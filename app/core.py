"""core.py -- reads the inbox, merges all machines, finds phases and magnetic states, ranks them, builds the page data."""
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import threading
import time
import zipfile

import numpy as np
import spglib

APP = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(APP)
sys.path[:0] = [APP, os.path.join(BASE, "to_other_PCs")]
import dft_collect as C          # noqa: E402
import dft_tracker as T          # noqa: E402

STAGES = T.STAGES
SAME_E, SAME_M = 0.5, 0.03       # meV/atom and muB/f.u.: two runs that found the same solution
SYMPREC = 0.02                   # Angstrom


def rnd(x, n=6):
    return None if x is None or not math.isfinite(x) else round(float(x), n)


# ================================================================ structures
def parse_poscar(text):
    """-> {'L': 3x3, 'el': [per atom], 'x': fractional} or None"""
    ls = text.splitlines()
    try:
        scale = [float(v) for v in ls[1].split()[:3] if re.match(r"^[-+.\d]", v)]
        L = np.array([[float(v) for v in ls[i].split()[:3]] for i in (2, 3, 4)])
        if len(scale) == 3:
            L = L * np.array(scale)
        elif scale[0] < 0:
            L = L * (-scale[0] / abs(np.linalg.det(L))) ** (1 / 3.0)
        else:
            L = L * scale[0]
        names = [re.split(r"[_/]", t)[0] for t in ls[5].split()]
        if names[0].isdigit():                              # VASP 4: element names only in the first line
            nums, i = [int(v) for v in ls[5].split()], 6
            names = [w for w in ls[0].split() if w in T.ELEMENTS][:len(nums)]
        else:
            nums, i = [int(v) for v in ls[6].split()], 7
        if len(names) != len(nums) or any(n not in T.ELEMENTS for n in names) or not 0 < sum(nums) <= 2000:
            return None
        if ls[i].strip()[:1].lower() == "s":
            i += 1
        cart = ls[i].strip()[:1].lower() in ("c", "k")
        x = np.array([[float(v) for v in ls[i + 1 + k].split()[:3]] for k in range(sum(nums))])
        if cart:
            x = (x * (scale if len(scale) == 3 else abs(scale[0]) if scale[0] > 0 else 1.0)) @ np.linalg.inv(L)
        if x.shape != (sum(nums), 3) or not np.isfinite(x).all() or abs(np.linalg.det(L)) < 1e-3:
            return None
        return {"L": L, "el": [n for n, k in zip(names, nums) for _ in range(k)], "x": x}
    except (IndexError, ValueError, ZeroDivisionError):
        return None


# (space group, sorted stoichiometry, atoms in the conventional cell) -> common name
PROTO = {
    (225, (1, 1, 2), 16): ("L21", "full Heusler, Cu2MnAl type"), (216, (1, 1, 2), 16): ("XA", "inverse Heusler, Hg2CuTi type"),
    (216, (1, 1, 1, 1), 16): ("Y", "quaternary Heusler, LiMgPdSn type"), (216, (1, 1, 1), 12): ("C1b", "half Heusler, MgAgAs type"),
    (139, (1, 1, 2), 8): ("L21-tet", "tetragonally distorted full Heusler"), (119, (1, 1, 2), 8): ("XA-tet", "tetragonally distorted inverse Heusler"),
    (225, (1, 1), 8): ("B1", "rock salt"), (216, (1, 1), 8): ("B3", "zinc blende"), (221, (1, 1), 2): ("B2", "CsCl type"),
    (186, (1, 1), 4): ("B4", "wurtzite"), (225, (1, 2), 12): ("C1", "fluorite"), (221, (1, 1, 3), 5): ("E21", "cubic perovskite"),
    (221, (1, 3), 4): ("L12", "Cu3Au type"), (225, (1, 3), 16): ("D03", "BiF3 type"), (139, (1, 3), 8): ("D022", "Al3Ti type"),
    (123, (1, 1), 2): ("L10", "CuAu type"), (227, (1,), 8): ("A4", "diamond"), (225, (1,), 4): ("fcc", "A1"), (229, (1,), 2): ("bcc", "A2"),
    (194, (1,), 2): ("hcp", "A3"), (136, (1, 2), 6): ("C4", "rutile"), (227, (1, 2), 24): ("C15", "cubic Laves"),
    (194, (1, 2), 12): ("C14", "hexagonal Laves"), (191, (1, 2), 3): ("C32", "AlB2 type"), (223, (1, 3), 8): ("A15", "Cr3Si type"),
    (187, (1, 2), 3): ("1H", "trigonal-prismatic layer"), (164, (1, 2), 3): ("1T", "octahedral layer, CdI2 type"),
    (194, (1, 2), 6): ("2H", "2H-MX2 type"), (191, (1,), 2): ("honeycomb", "graphene type"),
}
_phase_cache = {}


def pack_cell(cell, names):
    L, x, t = cell
    return {"L": np.round(L, 6).tolist(), "x": np.round(np.asarray(x) % 1.0 % 1.0, 6).tolist(), "el": [names[i] for i in t]}


def phase_of(text):
    """Symmetry decides the phase, not the folder name. -> dict or None"""
    if not text:
        return None
    h = hashlib.md5(text.encode("utf-8", "ignore")).hexdigest()
    if h not in _phase_cache:
        s = parse_poscar(text)
        _phase_cache[h] = analyse_structure(s) if s else None
    return _phase_cache[h]


def analyse_structure(s):
    names = sorted(set(s["el"]))
    cell = (s["L"], s["x"], [names.index(e) for e in s["el"]])
    a, b, c = np.linalg.norm(s["L"], axis=1)
    out = {"label": "?", "about": "symmetry not found", "sg": None, "sym": "", "n": len(s["el"]), "sites": [], "id": "?",
           "own": pack_cell(cell, names), "volume": rnd(abs(np.linalg.det(s["L"])), 4)}
    try:
        ds = spglib.get_symmetry_dataset(cell, symprec=SYMPREC)
    except Exception:
        ds = None
    if ds is None:
        return out
    g = (lambda k: ds[k]) if isinstance(ds, dict) else (lambda k: getattr(ds, k))
    num, types = int(g("number")), [int(t) for t in g("std_types")]
    cnt = [types.count(i) for i in range(len(names))]
    div = 0
    for v in cnt:
        div = math.gcd(div, v)
    ratio = tuple(sorted(v // div for v in cnt))
    label, about = PROTO.get((num, ratio, len(types)), (g("international"), "space group %d" % num))
    seen, sites = {}, []
    eq, ssym, wy = g("equivalent_atoms"), g("site_symmetry_symbols"), g("wyckoffs")
    for i, e in enumerate(eq):
        seen.setdefault(int(e), []).append(i)
    for e, m in seen.items():
        mult = round(len(m) * len(types) / len(eq))
        sites.append({"el": s["el"][e], "wyckoff": "%d%s" % (mult, wy[e]), "sym": ssym[e], "atoms": m})
    prim = spglib.standardize_cell(cell, to_primitive=True, symprec=SYMPREC)
    std = (np.array(g("std_lattice")), np.array(g("std_positions")), types)
    la = [float(v) for v in np.linalg.norm(std[0], axis=1)]
    out.update(label=label, about=about, sg=num, sym=g("international"), sites=sites, conv=pack_cell(std, names),
               prim=pack_cell(prim, names) if prim else None, a=rnd(la[0], 5), b=rnd(la[1], 5), c=rnd(la[2], 5),
               id="%s|%s" % (label, ";".join(sorted("%s%s%s" % (x["el"], x["wyckoff"][:-1], x["sym"]) for x in sites))))
    if label in ("L21-tet", "XA-tet"):
        out["ca_cubic"] = rnd(la[2] / (la[0] * math.sqrt(2)), 4)
    return out


def public_phase(p):
    return {k: v for k, v in p.items() if k not in ("own", "conv", "prim")} if p else None


def mag_state(r, el):
    """FM / FiM / AFM / NM from the converged moments of the atoms; None if the output does not tell."""
    d, m = r["d"], r["d"].get("moments")
    if d.get("ispin") == 1 and not d.get("soc"):
        return "NM"
    if m and el and len(m) == len(el):
        top = max(abs(v) for v in m)
        if top < 0.05:
            return "NM"
        big = [(e, v) for e, v in zip(el, m) if abs(v) >= max(0.1, 0.05 * top)] or [(e, v) for e, v in zip(el, m) if abs(v) == top]
        if all(v > 0 for _, v in big) or all(v < 0 for _, v in big):
            return "FM"
        by = {}
        for e, v in big:
            by.setdefault(e, []).append(v)
        if r.get("M") is not None and abs(r["M"]) > 0.05 * sum(abs(v) for v in m):
            return "FiM"                                    # opposite moments, but the total does not cancel
        return "AFM" if all(abs(sum(v)) < 0.05 * sum(abs(w) for w in v) for v in by.values()) else "FiM"
    return None


# ================================================================ inbox
class Zip:
    def __init__(self, path):
        self.path = path

    def read(self, arc):
        try:
            with zipfile.ZipFile(self.path) as z:
                return z.read(arc).decode("utf-8", "ignore")
        except (OSError, KeyError, zipfile.BadZipFile):
            return ""


class Disk:
    def read(self, path):
        return C.read_text(path)


class Inbox:
    """One dictionary per source: {'machine', 'time', 'live', 'runs', 'units', 'files', 'roots'}"""
    def __init__(self, inbox, data):
        self.inbox, self.data, self.zips, self.raw = inbox, data, {}, {}

    def signature(self):
        out = []
        for d, subs, files in os.walk(self.inbox):
            for f in files:
                try:
                    s = os.stat(os.path.join(d, f))
                    out.append((d, f, s.st_size, int(s.st_mtime)))
                except OSError:
                    pass
        return hash(tuple(sorted(out)))

    def load(self):
        sources, problems, loose = [], [], False
        for e in sorted(os.listdir(self.inbox)):
            p = os.path.join(self.inbox, e)
            if os.path.isdir(p):
                has_other = False
                for d, _, files in os.walk(p):
                    for f in files:
                        if f.lower().endswith(".zip"):
                            sources += self.load_zip(os.path.join(d, f), e, problems)
                        else:
                            has_other = True
                if has_other:
                    sources.append(self.load_raw(p, e))
            elif e.lower().endswith(".zip"):
                sources += self.load_zip(p, os.path.splitext(e)[0], problems)
            elif e.lower().endswith(".part"):
                problems.append("%s: copy not finished yet" % e)
            elif not e.lower().startswith("readme"):
                loose = True
        if loose:
            problems.append("Single files directly in inbox are ignored. Put them in a folder with the machine's name.")
        return sources, problems

    def load_zip(self, path, machine, problems):
        rel = os.path.relpath(path, self.inbox)
        try:
            st = os.stat(path)
            key = (path, st.st_size, st.st_mtime)
            if key in self.zips:
                return [self.zips[key]]
            with zipfile.ZipFile(path) as z:
                if "manifest.json" in z.namelist():
                    snap = T.clean(json.loads(z.read("manifest.json").decode("utf-8")))
                    if not T.good_snap(snap):
                        raise ValueError("unknown content")
                    snap.update(live=True, src=Zip(path), source=rel)
                    for r in snap["runs"]:
                        r.setdefault("d", {}), r.setdefault("files", {})
                    for k in ("files", "roots", "problems"):
                        snap.setdefault(k, [])
                    self.zips[key] = snap
                    return [snap]
                target = os.path.join(self.data, "unpacked", hashlib.md5(repr(key).encode()).hexdigest()[:12])
                if not os.path.isdir(target):               # a zip made by hand: unpack it and read it like a folder
                    for i in z.infolist():
                        if i.is_dir() or os.path.basename(i.filename) in ("WAVECAR", "CHGCAR", "CHG", "vasprun.xml", "POTCAR"):
                            continue
                        f = z.extract(i, target + ".tmp")
                        t = time.mktime(i.date_time + (0, 0, -1))
                        os.utime(f, (t, t))
                    os.makedirs(target + ".tmp", exist_ok=True)
                    os.replace(target + ".tmp", target)
            snap = self.load_raw(target, machine)
            snap["source"] = rel
            self.zips[key] = snap
            return [snap]
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
            problems.append("%s cannot be read, maybe the copy is not finished (%s)" % (rel, type(exc).__name__))
            return []

    def load_raw(self, folder, machine):
        """Copied folders: nobody can see whether an unfinished job is still running."""
        snap = C.scan(machine, [folder])
        snap.update(live=False, src=Disk(), source=os.path.basename(folder), roots=[folder], format=2)
        for r in snap["runs"]:
            o = os.path.join(r["path"], "OUTCAR")
            key = (r["path"], C.mtime(o), os.path.getsize(o) if os.path.isfile(o) else 0)
            if key not in self.raw:
                self.raw[key] = C.details(r["path"])
            r["d"] = self.raw[key]
            r["files"] = {n: os.path.join(r["path"], n) for n in C.wanted_files(r)}
            if r["state"] == "running" or (r["state"] == "failed" and r["note"].startswith("stopped")):
                r["state"], r["note"] = "running", re.sub(r"^stopped( at)? ?", "", r["note"]) or "just started"
        snap["files"] = [{"kind": k, "path": p, "arc": p, "time": C.mtime(p)} for k, p in C.side_files([folder])]
        snap["time"] = max([r["mtime"] for r in snap["runs"]] + [f["time"] for f in snap["files"]] + [1])
        return snap


def under(path, root):
    a, b = path.replace("\\", "/").rstrip("/"), root.replace("\\", "/").rstrip("/")
    return a == b or a.startswith(b + "/")


def merge(sources):
    """Newest collection of a machine wins; the same run copied to two machines is counted once."""
    runs, files, newest = [], [], {}
    done_roots = {}
    for s in sorted(sources, key=lambda s: -s["time"]):
        prev = done_roots.setdefault(s["machine"], [])
        old = lambda p: any(under(p, r) for r in prev)
        for r in s["runs"]:
            if not old(r["path"]):
                q = dict(r, machine=s["machine"], seen=s["time"], live=s["live"], src=s["src"], also=[])
                q["id"] = hashlib.sha1((s["machine"] + "|" + r["path"]).encode()).hexdigest()[:14]
                q["planned"] = s["units"].get(r["unit"], {})
                runs.append(q)
        files += [dict(f, machine=s["machine"], src=s["src"], id=hashlib.sha1((s["machine"] + "|" + f["path"]).encode()).hexdigest()[:14])
                  for f in s["files"] if not old(f["path"])]
        prev += s["roots"]
        newest.setdefault(s["machine"], s)
    first, out = {}, []
    for r in sorted(runs, key=lambda r: (r["mtime"], not r["live"])):
        f = r["d"].get("finger")
        k = (f, r["stage"]) if f and r["state"] in ("done", "failed") else None
        if k and k in first:
            if r["machine"] not in first[k]["also"] + [first[k]["machine"]]:
                first[k]["also"].append(r["machine"])
            if r["machine"] != first[k]["machine"]:
                continue
        elif k:
            first[k] = r
        out.append(r)
    return out, files, newest


# ================================================================ evaluation
def settings(r):
    """Total energies can only be compared if these agree."""
    d, inc = r["d"], r["incar"]
    g = (d.get("gga") or inc.get("GGA") or "").strip("-").upper()
    if not g and d.get("potcar") and all(t.startswith("PAW_PBE") for t in d["potcar"]):
        g = "PE"                                            # no GGA tag: VASP takes the functional of the POTCAR
    g = {"PE": "PBE", "PS": "PBEsol", "91": "PW91", "RP": "RPBE"}.get(g, g)
    u = " ".join(inc.get(k, "") for k in ("LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ")) if d.get("ldau") else ""
    return {"ENCUT": d.get("encut"), "functional": inc.get("METAGGA", "").upper() or g or "from POTCAR", "+U": u or "off",
            "SOC": "on" if d.get("soc") else "off", "vdW": inc.get("IVDW", "0"), "POTCAR": tuple(sorted(d.get("potcar") or []))}


def k_spacing(r):
    """Largest distance between k-points in 1/A (2 pi included), from a regular mesh."""
    s = parse_poscar(r["poscar"]) if r["poscar"] else None
    ls = r["src"].read(r["files"]["KPOINTS"]).splitlines() if "KPOINTS" in r["files"] else []
    if s is None:
        return None
    if len(ls) < 4:
        v = T.to_float(r["incar"].get("KSPACING", "").split(" ")[0])
        return v
    if ls[1].split()[:1] != ["0"] or ls[2].strip()[:1].lower() not in ("g", "m"):
        return None
    try:
        n = [int(v) for v in ls[3].split()[:3]]
        rec = 2 * np.pi * np.linalg.norm(np.linalg.inv(s["L"]), axis=0)
        return float(max(b / k for b, k in zip(rec, n) if k > 1)) if max(n) > 1 else None
    except (ValueError, IndexError):
        return None


def prepare(r):
    get = lambda n: r["src"].read(r["files"][n]) if n in r["files"] else ""
    r["incar"] = {}
    for line in get("INCAR").splitlines():
        for part in re.split(r"[#!]", line)[0].split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                r["incar"][k.strip().upper()] = v.strip()
    r["poscar"], r["contcar"] = get("POSCAR"), get("CONTCAR")
    moved = r["stage"] in ("relax", "prep") and T.to_int(r["incar"].get("NSW", ""), 0) > 0
    disp = r["stage"] == "phonon" and (C.is_displacement(r) or T.to_int(r["incar"].get("IBRION", ""), -1) >= 5)
    r["start"] = None if disp else phase_of(r["poscar"])
    r["phase"] = (phase_of(r["contcar"]) if moved and r["contcar"] else None) or r["start"]
    s = parse_poscar(r["poscar"])
    r["n"] = r["d"].get("nions") and int(r["d"]["nions"]) or (len(s["el"]) if s else r.get("n"))
    r["el"] = s["el"] if s else None
    r["mag"] = mag_state(r, r["el"])
    comp = T.formula_comp(r["name"]) or {}
    r["fu"] = r["n"] / float(sum(comp.values())) if r["n"] and comp else None
    r["set"] = settings(r)
    r["k"] = k_spacing(r)
    return r


def state_name(r):
    return " ".join(x for x in (r["phase"]["label"] if r.get("phase") else None, r.get("mag")) if x) or "unknown"


def same_state(a, b):
    """Unknown parts never count as a difference."""
    if a.get("phase") and b.get("phase") and a["phase"]["sg"] and b["phase"]["sg"] and a["phase"]["id"] != b["phase"]["id"]:
        return False
    return not (a.get("mag") and b.get("mag") and a["mag"] != b["mag"])


def ranking(runs, pre):
    """Which phase and magnetic state is lowest? Only equal settings are compared."""
    warn = []
    pool = [r for r in runs if r["state"] == "done" and r["E"] is not None and r["n"]]
    prep = [r for r in pool if r["stage"] == "prep"]
    from_prep = bool(prep)
    pool = prep or [r for r in pool if r["stage"] in ("relax", "scf")]
    groups = {}
    for r in pool:
        parts, kind = T.candidate(r)
        if not from_prep:
            kind = "static" if r["stage"] == "scf" else "relax"
            parts = (r["phase"]["id"] if r["phase"] else "?", r["mag"] or "?")
        r["cand"], r["kind"] = parts, kind
        g = groups.setdefault((kind, json.dumps(r["set"], sort_keys=True)), {})
        old = g.get(parts)
        if old is None or r["mtime"] > old["mtime"]:
            g[parts] = r
    if not groups:
        return None, warn
    order = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0][0] != "relax"))
    (kind, sig), main = order[0]
    if len(main) < 2:
        if len(set(p for g in groups.values() for p in g)) > 1:
            warn.append(("serious", "Energies cannot be compared", "the candidates were calculated with different settings: " + differences([r["set"] for g in groups.values() for r in g.values()])))
        return None, warn
    rows = sorted(main.values(), key=lambda r: r["E"] / r["n"])
    fine = {}
    for (k2, s2), g in order[1:]:
        if k2 != kind and rows[0]["cand"] in g and len(g) > 1:
            fine = {p: r for p, r in g.items() if p in main}
            break
    if len(fine) > 1:
        rows.sort(key=lambda r: (r["cand"] not in fine, fine[r["cand"]]["E"] / fine[r["cand"]]["n"] if r["cand"] in fine else r["E"] / r["n"]))
    lost = set(p for g in groups.values() for p in g) - set(main)
    if lost:
        warn.append(("serious", "Candidates left out of the ranking", "%s used other settings (%s)" % (", ".join(" ".join(p).split("|")[0] for p in sorted(lost)),
                     differences([r["set"] for g in groups.values() for r in g.values()]))))
    ks = [r["k"] for r in rows if r["k"]]
    if ks and max(ks) / min(ks) > 1.2:
        warn.append(("warning", "Different k-mesh density", "spacing from %.3f to %.3f 1/A between the compared runs: small energy differences are not reliable" % (min(ks), max(ks))))
    ref, out = rows[0], []
    for r in rows:
        f = fine.get(r["cand"])
        both = f and ref["cand"] in fine
        g = fine[ref["cand"]] if both else ref
        q = f if both else r
        m = r["M"] / r["fu"] if r.get("M") is not None and r["fu"] else None
        same = next((o["start"] for o in out if o["phase_id"] == (r["phase"] or {}).get("id") and abs(o["e"] - 1e3 * r["E"] / r["n"]) < SAME_E
                     and m is not None and o["M"] is not None and abs(abs(o["M"]) - abs(m)) < SAME_M), "")
        begin = " ".join(r["cand"]) if from_prep else state_name(r)
        out.append({"start": begin, "final": state_name(r), "phase_id": (r["phase"] or {}).get("id"), "e": 1e3 * r["E"] / r["n"], "M": rnd(m, 4),
                    "dE": rnd(1e3 * (q["E"] / q["n"] - g["E"] / g["n"]), 3), "how": "static" if both else r["kind"], "same": same, "run": r["id"],
                    "sg": (r["phase"] or {}).get("sym"), "machine": r["machine"]})
        want = [w for w in (T.MAG.get(p.upper()) for p in r["cand"]) if w] if from_prep else []
        if want and r["mag"] and want[-1] != r["mag"]:
            warn.append(("info", "Magnetic state changed", "started as %s, ended as %s" % (begin, state_name(r))))
        if r["start"] and r["phase"] and r["start"]["id"] != r["phase"]["id"]:
            warn.append(("warning", "Structure changed its symmetry", "%s: %s before, %s after the relaxation" % (begin, r["start"]["label"], r["phase"]["label"])))
    twice = {}
    for o in out:
        if o["same"]:
            twice.setdefault((o["same"], o["final"]), []).append(o["start"])
    for (first, final), others in twice.items():
        warn.append(("info", "Several runs found the same state", "%s and %s all ended as %s with equal energy and moment: they count as one result" % (first, ", ".join(others), final) if len(others) > 1
                     else "%s and %s both ended as %s with equal energy and moment: they count as one result" % (first, others[0], final)))
    complete = not from_prep or pre["state"] == "done"
    nxt = next((o for o in out[1:] if not o["same"]), None)
    res = {"rows": out, "complete": complete, "gs": out[0]["final"], "margin": nxt["dE"] if nxt else None, "next": nxt["final"] if nxt else None, "best": rows[0]}
    if complete and nxt and nxt["dE"] < 1.0:
        warn.append(("warning", "Ground state is very close", "%s is only %.2f meV/atom above %s" % (nxt["final"], nxt["dE"], out[0]["final"])))
    return res, warn


def differences(sets):
    out = []
    for k in sets[0]:
        v = sorted(set(str(s[k]) if k != "POTCAR" else " + ".join(s[k]) for s in sets))
        if len(v) > 1:
            out.append("%s: %s" % (k, " / ".join(v[:4])))
    return "; ".join(out) or "relaxation and static energies are mixed"


PRIO = lambda u: (0 if u["other"] else 1, {"running": 5 if u["live"] else 3.5, "done": 4, "failed": 3, "partial": 2, "ready": 1}[u["state"]], u["time"])


def build_material(key, runs, plan, extras):
    name = T.path_parts(runs[0]["name"])[-1] if runs else plan.get("names", {}).get(key, key)
    warn, found, stages = [], {}, {}
    prep = [(r["machine"], r["seen"], r, r["planned"].get("total") or 0) for r in runs if r["stage"] == "prep"]
    pre = T.precheck(prep)
    pre["live"] = all(r["live"] for r in runs if r["stage"] == "prep" and r["state"] == "running")
    rank, w = ranking(runs, pre)
    warn += w
    best = rank["best"] if rank and rank["complete"] else None
    groups = {}
    for r in runs:
        if r["stage"] != "prep":
            groups.setdefault((r["stage"], r["machine"], r["unit"]), []).append(r)
    for (stage, mach, unit), rs in groups.items():
        u = T.unit_state(stage, rs, rs[0]["planned"])
        main = max(rs, key=lambda r: (r["state"] == "done", r["mtime"]))
        ref = next((r for r in rs if r["phase"]), main)
        u.update(machine=mach, live=rs[0]["live"], seen=rs[0]["seen"], run=main["id"], runs=len(rs), stage=stage, unit=unit, what=state_name(ref),
                 other=bool(best and stage != "phonon" and not same_state(ref, best)), also=main["also"], E=None)
        found.setdefault(stage, []).append(u)
    skip = plan.get("skip", {}).get(key, {})
    comp = T.formula_comp(name)
    element = bool(comp and len(comp) == 1) and bool(found) and set(found) <= {"relax", "scf"}
    for s in STAGES:
        us = sorted(found.get(s, []), key=PRIO, reverse=True)
        found[s] = us
        x = dict(us[0]) if us else {"state": "missing", "note": "", "frac": None, "machine": "", "time": 0, "live": True, "seen": 0}
        if s == "pre":
            x = {k: pre.get(k) for k in ("state", "note", "frac", "machine", "time", "live", "seen", "count")}
            if x["state"] == "done" and rank:
                x["note"] = "%s is lowest" % rank["gs"] + (", next %s +%.2f meV/atom" % (rank["next"], rank["margin"]) if rank["next"] else "")
        if x.get("other") and x["state"] == "done":
            x.update(state="partial", note="done for %s, not for the ground state %s" % (x["what"], rank["gs"]))
        off = skip.get(s, [False, 0])[0] or (element and s not in ("relax", "scf"))
        if s == "pre" and "pre" not in skip and x["state"] == "missing" and runs:
            off = True
        if off and (x["state"] in ("missing", "ready") or s == "pre"):
            x["state"] = "skip"
        if x["state"] == "running" and not x["live"]:
            x["state"] = "unfinished"
        stages[s] = x
    need = [x for x in stages.values() if x["state"] != "skip"]
    done = sum(x["state"] == "done" for x in need)
    got = done + sum(x["frac"] or 0 for x in need if x["state"] in ("running", "unfinished"))
    todo = []
    for s in STAGES:
        if stages[s]["state"] in ("missing", "ready", "partial"):
            wait = [p for p in T.NEEDS.get(s, []) if stages[p]["state"] not in ("done", "skip")]
            todo.append({"stage": s, "after": wait[0] if wait else ""})
    phases = {}
    for r in runs:
        if r["phase"] and r["state"] != "ready":
            p = phases.setdefault(r["phase"]["id"], {"label": r["phase"]["label"], "about": r["phase"]["about"], "sym": r["phase"]["sym"], "runs": 0, "mags": []})
            p["runs"] += 1
            if r["mag"] and r["mag"] not in p["mags"]:
                p["mags"].append(r["mag"])
    labels = [p["label"] for p in phases.values()]
    for i, p in enumerate(phases.values()):
        if labels.count(p["label"]) > 1:
            p["label"] += " #%d" % (labels[:i + 1].count(p["label"]))
    m = {"key": key, "name": name, "element": element, "stages": stages, "total": len(need), "done": done, "pct": got / len(need) if need else 1.0,
         "todo": todo, "phases": list(phases.values()), "units": found, "rank": {k: v for k, v in rank.items() if k != "best"} if rank else None,
         "pre_rows": [{"label": " ".join(x["label"]), "state": x["state"] if x["state"] != "running" or pre["live"] else "unfinished", "note": x["note"], "machine": x["machine"]} for x in pre["rows"]],
         "machines": sorted(set(r["machine"] for r in runs))}
    m["res"], w = results(m, runs, best, extras)
    m["warn"] = [{"level": a, "title": b, "text": c} for a, b, c in sorted(warn + w, key=lambda x: ["serious", "warning", "info"].index(x[0]))]
    m["consistency"] = consistency(runs)
    return m


def consistency(runs):
    """One line per stage: which settings its finished runs used. 'bad' marks what differs from the rest."""
    done = [r for r in runs if r["state"] == "done" and r["d"].get("encut")]
    keys, table = ["ENCUT", "functional", "+U", "vdW", "POTCAR"], []
    show = lambda k, v: " + ".join(v) if k == "POTCAR" else "%g" % v if k == "ENCUT" else str(v)
    count = {k: {} for k in keys}
    for r in done:
        for k in keys:
            v = show(k, r["set"][k])
            count[k][v] = count[k].get(v, 0) + 1
    usual = {k: max(c, key=c.get) for k, c in count.items() if c}
    for s in STAGES:
        rs = [r for r in done if r["stage"] == ("prep" if s == "pre" else s)]
        if not rs:
            continue
        cells = {}
        for k in keys:
            v = sorted(set(show(k, r["set"][k]) for r in rs))
            cells[k] = {"text": " / ".join(v), "bad": v != [usual[k]]}
        ks = [r["k"] for r in rs if r["k"]]
        cells["k-spacing"] = {"text": "" if not ks else "%.3f" % ks[0] if max(ks) - min(ks) < 0.0005 else "%.3f to %.3f" % (min(ks), max(ks)),
                              "bad": bool(ks) and s in ("pre", "eos") and max(ks) / min(ks) > 1.2}
        table.append({"stage": s, "runs": len(rs), "cells": cells})
    return table


def pick(runs, stages, best, test=lambda r: True):
    """Newest finished run of the wanted stages that belongs to the ground state."""
    for s in stages:
        c = [r for r in runs if r["stage"] == s and r["state"] == "done" and test(r) and (best is None or same_state(r, best))]
        if c:
            return max(c, key=lambda r: r["mtime"])
    return None


def results(m, runs, best, extras):
    res, warn = {}, []
    geo = pick(runs, ["relax"], best, lambda r: r["phase"]) or best or pick(runs, ["scf"], best, lambda r: r["phase"])
    if geo is None:
        geo = max([r for r in runs if r["phase"]], key=lambda r: (r["state"] == "done", r["mtime"]), default=None)
    if geo and geo["phase"]:
        p = geo["phase"]
        res.update(structure=geo["id"], phase=public_phase(p), relaxed=geo["state"] == "done" and geo["stage"] in ("relax", "prep"),
                   vol_atom=rnd(p["volume"] / p["n"], 4))
        if geo["start"] and geo["start"]["n"] == p["n"] and geo["contcar"] and geo["stage"] in ("relax", "prep"):
            res["dV"] = rnd(100 * (p["volume"] / geo["start"]["volume"] - 1), 3)
    scf = pick(runs, ["scf"], best) or best
    if scf:
        res["scf"] = scf["id"]
        res["E_atom"] = rnd(scf["E"] / scf["n"], 6) if scf["E"] is not None and scf["n"] else None
        if scf.get("M") is not None and scf["fu"]:
            res["M"] = rnd(scf["M"] / scf["fu"], 4)
        res["mag"], res["efermi"] = scf["mag"], scf["d"].get("efermi")
        res["settings"] = dict(scf["set"], POTCAR=", ".join(scf["set"]["POTCAR"]))
        p = scf["d"].get("pressure")
        res["pressure"] = p
        if p is not None and scf["stage"] == "scf" and abs(p) > 5:
            warn.append(("warning", "Pressure left in the static run", "%.1f kB: the cell is not fully relaxed for these settings" % p))
        if scf["d"].get("moments") and scf["el"]:
            by = {}
            for e, v in zip(scf["el"], scf["d"]["moments"]):
                by.setdefault(e, set()).add(round(v, 2))
            res["site_m"] = {e: sorted(v) for e, v in by.items()}
    for s in ("dos", "scf"):
        r = pick(runs, [s], best, lambda r: "EIGENVAL" in r["files"])
        g = gap_of(r) if r else None
        if g:
            res["gap"] = dict(g, source=s, run=r["id"])
            up = g["spin"]
            if len(up) == 2 and (up[0] is None) != (up[1] is None) and max(v or 0 for v in up) > 0.05:
                res["half_metal"] = True
                if res.get("M") is not None and abs(res["M"] - round(res["M"])) > 0.05:
                    warn.append(("warning", "Half-metal with a non-integer moment", "gap in one spin channel, but M = %.3f muB/f.u.: check the k-mesh and smearing" % res["M"]))
            break
    if res.get("M") is not None and res.get("mag") not in ("NM", None) and not res.get("half_metal") and abs(res["M"] - round(res["M"])) > 0.1:
        warn.append(("info", "Moment is not an integer", "M = %.3f muB/f.u. This is normal for a metal, but it rules out a half-metal at these settings" % res["M"]))
    for r in sorted((r for r in runs if r["d"].get("elastic") and r["state"] == "done"), key=lambda r: (best is None or same_state(r, best), r["mtime"]), reverse=True)[:1]:
        res["elastic"] = dict(elastic(np.array(r["d"]["elastic"])), run=r["id"], what=state_name(r))
        if not res["elastic"]["stable"]:
            warn.append(("serious", "Mechanically unstable", "the elastic tensor has a negative eigenvalue (%.1f GPa)" % res["elastic"]["eig"][0]))
    e = eos([r for r in runs if r["stage"] == "eos" and r["state"] == "done" and r["d"].get("volume") and r["E"] is not None and (best is None or same_state(r, best))])
    if e:
        res["eos"] = e
        if "B0" in e and "elastic" in res and abs(e["B0"] / res["elastic"]["B"] - 1) > 0.1:
            warn.append(("info", "Two bulk moduli disagree", "%.0f GPa from the EOS, %.0f GPa from the elastic tensor" % (e["B0"], res["elastic"]["B"])))
        ke = [r["k"] for r in runs if r["stage"] == "eos" and r["state"] == "done" and r["k"]]
        if ke and max(ke) / min(ke) > 1.2:
            warn.append(("warning", "EOS runs use different k-meshes", "spacing from %.3f to %.3f 1/A: the fitted bulk modulus is not reliable" % (min(ke), max(ke))))
        if e.get("edge"):
            warn.append(("warning", "EOS minimum is not bracketed", "the lowest energy is at the edge of the volume range"))
    ph = phonon_bands(extras)
    if ph:
        res["phonon_min"] = rnd(ph["min"], 3)
        if ph["min"] < -0.1:
            warn.append(("serious", "Imaginary phonons", "lowest frequency %.2f THz: dynamically unstable, or the supercell is too small" % ph["min"]))
    socs = [r for r in runs if r["d"].get("soc") and r["state"] == "done" and r["E"] is not None and r["n"] and T.to_int(r["incar"].get("ICHARG", ""), 2) < 10 or
            r["d"].get("soc") and r["state"] == "done" and r["E"] is not None and r["n"] and r["incar"].get("SAXIS")]
    ax = {}
    for r in socs:
        if r["incar"].get("SAXIS"):
            ax.setdefault((json.dumps(r["set"], sort_keys=True), r["n"], rnd(r["k"], 3)), {})[" ".join(r["incar"]["SAXIS"].split())] = r["E"] / r["n"]
    ax = max(ax.values(), key=len, default={})
    if len(ax) > 1:
        lo = min(ax.values())
        res["mae"] = sorted(([k, rnd(1e6 * (v - lo), 2)] for k, v in ax.items()), key=lambda t: t[1])
    sets = [r["set"] for r in runs if r["state"] == "done" and r["d"].get("encut")]
    if sets:
        for k in ("ENCUT", "functional", "POTCAR", "+U"):
            v = set(str(s[k]) for s in sets)
            if len(v) > 1 and not any(w[1].startswith(("Energies", "Candidates")) for w in warn):
                warn.append(("warning", "Runs use different %s" % k, " / ".join(sorted(", ".join(s[k]) if k == "POTCAR" else str(s[k]) for s in {str(s[k]): s for s in sets}.values()))))
    return res, warn


def formation(mats, runs):
    """Formation energy against the user's own reference elements, only with equal settings."""
    refs = {}
    for r in runs:
        c = T.formula_comp(r["name"])
        if c and len(c) == 1 and r["stage"] in ("scf", "relax") and r["state"] == "done" and r["E"] is not None and r["n"] and r["fu"]:
            refs.setdefault(list(c)[0], []).append(r)
    by_id = {r["id"]: r for r in runs}
    for m in mats:
        comp, scf = T.formula_comp(m["name"]), by_id.get(m["res"].get("scf"))
        if not comp or len(comp) < 2 or not scf or scf["E"] is None or not scf["n"]:
            continue
        e, miss = scf["E"] / scf["n"], []
        for el, n in comp.items():
            ok = [r for r in refs.get(el, []) if r["stage"] == scf["stage"] and all(r["set"][k] == scf["set"][k] for k in ("ENCUT", "functional", "+U", "SOC", "vdW"))
                  and set(r["set"]["POTCAR"]) <= set(scf["set"]["POTCAR"])]
            if ok:
                e -= n / float(sum(comp.values())) * min(r["E"] / r["n"] for r in ok)
            else:
                miss.append(el)
        if not miss:
            m["res"]["Hf"] = rnd(e, 5)
        elif any(el in refs for el in comp):
            m["res"]["Hf_missing"] = miss


def elastic(M):
    M = (M + M.T) / 2
    eig = np.linalg.eigvalsh(M)
    out = {"C": np.round(M, 1).tolist(), "eig": [rnd(v, 2) for v in eig], "stable": bool(eig[0] > 0)}
    Bv = (M[0, 0] + M[1, 1] + M[2, 2] + 2 * (M[0, 1] + M[1, 2] + M[0, 2])) / 9
    Gv = (M[0, 0] + M[1, 1] + M[2, 2] - M[0, 1] - M[1, 2] - M[0, 2] + 3 * (M[3, 3] + M[4, 4] + M[5, 5])) / 15
    B, G = Bv, Gv
    if out["stable"]:
        S = np.linalg.inv(M)
        Br = 1 / (S[0, 0] + S[1, 1] + S[2, 2] + 2 * (S[0, 1] + S[1, 2] + S[0, 2]))
        Gr = 15 / (4 * (S[0, 0] + S[1, 1] + S[2, 2]) - 4 * (S[0, 1] + S[1, 2] + S[0, 2]) + 3 * (S[3, 3] + S[4, 4] + S[5, 5]))
        B, G = (Bv + Br) / 2, (Gv + Gr) / 2
        out.update(G=rnd(G, 1), E=rnd(9 * B * G / (3 * B + G), 1), nu=rnd((3 * B - 2 * G) / (2 * (3 * B + G)), 3), pugh=rnd(B / G, 2))
    out["B"] = rnd(B, 1)
    return out


def eos(rs):
    """Third-order Birch-Murnaghan: E is a cubic polynomial in V^(-2/3)."""
    if len(rs) < 3:
        return None
    unit = max(set(r["unit"] for r in rs), key=lambda u: max(r["mtime"] for r in rs if r["unit"] == u))
    pts = sorted((r["d"]["volume"] / r["n"], r["E"] / r["n"]) for r in rs if r["unit"] == unit and r["n"])
    V, E = np.array(pts).T if len(pts) > 2 else (np.zeros(0), np.zeros(0))
    if len(V) < 3:
        return None
    out = {"V": np.round(V, 5).tolist(), "E": np.round(1e3 * (E - E.min()), 4).tolist(), "edge": bool(np.argmin(E) in (0, len(E) - 1))}
    if len(V) >= 5:
        p = np.polynomial.Polynomial.fit(V ** (-2 / 3.0), E, 3)
        roots = [x.real for x in p.deriv().roots() if abs(x.imag) < 1e-9 and x.real > 0 and p.deriv(2)(x.real) > 0]
        roots = [x for x in roots if V.min() * 0.95 < x ** -1.5 < V.max() * 1.05]
        if roots:
            x = roots[0]
            V0 = x ** -1.5
            d2, d3 = p.deriv(2)(x), p.deriv(3)(x)
            B = 4 / 9.0 * d2 * V0 ** (-7 / 3.0)             # E'' = (4/9) x^5 p''(x) at the minimum
            Bp = 4 + (2 / 3.0) * x * d3 / d2
            vv = np.linspace(V.min(), V.max(), 80)
            out.update(V0=rnd(V0, 4), B0=rnd(B * 160.21766, 1), B0p=rnd(Bp, 2), fitV=np.round(vv, 4).tolist(),
                       fitE=np.round(1e3 * (p(vv ** (-2 / 3.0)) - E.min()), 4).tolist(), rms=rnd(1e3 * float(np.sqrt(np.mean((p(V ** (-2 / 3.0)) - E) ** 2))), 3))
    return out


# ================================================================ spectra
def read_eigenval(text):
    """-> k (nk,3), E (ispin, nk, nb), occ or None"""
    ls = text.splitlines()
    ispin = int(ls[0].split()[3])
    _, nk, nb = [int(v) for v in ls[5].split()[:3]]
    data = " ".join(ls[6:]).split()
    per = len(ls[8].split())
    block = 4 + nb * per
    A = np.array(data[:nk * block], dtype=float).reshape(nk, block)
    k, B = A[:, :3], A[:, 4:].reshape(nk, nb, per)
    E = np.array([B[:, :, 1 + s] for s in range(ispin)])
    occ = np.array([B[:, :, 1 + ispin + s] for s in range(ispin)]) if per >= 1 + 2 * ispin else None
    return k, E, occ


_gap_cache = {}


def gap_of(r):
    key = (r["id"], r["mtime"])
    if key not in _gap_cache:
        _gap_cache[key] = None
        try:
            k, E, occ = read_eigenval(r["src"].read(r["files"]["EIGENVAL"]))
            if occ is not None and len(k) > 1:
                spin, edges = [], []
                for s in range(len(E)):
                    full = occ[s] > 0.5 * max(1.0, round(float(occ[s].max())))
                    v = E[s][full].max() if full.any() else None
                    c = E[s][~full].min() if (~full).any() else None
                    ok = v is not None and c is not None and c - v > 0.01 and len(set(full.sum(axis=1))) == 1
                    spin.append(rnd(c - v, 3) if ok else None)
                    edges.append((v, c, ok))
                total = None
                if all(e[2] for e in edges):
                    t = min(e[1] for e in edges) - max(e[0] for e in edges)
                    total = rnd(t, 3) if t > 0.01 else None
                _gap_cache[key] = {"total": total, "spin": spin}
        except (ValueError, IndexError):
            pass
    return _gap_cache[key]


def dos_of(r, window=(-10, 6)):
    ls = r["src"].read(r["files"]["DOSCAR"]).splitlines()
    n, ef = int(float(ls[5].split()[2])), float(ls[5].split()[3])
    T0 = np.array([[float(v) for v in l.split()] for l in ls[6:6 + n]])
    e = T0[:, 0] - ef
    keep = (e > window[0]) & (e < window[1])
    keep[np.where(keep)[0][::1]] = True
    step = max(1, int(keep.sum() / 900))
    idx = np.where(keep)[0][::step]
    spin = T0.shape[1] == 5
    out = {"e": np.round(e[idx], 4).tolist(), "spin": spin, "total": [np.round(T0[idx, 1 + s], 4).tolist() for s in range(2 if spin else 1)], "el": {}}
    for i, el in enumerate(r["el"] or []):
        a = 6 + n + i * (n + 1) + 1
        if a + n > len(ls):
            break
        P = np.array([[float(v) for v in ls[a + j].split()[1:]] for j in idx])
        parts = [P[:, 0::2].sum(axis=1), P[:, 1::2].sum(axis=1)] if spin else [P[:, 0::4].sum(axis=1) if r["d"].get("soc") else P.sum(axis=1)]
        cur = out["el"].setdefault(el, [0, 0][:len(parts)])
        out["el"][el] = [c + p for c, p in zip(cur, parts)]
    out["el"] = {k: [np.round(p, 4).tolist() for p in v] for k, v in out["el"].items()}
    return out


def bands_of(r, efermi):
    k, E, _ = read_eigenval(r["src"].read(r["files"]["EIGENVAL"]))
    kp = r["src"].read(r["files"]["KPOINTS"]).splitlines() if "KPOINTS" in r["files"] else []
    rec = np.linalg.inv(parse_poscar(r["poscar"])["L"]).T * 2 * np.pi
    step = np.linalg.norm(np.diff(k @ rec, axis=0), axis=1)
    line = len(kp) > 4 and kp[2].strip()[:1].lower() == "l"
    npt, ends = len(k), []
    if line:
        npt = int(kp[1].split()[0])
        for l in kp[4:]:
            w = l.replace("!", " ").split()
            if len(w) >= 3:
                ends.append({"GAMMA": u"\u0393", "G": u"\u0393", "\\GAMMA": u"\u0393"}.get(w[3].upper(), w[3]) if len(w) > 3 else "")
    x = np.zeros(len(k))
    for i in range(1, len(k)):
        x[i] = x[i - 1] + (0 if line and i % npt == 0 else step[i - 1])
    ticks = []
    if line:
        for s in range(len(k) // npt):
            a, b = ends[2 * s:2 * s + 2] if len(ends) >= 2 * s + 2 else ("", "")
            if ticks and ticks[-1][1] != a:
                ticks[-1][1] += "|" + a
            elif not ticks:
                ticks.append([0.0, a])
            ticks.append([rnd(x[(s + 1) * npt - 1], 5), b])
    ef = efermi if efermi is not None else r["d"].get("efermi") or 0.0
    E = E - ef
    near = [n for n in range(E.shape[2]) if E[:, :, n].max() > -12 and E[:, :, n].min() < 10]
    return {"x": np.round(x, 5).tolist(), "ticks": ticks, "breaks": list(range(npt, len(k), npt)), "ef": rnd(ef, 4), "ef_from_scf": efermi is not None,
            "bands": [[np.round(E[s, :, n], 4).tolist() for n in near] for s in range(len(E))]}


def phonon_bands(extras):
    """From phonon_bands.dat (your phonon script) or band.yaml (phonopy)."""
    for f in sorted(extras, key=lambda f: (not f["path"].endswith(".dat"), -f["time"])):
        name = T.path_parts(f["path"])[-1]
        key = ("ph", f["id"], f["time"])
        if name not in ("phonon_bands.dat", "band.yaml"):
            continue
        if key not in _gap_cache:
            _gap_cache[key] = None
            text = f["src"].read(f["arc"])
            try:
                ticks, lines = [], []
                if name == "band.yaml":
                    x = [float(v) for v in re.findall(r"^\s+distance:\s*([-\d.Ee+]+)", text, re.M)]
                    fr = np.array([float(v) for v in re.findall(r"frequency:\s*([-\d.Ee+]+)", text)]).reshape(len(x), -1)
                    lines = [[x, np.round(fr[:, b], 4).tolist()] for b in range(fr.shape[1])]
                else:
                    m = re.search(r"# ticks:(.*)", text)
                    ticks = [[float(t.rsplit("=", 1)[1]), t.rsplit("=", 1)[0]] for t in (m.group(1).split("  ") if m else []) if "=" in t]
                    ticks = [[a, b.strip()] for a, b in ticks]
                    for block in re.split(r"\n\s*\n", text):
                        P = [[float(v) for v in l.split()] for l in block.splitlines() if l.strip() and not l.startswith("#")]
                        if P:
                            lines.append([[p[0] for p in P], [p[1] for p in P]])
                if lines:
                    _gap_cache[key] = {"lines": lines, "ticks": ticks, "min": min(min(l[1]) for l in lines), "source": f["path"]}
            except (ValueError, IndexError):
                pass
        if _gap_cache[key]:
            return _gap_cache[key]
    return None


# ================================================================ everything together
class Store:
    def __init__(self, base=BASE):
        self.inbox_dir, self.data = os.path.join(base, "inbox"), os.path.join(base, "data")
        os.makedirs(self.inbox_dir, exist_ok=True)
        os.makedirs(self.data, exist_ok=True)
        self.inbox, self.lock = Inbox(self.inbox_dir, self.data), threading.RLock()
        self.sig, self.version, self.state, self.runs, self.files, self.mats = None, 0, {}, {}, {}, {}
        self.plan_file, self.notes_file, self.seen_file = [os.path.join(self.data, f) for f in ("plan.json", "notes.json", "history.json")]
        self.busy, self.error = False, ""

    def plan(self):
        return T.merge_plan({}, T.load_json(self.plan_file, {}))

    def refresh(self, force=False):
        sig = self.inbox.signature()
        if sig == self.sig and not force:
            return False
        self.busy = True
        try:
            sources, problems = self.inbox.load()
            runs, files, newest = merge(sources)
            for r in runs:
                prepare(r)
            with self.lock:
                self.problems = problems + ["%s: %s" % (s["machine"], p) for s in newest.values() for p in s["problems"]]
                self.runs, self.files, self.newest, self.sources = {r["id"]: r for r in runs}, {f["id"]: f for f in files}, newest, sources
                self.sig = sig
                self.rebuild()
            self.error = ""
        finally:
            self.busy = False
        return True

    def material_of_file(self, path, units):
        """Analysis files belong to the material whose run folders are closest."""
        best, n = None, 1
        p = T.path_parts(path)[:-1]
        for key, up in units:
            k = 0
            while k < min(len(p), len(up)) and p[k] == up[k]:
                k += 1
            if k > n or k == n and best is None:
                best, n = key, k
        return best

    def rebuild(self):
        plan, by = self.plan(), {}
        for r in self.runs.values():
            by.setdefault(r["key"], []).append(r)
        units = {}
        for r in self.runs.values():
            units.setdefault(r["machine"], set()).add((r["key"], tuple(T.path_parts(r["unit"]))))
        extras = {}
        for f in self.files.values():
            if f["kind"] == "extra":
                k = self.material_of_file(f["path"], sorted(units.get(f["machine"], ())))
                extras.setdefault(k, []).append(f)
        hidden = {k for k, v in plan["materials"].items() if not v[0]}
        for k, v in plan["materials"].items():
            if v[0]:
                by.setdefault(k, [])
        mats = [build_material(k, rs, plan, extras.get(k, [])) for k, rs in by.items() if k not in hidden]
        formation(mats, [r for k, rs in by.items() for r in rs])
        busy = lambda m: min({"running": 0, "failed": 1, "unfinished": 1}.get(x["state"], 2) for x in m["stages"].values())
        mats.sort(key=lambda m: (m["element"], m["done"] == m["total"], busy(m), -m["pct"], m["name"]))
        self.mats, self.extras = {m["key"]: m for m in mats}, extras
        # history: when did the dashboard first see each folder in its present state
        seen, now, log = T.load_json(self.seen_file, {}), time.time(), []
        for m in mats:
            for s in STAGES:
                for u in m["units"][s]:
                    k = "|".join((u["machine"], u["unit"], s))
                    if seen.get(k, [None])[0] != u["state"]:
                        seen[k] = [u["state"], now]
                    st = "unfinished" if u["state"] == "running" and not u["live"] else u["state"]
                    log.append({"key": m["key"], "name": m["name"], "stage": s, "state": st, "note": u["note"], "time": u["time"], "new": seen[k][1], "machine": u["machine"],
                                "what": "" if u["what"] == "unknown" else u["what"], "runs": u["runs"], "run": u["run"], "path": u["unit"]})
            if m["pre_rows"]:
                x = m["stages"]["pre"]
                k = "pre|" + m["key"]
                if seen.get(k, [None])[0] != x.get("count"):
                    seen[k] = [x.get("count"), now]
                log.append({"key": m["key"], "name": m["name"], "stage": "pre", "state": x["state"] if x["state"] != "skip" else "done", "note": x["note"], "time": x["time"], "new": seen[k][1],
                            "machine": x["machine"], "what": "", "runs": len(m["pre_rows"]), "run": None, "path": ""})
        T.save_json(self.seen_file, seen)
        structs = []
        for r in self.runs.values():
            if r["phase"] and not C.is_displacement(r) and r["stage"] != "eos":
                structs.append({"id": r["id"], "name": r["name"], "from": ("pre-check " + " ".join(T.candidate(r)[0]) if r["stage"] == "prep" else r["stage"]), "machine": r["machine"],
                                "label": r["phase"]["label"], "sym": r["phase"]["sym"], "n": r["phase"]["n"], "mag": r["mag"], "path": r["path"], "key": r["key"]})
        for f in self.files.values():
            if f["kind"] == "structure":
                p = phase_of(f["src"].read(f["arc"]))
                if p:
                    el = p["own"]["el"]
                    c = T.reduce_comp({e: el.count(e) for e in dict.fromkeys(el)})
                    structs.append({"id": f["id"], "name": "".join(e + (str(n) if n > 1 else "") for e, n in c.items()), "from": T.path_parts(f["path"])[-1], "machine": f["machine"],
                                    "label": p["label"], "sym": p["sym"], "n": p["n"], "mag": None, "path": f["path"], "key": T.comp_key(c)})
        machines = [{"name": k, "time": s["time"], "live": s["live"], "source": s["source"], "runs": sum(r["machine"] == k for r in self.runs.values()),
                     "running": len(set(r["unit"] for r in self.runs.values() if r["machine"] == k and r["state"] == "running"))} for k, s in sorted(self.newest.items())]
        self.version = int(now * 1000)
        self.state = {"version": self.version, "now": now, "materials": mats, "log": sorted(log, key=lambda x: -x["time"]), "machines": machines,
                      "structures": sorted(structs, key=lambda s: (s["name"], s["from"])), "problems": self.problems, "hidden": sorted(plan["names"].get(k, k) for k in hidden),
                      "notes": T.load_json(self.notes_file, []), "stages": STAGES, "inbox": self.inbox_dir, "runs": len(self.runs)}

    def edit(self, cmd, args):
        with self.lock:
            plan, now = self.plan(), time.time()
            name = str(args[0]).strip()[:60] if args else ""
            key = next((m["key"] for m in self.mats.values() if m["name"].lower() == name.lower() or m["key"] == name), T.name_key(name))
            new = {"names": {key: self.mats[key]["name"] if key in self.mats else name}}
            if cmd in ("skip", "need"):
                st = [s for s in args[1:] if s in STAGES]
                if key not in self.mats or not st:
                    raise ValueError("Example: /%s Mn2OsAl phonon" % cmd)
                new["skip"] = {key: {s: [cmd == "skip", now] for s in st}}
            elif cmd in ("add", "forget"):
                if not T.formula_comp(name) and key not in self.mats:
                    raise ValueError("Give a chemical formula, e.g. /%s Mn2OsGa" % cmd)
                new["materials"] = {key: [cmd == "add", now]}
            else:
                raise ValueError("Unknown command")
            T.save_json(self.plan_file, T.merge_plan(plan, new))
            self.rebuild()
            return "%s %s" % (cmd, " ".join(str(a) for a in args))

    def note(self, text, name="", delete=None):
        with self.lock:
            notes = T.load_json(self.notes_file, [])
            if delete is not None:
                notes = [n for n in notes if n["id"] != delete]
            elif str(text).strip():
                now = time.time()
                notes.append({"id": "%d" % (now * 1000), "time": now, "text": str(text).strip()[:4000], "name": str(name)[:60]})
            T.save_json(self.notes_file, notes)
            self.rebuild()

    def structure(self, sid):
        with self.lock:
            if sid in self.runs:
                r = self.runs[sid]
                p, extra = r["phase"], {"title": r["name"], "sub": state_name(r), "path": r["path"], "machine": r["machine"]}
                if p and r["d"].get("moments") and len(r["d"]["moments"]) == p["n"]:
                    extra["moments"] = r["d"]["moments"]
                if r["start"] and p and r["start"] is not p:
                    extra["before"] = public_phase(r["start"])
            elif sid in self.files:
                f = self.files[sid]
                p, extra = phase_of(f["src"].read(f["arc"])), {"title": T.path_parts(f["path"])[-1], "sub": "", "path": f["path"], "machine": f["machine"]}
            else:
                raise KeyError(sid)
            return dict(p or {}, **extra)

    def run(self, rid):
        with self.lock:
            r = self.runs[rid]
        get = lambda n: r["src"].read(r["files"][n]) if n in r["files"] else ""
        steps = C.read_oszicar_text(get("OSZICAR"))
        E = [s["E"] for s in steps if s["E"] is not None]
        return {"id": rid, "name": r["name"], "stage": r["stage"], "state": r["state"] if r["state"] != "running" or r["live"] else "unfinished", "note": r["note"], "machine": r["machine"],
                "path": r["path"], "time": r["mtime"], "what": state_name(r), "E": r["E"], "M": r.get("M"), "n": r["n"], "k": rnd(r["k"], 4), "d": {k: v for k, v in r["d"].items() if k != "finger"},
                "set": dict(r["set"], POTCAR=", ".join(r["set"]["POTCAR"])), "incar": get("INCAR")[:20000], "kpoints": get("KPOINTS")[:4000],
                "ionic": [rnd(1e3 * (e - E[-1]) / (r["n"] or 1), 5) for e in E][-300:], "scf": [rnd(v, 12) for v in (steps[-1]["de"] if steps else [])], "also": r["also"]}

    def plots(self, key):
        with self.lock:
            m, runs = self.mats[key], [r for r in self.runs.values() if r["key"] == key]
            extras = self.extras.get(key, [])
        best = self.runs.get(m["rank"]["rows"][0]["run"]) if m["rank"] and m["rank"]["complete"] else None
        out = {"dos": None, "bands": [], "phonon": None}
        d = pick(runs, ["dos", "scf"], best, lambda r: "DOSCAR" in r["files"])
        try:
            if d:
                out["dos"] = dict(dos_of(d), source=d["path"], machine=d["machine"], stage=d["stage"], what=state_name(d))
        except (ValueError, IndexError):
            pass
        for soc in (False, True):
            is_line = lambda r: "EIGENVAL" in r["files"] and bool(r["d"].get("soc")) == soc and r["src"].read(r["files"].get("KPOINTS", "")).splitlines()[2:3] and \
                r["src"].read(r["files"]["KPOINTS"]).splitlines()[2].strip()[:1].lower() == "l"
            b = pick(runs, ["soc"] if soc else ["band"], best, lambda r: "KPOINTS" in r["files"] and is_line(r))
            if not b:
                continue
            s = pick(runs, ["soc"] if soc else ["scf"], b, lambda r: r["d"].get("efermi") is not None and r is not b and bool(r["d"].get("soc")) == soc and not is_line(r)
                     if "KPOINTS" in r["files"] else r["d"].get("efermi") is not None and r is not b)
            try:
                out["bands"].append(dict(bands_of(b, s["d"]["efermi"] if s else None), soc=soc, source=b["path"], machine=b["machine"], what=state_name(b)))
            except (ValueError, IndexError, TypeError):
                pass
        out["phonon"] = phonon_bands(extras)
        out["reports"] = [{"id": f["id"], "name": T.path_parts(f["path"])[-1]} for f in extras if f["path"].endswith(".md")]
        return out

    def text(self, fid):
        with self.lock:
            f = self.files[fid]
        return f["src"].read(f["arc"])[:400000]

    def csv(self):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["material", "phase", "space_group", "magnetic_state", "a_A", "b_A", "c_A", "V_A3_per_atom", "M_muB_per_fu", "gap_eV", "gap_up_eV", "gap_down_eV", "E_eV_per_atom",
                    "formation_eV_per_atom", "B_EOS_GPa", "B_elastic_GPa", "G_GPa", "E_young_GPa", "poisson", "stable_elastic", "lowest_phonon_THz", "next_state", "next_meV_per_atom", "done", "stages"])
        for m in self.mats.values():
            r, p, e = m["res"], m["res"].get("phase") or {}, m["res"].get("elastic") or {}
            g = r.get("gap") or {}
            sp = (g.get("spin") or []) + [None, None]
            f = lambda has, v: (0 if v is None else v) if has else ""
            w.writerow([m["name"], p.get("label"), p.get("sym"), r.get("mag"), p.get("a"), p.get("b"), p.get("c"), r.get("vol_atom"), r.get("M"), f(g, g.get("total")), f(g, sp[0]),
                        f(len(sp) > 3, sp[1]), r.get("E_atom"), r.get("Hf"), (r.get("eos") or {}).get("B0"), e.get("B"), e.get("G"), e.get("E"), e.get("nu"), e.get("stable"), r.get("phonon_min"),
                        (m["rank"] or {}).get("next"), (m["rank"] or {}).get("margin"), m["done"], m["total"]])
        return u"\ufeff" + out.getvalue()
