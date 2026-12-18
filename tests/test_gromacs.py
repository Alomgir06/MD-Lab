"""Tests for the GROMACS pipeline's text handling (topology, index, gmx_MMPBSA output).

    python tests/test_gromacs.py

Needs nothing beyond the Python standard library: OpenMM and the GROMACS programs are not
used, because these are the pure helpers that turn ACPYPE and gmx_MMPBSA files into what
the pipeline and the analysis read. The sample files in tests/fixtures/gromacs are real output
from a small villin + benzoate run (ACPYPE 2026.11, gmx_MMPBSA 1.7.1).

If `gmx` and `acpype` are on PATH and MDLAB_GMX_INTEGRATION=1 is set, it also runs a tiny
protein-ligand simulation from start to finish on the CPU (about two minutes).
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "fixtures", "gromacs")
sys.path.insert(0, os.path.join(HERE, "..", "worker"))

# pipeline_gromacs imports a few helpers from the OpenMM pipeline; they are not needed here.
if os.environ.get("MDLAB_GMX_INTEGRATION") != "1":
    stub = types.ModuleType("pipeline")
    stub.Cancelled = type("Cancelled", (Exception,), {})
    stub.Ctx = object
    stub.prepare_protein = lambda *a, **k: None
    sys.modules["pipeline"] = stub
import pipeline_gromacs as pg  # noqa: E402

WORK = tempfile.mkdtemp(prefix="mdlab-gmx-test-")
fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


# --- ACPYPE topology -> atom types + molecule -------------------------------------------
itp = open(os.path.join(DATA, "LIG_GMX.itp")).read()
types_, mol = pg.split_ligand_itp(itp)
check("atom types are split off", types_.lstrip().startswith("[ atomtypes ]") and "moleculetype" not in types_)
check("all four GAFF2 types are kept", sum(1 for ln in types_.splitlines()[1:]
                                           if ln.strip() and not ln.strip().startswith(";")) == 4)
check("the molecule is renamed LIG", "\n LIG " in mol and " MOL " not in mol)
check("the molecule keeps its bonds", "[ bonds ]" in mol)
atoms = [ln.split() for ln in mol.split("[ atoms ]")[1].split("[")[0].splitlines()
         if ln.strip() and not ln.strip().startswith(";")]
check("14 ligand atoms, every residue named LIG", len(atoms) == 14 and all(a[3] == "LIG" for a in atoms))
charge = sum(float(a[6]) for a in atoms)
check("the net charge is -1 (benzoate)", abs(charge + 1) < 1e-3, round(charge, 4))

posres = pg.heavy_atom_posres(mol)
rows = [ln.split() for ln in posres.splitlines()[2:] if ln.strip()]
check("restraints only on the 9 heavy atoms", [int(r[0]) for r in rows] == list(range(1, 10)))
check("ligand elements come from the masses", pg.ligand_elements(mol) == ["O", "C", "O"] + ["C"] * 6 + ["H"] * 5)

# --- topology with the ligand added ------------------------------------------------------
TOP = """; topol.top from pdb2gmx
#include "amber99sb-ildn.ff/forcefield.itp"

[ moleculetype ]
Protein_chain_A 3

; Include Position restraint file
#ifdef POSRES
#include "posre.itp"
#endif

; Include water topology
#include "amber99sb-ildn.ff/tip3p.itp"

; Include topology for ions
#include "amber99sb-ildn.ff/ions.itp"

[ system ]
Protein

[ molecules ]
; Compound        #mols
Protein_chain_A     1
"""
top = pg.add_ligand_to_topology(TOP)
lines = top.splitlines()
pos = {k: next(i for i, ln in enumerate(lines) if k in ln)
       for k in ("forcefield.itp", "LIG_atomtypes.itp", "posre.itp", '"LIG.itp"', "posre_LIG.itp", "tip3p.itp")}
check("ligand atom types come right after the force field", pos["forcefield.itp"] < pos["LIG_atomtypes.itp"]
      < next(i for i, ln in enumerate(lines) if "moleculetype" in ln))
check("the ligand molecule comes after the protein's restraints and before the water",
      pos["posre.itp"] < pos['"LIG.itp"'] < pos["posre_LIG.itp"] < pos["tip3p.itp"])
check("the ligand restraints only apply with -DPOSRES",
      lines[pos["posre_LIG.itp"] - 1].strip() == "#ifdef POSRES" and lines[pos["posre_LIG.itp"] + 1].strip() == "#endif")
check("one LIG is listed after the protein", lines[-1].split() == ["LIG", "1"] and lines[-2].split()[0] == "Protein_chain_A")

full = top + "SOL         2591\nNA               8\nCL               9\n"
sol = pg.solute_topology(full)
mols = sol.split("[ molecules ]")[1].split()
check("the solute topology drops water and ions", "SOL" not in mols and "NA" not in mols and "CL" not in mols
      and "LIG" in mols)
check("the solute topology keeps everything else", sol.count("#include") == full.count("#include"))
try:
    pg.add_ligand_to_topology("[ molecules ]\nProtein 1\n")
    check("a topology without a force field is refused", False)
except ValueError:
    check("a topology without a force field is refused", True)

# --- coordinates and index ---------------------------------------------------------------
PROT = "Protein\n    3\n    1MET      N    1   1.000   1.000   1.000\n    1MET     CA    2   1.100   1.000   1.000\n" \
       "    1MET      C    3   1.200   1.000   1.000\n   5.00000   5.00000   5.00000\n"
LIG = "LIG\n    2\n    1MOL     C1    1   2.000   2.000   2.000\n    1MOL     O1    2   2.100   2.000   2.000\n" \
      "   1.00000   1.00000   1.00000\n"
merged = pg.merge_gro(PROT, pg.rename_gro_residue(LIG))
ml = merged.splitlines()
check("merged coordinates count both molecules", ml[1].strip() == "5")
check("ligand atoms are renumbered after the protein", ml[5][15:20].strip() == "4" and ml[6][15:20].strip() == "5")
check("the ligand residue is renamed LIG", ml[5][5:10].strip() == "LIG")
check("the protein's box is kept", ml[-1].split() == ["5.00000"] * 3)

atoms_ = [(1, "MET"), (2, "MET"), (3, "LIG"), (4, "SOL"), (5, "SOL"), (6, "NA"), (7, "CL")]
ndx = os.path.join(WORK, "index.ndx")
names = pg.write_index(atoms_, ndx)
check("index groups in a fixed order", names == ["System", "Protein", "LIG", "Solute", "Water_and_ions"], names)
text = open(ndx).read()
check("the Solute group is protein plus ligand", "[ Solute ]\n1 2 3\n" in text)
check("water and ions are grouped", "[ Water_and_ions ]\n4 5 6 7\n" in text)
check("a protein-only index has no LIG group",
      pg.write_index([(1, "ALA"), (2, "SOL")], os.path.join(WORK, "p.ndx")) == ["System", "Protein", "Solute",
                                                                              "Water_and_ions"])

pdb = "ATOM      1  N   MET A   1       1.0   1.0   1.0  1.00  0.00           N\n" \
      "ATOM      2  CL1 LIG A   2       2.0   2.0   2.0  1.00  0.00\n" \
      "ATOM      3  C1  LIG A   2       2.0   2.0   2.0  1.00  0.00\n"
pl = pg.set_pdb_elements(pdb, "LIG", ["CL", "C"]).splitlines()
check("element columns are filled for the ligand", pl[1][76:78] == "CL" and pl[2][76:78] == " C", pl[1:])
check("protein atoms are left as they were", pl[0] == pdb.splitlines()[0])

# --- gmx_MMPBSA output -------------------------------------------------------------------
inp = pg.mmpbsa_input(1000, 100, 300.0, 0.15)
check("MM-GBSA takes 100 evenly spaced frames", "endframe=1000, interval=10" in inp)
check("MM-GBSA uses GB igb 5 with salt", "igb=5, saltcon=0.150" in inp)
check("MM-GBSA asks for the per-residue split", "idecomp=2" in inp and 'print_res="within 6"' in inp)
check("a short run uses every frame", "interval=1" in pg.mmpbsa_input(40, 100, 300.0, 0.15))

frames = pg.parse_mmpbsa_frames(os.path.join(DATA, "mmpbsa_frames.csv"))
check("one row per frame", len(frames) == 21 and [f[0] for f in frames[:3]] == [1, 2, 3], len(frames))
f1 = frames[0]
check("frame 1 totals are read", f1[1] == -1013.48, f1)
check("ΔG = complex - receptor - ligand for every frame",
      all(abs(f[4] - (f[1] - f[2] - f[3])) < 0.05 for f in frames), frames[:2])

dec = dict((r, (m, s)) for r, m, s in pg.parse_decomp(os.path.join(DATA, "mmpbsa_decomp.csv")))
check("residues within 6 Å are listed, the ligand is not", set(dec) == {"PRO22", "TRP24"}, dec)
check("the TOTAL column's mean and SD are read", abs(dec["TRP24"][0] + 0.1346) < 1e-3 and
      abs(dec["TRP24"][1] - 0.416) < 1e-3, dec.get("TRP24"))

method = pg.ENERGY_METHOD
check("the energy figures name gmx_MMPBSA", "gmx_MMPBSA" in method["mmgbsa_title"] and
      "gmx_MMPBSA" in method["residue_caption"])

# --- optional: a real run ----------------------------------------------------------------
if os.environ.get("MDLAB_GMX_INTEGRATION") == "1" and pg.ligand_tools_available():
    import json
    wd = os.path.join(WORK, "run")
    os.makedirs(os.path.join(wd, "input"))
    src = os.path.join(HERE, "..", "server", "static", "samples", "topology_solute.pdb")
    shutil.copy(src, os.path.join(wd, "input", "protein.pdb"))
    lig_sdf = os.environ.get("MDLAB_GMX_TEST_LIGAND")
    system = "protein_ligand" if lig_sdf else "protein"
    if lig_sdf:
        shutil.copy(lig_sdf, os.path.join(wd, "input", "ligand.sdf"))
    s = pg.run(wd, {"system_type": system, "padding_nm": 0.8, "equil_ns": 0.01, "prod_ns": 0.02, "save_ps": 1.0,
                    "min_steps": 500}, lambda *a: False, "CPU")
    check("a real GROMACS run finishes with figures", s.get("figures", 0) > 10, json.dumps(s)[:300])

print()
print("FAILURES:", ", ".join(fails) if fails else "none")
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(1 if fails else 0)
