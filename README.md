# DFT dashboard

## Every time

1. On each machine: `python3 dft_collect.py` (from `to_other_PCs`). Put it next to your material folders. The first start asks for a
   machine name and lists the folders with numbers: type `1 3 5-7`, or `a` for all, then Enter. Change it later with `--setup`.
2. Copy the zip it writes into `inbox`.
3. Double-click `start.bat`. The page updates by itself when a new zip arrives.

Use the same machine name every time: a newer zip replaces the older one of that machine. Old zips can be deleted.
A folder also works: `inbox\PC-2\...`. Leave out WAVECAR and CHGCAR. Unfinished runs then say "unfinished when copied".

Needs Python with `numpy` and `spglib` on this PC. The other machines need only Python 3.6+.

## How it decides

* **Phase:** symmetry of the POSCAR/CONTCAR (spglib, tolerance 0.02 A), not the folder name. Known types get a name
  (L21, XA, C1b, B1, 1T, perovskite ...), all others show their space group. Add names in `PROTO` in `app\core.py`.
* **Magnetic state:** converged atomic moments in the OUTCAR (needs `LORBIT = 11`). Without them the state stays empty.
  AFM = the moments cancel within each element and in total. FiM = opposite moments that do not.
* **Ground state:** lowest energy per atom among runs with equal ENCUT, functional, +U, vdW, SOC and POTCAR.
  With pre-check folders (`01_relax_mag`, `02_screening`) it is final only when all of them have converged.
* **Stage (relax, scf, dos ...):** folder name first, then INCAR and KPOINTS. Same rules as `dft_tracker.py`.
* **Gap:** from the k-mesh of the DOS or SCF run, so it can be larger than the true gap.
* **Bulk modulus from EOS:** third-order Birch-Murnaghan, at least 5 volumes. Your own scripts may use another fit.
* **Formation energy:** only if your element runs have the same ENCUT, functional and POTCAR. It takes the lowest element
  energy it finds: make sure that is the correct phase of the element.

## Checks and summary

* **Checks page:** all warnings of all materials, and one table per material with ENCUT, k-spacing, functional, +U, vdW and POTCAR of
  every stage. A mark means: different from most runs of this material.
* Warned about: different settings or k-meshes between compared energies, runs that ended in the same state, unstable elastic tensor,
  phonons below -0.1 THz, moments more than 0.1 muB from an integer (0.05 for half-metals), pressure above 5 kB in the static run.
* **Summary page:** a report for 7, 14 or 30 days. Long lists are cut so that it stays on one A4 page.

## Folders

* `inbox`: your data. `data`: checklist, notes, history (keep it). `app`: the program.
* `tests`: `python tests\test_dashboard.py EMPTY_FOLDER` runs the test with invented data.
  `dft_collect.py` is built from `tests\_*.py` with `python tests\build_collect.py`.
