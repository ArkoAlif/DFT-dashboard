#!/usr/bin/env python3
"""
dft_tracker.py -- DFT MISSION CONTROL: one screen for all VASP runs on all your machines.

  python dft_tracker.py                      show everything (the first start asks a few questions)
  python dft_tracker.py live                 stay open, refresh by itself, type /commands   (q = quit)
  python dft_tracker.py demo                 example screen with invented data

  python dft_tracker.py show Mn2OsAl         every run of one material, with folders and energies
  python dft_tracker.py skip Mn2OsAl phonon  this material does not need this stage
  python dft_tracker.py need Mn2OsAl phonon  it needs it again
  python dft_tracker.py add Mn2OsGa          plan a material that has no runs yet
  python dft_tracker.py forget Mn2OsGa       hide a material          (add = show it again)

  python dft_tracker.py export               no ssh on this PC? writes one small file to carry over
  python dft_tracker.py import FILE          reads that file on another machine
  python dft_tracker.py setup                change the answers of the first start

Options:  --offline  do not contact the server       --ascii  plain characters       --no-color

It only READS calculation folders. Needs Python 3.6+, no packages. Works in PowerShell and in a Linux terminal.
Its own files (tracker_config.json, tracker_data/) are next to this script; on the server: ~/.dft_tracker_hub/
"""
# This file is plain ASCII on purpose: it is also sent through ssh to servers with old language settings.
import json
import math
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time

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
    """List of ionic steps: {'n': electronic iterations, 'de': [...], 'E': energy or None}; the last may be unfinished."""
    steps, cur = [], None
    for line in read_text(path, 8000000).splitlines():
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


# ======================================================================================================
# 2. FROM RUNS TO "WHAT IS DONE, WHAT IS MISSING"
# ======================================================================================================
RANK = {"missing": 0, "ready": 1, "partial": 2, "failed": 3, "done": 4, "running": 5}


def unit_state(stage, runs, extra):
    """State of one stage folder, which can hold several VASP runs."""
    by = lambda s: [r for r in runs if r["state"] == s]
    newest = lambda rs: max(rs, key=lambda r: r["mtime"])
    done, live, bad = by("done"), by("running"), by("failed")
    out = {"frac": None, "E": None, "time": max(r["mtime"] for r in runs), "path": runs[0]["unit"]}
    if not (done or live or bad):
        return dict(out, state="ready", note="inputs ready, not started")
    if stage in ("relax", "scf", "dos", "band", "elastic"):
        r = newest(live or done + bad)
        return dict(out, state=r["state"], note=r["note"], frac=r["frac"], E=r["E"], path=r["path"])

    count = "%d of %d runs finished" % (len(done), len(runs))
    if stage == "phonon":
        disp = [r for r in done if re.search(r"(?i)^dis\w*[-_]?0*[1-9]\d*$", os.path.basename(r["path"].replace("\\", "/")))]
        total = extra.get("total") or 0
        if total:
            count = "%d of %d displacements" % (min(len(disp), total), total)
            out["frac"] = min(len(disp), total) / float(total)
    if live:
        r = newest(live)
        if len(runs) == 1:
            out["frac"], count = r["frac"], r["note"]
        return dict(out, state="running", note=count, path=r["path"])
    out["frac"] = None
    if stage in ("eos", "phonon") and extra.get("marker"):
        return dict(out, state="done", note="finished and analysed", frac=1.0)
    if bad:
        r = newest(bad)
        return dict(out, state="failed", note=r["note"], path=r["path"])
    if by("ready"):
        return dict(out, state="partial", note=count)
    if stage == "soc":
        r = newest(done)
        return dict(out, state="done", note="%d run%s converged" % (len(done), "s" * (len(done) > 1)), frac=1.0, E=r["E"])
    if stage == "eos":
        if len(done) >= 5:
            return dict(out, state="done", note="%d volumes finished" % len(done), frac=1.0)
        return dict(out, state="partial", note="only %d volumes" % len(done))
    return dict(out, state="partial", note=count + ", analysis missing")


MAG = {"FM": "FM", "FIM": "FiM", "AFM": "AFM", "NM": "NM"}
PHASE = re.compile(r"(?i)^(L21|XA|Y1|D022|DO22|C1B|A2|B2)$")
SAME_MEV = 0.01           # energies closer than this (meV/atom) are the same solution


def path_parts(path):
    return [p for p in re.split(r"[\\/]+", path) if p]


def words_of(part):
    return [w for w in re.split(r"[^A-Za-z0-9]+", part) if w]


def candidate(r):
    """01_relax_mag/L21/FM -> (('L21', 'FM'), 'relax').  02_screening/<name>/<state>/static -> (..., 'static')."""
    up = path_parts(r["unit"])
    parts, kind = path_parts(r["path"])[len(up):], "relax"
    if parts and parts[-1].lower() in ("relax", "static"):
        kind = parts.pop().lower()
    parts = [MAG.get(p.upper(), p) for p in parts] or [MAG[w.upper()] for w in words_of(up[-1]) if w.upper() in MAG][:1] or [up[-1]]
    if len(parts) == 1:                                     # Mn2OsAl_XA/01_relax_mag/FM: the phase is in a folder above
        above = [w for p in reversed(up[-3:]) for w in words_of(p) if PHASE.match(w)]
        parts = above[:1] + parts
    return tuple(parts), kind


def precheck(items):
    """Ground-state search of one material. items = [(machine, scan time, run, planned candidates)], all machines together.
    The winner is the lowest energy per atom, and it is named only when every candidate has converged."""
    tests = [i for i in items if not re.search(r"(?i)relax_?mag|relax_?pre|screen", path_parts(i[2]["unit"])[-1])]
    items = [i for i in items if i not in tests]
    empty = {"state": "missing", "note": "", "frac": None, "machine": "", "path": "", "time": 0, "E": None, "rows": [], "gs": None}
    if not items:
        now = [i for i in tests if i[2]["state"] == "running"]
        if now:                                             # ENCUT / k-mesh test: preparation, but no ground state
            mach, seen, r, _ = now[0]
            return dict(empty, state="running", note="convergence test", machine=mach, seen=seen, path=r["path"], time=r["mtime"])
        return empty
    cand = {}
    for mach, seen, r, _ in items:
        label, kind = candidate(r)
        old = cand.setdefault(label, {}).get(kind)
        if old is None or (RANK[r["state"]], r["mtime"]) > (RANK[old[2]["state"]], old[2]["mtime"]):
            cand[label][kind] = (mach, seen, r)
    rows = []
    for label, kinds in cand.items():
        best = kinds.get("relax") or kinds["static"]
        active = [k for k in kinds.values() if k[2]["state"] in ("running", "failed")] or [best]
        mach, seen, r = active[0]
        ea = {k: v[2]["E"] / v[2]["n"] for k, v in kinds.items() if v[2]["state"] == "done" and v[2].get("n") and v[2]["E"] is not None}
        last = (kinds["static"] if "static" in ea else best)[2]
        row = {"label": label, "state": r["state"], "note": r["note"], "machine": mach, "seen": seen, "path": r["path"],
               "time": r["mtime"], "relax": ea.get("relax"), "static": ea.get("static"), "M": last.get("M"), "dE": None}
        if row["state"] == "done" and not ea:
            row.update(state="failed", note="no energy per atom: update the tracker on " + mach if "n" not in r else "no energy found")
        rows.append(row)
    # same order as in the workflow scripts: accurate static rechecks first, then the screening energies
    big = float("inf")
    rows.sort(key=lambda x: (x["static"] is None, x["static"] if x["static"] is not None else big if x["relax"] is None else x["relax"]))
    for x in rows:
        kind = "static" if x["static"] is not None and rows[0]["static"] is not None else "relax"
        if x[kind] is not None and rows[0][kind] is not None:
            x["dE"] = 1e3 * (x[kind] - rows[0][kind])
    # planned number: from the settings file, or a full table of phases x magnetic states
    two = [x["label"] for x in rows if len(x["label"]) == 2]
    total = max([len(rows), len(set(a for a, _ in two)) * len(set(b for _, b in two))] + [i[3] for i in items])
    by = lambda s: [x for x in rows if x["state"] == s]
    done, live, bad = by("done"), by("running"), by("failed")
    count = "%d/%d" % (len(done), total)
    lead = max(live or bad or rows, key=lambda x: x["time"])
    out = dict(empty, rows=rows, count=count, machine=lead["machine"], path=lead["path"], time=lead["time"], seen=lead["seen"])
    name = lambda x: " ".join(x["label"])
    if live:
        return dict(out, state="running", frac=len(done) / float(total), note="%s runs, now %s" % (count, ", ".join(name(x) for x in live)))
    if bad:
        return dict(out, state="failed", note="%s: %s" % (name(lead), lead["note"]))
    if len(done) < total:
        return dict(out, state="partial" if done else "ready", note=count + " runs finished")
    if total < 2:
        return dict(out, state="done", note="one candidate, nothing to compare", frac=1.0)
    return dict(out, state="done", frac=1.0, gs=rows[0]["label"], note="ground state %s, next %s +%.2f meV/atom" % (
        name(rows[0]), name(rows[1]), rows[1]["dE"] if rows[1]["dE"] is not None else 0.0))


def other_state(unit, name, pre):
    """'XA FM' if the folder names say that this run belongs to another candidate than the ground state, else ''."""
    same = [x["label"] for x in pre["rows"] if x["dE"] is not None and abs(x["dE"]) < SAME_MEV]
    phases = {x["label"][0].upper(): x["label"][0] for x in pre["rows"] if len(x["label"]) == 2 and len(x["label"][0]) > 1}
    phase = mag = None
    for part in reversed(path_parts(unit)[-3:]):
        words = words_of(part)
        phase = phase or ([phases[w.upper()] for w in words if w.upper() in phases] or [None])[0]
        mag = mag or ([MAG[w.upper()] for w in words if w.upper() in MAG] or [None])[0]
        if name in words:
            break
    fits = lambda c: (mag is None or c[-1] not in MAG.values() or c[-1] == mag) and (phase is None or len(c) < 2 or c[0] == phase)
    return "" if any(fits(c) for c in same) else " ".join(x for x in (phase, mag) if x)


def build(snaps, plan):
    """All snapshots + the checklist -> list of materials, each with one state per stage."""
    mats = {}
    for snap in snaps:
        groups = {}
        for r in snap["runs"]:
            groups.setdefault((r["key"], r["stage"], r["unit"]), []).append(r)
        for (key, stage, unit), runs in groups.items():
            m = mats.setdefault(key, {"key": key, "name": runs[0]["name"], "found": {}, "prep": []})
            if stage == "prep":
                planned = snap.get("units", {}).get(unit, {}).get("total") or 0
                m["prep"] += [(snap["machine"], snap["time"], r, planned) for r in runs]
                continue
            u = unit_state(stage, runs, snap.get("units", {}).get(unit, {}))
            u.update(machine=snap["machine"], seen=snap["time"], other="")
            m["found"].setdefault(stage, []).append(u)
    for key, (on, _) in plan.get("materials", {}).items():
        if on and key not in mats:
            mats[key] = {"key": key, "name": plan.get("names", {}).get(key, key), "found": {}, "prep": []}
        elif not on:
            mats.pop(key, None)
    out = []
    for key, m in mats.items():
        comp = formula_comp(m["name"])
        m["element"] = bool(comp and len(comp) == 1) and bool(m["found"]) and set(m["found"]) <= {"relax", "scf"}
        skip = plan.get("skip", {}).get(key, {})
        m["stages"] = {}
        pre = m["pre"] = precheck(m["prep"])
        if skip.get("pre", [False, 0])[0]:
            pre["gs"] = None
        for s in STAGES:
            units = m["found"].get(s, [])
            for u in units:
                u["other"] = other_state(u["path"], m["name"], pre) if pre["gs"] else ""
                if u["other"] and u["state"] in ("done", "failed", "partial", "running"):
                    u["note"] = "this is %s, the ground state is %s" % (u["other"], " ".join(pre["gs"]))
                    u["frac"], u["state"] = None, "running" if u["state"] == "running" else "failed"
            real = [u for u in units if u["state"] != "ready"]
            pick = [u for u in real if not u["other"]] or real or units
            best = max(pick, key=lambda u: (RANK[u["state"]], u["time"])) if pick else \
                {"state": "missing", "note": "", "frac": None, "machine": "", "path": "", "time": 0, "E": None}
            if s == "pre":
                best = pre
            best = dict(best)
            off = skip.get(s, [False, 0])[0] or (m["element"] and s not in ("relax", "scf"))
            if s == "pre" and "pre" not in skip and best["state"] == "missing" and m["found"]:
                off = True                                  # later stages exist and there never was a pre-check
            if off and (best["state"] in ("missing", "ready") or s == "pre"):
                best["state"] = "skip"
            m["stages"][s] = best
        need = [x for x in m["stages"].values() if x["state"] != "skip"]
        m["total"], m["done"] = len(need), sum(x["state"] == "done" for x in need)
        got = sum(1.0 if x["state"] == "done" else (x["frac"] or 0.0) if x["state"] == "running" else 0.0 for x in need)
        m["pct"] = got / len(need) if need else 1.0
        out.append(m)
    finished = lambda m: m["done"] == m["total"]
    busy = lambda m: min([{"running": 0, "failed": 1}.get(x["state"], 2) for x in m["stages"].values()])
    out.sort(key=lambda m: (finished(m), busy(m), -m["pct"], m["name"]))
    return out


def missing_of(m):
    """[(stage, reason to wait or '')] of everything that still has to be started."""
    out = []
    for s in STAGES:
        x = m["stages"][s]
        if x["state"] in ("missing", "ready", "partial"):
            wait = [p for p in NEEDS.get(s, []) if m["stages"][p]["state"] not in ("done", "skip")]
            out.append((s, wait[0] if wait else ""))
    return out


# ======================================================================================================
# 3. DRAWING
# ======================================================================================================
UNI = {"done": u"\u25cf", "running": u"\u25ba", "failed": u"\u25b2", "partial": u"\u25ca", "ready": u"\u25cb",
       "missing": u"\u25cb", "skip": u"\u00b7", "line": u"\u2500", "full": u"\u2588", "empty": u"\u2591",
       "tl": u"\u256d", "tr": u"\u256e", "bl": u"\u2570", "br": u"\u256f", "sub": u"\u2514", "dot": u"\u00b7", "v": u"\u2502", "gem": u"\u2666",
       "on": u"\u25cf", "off": u"\u25cb", "busy": u"\u2592"}
ASC = {"done": "o", "running": ">", "failed": "X", "partial": "%", "ready": ".", "missing": ".", "skip": " ", "line": "-",
       "full": "#", "empty": "-", "tl": "+", "tr": "+", "bl": "+", "br": "+", "sub": "`", "dot": "-", "v": "|", "gem": "*", "on": "*",
       "off": ".", "busy": "="}
COL = {"done": "38;5;114", "running": "38;5;111", "failed": "38;5;210", "partial": "38;5;179", "ready": "38;5;247",
       "missing": "38;5;247", "skip": "38;5;239", "dim": "38;5;245", "faint": "38;5;239", "bold": "1", "title": "1;38;5;173",
       "accent": "38;5;173", "head": "1;38;5;173", "": ""}
STYLE = {"g": UNI, "color": True}
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def paint(text, style=""):
    return "\x1b[%sm%s\x1b[0m" % (COL[style], text) if STYLE["color"] and COL[style] and text else text


def vlen(s):
    return len(ANSI.sub("", s))


def pad(s, w):
    return s + " " * max(0, w - vlen(s))


def cut(s, w):
    dots = u"\u2026" if STYLE["g"] is UNI else "~"
    return s if len(s) <= w else s[:max(0, w - 1)] + dots


def ago(t, now=None):
    s = max(0, (now or time.time()) - t)
    if s < 90:
        return "just now"
    if s < 5400:
        return "%dm ago" % round(s / 60)
    if s < 172800:
        return "%dh ago" % round(s / 3600)
    return "%dd ago" % round(s / 86400)


def bar(frac, w, style="done"):
    g = STYLE["g"]
    if frac is None:
        return paint(g["busy"] * w, style)
    n = int(round(max(0.0, min(1.0, frac)) * w))
    n = min(n, w - 1) if frac < 1 else w
    n = max(n, 1) if frac > 0 else n
    return paint(g["full"] * n, style) + paint(g["empty"] * (w - n), "faint")


def pct(x):
    return "%d%%" % (100 if x >= 1 else min(99, int(100 * x)))


def section(title, hint=""):
    return "   " + paint(title, "head") + ("   " + paint(hint, "dim") if hint else "")


def frame(title, rows, w, edge="faint", head="bold"):
    """Rounded box with the title in its upper border."""
    g, title = STYLE["g"], cut(title, w - 6)
    e = lambda s: paint(s, edge)
    out = [e(g["tl"] + g["line"] + " ") + paint(title, head) + e(" " + g["line"] * (w - 5 - len(title)) + g["tr"])]
    out += [e(g["v"]) + " " + pad(r, w - 4) + " " + e(g["v"]) for r in rows]
    return out + [e(g["bl"] + g["line"] * (w - 2) + g["br"])]


def crystal(frac):
    """A small lattice: its atoms light up from the bottom while the campaign gets finished."""
    g, nx, ny = STYLE["g"], 6, 3
    lit = int(frac * nx * ny + 1e-9)
    rows = []
    for y in range(ny):
        full = [(ny - 1 - y) * nx + x < lit for x in range(nx)]
        row = ""
        for x in range(nx):
            row += paint(g["on"], "accent") if full[x] else paint(g["off"], "faint")
            if x < nx - 1:
                row += paint(g["line"] * 3, "accent" if full[x] and full[x + 1] else "faint")
        rows.append(row)
        if y < ny - 1:
            rows.append((" " * 3).join(paint(g["v"], "accent" if f else "faint") for f in full))
    return rows


def track(m, cell):
    """The stages as stations on a line; the line is coloured up to where the material has come."""
    g, out = STYLE["g"], ""
    for i, s in enumerate(STAGES):
        st = m["stages"][s]["state"]
        out += paint(g[st], st)
        if i < len(STAGES) - 1:
            nxt = m["stages"][STAGES[i + 1]]["state"]
            both = st == "done" and nxt in ("done", "running")
            out += paint(" " + g["line"] * (cell - 3) + " ", "done" if both else "faint")
    return out


def card(title, lines, w, style):
    return frame(title, [t if "\x1b" in t else paint(cut(t, w - 4), st) for t, st in lines], w)


def wrap(text, w, most=2):
    ls = textwrap.wrap(text, w) or [""]
    if len(ls) > most:
        ls = ls[:most - 1] + [cut(" ".join(ls[most - 1:]), w)]
    return ls


def render(snaps, plan, width, messages=(), demo=False, now=None, most=4):
    now, g = now or time.time(), STYLE["g"]
    W = max(74, min(width - 4, 112))
    mats = build(snaps, plan)
    main = [m for m in mats if not m["element"]]
    states = [x["state"] for m in mats for x in m["stages"].values()]
    n = lambda *s: sum(x in s for x in states)
    need = sum(m["total"] for m in mats)
    total = sum(m["pct"] * m["total"] for m in mats) / need if need else 0.0

    # --- welcome panel: crystal on the left, machines and problems on the right
    lw = 29
    rw = W - 4 - lw - 3
    center = lambda s: " " * max(0, (lw - vlen(s)) // 2) + s
    left = [""] + [center(r) for r in crystal(total)] + [
        "", center(paint(pct(total), "title") + paint(" of the campaign done", "dim")),
        center(paint(time.strftime("%a %d %b  %H:%M", time.localtime(now)), "dim"))]
    right = [paint("Machines", "head")]
    for s in snaps:
        k = len(set(r["unit"] for r in s["runs"] if r["state"] == "running"))
        old = now - s["time"] > OLD
        right.append((paint(g["on"], "partial" if old else "done") if k else paint(g["off"], "dim")) + " " + pad(cut(s["machine"], 11), 13)
                     + pad(paint("%d %s" % (k, "ran then" if old else "running"), "partial" if old else "running") if k else paint("idle", "dim"), 12)
                     + paint(ago(s["time"], now) + (", old" if old else ""), "partial" if old else "dim"))
        right += [paint(cut("  " + p, rw), "failed") for p in s.get("problems", [])]
    if not snaps:
        right.append(paint("nothing scanned yet", "dim"))
    right += [paint(g["line"] * rw, "faint"), paint("Needs you", "head")]
    broken = [(m["name"], s) for m in mats for s in STAGES if m["stages"][s]["state"] == "failed"]
    for name, s in broken[:2]:
        right.append(paint(g["failed"], "failed") + " " + cut("%s  %s on %s" % (name, s, [m for m in mats if m["name"] == name][0]["stages"][s]["machine"]), rw - 2))
    if len(broken) > 2:
        right.append(paint("  and %d more below" % (len(broken) - 2), "dim"))
    if not broken:
        right.append(paint("nothing is broken", "dim"))
    h = max(len(left), len(right))
    left, right = left + [""] * (h - len(left)), right + [""] * (h - len(right))
    rows = [pad(a, lw) + " " + paint(g["v"], "faint") + " " + b for a, b in zip(left, right)]
    L = [""] + ["   " + x for x in frame("DFT Mission Control", rows, W, "accent", "title")] + [""]
    if demo:
        L += ["   " + paint("Demo: all materials and numbers here are invented", "partial"), ""]

    # --- totals
    L += ["   " + bar(total, W, "accent"), ""]
    parts = [("done", n("done"), "done"), ("running", n("running"), "running"), ("failed", n("failed"), "to fix"),
             ("partial", n("partial"), "half finished"), ("missing", n("missing", "ready"), "missing"), ("skip", None, "not needed")]
    L.append("   " + (" " * (5 if W > 90 else 2)).join(
        paint(g[s], s) + " " + (paint(str(c), "bold") + " " if c is not None else "") + paint(t, "dim") for s, c, t in parts if W > 90 or s != "skip"))
    L += ["", ""]

    # --- one line per material
    cell = max(6, min(9, (W - 14 - 8) // len(STAGES)))
    L += [section("Materials", "%d of %d complete" % (sum(m["done"] == m["total"] for m in main), len(main)) if main else ""), ""]
    if main:
        L += ["   " + " " * 14 + paint("".join(HEAD[s].lower().ljust(cell) for s in STAGES).rstrip(), "dim"), ""]
    else:
        L += ["   " + paint("no compounds found yet", "dim"), ""]
    for m in main:
        full = m["done"] == m["total"]
        L.append("   " + pad(paint(cut(m["name"], 12), "done" if full else "bold"), 14) + pad(track(m, cell), cell * len(STAGES))
                 + paint(pct(m["pct"]).rjust(4), "done" if full else "bold"))
        if m["pre"].get("count") and m["stages"]["pre"]["state"] != "skip":
            gs = "GS " + " ".join(m["pre"]["gs"]) if m["pre"]["gs"] else ""
            L.append("   " + pad(paint(cut(gs, 13), "accent"), 14) + paint(m["pre"]["count"], "dim"))
        L.append("")
    el = [m for m in mats if m["element"]]
    if el:
        row = "   " + paint("elements", "dim") + " " * 6
        for m in el:
            ok = m["done"] == m["total"]
            it = paint(g["done"], "done") + " " + m["name"] if ok else paint(g["missing"], "missing") + " %s %d/%d" % (m["name"], m["done"], m["total"])
            if vlen(row) + vlen(it) > W:
                L.append(row.rstrip())
                row = " " * 17
            row += it + "   "
        L += [row.rstrip(), ""]
    L.append("")

    # --- board
    gap = 2
    cw = (W - 2 * gap) // 3
    inner = cw - 4
    live, fix, todo = [], [], []
    for m in mats:
        for s in STAGES:
            x = m["stages"][s]
            where = paint("pre-check" if s == "pre" else s, "running" if x["state"] == "running" else "failed") + paint(cut("  on " + x.get("machine", ""), inner - (9 if s == "pre" else len(s))), "dim")
            if x["state"] == "running":
                b = bar(x["frac"], inner - 5, "running") + (paint(pct(x["frac"]).rjust(5), "bold") if x["frac"] is not None else "")
                live.append(card(m["name"], [(where, ""), (b, "")] + [(t, "") for t in wrap(x["note"], inner)]
                                 + [("last output " + ago(x["time"], now), "dim")]
                                 + ([("not checked since: sync", "partial")] if now - x["seen"] > OLD else []), cw, "running"))
            elif x["state"] == "failed":
                fix.append(card(m["name"], [(where, "")] + [(t, "") for t in wrap(x["note"], inner)] + [(ago(x["time"], now), "dim")], cw, "failed"))
        todo_m = missing_of(m)
        if todo_m:
            can, body = [s for s, w in todo_m if not w], []
            if can:
                body += [("start now", "dim")] + [(t, "partial") for t in wrap(", ".join(can), inner, 3)]
            for w in sorted(set(w for _, w in todo_m if w), key=STAGES.index):
                body += [("after " + ("pre-check" if w == "pre" else w), "dim")] + [(t, "") for t in wrap(", ".join(s for s, v in todo_m if v == w), inner, 3)]
            todo.append((not can, card(m["name"], body, cw, "missing")))
    todo = [c for _, c in sorted(todo, key=lambda t: t[0])]
    L += [section("Board"), ""]
    cols = []
    for sym, name, cards, empty in (("running", "Running", live, "nothing is running"), ("failed", "Fix this", fix, "nothing is broken"),
                                    ("missing", "Missing", todo, "nothing is missing")):
        count = "  %d%s" % (len(cards), " materials" if sym == "missing" and len(cards) > 1 else "")
        col = [paint(g[sym], sym) + " " + paint(name, "bold") + paint(count, "dim"), ""]
        shown = cards if most is None else cards[:most]
        for c in shown:
            col += c
        if len(cards) > len(shown):
            col.append(paint("  + %d more (all)" % (len(cards) - len(shown)), "dim"))
        if not cards:
            col.append(paint("  " + empty, "dim"))
        cols.append(col)
    for i in range(max(len(c) for c in cols)):
        L.append("   " + (" " * gap).join(pad(c[i] if i < len(c) else "", cw) for c in cols).rstrip())
    if messages:
        L.append("")
        for m in messages:
            for i, x in enumerate(textwrap.wrap(m, W - 4)):
                L.append("   " + (paint(g["sub"], "dim") if i == 0 else " ") + " " + paint(x, "partial"))
    L.append("")
    return L


def render_material(snaps, plan, name):
    g, key, mats = STYLE["g"], name_key(name), build(snaps, plan)
    hit = [m for m in mats if m["key"] == key or m["name"].lower() == name.lower()]
    if not hit:
        return ["", "   No material called %s. Known: %s" % (name, ", ".join(m["name"] for m in mats) or "none"), ""]
    m = hit[0]
    L = [""] + ["   " + x for x in frame(m["name"], ["", bar(m["pct"], 48, "accent") + "  " + paint(pct(m["pct"]), "title"), "",
                                                     paint("%d of %d stages done" % (m["done"], m["total"]), "dim")], 62, "accent", "title")] + [""]
    for s in STAGES:
        best = m["stages"][s]
        word = {"skip": "not needed", "failed": "to fix", "partial": "half finished"}.get(best["state"], best["state"])
        L.append("   " + paint(g[best["state"]], best["state"]) + " " + pad(paint(s, "bold"), 9) + paint(word, best["state"]))
        if s == "pre" and m["pre"]["rows"]:
            L += ["     " + paint(g["sub"], "dim") + " " + m["pre"]["note"], ""]
            wide = max([10] + [len(" ".join(x["label"])) for x in m["pre"]["rows"]]) + 2
            L.append("       " + paint(pad("candidate", wide) + pad("meV/atom", 11) + pad("M (muB)", 10) + "state", "dim"))
            for x in m["pre"]["rows"]:
                win = m["pre"]["gs"] == x["label"]
                L.append("     " + (paint(g["gem"], "accent") if win else " ") + " " + pad(paint(" ".join(x["label"]), "title" if win else ""), wide)
                         + pad("%+.2f" % x["dE"] if x["dE"] is not None else "", 11) + pad("%.3f" % x["M"] if x["M"] is not None else "", 10)
                         + pad(paint("to fix" if x["state"] == "failed" else x["state"], x["state"]), 9)
                         + paint(x["machine"] + ("" if x["state"] == "done" else "  " + x["note"]), "dim"))
        for u in sorted(m["found"].get(s, []), key=lambda u: -u["time"]):
            sep = paint(" " + g["dot"] + " ", "dim")
            tag = {"failed": "to fix", "partial": "half finished"}.get(u["state"], u["state"])
            L.append("     " + paint(g["sub"], "dim") + " " + u["machine"] + sep + paint(tag, u["state"]) + sep + u["note"]
                     + (sep + "E0 = %.6f eV" % u["E"] if u["E"] is not None else "") + sep + paint(ago(u["time"]), "dim"))
            L.append("       " + paint(u["path"], "dim"))
        L.append("")
    return L


# ======================================================================================================
# 4. SETTINGS, FILES, SERVER
# ======================================================================================================
HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() and not globals().get("AGENT_PAYLOAD") else ""
CONFIG = os.path.join(HERE, "tracker_config.json")
DATA = os.path.join(HERE, "tracker_data")
HUB = os.path.join(os.path.expanduser("~"), ".dft_tracker_hub")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def clean(x):
    """Data from other machines is printed in the terminal: remove control characters."""
    if isinstance(x, str):
        return "".join(c for c in x if c.isprintable())
    if isinstance(x, list):
        return [clean(i) for i in x]
    if isinstance(x, dict):
        return {clean(k): clean(v) for k, v in x.items()}
    return x


def good_snap(s):
    try:
        ok = isinstance(s["machine"], str) and s["machine"] and s["time"] + 0 > 0 and isinstance(s["units"], dict)
        for r in s["runs"]:
            ok = ok and r["state"] in RANK and r["stage"] in STAGES + ["prep"] and r["mtime"] + 0 >= 0 \
                and all(r.get(k) is None or isinstance(r[k], (int, float)) for k in ("E", "M", "n")) \
                and all(isinstance(r[k], str) for k in ("key", "name", "unit", "path", "note"))
        return bool(ok)
    except (KeyError, TypeError):
        return False


def snap_file(folder, machine):
    return os.path.join(folder, "machine_%s.json" % re.sub(r"[^A-Za-z0-9_-]+", "_", machine))


def store_snap(folder, snap):
    """Keep the newest picture of each machine."""
    f = snap_file(folder, snap["machine"])
    old = load_json(f, {})
    if snap["time"] >= old.get("time", 0):
        save_json(f, snap)


def load_snaps(folder):
    if not os.path.isdir(folder):
        return []
    out = [clean(load_json(os.path.join(folder, f), {})) for f in sorted(os.listdir(folder))
           if f.startswith("machine_") and f.endswith(".json")]
    return [s for s in out if good_snap(s)]


def merge_plan(a, b):
    """The checklist is shared by all machines: for every entry the newest decision wins."""
    out = {"skip": {}, "materials": {}, "names": dict(a.get("names", {}))}
    out["names"].update(b.get("names", {}))
    for p in (a, b):
        for k, v in p.get("materials", {}).items():
            if k not in out["materials"] or v[1] > out["materials"][k][1]:
                out["materials"][k] = v
        for k, st in p.get("skip", {}).items():
            mine = out["skip"].setdefault(k, {})
            for s, v in st.items():
                if s not in mine or v[1] > mine[s][1]:
                    mine[s] = v
    return out


def hub_exchange(p):
    """Runs ON THE SERVER: scan it, store what came in, give back everything that is known."""
    info_file, plan_file = os.path.join(HUB, "server.json"), os.path.join(HUB, "plan.json")
    info = load_json(info_file, {})
    if p.get("roots"):
        info = {"name": p.get("name") or "SERVER", "roots": p["roots"]}
        save_json(info_file, info)
    if p.get("snap"):
        store_snap(HUB, p["snap"])
    plan = merge_plan(load_json(plan_file, {}), p.get("plan") or {})
    save_json(plan_file, plan)
    if info.get("roots"):
        store_snap(HUB, scan(info["name"], info["roots"]))
    return {"snaps": load_snaps(HUB), "plan": plan}


def ssh_sync(cfg, snap, plan, batch):
    """One ssh connection: this script is sent to 'python3 -' on the server, nothing has to be installed there."""
    payload = {"snap": snap, "plan": plan, "roots": cfg.get("server_roots"), "name": cfg.get("server_name")}
    with open(os.path.abspath(__file__), encoding="utf-8") as fh:
        src = fh.read()
    text = "AGENT_PAYLOAD = %r\n%s" % (json.dumps(payload), src)
    cmd = ["ssh", "-T", "-o", "ConnectTimeout=12"] + (["-o", "BatchMode=yes"] if batch else [])
    if cfg.get("port"):
        cmd += ["-p", str(cfg["port"])]
    test = os.environ.get("DFT_TRACKER_SSH")          # only for the tests: another program instead of ssh
    if test:
        cmd = json.loads(test)
    cmd += [cfg["server"], (cfg.get("python") or "python3") + " -"]
    try:
        p = subprocess.run(cmd, input=text.encode("ascii"), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE if batch else None, timeout=300)
    except FileNotFoundError:
        raise RuntimeError("the program 'ssh' was not found on this machine")
    except subprocess.TimeoutExpired:
        raise RuntimeError("the server did not answer within 5 minutes")
    out = p.stdout.decode("utf-8", "ignore")
    if MARK_BEGIN not in out or MARK_END not in out:
        err = (p.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        raise RuntimeError(clean(err[-1]) if err else "ssh stopped with code %d" % p.returncode)
    return clean(json.loads(out.split(MARK_BEGIN, 1)[1].split(MARK_END, 1)[0]))


class Tracker:
    def __init__(self, cfg):
        self.cfg, self.cache, self.message, self.lock = cfg, {}, "", threading.Lock()

    @property
    def plan_file(self):
        return os.path.join(DATA, "plan.json")

    def plan(self):
        return merge_plan({}, load_json(self.plan_file, {}))

    def edit(self, cmd, args):
        with self.lock:
            plan, msg = edit_plan(load_snaps(DATA), self.plan(), cmd, args)
            save_json(self.plan_file, plan)
        return msg

    def scan_here(self):
        if self.cfg["roots"]:
            store_snap(DATA, scan(self.cfg["machine"], self.cfg["roots"], self.cache))

    def sync(self, batch=False):
        """Exchange with the server. On the server itself the mailbox folder is read directly."""
        mine = [s for s in load_snaps(DATA) if s["machine"] == self.cfg["machine"]]
        try:
            if self.cfg.get("is_server"):
                res = hub_exchange({"snap": mine[0] if mine else None, "plan": self.plan(),
                                    "roots": self.cfg["roots"], "name": self.cfg["machine"]})
            elif self.cfg.get("server"):
                res = ssh_sync(self.cfg, mine[0] if mine else None, self.plan(), batch)
            else:
                return
            for s in res["snaps"]:
                if good_snap(s) and s["machine"] != self.cfg["machine"]:
                    store_snap(DATA, s)
            with self.lock:
                save_json(self.plan_file, merge_plan(self.plan(), res["plan"]))
            self.message = ""
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            self.message = "Server not reached, showing its last known state: %s" % exc


# ======================================================================================================
# 5. COMMANDS
# ======================================================================================================
def ask(text, default=""):
    try:
        v = input("   %s%s: " % (text, " [%s]" % default if default else "")).strip()
    except EOFError:
        raise SystemExit("\n   Setup needs a terminal in which you can type.")
    return v or default


def ask_folders(where):
    print("\n   Folders %s that contain your materials. One per line, empty line = finished." % where)
    out = []
    while True:
        v = ask("folder %d" % (len(out) + 1)).strip("\"'")
        if not v:
            return out
        out.append(v)


def setup(old):
    print("\n\n   " + paint("DFT MISSION CONTROL: first start", "title") + "\n")
    import platform
    cfg = {"machine": ask("Name of THIS machine, e.g. MY-PC, PC-1, SERVER", old.get("machine") or platform.node() or "MY-PC")}
    cfg["is_server"] = ask("Is this machine the server itself? y/n", "n").lower().startswith("y")
    roots = []
    for r in ask_folders("on this machine"):
        full = os.path.abspath(os.path.expanduser(r))
        if not os.path.isdir(full):
            print("   " + paint("not found, please check it later: " + full, "failed"))
        roots.append(full)
    cfg["roots"] = roots
    if not cfg["is_server"]:
        print("\n   The server is also the meeting point: every machine leaves its status there.")
        srv = ask("Server address as you type it after ssh, e.g. name@10.0.0.5 (empty = no ssh here)", old.get("server", ""))
        if srv.startswith("ssh "):
            srv = srv[4:].strip()
        if srv.startswith("-") or " " in srv:
            raise SystemExit("   Please give only  name@address  (a port is asked separately). Run setup again.")
        if srv:
            cfg["server"] = srv
            port = ask("Port", str(old.get("port") or 22))
            cfg["port"] = int(port) if port.isdigit() and port != "22" else None
            cfg["python"] = ask("Python command on the server", old.get("python") or "python3")
            roots = ask_folders("ON THE SERVER (leave empty if another PC already told it)")
            if roots:
                cfg["server_roots"] = roots
                cfg["server_name"] = ask("Name for the server on the screen", old.get("server_name") or "SERVER")
                if cfg["server_name"] == cfg["machine"]:
                    raise SystemExit("   The server and this machine need different names. Run setup again.")
    save_json(CONFIG, cfg)
    print("\n   Saved in " + CONFIG + "\n")
    return cfg


def edit_plan(snaps, plan, cmd, args):
    """-> (new checklist, message). Wrong input raises ValueError with a sentence for the user."""
    if not args:
        raise ValueError("Example: %s Mn2OsAl%s" % (cmd, " phonon" if cmd in ("skip", "need") else ""))
    mats = build(snaps, plan)
    known = {m["name"].lower(): m["key"] for m in mats}
    name, now = args[0], time.time()
    key = known.get(name.lower(), name_key(name))
    new = {"names": {key: name}}
    if cmd in ("skip", "need"):
        if key not in known.values():
            raise ValueError("No material called %s. Known: %s" % (name, ", ".join(m["name"] for m in mats) or "none"))
        st = [s.lower() for s in args[1:]]
        if not st or [s for s in st if s not in STAGES]:
            raise ValueError("Stages are: " + ", ".join(STAGES))
        new["skip"] = {key: {s: [cmd == "skip", now] for s in st}}
    else:
        new["materials"] = {key: [cmd == "add", now]}
    return merge_plan(plan, new), "OK: %s %s" % (cmd, " ".join(args))


class Keys:
    """Single key presses without Enter, on Windows and Linux."""
    def __enter__(self):
        self.old = None
        if os.name != "nt":
            import termios
            import tty
            self.old = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())
        return self

    def __exit__(self, *_):
        if self.old:
            import termios
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self.old)

    def get(self, wait):
        if os.name == "nt":
            import msvcrt
            end = time.time() + wait
            while time.time() < end:
                if msvcrt.kbhit():
                    k = msvcrt.getwch()
                    if k == u"\x03":
                        raise KeyboardInterrupt
                    if k in (u"\x00", u"\xe0"):
                        return {"H": "up", "P": "down", "I": "pgup", "Q": "pgdn"}.get(msvcrt.getwch(), "")
                    return k
                time.sleep(0.02)
            return ""
        import select
        if not select.select([sys.stdin], [], [], wait)[0]:
            return ""
        k = os.read(sys.stdin.fileno(), 64).decode("utf-8", "ignore")
        return {"\x1b[A": "up", "\x1b[B": "down", "\x1b[5~": "pgup", "\x1b[6~": "pgdn"}.get(k, "" if k[:1] == "\x1b" and len(k) > 1 else k)


COMMANDS = [("/show", "one material in detail: /show Mn2OsAl"), ("/skip", "stage not needed: /skip Mn2OsAl phonon"),
            ("/need", "stage needed again: /need Mn2OsAl phonon"), ("/add", "plan a new material: /add Mn2OsGa"),
            ("/forget", "hide a material: /forget Mn2OsGa"), ("/all", "show all cards, or only the first ones"),
            ("/refresh", "scan and ask the server now"), ("/home", "back to the main screen (or Esc)"), ("/quit", "close")]


def suggest(text, names):
    """What Tab can complete: [(full input line, explanation)]."""
    if not text.startswith("/"):
        return []
    words = text.split(" ")
    if len(words) == 1:
        return [(c + " ", h) for c, h in COMMANDS if c.startswith(text)]
    pool = names if len(words) == 2 and words[0] in ("/show", "/skip", "/need", "/forget") else \
        STAGES if len(words) > 2 and words[0] in ("/skip", "/need") else []
    last = words[-1].lower()
    return [(" ".join(words[:-1] + [p]) + " ", "") for p in pool if p.lower().startswith(last) and p.lower() != last]


def live(tr, offline, most, demo=None):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit("   'live' needs a normal terminal window.")
    stop, wake = threading.Event(), threading.Event()
    status = {"text": "", "since": time.time()}

    def say(text):
        status.update(text=text, since=time.time())

    def worker():
        last = 0.0
        while not stop.is_set():
            force = wake.is_set()
            wake.clear()
            try:
                say("Reading folders")
                tr.scan_here()
                if not offline and (tr.cfg.get("server") or tr.cfg.get("is_server")) and (force or time.time() - last > 180):
                    say("Asking the server")
                    tr.sync(batch=True)
                    last = time.time()
            except Exception as exc:
                tr.message = "%s: %s" % (type(exc).__name__, exc)
            say("")
            wake.wait(30)

    if demo:
        demo = list(demo)
    else:
        threading.Thread(target=worker, daemon=True).start()
    g = STYLE["g"]
    pulse = [g["dot"], u"\u2022", g["gem"], u"\u2022"] if g is UNI else ["-", "+", "*", "+"]
    top, lines, due, text, view, answer, drawn = 0, [], 0.0, "", "", ("", ""), None
    cards = most

    def command(line):
        """-> False to quit"""
        nonlocal view, answer, cards, top
        words = line.split()
        cmd, args = (words[0].lower().lstrip("/"), words[1:]) if words else ("home", [])
        answer = ("", "")
        if cmd in ("quit", "exit", "q"):
            return False
        if cmd in ("home", "map"):
            view, top = "", 0
        elif cmd == "all":
            cards, view = (4 if cards is None else None), ""
        elif cmd == "refresh":
            wake.set()
            answer = ("the demo has nothing to refresh" if demo else "refreshing", "dim")
        elif cmd in ("skip", "need", "add", "forget"):
            try:
                if demo:
                    demo[1], msg = edit_plan(demo[0], demo[1], cmd, args)
                else:
                    msg = tr.edit(cmd, args)
                answer = (msg, "done")
            except ValueError as exc:
                answer = (str(exc), "failed")
        else:
            name = args[0] if cmd == "show" and args else words[0] if cmd != "show" and not line.startswith("/") else ""
            if any(m["name"].lower() == name.lower() or m["key"] == name_key(name) for m in build(*data())):
                view, top = name, 0
            elif cmd == "show" or name:
                answer = ("Which material? Known: " + ", ".join(names), "failed")
            else:
                answer = ("Unknown command. Type / to see all commands", "failed")
        return True

    data = lambda: tuple(demo) if demo else (load_snaps(DATA), tr.plan())
    names = []
    sys.stdout.write("\x1b[?1049h\x1b[?25l")
    try:
        with Keys() as keys:
            while True:
                size = shutil.get_terminal_size((100, 40))
                wide = size.columns - 1
                if time.time() > due:
                    snaps, plan = data()
                    names = [m["name"] for m in build(snaps, plan)]
                    msg = [tr.message] if tr and tr.message else []
                    if msg:
                        msg.append("If the server asks for a password, live cannot type it: see 'ssh key' in README.md")
                    lines = render_material(snaps, plan, view) if view else render(snaps, plan, size.columns, msg, bool(demo), most=cards)
                    due = time.time() + 3
                # bottom: status, prompt between two lines, hints
                hints = suggest(text, names)
                W = max(20, min(size.columns - 4, 112))
                rule = "   " + paint(g["line"] * min(W, wide - 3), "faint")
                foot = []
                if status["text"]:
                    beat = pulse[int(time.time() * 4) % 4]
                    foot.append("   " + paint(beat + " " + status["text"] + "...", "accent") + paint("  (%ds)" % (time.time() - status["since"]), "dim"))
                else:
                    foot.append("   " + (paint(g["sub"], "dim") + " " + paint(cut(answer[0], wide - 6), answer[1]) if answer[0] else ""))
                field = cut(text, wide - 8) if text else ""
                foot += [rule, "   " + paint(">", "accent") + " " + field + "\x1b[7m \x1b[0m"
                         + ("" if text else paint(cut(" type a material, or / for commands", wide - 7), "dim")), rule]
                if hints:
                    for full, h in hints[:min(9, max(2, size.lines // 3))]:
                        foot.append(paint(cut("     " + full.strip().ljust(22) + h, wide), "accent" if full == hints[0][0] else "dim"))
                else:
                    room = max(3, size.lines - len(foot) - 2)
                    pos = "%d%%" % int(100.0 * min(len(lines), top + room) / max(1, len(lines)))
                    foot.append(paint(cut("     arrows or space scroll %s Tab completes %s Esc back %s /quit   %s" % (g["dot"], g["dot"], g["dot"], pos), wide), "dim"))
                room = max(3, size.lines - len(foot) - 1)
                top = max(0, min(top, len(lines) - room))
                body = lines[top:top + room]
                body += [""] * (room - len(body))
                screen = "\x1b[H" + "".join(x + "\x1b[0m\x1b[K\n" for x in body + foot[:-1]) + foot[-1] + "\x1b[K\x1b[J"
                if screen != drawn or size != seen:
                    sys.stdout.write(("" if drawn and size == seen else "\x1b[2J") + screen)
                    sys.stdout.flush()
                    drawn, seen = screen, size

                k = keys.get(0.25)
                if not k:
                    continue
                if k in ("up", "down", "pgup", "pgdn") or (k == " " and not text):
                    if k == " " and top + room >= len(lines):
                        top = 0
                    else:
                        top += {"up": -2, "down": 2, "pgup": -room, "pgdn": room, " ": room}[k]
                    continue
                if k == "\x1b":
                    if text or answer[0]:
                        text, answer = "", ("", "")
                    else:
                        view, top, due = "", 0, 0.0
                elif k == "\t":
                    text = hints[0][0] if hints else text
                elif k in ("\x7f", "\b"):
                    text = text[:-1]
                elif k == "q" and not text:
                    return
                else:
                    for ch in k:
                        if ch in "\r\n":
                            line = text.strip()
                            if line.startswith("/") and " " not in line and hints:
                                line = hints[0][0].strip()         # Enter takes the marked command
                            text, due = "", 0.0
                            if not command(line):
                                return
                        elif ch.isprintable():
                            text += ch
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        wake.set()
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()


def demo_data():
    now = time.time()

    def run(name, stage, state="done", frac=None, note="converged", age=9000, n=1):
        return [{"key": name_key(name), "name": name, "stage": stage, "state": state, "note": note, "E": -31.5, "mtime": now - age,
                 "frac": 1.0 if state == "done" else frac, "unit": "/demo/%s/%s" % (name, stage),
                 "path": "/demo/%s/%s/run-%03d" % (name, stage, i + 1)} for i in range(n)]

    def many(name, stages):
        return [r for s in stages.split() for r in run(name, s, n=7 if s == "eos" else 1)]

    def pre(name, best, ready=0, bad=None, live=None):
        """Invented pre-check: L21 and XA with four magnetic states each."""
        out, i = [], 0
        for p in ("L21", "XA"):
            for s in ("FM", "FiM", "AFM", "NM"):
                r = run(name, "prep", age=9e4)[0]
                i += 1
                r.update(unit="/demo/%s/01_relax_mag" % name, path="/demo/%s/01_relax_mag/%s/%s" % (name, p, s), n=4,
                         E=-31.5 + (0 if (p, s) == best else 0.004 + 0.013 * i), M=0.0 if s == "NM" else 2.0)
                if i > 8 - ready:
                    r.update(state="ready", note="inputs ready, not started", E=None, M=None)
                if (p, s) in (bad, live):
                    r.update(state="failed" if bad else "running", note="not relaxed after 100 steps" if bad else "ionic step 14 (limit 100)",
                             mtime=now - (21000 if bad else 90), E=None, M=None)
                out.append(r)
        return out

    ph = {"/demo/Fe2VAl/phonon": {"marker": True, "total": 0}, "/demo/Cu2MnAl/phonon": {"marker": False, "total": 12}}
    disp = run("Cu2MnAl", "phonon", n=8) + run("Cu2MnAl", "phonon", "running", age=200)
    checks = pre("Cu2MnAl", ("L21", "FM")) + pre("Co2MnSi", ("L21", "FM")) + pre("Fe2VAl", ("L21", "NM"))
    for i, r in enumerate(disp):
        r["path"] = "/demo/Cu2MnAl/phonon/dis-%03d" % (i + 1)
    server = checks + many("Fe2VAl", "relax eos scf dos band elastic soc phonon") + many("Co2MnSi", "relax eos scf dos band") \
        + run("Co2MnSi", "elastic", "running", 0.62, "displacement 16 of 24", 240) + many("Cu2MnAl", "relax eos scf dos band elastic soc") + disp
    pc1 = pre("Mn2VGa", ("L21", "FiM")) + many("Mn2VGa", "relax eos scf") + run("Mn2VGa", "dos", "failed", None, "electrons not converged (NELM 200)", 21000) \
        + many("Fe", "relax scf") + many("V", "relax scf") + many("Al", "relax")
    server += pre("Mn2CoAl", ("XA", "FiM"), ready=3, live=("XA", "FM"))
    pc1 += pre("Fe2CoSi", ("XA", "FM"), bad=("L21", "AFM"))
    pc2 = run("Ni2MnGa", "relax", "running", None, "ionic step 14 (limit 100)", 9 * 3600 + 60) \
        + many("Co2FeSi", "relax scf band")
    mk = lambda m, runs, age, units: {"machine": m, "time": now - age, "runs": runs, "units": units, "problems": []}
    return ([mk("SERVER", server, 20, ph), mk("PC-1", pc1, 300, {}), mk("PC-2", pc2, 9 * 3600, {})],
            {"skip": {name_key("Co2FeSi"): {"phonon": [True, 1]}}, "materials": {}, "names": {}})


def prepare_terminal(ascii_only, no_color):
    if os.name == "nt":                                     # switch colours on in PowerShell / cmd
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 4)
        except Exception:
            pass
    STYLE["color"] = not no_color and not os.environ.get("NO_COLOR") and sys.stdout.isatty()
    if os.environ.get("FORCE_COLOR"):
        STYLE["color"] = True
    enc = (sys.stdout.encoding or "").lower().replace("-", "")
    if enc != "utf8" and os.name == "nt" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        enc = "utf8"
    if os.name == "nt" and not (os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM")):
        UNI.update(tl=u"\u250c", tr=u"\u2510", bl=u"\u2514", br=u"\u2518")       # old console fonts have no round corners
    if ascii_only or enc != "utf8":
        STYLE["g"] = ASC


def main(argv):
    flags = {a for a in argv if a.startswith("--")}
    args = [a for a in argv if not a.startswith("--")]
    prepare_terminal("--ascii" in flags, "--no-color" in flags)
    wrong = flags - {"--ascii", "--no-color", "--offline", "--all", "--help"}
    cmd = args[0].lower() if args else "status"
    known = ("status", "live", "demo", "show", "skip", "need", "add", "forget", "export", "import", "setup", "help")
    if "--help" in flags or cmd == "help" or wrong or cmd not in known:
        print(__doc__)
        return 1 if wrong or cmd not in known else 0
    width, most = shutil.get_terminal_size((100, 40)).columns, None if "--all" in flags else 4
    offline = "--offline" in flags
    if cmd == "demo":
        if "live" in args:
            live(None, True, most, demo_data())
        else:
            print("\n".join(render(*demo_data(), width=width, demo=True, most=most)))
        return 0
    cfg = load_json(CONFIG, None)
    if cfg is None or cmd == "setup":
        cfg = setup(cfg or {})
    tr = Tracker(cfg)
    if cmd in ("skip", "need", "add", "forget"):
        tr.scan_here()
        try:
            print("   " + tr.edit(cmd, args[1:]))
        except ValueError as exc:
            raise SystemExit("   %s" % exc)
        return 0
    if cmd == "import":
        data = clean(load_json(args[1], {})) if len(args) > 1 else {}
        if not data.get("snaps") or not all(good_snap(s) for s in data["snaps"]):
            raise SystemExit("   Give the file that 'export' wrote, e.g.  python dft_tracker.py import tracker_PC-1.json")
        for s in data["snaps"]:
            if s["machine"] != cfg["machine"]:
                store_snap(DATA, s)
        save_json(tr.plan_file, merge_plan(tr.plan(), data.get("plan", {})))
        print("   Imported: " + ", ".join(s["machine"] for s in data["snaps"]))
        return 0
    if cmd == "live":
        live(tr, offline, most)
        return 0
    tr.scan_here()
    if cmd == "export":
        f = os.path.join(HERE, os.path.basename(snap_file("", cfg["machine"])).replace("machine_", "tracker_"))
        save_json(f, {"snaps": load_snaps(DATA), "plan": tr.plan()})
        print("   Wrote %s\n   Copy it to your main PC (AnyDesk file transfer), then there:  python dft_tracker.py import FILE" % f)
        return 0
    if not offline:
        if cfg.get("server"):
            print("   asking the server ...", flush=True)
        tr.sync()
    msg = [tr.message] if tr.message else []
    if cmd == "show":
        if len(args) < 2:
            raise SystemExit("   Example: python dft_tracker.py show Mn2OsAl")
        print("\n".join(render_material(load_snaps(DATA), tr.plan(), args[1]) + ["   " + m for m in msg]))
    else:
        print("\n".join(render(load_snaps(DATA), tr.plan(), width, msg, most=most)))
    return 0


if __name__ == "__main__":
    if globals().get("AGENT_PAYLOAD"):                      # we are on the server, sent there by ssh
        print(MARK_BEGIN + json.dumps(hub_exchange(json.loads(globals()["AGENT_PAYLOAD"]))) + MARK_END)
    else:
        try:
            sys.exit(main(sys.argv[1:]))
        except KeyboardInterrupt:
            print("\n   stopped")
            sys.exit(130)
