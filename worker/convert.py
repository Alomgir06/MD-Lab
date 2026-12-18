"""Turn the structure files people upload into what the pipelines read.

Protein or complex receptor: PDB, ENT, mmCIF/CIF, PQR, GRO or PDBQT  ->  protein.pdb (or protein.cif kept as is)
Ligand (docked pose):        SDF, MOL, MOL2, PDBQT or PDB (+ optional SMILES for bond orders)  ->  ligand.sdf
Hydrogens are added to the ligand when the file has none (Vina PDBQT files keep only polar H).
"""
from __future__ import annotations

import os

PROTEIN_EXTS = (".pdb", ".ent", ".cif", ".mmcif", ".pqr", ".gro", ".pdbqt")
LIGAND_EXTS = (".sdf", ".mol", ".mol2", ".pdbqt", ".pdb")

# AutoDock atom types -> element
AD_ELEMENT = {"A": "C", "C": "C", "N": "N", "NA": "N", "NS": "N", "OA": "O", "OS": "O", "O": "O", "S": "S",
              "SA": "S", "H": "H", "HD": "H", "HS": "H", "P": "P", "F": "F", "Cl": "Cl", "CL": "Cl", "Br": "Br",
              "BR": "Br", "I": "I", "Mg": "Mg", "MG": "Mg", "Zn": "Zn", "ZN": "Zn", "Ca": "Ca", "CA": "Ca",
              "Fe": "Fe", "FE": "Fe", "Mn": "Mn", "MN": "Mn", "G0": "C", "G1": "C", "G2": "C", "G3": "C",
              "CG0": "C", "CG1": "C", "CG2": "C", "CG3": "C", "W": "O"}


def find_input(folder, stem):
    """Return the uploaded file for 'protein' or 'ligand', whatever its extension."""
    for ext in (".pdb", ".cif", ".ent", ".mmcif", ".pqr", ".gro", ".pdbqt", ".sdf", ".mol", ".mol2"):
        p = os.path.join(folder, stem + ext)
        if os.path.exists(p):
            return p
    return None


def _first_model(lines):
    out, seen_model = [], False
    for ln in lines:
        if ln.startswith("MODEL"):
            if seen_model:
                break
            seen_model = True
            continue
        if ln.startswith("ENDMDL"):
            break
        out.append(ln)
    return out


def pdbqt_to_pdb_text(text, record=None):
    """PDBQT -> PDB: keep coordinates, cut the charge/type columns, set the element from the AutoDock type."""
    out = []
    for ln in _first_model(text.splitlines()):
        if ln.startswith(("ATOM", "HETATM")):
            adtype = ln[77:].strip() if len(ln) > 77 else ""
            el = AD_ELEMENT.get(adtype) or AD_ELEMENT.get(adtype.upper()) or ln[12:16].strip()[:1]
            rec = record or ln[:6]
            base = (rec + ln[6:66]).ljust(66)
            out.append(f"{base}          {el.upper():>2}")
        elif ln.startswith(("TER", "END")):
            out.append(ln[:6])
    out.append("END")
    return "\n".join(out) + "\n"


def pqr_to_pdb_text(text):
    """PQR (whitespace separated, charge and radius in place of occupancy and B-factor) -> PDB."""
    out, serial = [], 0
    for ln in text.splitlines():
        if not ln.startswith(("ATOM", "HETATM")):
            if ln.startswith("TER"):
                out.append("TER")
            continue
        f = ln.split()
        rec, name, resn = f[0], f[2], f[3]
        # with chain:    ATOM n name res chain resi x y z q r  (11 fields)
        # without chain: ATOM n name res resi x y z q r        (10 fields)
        if len(f) >= 11:
            chain, resi, xyz = f[4][:1], f[5], f[6:9]
        else:
            chain, resi, xyz = "A", f[4], f[5:8]
        serial += 1
        nm = name if len(name) == 4 else " " + name.ljust(3)
        el = name.lstrip("0123456789")[:1]
        out.append(f"{rec:<6}{serial % 100000:>5} {nm}{resn:>4} {chain}{int(float(resi)) % 10000:>4}    "
                   f"{float(xyz[0]):8.3f}{float(xyz[1]):8.3f}{float(xyz[2]):8.3f}{1.0:6.2f}{0.0:6.2f}          {el:>2}")
    out.append("END")
    return "\n".join(out) + "\n"


def protein_to_pipeline_input(path, workdir_input, log=print):
    """Write protein.pdb (or keep protein.cif) next to the upload and return its path."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".cif", ".mmcif"):
        dst = os.path.join(workdir_input, "protein.cif")
        if os.path.abspath(path) != os.path.abspath(dst):
            os.replace(path, dst)
        return dst
    dst = os.path.join(workdir_input, "protein.pdb")
    if ext in (".pdb", ".ent"):
        if os.path.abspath(path) != os.path.abspath(dst):
            os.replace(path, dst)
        return dst
    text = open(path, errors="replace").read()
    if ext == ".pdbqt":
        log("Converting the PDBQT receptor to PDB (AutoDock charges and types are dropped)")
        pdb = pdbqt_to_pdb_text(text, record="ATOM  ")
    elif ext == ".pqr":
        log("Converting the PQR file to PDB (charges and radii are dropped)")
        pdb = pqr_to_pdb_text(text)
    elif ext == ".gro":
        import mdtraj as md
        log("Converting the GRO file to PDB")
        md.load(path).save_pdb(dst)
        return dst
    else:
        raise ValueError(f"Unsupported protein file type {ext}")
    with open(dst, "w") as f:
        f.write(pdb)
    return dst


def _rdkit_from_pdb_block(block, smiles, log):
    from rdkit import Chem
    from rdkit.Chem import AllChem

    mol = Chem.MolFromPDBBlock(block, removeHs=False, sanitize=False, proximityBonding=True)
    if mol is None:
        raise ValueError("Could not read the ligand coordinates")
    if smiles:
        tmpl = Chem.MolFromSmiles(smiles)
        if tmpl is None:
            raise ValueError("The ligand SMILES could not be read")
        heavy = Chem.RemoveHs(mol, sanitize=False)
        mol = AllChem.AssignBondOrdersFromTemplate(tmpl, heavy)
        log("Ligand bond orders taken from the SMILES you gave")
        return mol
    from rdkit.Chem import rdDetermineBonds
    need = ("Could not work out the ligand's bond orders from a file without bonds. Please add the ligand's "
            "SMILES on the submit page, or upload it as SDF or MOL2.")
    if not _has_all_hydrogens(mol):
        # Without every hydrogen the geometry does not fix bond orders and charges (e.g. C=O vs C-O-).
        raise ValueError(need)
    last = None
    for charge in (0, 1, -1, 2, -2):
        try:
            m = Chem.Mol(mol)
            rdDetermineBonds.DetermineBondOrders(m, charge=charge, embedChiral=False)
            Chem.SanitizeMol(m)
            if any(a.GetFormalCharge() and a.GetAtomicNum() == 6 for a in m.GetAtoms()):
                continue
            log(f"Ligand bond orders worked out from the geometry and hydrogens (net charge {charge:+d})")
            return m
        except Exception as e:  # try the next charge
            last = e
    raise ValueError(need + f" ({last})" if last else need)


def _has_all_hydrogens(mol):
    """True when every heavy atom already carries its hydrogens (valence complete for common elements)."""
    n_h = sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() == 1)
    if not n_h:
        return False
    carbons_short = 0
    for a in mol.GetAtoms():
        if a.GetAtomicNum() == 6 and a.GetDegree() < 3:
            # sp3/sp2 carbons with fewer than 3 neighbours must carry H (sp carbons are rare in drugs)
            if not any(nb.GetAtomicNum() == 1 for nb in a.GetNeighbors()):
                carbons_short += 1
    return carbons_short == 0


def ligand_to_sdf(path, dst, smiles="", log=print):
    """Read any supported ligand file and write one SDF with all hydrogens at the docked pose."""
    from rdkit import Chem

    ext = os.path.splitext(path)[1].lower()
    smiles = (smiles or "").strip().split()[0] if (smiles or "").strip() else ""
    if ext in (".sdf", ".mol"):
        sup = Chem.SDMolSupplier(path, removeHs=False)
        mol = next((m for m in sup if m is not None), None)
        if mol is None:
            raise ValueError("Could not read the ligand SDF/MOL file")
    elif ext == ".mol2":
        text = open(path, errors="replace").read()
        first = "@<TRIPOS>MOLECULE" + text.split("@<TRIPOS>MOLECULE")[1] if "@<TRIPOS>MOLECULE" in text else text
        mol = Chem.MolFromMol2Block(first, removeHs=False)
        if mol is None:
            mol = Chem.MolFromMol2Block(first, removeHs=False, sanitize=False)
            if mol is None:
                raise ValueError("Could not read the ligand MOL2 file")
            if smiles:
                from rdkit.Chem import AllChem
                mol = AllChem.AssignBondOrdersFromTemplate(Chem.MolFromSmiles(smiles), Chem.RemoveHs(mol, sanitize=False))
            else:
                Chem.SanitizeMol(mol)
    elif ext in (".pdbqt", ".pdb"):
        text = open(path, errors="replace").read()
        if ext == ".pdbqt":
            if text.count("MODEL") > 1:
                log("The PDBQT file has several poses; using the first (best-scored) one")
            block = pdbqt_to_pdb_text(text, record="HETATM")
        else:
            block = "\n".join(_first_model(text.splitlines())) + "\nEND\n"
        mol = _rdkit_from_pdb_block(block, smiles, log)
    else:
        raise ValueError(f"Unsupported ligand file type {ext}")

    n_h = sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() == 1)
    n_heavy = mol.GetNumHeavyAtoms()
    implicit = sum(a.GetTotalNumHs() for a in mol.GetAtoms() if a.GetAtomicNum() != 1)
    if implicit:
        log(f"Adding {implicit} missing ligand hydrogens at their ideal positions (file had {n_h})")
        mol = Chem.AddHs(mol, addCoords=True)
    mol.SetProp("_Name", "LIG")
    w = Chem.SDWriter(dst)
    w.write(mol)
    w.close()
    log(f"Ligand ready: {n_heavy} heavy atoms, {mol.GetNumAtoms()} atoms with hydrogens, "
        f"net charge {Chem.GetFormalCharge(mol):+d}")
    return dst


def prepare_inputs(input_dir, log=print):
    """Convert whatever was uploaded into protein.pdb/cif and ligand.sdf. Returns (protein_path, ligand_path)."""
    prot = find_input(input_dir, "protein")
    if prot is None:
        raise ValueError("No protein file in the job input")
    prot = protein_to_pipeline_input(prot, input_dir, log)
    lig = find_input(input_dir, "ligand")
    if lig is not None:
        smi_path = os.path.join(input_dir, "ligand.smi")
        smiles = open(smi_path).read() if os.path.exists(smi_path) else ""
        dst = os.path.join(input_dir, "ligand_prepared.sdf")
        lig = ligand_to_sdf(lig, dst, smiles, log)
    return prot, lig
