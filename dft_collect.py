#!/usr/bin/env python3
"""
dft_collect.py -- run this on every machine. It writes ONE zip for the DFT dashboard.

  python3 dft_collect.py                               shows a numbered list of folders once, then remembers your choice
  python3 dft_collect.py --name PC-1 /path/to/runs     no questions (several folders are possible)
  python3 dft_collect.py --setup                       change the remembered answers

Then copy the zip into  I:\\DFT_Dashboard\\inbox  on your main PC.

It only READS your calculation folders. Needs Python 3.6+, no packages.
WAVECAR, CHGCAR, vasprun.xml and POTCAR are never copied (only the POTCAR titles are noted).
"""
# This file is plain ASCII on purpose, for servers with old language settings.
import hashlib
import json
import math
import os
import re
import sys
import time
import zipfile


# ======================================================================================================
# 1. READING VASP FOLDERS  (same rules as dft_tracker.py)
# ======================================================================================================
STAGES = ["pre", "relax", "eos", "scf", "dos", "band", "elastic", "soc", "phonon"]
HEAD = {"pre": "PRE", "relax": "RELAX", "eos": "EOS", "scf": "SCF", "dos": "DOS", "band": "BAND", "elastic": "ELAST",
        "soc": "SOC", "phonon": "PHON"}
NEEDS = {"relax": ["pre"], "eos": ["relax"], "scf": ["relax"], "dos": ["scf"], "band": ["scf"], "elastic": ["relax"],
         "soc": ["scf"], "phonon": ["scf"]}
STALE_MIN = 60            # a run without new output for this many minutes counts as stopped
OLD = 2 * 3600            # a machine not scanned for this many seconds is shown as an old picture
TAIL = 1000000            # bytes read from the end of an OUTCAR
MARK_BEGIN, MARK_END = "<<<DFT_TRACKER", "DFT_TRACKER>>>"

ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr
Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os
Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm""".split())


# ======================================================================================================
# 1. READING VASP FOLDERS
# ======================================================================================================
def read_text(path, limit=None):
    """Whole file, or only its last `limit` bytes."""
    try:
        with open(path, "rb") as fh:
            if limit:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - limit))
            return fh.read().decode("utf-8", "ignore")
    except OSError:
        return ""


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def to_float(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def to_int(s, default):
    v = to_float((str(s).split() or [""])[0])
    return default if v is None else int(v)


def parse_incar(path):
    out = {}
    for line in read_text(path).splitlines():
        for part in re.split(r"[#!]", line)[0].split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                out[k.strip().upper()] = v.strip()
    return out


def reduce_comp(comp):
    g = 0
    for n in comp.values():
        g = math.gcd(g, n)
    return {k: v // g for k, v in comp.items()} if g else {}


def comp_key(comp):
    return "".join("%s%d" % (k, comp[k]) for k in sorted(comp))


def formula_comp(text):
    """'Mn2OsAl' -> {'Mn': 2, 'Os': 1, 'Al': 1}; None if the text is not a formula."""
    if not re.match(r"^(?:[A-Z][a-z]?\d*)+$", text or ""):
        return None
    comp = {}
    for el, n in re.findall(r"([A-Z][a-z]?)(\d*)", text):
        if el not in ELEMENTS or n == "0":
            return None
        comp[el] = comp.get(el, 0) + int(n or 1)
    return reduce_comp(comp) or None


def name_key(name):
    comp = formula_comp(name)
    return comp_key(comp) if comp else name


def poscar_formula(folder):
    for f in ("POSCAR", "CONTCAR"):
        lines = read_text(os.path.join(folder, f)).splitlines()[:8]
        if len(lines) < 7:
            continue
        el = [re.split(r"[_/]", t)[0] for t in lines[5].split()]
        num = lines[6].split()
        if el and len(el) == len(num) and all(e in ELEMENTS for e in el) and all(n.isdigit() for n in num):
            comp, order = {}, []
            for e, n in zip(el, num):
                if e not in comp:
                    order.append(e)
                comp[e] = comp.get(e, 0) + int(n)
            comp = reduce_comp(comp)
            if comp:
                return comp, "".join(e + (str(comp[e]) if comp[e] > 1 else "") for e in order)
    return None, None


def poscar_atoms(folder):
    """Number of atoms: energies of L21 and XA are compared per atom."""
    for f in ("POSCAR", "CONTCAR"):
        num = (read_text(os.path.join(folder, f)).splitlines()[6:7] or [""])[0].split()
        if num and all(n.isdigit() for n in num):
            return sum(int(n) for n in num)
    return None


def material_of(folder, parts):
    """(key, name). The POSCAR decides what it is; a folder name with the same composition decides how it is written."""
    comp, name = poscar_formula(folder)
    words = [w for p in reversed(parts) for w in re.split(r"[^A-Za-z0-9]+", p)]
    if comp:
        for w in words:
            if formula_comp(w) == comp and (len(comp) > 1 or len(w) <= 2):
                return comp_key(comp), w
        return comp_key(comp), name
    for w in words:
        c = formula_comp(w)
        if c and len(c) > 1 and any(ch.islower() for ch in w):
            return comp_key(c), w
    top = parts[1] if len(parts) > 2 else parts[0]
    return top, top


# folder names, most specific meaning first: 10_phonon/1_relax is part of the phonons, not the relaxation
NAME_RULES = [
    ("phonon", r"^(phonon\w*|phonopy|dfpt|ph)$"),
    ("soc", r"^(soc|ncl|noncollinear|mae|socband|socdos)$"),
    ("eos", r"^(eos|birch|murnaghan|volumes?)$"),
    ("elastic", r"^(elast\w*|elas|mech|mechanical|cij)$"),
    ("prep", None),
    ("band", r"^(bands?|bandstructure|bs)$"),
    ("dos", r"^(dos|tdos|pdos|ldos)$"),
    ("scf", r"^(scf|static|selfconsistent)$"),
    ("relax", r"^(relax\w*|opt|optimi[sz]ation|vcrelax|geo|geoopt)$"),
]
PREP = re.compile(r"relax_?mag|relax_?pre|screen|converg|conv_?test|encut_?test|kpoints?_?test", re.I)
SKIP_DIR = re.compile(r"^(\.|__|00_|plots?$|html$|backup)|\.(try|prev|old|bak)\d*$", re.I)
MARKERS = {
    "phonon": {"phonon_bands.dat", "phonopy_params.yaml", "thermal_properties.dat", "thermal_properties.yaml",
               "band.yaml", "total_dos.dat", "mesh.yaml"},
    "eos": {"eos_data.dat", "EOS_data.csv", "EOS_fits.json"},
}


def stage_from_names(parts):
    """(stage, number of path parts that belong to it) from the folder names, else (None, 0)."""
    for stage, pat in NAME_RULES:
        for i, p in enumerate(parts):
            if stage == "prep":
                hit = PREP.search(p)
            else:
                hit = any(re.match(pat, w) for w in re.split(r"[^a-z]+", p.lower()) if w)
            if hit:
                return stage, i + 1
    return None, 0


def is_true(v):
    return (v or "").upper().lstrip(".").startswith("T")


def stage_from_inputs(folder, incar):
    ibrion = to_int(incar.get("IBRION", ""), -1)
    if is_true(incar.get("LSORBIT")):
        return "soc"
    if ibrion in (5, 6, 7, 8):
        return "elastic" if ibrion in (5, 6) and to_int(incar.get("ISIF", ""), 2) >= 3 else "phonon"
    if to_int(incar.get("NSW", ""), 0) > 0 and ibrion in (0, 1, 2, 3):
        return "relax"
    kp = read_text(os.path.join(folder, "KPOINTS")).splitlines()
    if len(kp) > 2 and kp[2].strip()[:1].lower() == "l":
        return "band"
    if to_int(incar.get("ICHARG", ""), 2) >= 10:
        return "dos"
    return "scf"


def vasp_folders():
    """Working folders of running VASP programs (Linux only)."""
    found = set()
    if not os.path.isdir("/proc"):
        return found
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return found
    for p in pids:
        try:
            with open("/proc/%s/comm" % p) as fh:
                if "vasp" in fh.read().lower():
                    found.add(os.path.realpath(os.readlink("/proc/%s/cwd" % p)))
        except OSError:
            continue
    return found


def read_oszicar(path):
    return read_oszicar_text(read_text(path, 8000000))


def read_oszicar_text(text):
    """List of ionic steps: {'n': electronic iterations, 'de': [...], 'E': energy or None}; the last may be unfinished."""
    steps, cur = [], None
    for line in text.splitlines():
        m = re.match(r"\s*[A-Z]{3}:\s*(\d+)\s+(\S+)\s+(\S+)", line)
        if m:
            if cur is None:
                cur = {"n": 0, "de": [], "E": None}
                steps.append(cur)
            cur["n"] = int(m.group(1))
            v = to_float(m.group(3))
            if v:
                cur["de"].append(abs(v))
            continue
        m = re.search(r"\bE0=\s*(\S+)", line)
        if m and "F=" in line:
            if cur is None:
                cur = {"n": 0, "de": [], "E": None}
                steps.append(cur)
            cur["E"] = to_float(m.group(1))
            mag = re.search(r"mag=\s*(\S+)", line)
            cur["M"] = to_float(mag.group(1)) if mag else None
            cur = None
    return steps


def analyse(folder, files, stage, incar, now, active):
    """State of ONE VASP run: ready | running | done | failed."""
    j = lambda f: os.path.join(folder, f)
    r = {"state": "ready", "frac": None, "note": "inputs ready, not started", "E": None,
         "mtime": max(mtime(j(f)) for f in ("INCAR", "POSCAR", "OUTCAR"))}
    seen = max([mtime(j(f)) for f in ("OUTCAR", "OSZICAR", "vasp.log", "vasp.out") if f in files] or [0.0])
    alive = os.path.realpath(folder) in active
    recent = seen and now - seen < STALE_MIN * 60
    if "OUTCAR" not in files or not os.path.getsize(j("OUTCAR")):
        if alive or recent:
            r.update(state="running", note="starting", mtime=seen or now)
        elif seen:
            r.update(state="failed", note="stopped right after the start", mtime=seen)
        return r
    r["mtime"] = seen
    tail = read_text(j("OUTCAR"), TAIL)
    steps = read_oszicar(j("OSZICAR")) if "OSZICAR" in files else []
    energies = [s["E"] for s in steps if s["E"] is not None]
    r["E"] = energies[-1] if energies else None
    r["M"] = ([s.get("M") for s in steps if s["E"] is not None] or [None])[-1]
    ibrion, nsw = to_int(incar.get("IBRION", ""), -1), to_int(incar.get("NSW", ""), 0)
    nelm = to_int(incar.get("NELM", ""), 60)
    finite = ibrion in (5, 6)
    moving = nsw > 0 and ibrion in (0, 1, 2, 3)

    if "General timing and accounting informations" in tail:
        good, bad = tail.rfind("aborting loop because EDIFF is reached"), tail.rfind("aborting loop EDIFF was not reached")
        full = [s for s in steps if s["n"] >= nelm]
        last_full = bool(steps) and steps[-1]["n"] >= nelm and not (good > bad and good > tail.rfind("Iteration "))
        if finite and len(full) > 0:
            r.update(state="failed", note="%d of %d displacements not converged (NELM)" % (len(full), len(steps)))
        elif bad > good or last_full:
            r.update(state="failed", note="electrons not converged (NELM %d)" % nelm)
        elif moving and ibrion != 0 and "reached required accuracy" not in tail:
            r.update(state="failed", note="not relaxed after %d steps" % len(energies))
        else:
            r.update(state="done", note="converged", frac=1.0)
        return r

    # not finished: running or stopped
    if finite:
        m = re.findall(r"Total:\s*(\d+)\s*/\s*(\d+)", tail)
        if m and int(m[-1][1]):
            i, n = int(m[-1][0]), int(m[-1][1])
            r["frac"], r["note"] = max(0, i - 1) / float(n), "displacement %d of %d" % (i, n)
        else:
            r["note"] = "%d displacements finished" % len(energies)
    elif moving:
        r["note"] = "ionic step %d (limit %d)" % (max(1, len(steps)), nsw)
    elif steps:
        s, target = steps[-1], to_float((incar.get("EDIFF", "1E-4").split() or ["1E-4"])[0].upper().replace("D", "E"))
        r["note"] = "iteration %d" % s["n"]
        if s["de"]:
            r["note"] += ", dE %.0E" % s["de"][-1]
            top = max(s["de"])
            if target and target > 0 and top > target:
                f = math.log(top / s["de"][-1]) / math.log(top / target)
                r["frac"] = max(0.0, min(0.95, f))
    else:
        r["note"] = "starting"
    if alive or recent:
        r["state"] = "running"
    else:
        r.update(state="failed", note="stopped at " + r["note"], frac=None)
    return r


def count_displacements(folder, files):
    n = sum(1 for f in files if re.match(r"^POSCAR-\d{3,}$", f) and int(f[7:]) > 0)
    if "phonopy_disp.yaml" in files:
        n = max(n, len(re.findall(r"^- atom:", read_text(os.path.join(folder, "phonopy_disp.yaml")), re.M)))
    return n


def scan(machine, roots, cache=None):
    """Read all folders below the roots -> one small dictionary (the 'snapshot' of this machine)."""
    now, active = time.time(), vasp_folders()
    runs, units, problems, seen = [], {}, [], set()
    for root in roots:
        root = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(root):
            problems.append("folder not found: " + root)
            continue
        base = os.path.basename(root) or root
        for d, subs, files in os.walk(root):
            rel = [] if d == root else os.path.relpath(d, root).split(os.sep)
            subs[:] = sorted(s for s in subs if not SKIP_DIR.search(s)) if len(rel) < 9 else []
            real = os.path.realpath(d)
            if real in seen:
                subs[:] = []
                continue
            seen.add(real)
            stage, depth = stage_from_names(rel)
            for st, names in MARKERS.items():
                if stage == st:
                    unit = os.path.join(root, *rel[:depth])
                    u = units.setdefault(unit, {"marker": False, "total": 0})
                    u["marker"] = u["marker"] or bool(names & set(files))
                    if st == "phonon":
                        u["total"] = max(u["total"], count_displacements(d, files))
            if "INCAR" not in files:
                continue
            incar = parse_incar(os.path.join(d, "INCAR"))
            if stage not in ("phonon", "soc", "prep") and is_true(incar.get("LSORBIT")):
                stage, depth = "soc", len(rel)
            if stage is None:
                stage, depth = stage_from_inputs(d, incar), len(rel)
            stamp = (mtime(os.path.join(d, "OUTCAR")), mtime(os.path.join(d, "INCAR")))
            old = cache.get(d) if cache is not None else None
            if old and old[0] == stamp and old[1]["state"] == "done":
                runs.append(old[1])
                continue
            r = analyse(d, files, stage, incar, now, active)
            key, name = material_of(d, [base] + rel)
            r.update(key=key, name=name, stage=stage, path=d, unit=os.path.join(root, *rel[:depth]))
            if stage == "prep":
                r["n"] = poscar_atoms(d)
                if r["unit"] not in units:                  # main_dft.py writes down how many candidates it will compare
                    plan = load_json(os.path.join(os.path.dirname(r["unit"]), "workflow_settings.json"), {})
                    c = plan.get("candidates") if isinstance(plan, dict) else None
                    units[r["unit"]] = {"marker": False, "total": len(c) if isinstance(c, list) else 0}
            runs.append(r)
            if cache is not None:
                cache[d] = (stamp, r)
    return {"format": 1, "machine": machine, "time": now, "runs": runs, "units": units, "problems": problems}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


# ======================================================================================================
# 2. NUMBERS FROM ONE RUN
# ======================================================================================================
RUN_FILES = ["INCAR", "KPOINTS", "POSCAR", "CONTCAR", "OSZICAR"]
BIG_FILES = ["DOSCAR", "EIGENVAL"]                          # only for the stages that need them
EXTRA = re.compile(r"^(EOS_data\.csv|EOS_fits\.json|elastic_summary\.json|soc_summary\.json|phonon_bands\.dat|phonon_dos\.dat"
                   r"|thermal_properties\.dat|band\.yaml|\w*REPORT\w*\.md)$")
LOOSE = re.compile(r"^(POSCAR|CONTCAR)([_.]\w[\w.+-]*)?$|\.(vasp|poscar)$", re.I)
MAX_FILE = 150 * 1000 * 1000


def read_head(path, limit):
    try:
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", "ignore")
    except OSError:
        return ""


def last(pattern, text):
    m = re.findall(pattern, text)
    return m[-1] if m else None


def site_moments(tail, axis):
    """Last 'magnetization (x)' table of the OUTCAR: total moment of every atom."""
    i = tail.rfind("magnetization (%s)" % axis)
    if i < 0:
        return None
    out = []
    for line in tail[i:].splitlines()[1:]:
        w = line.split()
        if len(w) >= 4 and w[0].isdigit() and int(w[0]) == len(out) + 1:
            out.append(to_float(w[-1]))
        elif out:
            break
    return out if out and None not in out else None


def elastic_matrix(tail):
    """TOTAL ELASTIC MODULI in GPa, VASP order XX YY ZZ XY YZ ZX -> Voigt order XX YY ZZ YZ ZX XY."""
    i = tail.rfind("TOTAL ELASTIC MODULI")
    if i < 0:
        return None
    rows = []
    for line in tail[i:].splitlines()[1:14]:
        w = line.split()
        if len(w) == 7 and w[0] in ("XX", "YY", "ZZ", "XY", "YZ", "ZX"):
            rows.append([to_float(x) for x in w[1:]])
    if len(rows) != 6 or any(None in r for r in rows):
        return None
    o = [0, 1, 2, 4, 5, 3]
    return [[rows[a][b] / 10.0 for b in o] for a in o]


def details(folder):
    """Settings and results that are only in the OUTCAR."""
    f = os.path.join(folder, "OUTCAR")
    head, tail = read_head(f, 3000000), read_text(f, 3000000)
    d = {}
    if not head:
        return d
    first = lambda pat: (re.search(pat, head) or [None, None])[1]
    d["vasp"] = first(r"vasp\.([\w.]+)")
    titles = []
    for t in re.findall(r"TITEL\s*=\s*(.+)", head):
        if t.strip() not in titles:
            titles.append(t.strip())
    d["potcar"] = titles
    for key, pat in (("encut", r"\bENCUT\s*=\s*([\d.]+)"), ("ispin", r"\bISPIN\s*=\s*(\d)"), ("nk", r"\bNKPTS\s*=\s*(\d+)"),
                     ("nions", r"\bNIONS\s*=\s*(\d+)"), ("nelect", r"\bNELECT\s*=\s*([\d.]+)"), ("ismear", r"\bISMEAR\s*=\s*(-?\d+)")):
        d[key] = to_float(first(pat))
    d["gga"] = first(r"\n\s*GGA\s*=\s*(\S+)")
    d["soc"] = (first(r"\bLSORBIT\s*=\s*(\S)") or "F") == "T"
    d["ldau"] = (first(r"\n\s*LDAU\s*=\s*(\S)") or "F") == "T"
    d["efermi"] = to_float(last(r"E-fermi\s*:\s*([-\d.]+)", tail))
    d["volume"] = to_float(last(r"volume of cell\s*:\s*([\d.]+)", tail) or last(r"volume of cell\s*:\s*([\d.]+)", head))
    d["pressure"] = to_float(last(r"external pressure\s*=\s*([-\d.]+)", tail))
    d["seconds"] = to_float(last(r"Elapsed time \(sec\):\s*([\d.]+)", tail))
    axes = [site_moments(tail, a) for a in "xyz"]
    axes = [a for a in axes if a]
    if axes:                                                # with SOC: the axis that carries the moments
        d["moments"] = max(axes, key=lambda a: sum(abs(v) for v in a))
    d["elastic"] = elastic_matrix(tail)
    d["finger"] = hashlib.md5(tail[-20000:].encode("utf-8", "ignore")).hexdigest()
    return d


def is_displacement(run):
    return bool(re.search(r"(?i)[\\/]dis\w*[-_]?\d+$", run["path"]))


def wanted_files(run):
    names = list(RUN_FILES)
    if run["stage"] in ("dos", "band", "scf", "soc") and run["state"] == "done":
        names += BIG_FILES
    out = []
    for n in names:
        p = os.path.join(run["path"], n)
        if os.path.isfile(p) and 0 < os.path.getsize(p) < MAX_FILE:
            out.append(n)
    return out


def side_files(roots):
    """Analysis files and loose structures: [(kind, path)]."""
    out = []
    for root in roots:
        for d, subs, files in os.walk(os.path.abspath(os.path.expanduser(root))):
            subs[:] = sorted(s for s in subs if not SKIP_DIR.search(s))
            for f in sorted(files):
                p = os.path.join(d, f)
                if EXTRA.match(f):
                    kind = "extra"
                elif LOOSE.search(f) and "INCAR" not in files:
                    kind = "structure"
                else:
                    continue
                try:
                    if 0 < os.path.getsize(p) < MAX_FILE:
                        out.append((kind, p))
                except OSError:
                    pass
    return out


def write_zip(name, roots, folder):
    roots = [os.path.abspath(os.path.expanduser(r)) for r in roots]
    print("   reading folders ...")
    snap = scan(name, roots)
    snap.update(format=2, roots=roots, files=[])
    stamp = time.strftime("%Y-%m-%d_%H%M", time.localtime(snap["time"]))
    out = os.path.join(folder, "%s_%s.zip" % (re.sub(r"[^A-Za-z0-9_-]+", "_", name), stamp))
    with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        def add(path, arc):
            try:
                with open(path, "rb") as fh:
                    info = zipfile.ZipInfo(arc, time.localtime()[:6])
                    info.compress_type = zipfile.ZIP_DEFLATED
                    z.writestr(info, fh.read())
                return True
            except OSError as exc:
                snap["problems"].append("cannot read %s: %s" % (path, exc.strerror))
                return False
        for i, r in enumerate(snap["runs"]):
            r["d"], r["files"] = details(r["path"]), {}
            for n in wanted_files(r):
                arc = "runs/%05d/%s" % (i, n)
                if add(os.path.join(r["path"], n), arc):
                    r["files"][n] = arc
        for i, (kind, p) in enumerate(side_files(roots)):
            arc = "side/%05d_%s" % (i, os.path.basename(p))
            if add(p, arc):
                snap["files"].append({"kind": kind, "path": p, "arc": arc, "time": mtime(p)})
        z.writestr("manifest.json", json.dumps(snap))
    os.replace(out + ".part", out)
    return out, snap


def printable(text):
    """Folder names with characters that this terminal cannot show must not stop the program."""
    enc = sys.stdout.encoding or "ascii"
    return text.encode(enc, "backslashreplace").decode(enc)


def count_runs(folder, until):
    """Number of VASP runs (folders with an INCAR) in and below a folder; None if there was no time to finish."""
    n = 0
    for d, subs, files in os.walk(folder):
        if time.time() > until:
            return None
        rel = [] if d == folder else os.path.relpath(d, folder).split(os.sep)
        subs[:] = [s for s in subs if not SKIP_DIR.search(s)] if len(rel) < 9 else []
        n += "INCAR" in files
    return n


def subfolders(folder):
    try:
        names = [f for f in os.listdir(folder) if not SKIP_DIR.search(f) and os.path.isdir(os.path.join(folder, f))]
    except OSError as exc:
        print("   cannot open this folder: %s" % exc.strerror)
        return []
    return sorted(names, key=lambda s: [int(t) if t.isdecimal() else t.lower() for t in re.split(r"(\d+)", s)])


def inside(path, parent):
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def parse_numbers(text, top):
    """'1 3 5-7' or '1,3,5-7' -> [1, 3, 5, 6, 7]; None if something is not a number from 1 to top."""
    out = []
    for w in re.sub(r"\s*-\s*", "-", text).replace(",", " ").split():
        m = re.match(r"^([0-9]+)(?:-([0-9]+))?$", w)
        if not m:
            return None
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if not 1 <= a <= b <= top:
            return None
        out += [i for i in range(a, b + 1) if i not in out]
    return out


def choose_folders(start):
    """Menu: folders are chosen by number, nothing has to be typed by name."""
    here, chosen, counts = os.path.abspath(start), [], {}
    while True:
        names = subfolders(here)
        paths = [os.path.join(here, n) for n in names]
        until = time.time() + 5
        for p in paths:
            if counts.get(p) is None:
                counts[p] = count_runs(p, until)
        print("\n   Folders in  %s\n" % printable(here))
        wide = min(44, max([len(n) for n in names] or [0]))
        for i, (n, p) in enumerate(zip(names, paths), 1):
            c = counts[p]
            info = "not counted" if c is None else "no runs" if not c else "%d run%s" % (c, "s" * (c > 1))
            mark = "x" if any(inside(p, r) for r in chosen) else " "
            print("   %3d  [%s] %s   %s" % (i, mark, printable(n).ljust(wide), info))
        if not names:
            print("        (no folders in here)")
        if chosen:
            print("\n   Chosen:")
            for r in chosen:
                print("     " + printable(r))
        print("\n   1 3 5-7   choose these numbers (again = remove)      a   everything in this folder")
        print("   o 2       open folder 2                              u   one folder up")
        print("   Enter     finished                                   q   quit")
        v = input("\n   Your choice: ").strip().lower()
        picks = []
        if not v:
            if chosen:
                return chosen
            print("\n   ! Nothing chosen yet. Type a number, or  a  for everything.")
        elif v == "q":
            return []
        elif v == "u":
            here = os.path.dirname(here)
        elif v == "a":
            picks = [here]
        elif re.match(r"^o\s*[0-9]+$", v):
            i = int(v[1:])
            if 1 <= i <= len(paths):
                here = paths[i - 1]
            else:
                print("\n   ! There is no folder number %d." % i)
        else:
            nums = parse_numbers(v, len(paths))
            if nums is None:
                print("\n   ! Not understood: %s   (numbers go from 1 to %d)" % (printable(v), len(paths)))
            picks = [paths[i - 1] for i in nums or []]
        for p in picks:
            if p in chosen:
                chosen.remove(p)
            elif any(inside(p, r) for r in chosen):
                print("\n   ! %s is already included in a chosen folder." % printable(os.path.basename(p)))
            else:                                           # a folder replaces its own subfolders: nothing is read twice
                chosen = [r for r in chosen if not inside(r, p)] + [p]


def ask_name(default=""):
    while True:
        v = input("   Name of this machine, e.g. PC-1%s: " % (" [%s]" % default if default else "")).strip() or default
        if v:
            return v


def main(argv):
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    here = os.path.dirname(os.path.abspath(__file__))
    cfg_file = os.path.join(here, "dft_collect.json")
    cfg, args, name = load_json(cfg_file, {}), list(argv), None
    if "--name" in args:
        i = args.index("--name")
        if i + 1 >= len(args):
            print(__doc__)
            return 1
        name = args[i + 1]
        del args[i:i + 2]
    setup = "--setup" in args
    roots = [a for a in args if not a.startswith("--")]
    if roots:
        name = name or cfg.get("name") or ask_name()
    else:
        gone = [r for r in cfg.get("roots", []) if not os.path.isdir(r)]
        if cfg.get("name") and cfg.get("roots") and not setup and not gone:
            name, roots = name or cfg["name"], cfg["roots"]
        else:
            for r in gone:
                print("   ! This folder does not exist any more: " + printable(r))
            print("\n   Your answers are remembered in dft_collect.json   (change them: python3 dft_collect.py --setup)\n")
            name = name or (cfg["name"] if gone and not setup and cfg.get("name") else ask_name(cfg.get("name", "")))
            roots = choose_folders(here)
            if not roots:
                print("   Stopped, nothing was written.")
                return 1
    missing = [r for r in roots if not os.path.isdir(os.path.expanduser(r))]
    if not name or not roots or missing:
        print("   " + ("Folder not found: " + ", ".join(missing) if missing else "A name and at least one folder are needed."))
        return 1
    try:
        with open(cfg_file, "w") as fh:
            json.dump({"name": name, "roots": [os.path.abspath(os.path.expanduser(r)) for r in roots]}, fh, indent=1)
    except OSError:
        pass
    out, snap = write_zip(name, roots, here if os.access(here, os.W_OK) else os.getcwd())
    count = {}
    for r in snap["runs"]:
        count[r["state"]] = count.get(r["state"], 0) + 1
    print("   %d runs: %s" % (len(snap["runs"]), ", ".join("%d %s" % (n, s) for s, n in sorted(count.items())) or "none found"))
    for p in snap["problems"]:
        print("   ! " + p)
    print("\n   Wrote  %s  (%.1f MB)\n   Copy it into  I:\\DFT_Dashboard\\inbox\n" % (out, os.path.getsize(out) / 1e6))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except EOFError:
        sys.exit("\n   The questions need a terminal. Without one:  python3 dft_collect.py --name PC-1 /path/to/runs")
    except KeyboardInterrupt:
        sys.exit("\n   stopped")
