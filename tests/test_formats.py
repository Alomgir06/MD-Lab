"""Checks that every accepted upload format becomes a usable protein.pdb and ligand.sdf.

    python tests/test_formats.py path/to/protein.pdb      (needs rdkit, mdtraj, pdbfixer; gmx optional)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "worker"))
from convert import prepare_inputs  # noqa: E402
from rdkit import Chem  # noqa: E402
from rdkit.Chem import AllChem  # noqa: E402

PDB = sys.argv[1]
n_ok = 0
AD = {"C": "C", "N": "N", "O": "OA", "S": "SA", "H": "HD"}


def check(c, m):
    global n_ok
    if not c:
        raise AssertionError(m)
    n_ok += 1
    print("  ok:", m)


def atoms(text):
    return [ln for ln in text.splitlines() if ln.startswith(("ATOM", "HETATM"))]


prot_lines = atoms(open(PDB).read())
n_prot = len(prot_lines)


def to_pdbqt(lines, ligand=False):
    out = ["ROOT"] if ligand else []
    for ln in lines:
        el = (ln[76:78].strip() or ln[12:16].strip()[0]).capitalize()
        t = AD.get(el, el)
        if el == "C" and ligand and "ar" in ln:
            t = "A"
        out.append(f"{ln[:66].ljust(66)}    +0.000 {t:<2}")
    if ligand:
        out += ["ENDROOT", "TORSDOF 0"]
    return "\n".join(out) + "\n"


def to_pqr(lines):
    return "".join(f"ATOM  {i:5d} {ln[12:16]} {ln[17:20]} {ln[21]}{ln[22:26]}    {ln[30:38]}{ln[38:46]}{ln[46:54]}"
                   f"  0.0000 1.5000\n" for i, ln in enumerate(lines, 1)) + "END\n"


def protein_case(name, fn, content):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, fn), "w") as f:
        f.write(content)
    p, lig = prepare_inputs(d, lambda *a: None)
    from openmm.app import PDBFile, PDBxFile
    s = PDBxFile(p) if p.endswith(".cif") else PDBFile(p)
    n = s.topology.getNumAtoms()
    check(lig is None and n == n_prot, f"protein {name}: {n} atoms read back")
    shutil.rmtree(d)


protein_case("PDB", "protein.pdb", open(PDB).read())
protein_case("PDBQT (AutoDock receptor)", "protein.pdbqt", to_pdbqt(prot_lines))
protein_case("PQR", "protein.pqr", to_pqr(prot_lines))
if shutil.which("gmx"):
    d = tempfile.mkdtemp()
    subprocess.run(["gmx", "editconf", "-f", PDB, "-o", os.path.join(d, "p.gro")], capture_output=True, check=True)
    protein_case("GRO", "protein.gro", open(os.path.join(d, "p.gro")).read())
import mdtraj  # noqa: E402
d = tempfile.mkdtemp()
mdtraj.load(PDB).save_pdbx(os.path.join(d, "p.cif")) if hasattr(mdtraj.Trajectory, "save_pdbx") else None
if os.path.exists(os.path.join(d, "p.cif")):
    protein_case("mmCIF", "protein.cif", open(os.path.join(d, "p.cif")).read())
else:
    from openmm.app import PDBFile, PDBxFile
    pf = PDBFile(PDB)
    with open(os.path.join(d, "p.cif"), "w") as f:
        PDBxFile.writeFile(pf.topology, pf.positions, f)
    protein_case("mmCIF", "protein.cif", open(os.path.join(d, "p.cif")).read())

# ---- ligands: aspirin docked pose in several formats
SMI = "CC(=O)Oc1ccccc1C(=O)O"
m = Chem.AddHs(Chem.MolFromSmiles(SMI))
AllChem.EmbedMolecule(m, randomSeed=7)
AllChem.MMFFOptimizeMolecule(m)
heavy = Chem.RemoveHs(m)
n_all, n_heavy = m.GetNumAtoms(), heavy.GetNumAtoms()


def mol2(mol):
    Chem.Kekulize(mol, clearAromaticFlags=False)
    lines = ["@<TRIPOS>MOLECULE", "LIG", f"{mol.GetNumAtoms()} {mol.GetNumBonds()} 1 0 0", "SMALL", "NO_CHARGES", "",
             "@<TRIPOS>ATOM"]
    conf = mol.GetConformer()
    for a in mol.GetAtoms():
        p = conf.GetAtomPosition(a.GetIdx())
        el = a.GetSymbol()
        hyb = {Chem.HybridizationType.SP2: "2", Chem.HybridizationType.SP3: "3", Chem.HybridizationType.SP: "1"}
        t = el if el == "H" else (f"{el}.ar" if a.GetIsAromatic() else f"{el}.{hyb.get(a.GetHybridization(), '3')}")
        lines.append(f"{a.GetIdx() + 1:7d} {el}{a.GetIdx() + 1:<4} {p.x:10.4f}{p.y:10.4f}{p.z:10.4f} {t:<6} 1 LIG 0.0000")
    lines.append("@<TRIPOS>BOND")
    for i, b in enumerate(mol.GetBonds(), 1):
        bt = "ar" if b.GetIsAromatic() else {1.0: "1", 2.0: "2", 3.0: "3"}[b.GetBondTypeAsDouble()]
        lines.append(f"{i:6d}{b.GetBeginAtomIdx() + 1:6d}{b.GetEndAtomIdx() + 1:6d} {bt}")
    return "\n".join(lines) + "\n"


def lig_case(name, fn, content, smiles=None, expect=n_all):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "protein.pdb"), "w") as f:
        f.write(open(PDB).read())
    with open(os.path.join(d, fn), "w") as f:
        f.write(content)
    if smiles:
        with open(os.path.join(d, "ligand.smi"), "w") as f:
            f.write(smiles)
    _, lig = prepare_inputs(d, lambda *a: None)
    out = Chem.MolFromMolFile(lig, removeHs=False)
    same = Chem.MolToSmiles(Chem.RemoveHs(out)) == Chem.MolToSmiles(heavy)
    check(out is not None and out.GetNumAtoms() == expect and same and out.GetNumConformers() == 1,
          f"ligand {name}: {out.GetNumAtoms()} atoms, same molecule, hydrogens present")
    shutil.rmtree(d)


lig_case("SDF with H", "ligand.sdf", Chem.MolToMolBlock(m) + "$$$$\n")
lig_case("SDF without H", "ligand.sdf", Chem.MolToMolBlock(heavy) + "$$$$\n")
lig_case("MOL", "ligand.mol", Chem.MolToMolBlock(m))
lig_case("MOL2", "ligand.mol2", mol2(Chem.Mol(m)))
pdb_block = Chem.MolToPDBBlock(m, flavor=4)  # no CONECT records
lig_case("PDB with all H, no bonds, no SMILES", "ligand.pdb", pdb_block)
try:
    lig_case("PDB heavy atoms only, no SMILES", "ligand.pdb", Chem.MolToPDBBlock(heavy, flavor=4))
    check(False, "heavy-only PDB without SMILES should ask for SMILES")
except ValueError as e:
    check("SMILES" in str(e), "heavy-only PDB without SMILES asks for the SMILES")
lig_case("PDB heavy atoms only + SMILES", "ligand.pdb", Chem.MolToPDBBlock(heavy, flavor=4), SMI)
lig_case("PDB + SMILES", "ligand.pdb", pdb_block, SMI)
polarH = Chem.RWMol(m)
for a in sorted([a.GetIdx() for a in m.GetAtoms() if a.GetSymbol() == "H" and a.GetNeighbors()[0].GetSymbol() == "C"],
                reverse=True):
    polarH.RemoveAtom(a)
pq = to_pdbqt(atoms(Chem.MolToPDBBlock(polarH.GetMol(), flavor=4)), ligand=True)
pq = "MODEL 1\nREMARK VINA RESULT:    -6.1      0.000      0.000\n" + pq + "ENDMDL\nMODEL 2\n" + pq + "ENDMDL\n"
lig_case("PDBQT from Vina (polar H, 2 poses) + SMILES", "ligand.pdbqt", pq, SMI)
try:
    lig_case("PDBQT from Vina without SMILES", "ligand.pdbqt", pq)
    check(False, "PDBQT without SMILES should ask for SMILES")
except ValueError as e:
    check("SMILES" in str(e), "Vina PDBQT without SMILES asks for the SMILES")
print(f"\nall {n_ok} format checks passed")
