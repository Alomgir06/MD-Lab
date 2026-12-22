"""Checks on the uploaded structure files, run before a job is queued.

The worker cleans every protein with PDBFixer (waters, ions and other non-protein molecules are
removed, short internal gaps of up to 10 residues are rebuilt, missing atoms and hydrogens are added)
and turns every ligand into one SDF with all hydrogens (worker/convert.py). These checks tell people
in plain words, before they spend GPU time, what that cleaning will do to their file and stop the
inputs that would surely fail.

Each finding is a dict: level ("block", "warn" or "info"), code, title, detail and fix.
"block" findings stop the submit; the others are shown and the run may go ahead.
Pure Python, no RDKit or OpenMM, so it runs on the website.
"""
from __future__ import annotations

import math
import re
import shlex

AMINO = {"ALA", "ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "GLY", "HIS", "ILE", "LEU", "LYS", "MET", "PHE",
         "PRO", "SER", "THR", "TRP", "TYR", "VAL"}
# Names that force-field tools write for the same 20 residues (AMBER, CHARMM, GROMACS); OpenMM reads them.
AMINO_ALIASES = {"HID", "HIE", "HIP", "HSD", "HSE", "HSP", "HISA", "HISB", "HISH", "HISD", "HISE", "CYX", "CYM",
                 "CYS2", "ASH", "GLH", "LYN", "ASPH", "GLUH", "LYSN", "ACE", "NME", "NH2"}
NUCLEIC = {"DA", "DC", "DG", "DT", "A", "C", "G", "U", "DA5", "DA3", "DC5", "DC3", "DG5", "DG3", "DT5", "DT3",
           "RA", "RC", "RG", "RU", "ADE", "CYT", "GUA", "THY", "URA"}
WATER = {"HOH", "WAT", "SOL", "TIP3", "TIP", "H2O", "DOD", "TIP4", "SPC", "T3P", "T4P"}
METALS = {"ZN", "MG", "CA", "FE", "FE2", "FE3", "MN", "MN3", "CU", "CU1", "CU2", "CO", "NI", "CD", "HG", "PT",
          "MO", "W", "V", "CR", "SR", "BA", "AL", "GA", "PB", "AG", "AU", "LI", "RB", "CS", "YB", "SM", "TB", "EU"}
SIMPLE_IONS = {"NA", "K", "CL", "BR", "IOD", "F", "SOD", "CLA", "POT", "NA+", "CL-", "K+"}
# Common modified residues PDBFixer turns back into the parent amino acid when the file lists its sequence.
MODIFIED = {"MSE": "MET", "SEP": "SER", "TPO": "THR", "PTR": "TYR", "HYP": "PRO", "MLY": "LYS", "M3L": "LYS",
            "CSO": "CYS", "CSD": "CYS", "CME": "CYS", "OCS": "CYS", "KCX": "LYS", "LLP": "LYS", "PCA": "GLU",
            "CGU": "GLU", "MLZ": "LYS", "ALY": "LYS", "SAC": "SER", "NLE": "LEU", "ABA": "ALA", "AIB": "ALA",
            "DAL": "ALA", "FME": "MET", "SCH": "CYS", "TYS": "TYR", "CAS": "CYS", "MHO": "MET", "HIC": "HIS",
            "DDE": "HIS", "NEP": "HIS", "TRQ": "TRP", "CSX": "CYS", "SMC": "CYS", "TYI": "TYR", "SNC": "CYS"}
# What the ligand force fields (OpenFF Sage, GAFF2) can describe.
LIGAND_OK = {"H", "C", "N", "O", "S", "P", "F", "CL", "BR", "I"}
LIGAND_HARD = {"B", "SI", "SE", "AS"}
GAP_FILL_MAX = 10           # same rule as worker/pipeline.py prepare_protein
WATER_ATOMS_PER_NM3 = 100   # ~33 water molecules per nm³


def _f(level, code, title, detail="", fix=""):
    return {"level": level, "code": code, "title": title, "detail": detail, "fix": fix}


def _names(items, n=6):
    items = list(items)
    s = ", ".join(items[:n])
    return s + (f" and {len(items) - n} more" if len(items) > n else "")


# ----------------------------------------------------------------------------
# Readers: each returns a list of atoms {rec, name, alt, res, chain, seq, icode, x, y, z, el}
# ----------------------------------------------------------------------------
def _element(name, el_field, resname):
    el = (el_field or "").strip().upper()
    if el and el.isalpha():
        return el
    n = name.strip().lstrip("0123456789").upper()
    if resname.strip().upper() in METALS | SIMPLE_IONS:
        return resname.strip().upper().rstrip("+-23")
    return n[:1] if n else ""


def read_pdb(text):
    atoms, models, altlocs, remark465, seqres = [], 0, set(), [], {}
    in_first = True
    for ln in text.splitlines():
        rec = ln[:6]
        if rec.startswith("MODEL"):
            models += 1
            in_first = models == 1
            continue
        if rec.startswith("ENDMDL"):
            in_first = False
            continue
        if rec.startswith("REMARK 465") and len(ln) > 26:
            parts = ln[10:].split()
            # "REMARK 465   M RES C SSSEQI" lines: model, residue, chain, number
            if len(parts) >= 3 and parts[-1].lstrip("-").rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ").isdigit():
                remark465.append(parts)
            continue
        if rec.startswith("SEQRES"):
            seqres.setdefault(ln[11:12], []).extend(ln[19:].split())
            continue
        if not in_first or not rec.startswith(("ATOM", "HETATM")):
            continue
        try:
            x, y, z = float(ln[30:38]), float(ln[38:46]), float(ln[46:54])
        except ValueError:
            continue
        name, alt, res = ln[12:16], ln[16:17].strip(), ln[17:21].strip().upper()
        if alt:
            altlocs.add(alt)
        atoms.append({"rec": rec.strip(), "name": name.strip(), "alt": alt, "res": res, "chain": ln[21:22].strip(),
                      "seq": ln[22:26].strip(), "icode": ln[26:27].strip(), "x": x, "y": y, "z": z,
                      "el": _element(name, ln[76:78] if len(ln) >= 78 else "", res)})
    return {"atoms": atoms, "models": max(models, 1), "altlocs": altlocs, "remark465": remark465,
            "seqres": seqres}


def read_cif(text):
    lines = text.splitlines()
    i, atoms, models, altlocs = 0, [], set(), set()
    while i < len(lines):
        if lines[i].strip() == "loop_" and i + 1 < len(lines) and lines[i + 1].startswith("_atom_site."):
            i += 1
            cols = []
            while i < len(lines) and lines[i].startswith("_atom_site."):
                cols.append(lines[i].strip().split(".", 1)[1])
                i += 1
            idx = {c: k for k, c in enumerate(cols)}

            def g(row, *keys):
                for k in keys:
                    if k in idx and idx[k] < len(row):
                        v = row[idx[k]]
                        return "" if v in (".", "?") else v
                return ""
            first_model = None
            while i < len(lines) and lines[i].strip() and not lines[i].startswith(("loop_", "_", "#")):
                try:
                    row = shlex.split(lines[i], posix=True)
                except ValueError:
                    row = lines[i].split()
                i += 1
                if len(row) < len(cols):
                    continue
                model = g(row, "pdbx_PDB_model_num") or "1"
                models.add(model)
                first_model = first_model or model
                if model != first_model:
                    continue
                try:
                    x, y, z = float(g(row, "Cartn_x")), float(g(row, "Cartn_y")), float(g(row, "Cartn_z"))
                except ValueError:
                    continue
                alt = g(row, "label_alt_id")
                if alt:
                    altlocs.add(alt)
                res = g(row, "auth_comp_id", "label_comp_id").upper()
                atoms.append({"rec": g(row, "group_PDB") or "ATOM", "name": g(row, "auth_atom_id", "label_atom_id"),
                              "alt": alt, "res": res, "chain": g(row, "auth_asym_id", "label_asym_id"),
                              "seq": g(row, "auth_seq_id", "label_seq_id"), "icode": g(row, "pdbx_PDB_ins_code"),
                              "x": x, "y": y, "z": z, "el": g(row, "type_symbol").upper()})
            break
        i += 1
    seq = {"cif": ["?"]} if "_entity_poly_seq." in text else {}
    return {"atoms": atoms, "models": max(len(models), 1), "altlocs": altlocs, "remark465": [], "seqres": seq}


def read_gro(text):
    lines = text.splitlines()
    atoms = []
    try:
        n = int(lines[1].strip())
    except (IndexError, ValueError):
        n = 0
    for ln in lines[2:2 + n]:
        try:
            x, y, z = (float(ln[20:28]) * 10, float(ln[28:36]) * 10, float(ln[36:44]) * 10)
        except ValueError:
            continue
        res, name = ln[5:10].strip().upper(), ln[10:15].strip()
        atoms.append({"rec": "ATOM", "name": name, "alt": "", "res": res, "chain": "", "seq": ln[0:5].strip(),
                      "icode": "", "x": x, "y": y, "z": z, "el": _element(name, "", res)})
    return {"atoms": atoms, "models": 1, "altlocs": set(), "remark465": [], "seqres": {}}


def read_protein(data: bytes, ext: str):
    text = data.decode("utf-8", "replace")
    if ext in (".cif", ".mmcif"):
        return read_cif(text)
    if ext == ".gro":
        return read_gro(text)
    return read_pdb(text)


# ----------------------------------------------------------------------------
# Protein
# ----------------------------------------------------------------------------
def _residues(atoms):
    """Residues in file order: list of dicts {key, res, chain, seq, icode, atoms}."""
    out, last = [], None
    for a in atoms:
        key = (a["chain"], a["seq"], a["icode"], a["res"])
        if key != last:
            out.append({"key": key, "res": a["res"], "chain": a["chain"], "seq": a["seq"], "icode": a["icode"],
                        "atoms": {}, "rec": a["rec"]})
            last = key
        if not a["alt"] or a["alt"] in ("A", "1") or a["name"] not in out[-1]["atoms"]:
            out[-1]["atoms"].setdefault(a["name"], a)
    return out


def _dist(a, b):
    return math.sqrt((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2 + (a["z"] - b["z"]) ** 2)


def _seqnum(s):
    m = re.match(r"-?\d+", s or "")
    return int(m.group()) if m else None


def check_protein(data: bytes, ext: str, *, engine="openmm", padding_nm=1.0, max_atoms=250000,
                  system_type="protein"):
    """Return (findings, info, protein heavy atoms) for one protein file."""
    found = []
    try:
        st = read_protein(data, ext)
    except Exception:
        return [_f("block", "unreadable", "The protein file could not be read",
                   "MD Lab could not find atom coordinates in it.",
                   "Open it in PyMOL or Chimera and save it again as PDB.")], {}, []
    atoms = st["atoms"]
    if not atoms:
        return [_f("block", "no_atoms", "No atoms were found in the protein file",
                   "There are no ATOM or HETATM lines with coordinates.",
                   "Check that this is the right file, then save it again as PDB.")], {}, []
    residues = _residues(atoms)
    prot = [r for r in residues if r["res"] in AMINO | AMINO_ALIASES]
    nucl = [r for r in residues if r["res"] in NUCLEIC]
    waters = [r for r in residues if r["res"] in WATER]
    metals = [r for r in residues if r["res"] in METALS and r["res"] not in AMINO]
    ions = [r for r in residues if r["res"] in SIMPLE_IONS]
    modified = [r for r in residues if r["res"] in MODIFIED]
    others = [r for r in residues if r not in prot and r not in nucl and r not in waters and r not in metals
              and r not in ions and r not in modified]
    # A non-standard residue written as ATOM sits inside the chain; HETATM ones are ligands or cofactors.
    odd_polymer = [r for r in others if r["rec"] == "ATOM" and len(r["atoms"]) > 1]
    hets = [r for r in others if r not in odd_polymer]
    chains = sorted({r["chain"] or "-" for r in prot + nucl})
    n_h = sum(1 for a in atoms if a["el"] in ("H", "D"))
    info = {"atoms": len(atoms), "residues": len(prot), "chains": len(chains), "hydrogens": n_h,
            "waters": len(waters)}

    if not prot and not nucl:
        found.append(_f("block", "no_protein", "No protein residues were found",
                        "The file has atoms, but none of them belong to standard amino acids, so after cleaning "
                        "nothing would be left to simulate.",
                        "Upload the receptor (the protein) here, and the small molecule in the ligand box."))
        return found, info, []

    # CA-only traces (coarse models, some PDBQT exports)
    ca_only = sum(1 for r in prot if set(r["atoms"]) <= {"CA"})
    if prot and ca_only / len(prot) > 0.5:
        found.append(_f("block", "ca_only", "Most residues have only their CA atom",
                        f"{ca_only} of {len(prot)} residues are a single CA atom. The missing backbone and side "
                        "chains cannot be built reliably from that, so the run would fall apart in minimization.",
                        "Upload a full-atom model (for example from the PDB, AlphaFold or your modelling tool)."))

    # Chain breaks: the C of one residue far from the N of the next one in the same chain
    gaps = []
    by_chain = {}
    for r in prot:
        by_chain.setdefault(r["chain"], []).append(r)
    for ch, rs in by_chain.items():
        for a, b in zip(rs, rs[1:]):
            c_at, n_at = a["atoms"].get("C"), b["atoms"].get("N")
            sa, sb = _seqnum(a["seq"]), _seqnum(b["seq"])
            broken = c_at is not None and n_at is not None and _dist(c_at, n_at) > 2.0
            if c_at is None or n_at is None:
                broken = sa is not None and sb is not None and sb - sa > 1
            if broken:
                missing = (sb - sa - 1) if sa is not None and sb is not None and sb > sa else None
                gaps.append((ch or "-", a["res"] + (a["seq"] or ""), b["res"] + (b["seq"] or ""), missing))
    # REMARK 465 lists residues missing at the ends too
    ends = 0
    if st["remark465"]:
        for ch, rs in by_chain.items():
            nums = [_seqnum(r["seq"]) for r in rs if _seqnum(r["seq"]) is not None]
            if not nums:
                continue
            for p in st["remark465"]:
                if (p[-2] if len(p) >= 3 else "") == ch:
                    s = _seqnum(p[-1])
                    if s is not None and (s < min(nums) or s > max(nums)):
                        ends += 1
    # PDBFixer learns what is missing from the sequence the file lists (SEQRES in PDB files, the polymer
    # sequence in mmCIF). Docking receptors and PQR/GRO files have none, so then no gap is rebuilt.
    has_seq = bool(st["seqres"])
    short = [g for g in gaps if has_seq and g[3] is not None and 0 < g[3] <= GAP_FILL_MAX]
    long_ = [g for g in gaps if g not in short]
    if short:
        found.append(_f("info", "short_gaps", f"{len(short)} short gap{'s' if len(short) > 1 else ''} in the chain will be rebuilt",
                        "Missing stretches of up to 10 residues inside a chain are filled in by PDBFixer: "
                        + _names(f"chain {g[0]} {g[1]}–{g[2]} ({g[3]} missing)" for g in short) + ".",
                        "Nothing to do. Rebuilt loops start from a guess, so look at them in the trajectory."))
    if long_:
        def desc(g):
            return f"chain {g[0]} {g[1]}–{g[2]}" + (f" ({g[3]} missing)" if g[3] else "")
        why = ("These gaps are longer than 10 residues, or the file does not say how many are missing, "
               "so they stay open: " if has_seq else
               "The file has no sequence (SEQRES) lines, which docking receptors often lack, so PDBFixer "
               "cannot tell what is missing and the gaps stay open: ")
        found.append(_f("warn", "long_gaps", f"{len(long_)} chain break{'s' if len(long_) > 1 else ''} will not be rebuilt",
                        why + _names(desc(g) for g in long_) + ". The two loose ends can drift "
                        "apart or fold back during the run.",
                        "Model the missing loop first (MODELLER, SWISS-MODEL, AlphaFold), or cut the protein to "
                        "the domain you need, then upload that file."))
    if ends:
        found.append(_f("info", "missing_ends", f"{ends} residues missing at the chain ends are not built",
                        "The file says some residues at the start or end of a chain were not seen in the "
                        "experiment. MD Lab simulates the chain as it is, without them.", ""))

    # Missing side-chain atoms (only reported when many)
    heavy_short = 0
    full = {"ALA": 5, "ARG": 11, "ASN": 8, "ASP": 8, "CYS": 6, "GLN": 9, "GLU": 9, "GLY": 4, "HIS": 10, "ILE": 8,
            "LEU": 8, "LYS": 9, "MET": 8, "PHE": 11, "PRO": 7, "SER": 6, "THR": 7, "TRP": 14, "TYR": 12, "VAL": 7}
    for r in prot:
        want = full.get(r["res"])
        if want:
            heavy = sum(1 for n, a in r["atoms"].items() if a["el"] not in ("H", "D") and n != "OXT")
            if heavy < want - 1:
                heavy_short += 1
    if heavy_short and ca_only / max(len(prot), 1) <= 0.5:
        found.append(_f("info", "missing_atoms", f"{heavy_short} residues are missing side-chain atoms",
                        "PDBFixer adds the missing atoms before the run.", ""))

    if odd_polymer:
        found.append(_f("warn", "nonstandard", "Unknown residues inside the protein chain",
                        f"{_names(sorted({r['res'] for r in odd_polymer}))}: the force field has no parameters "
                        "for these, so they are removed, which leaves a hole in the chain where they were.",
                        "Rename them to the standard amino acid (for example HSD → HIS) if that is what they "
                        "are, or replace the modified residue in PyMOL or Chimera before uploading."))
    if modified:
        names = sorted({f"{r['res']} → {MODIFIED[r['res']]}" for r in modified})
        found.append(_f("warn", "modified", "Modified residues will become standard ones",
                        f"{_names(names)}. The modification (phosphate, selenium, methyl group and so on) is not "
                        "simulated. If the file has no SEQRES lines, the residue is removed instead and leaves a gap.",
                        "If the modification matters for your question, this server cannot simulate it yet."))
    if metals:
        names = sorted({r["res"] for r in metals})
        found.append(_f("warn", "metals", f"Metal ions will be removed: {_names(names)}",
                        f"{len(metals)} metal ion{'s' if len(metals) > 1 else ''} in the file. MD Lab removes all "
                        "non-protein atoms. Where a metal holds part of the fold (zinc fingers, calcium loops, "
                        "a catalytic site), that part can loosen or come apart during the run.",
                        "If the metal is essential, keep the run short and check that region, or use a server "
                        "or tool that supports metal parameters."))
    if hets:
        names = sorted({r["res"] for r in hets})
        lig_hint = (" For a protein-ligand run, upload your ligand in the ligand box: it is not taken from this file."
                    if system_type == "protein_ligand" else
                    " To keep a bound ligand, choose Protein-ligand complex and upload it separately.")
        found.append(_f("warn", "heterogens", f"Other molecules will be removed: {_names(names)}",
                        "Ligands, cofactors, sugars and buffer molecules in the protein file are taken out before "
                        "the run." + lig_hint, ""))
    if waters or ions:
        found.append(_f("info", "waters", "Crystal waters and ions are removed",
                        f"{len(waters)} waters and {len(ions)} simple ions from the file are replaced by fresh "
                        "water and 0.15 M salt (or what you chose).", ""))
    if st["models"] > 1:
        found.append(_f("warn", "models", f"The file has {st['models']} models; only the first is used",
                        "This is common for NMR structures and docking outputs.",
                        "If you wanted another model, save just that one and upload it."))
    if st["altlocs"]:
        found.append(_f("info", "altlocs", "Some atoms have alternative positions",
                        "Only the first position (A) of each atom is kept.", ""))
    if len(chains) > 1:
        found.append(_f("info", "chains", f"{len(chains)} chains: {_names(chains, 8)}",
                        "All chains are simulated together.", "Remove chains you do not need: the run is faster."))

    # Size: the box is the protein's longest extent plus padding on each side (a cube for OpenMM,
    # a rhombic dodecahedron, about 71% of that cube, for GROMACS).
    heavy = [a for r in prot + nucl for a in r["atoms"].values() if a["el"] not in ("H", "D")]
    if heavy:
        ext = max(max(a[k] for a in heavy) - min(a[k] for a in heavy) for k in ("x", "y", "z")) / 10.0
        edge = ext + 2 * float(padding_nm)
        vol = edge ** 3 * (0.707 if engine == "gromacs" else 1.0)
        est = int(vol * WATER_ATOMS_PER_NM3)
        info["box_nm"] = round(edge, 1)
        info["est_atoms"] = est
        if est > 1.6 * max_atoms:
            found.append(_f("block", "too_big", f"The solvated system would be about {est:,} atoms",
                            f"The limit is {max_atoms:,} atoms, and this protein is {ext:.1f} nm across, so the "
                            "run would stop during setup.",
                            "Cut the protein to the domain or chains you need, or lower the box padding."))
        elif est > 0.9 * max_atoms:
            found.append(_f("warn", "big", f"The solvated system may pass the {max_atoms:,}-atom limit",
                            f"Estimated about {est:,} atoms in a {edge:.1f} nm box. If it is over the limit, the "
                            "run stops during setup and the time is returned.",
                            "Lower the box padding a little or remove chains you do not need."))
    return found, info, heavy


# ----------------------------------------------------------------------------
# Ligand
# ----------------------------------------------------------------------------
def _read_mol_block(lines):
    """V2000 or V3000 block -> (atoms [(el,x,y,z,charge)], bonds [(i,j,order)])."""
    atoms, bonds = [], []
    if len(lines) < 4:
        return atoms, bonds
    counts = lines[3]
    if "V3000" in counts:
        mode = None
        for ln in lines[4:]:
            s = ln[7:].strip() if ln.startswith("M  V30") else ""
            if s.startswith("BEGIN ATOM"):
                mode = "a"
            elif s.startswith("BEGIN BOND"):
                mode = "b"
            elif s.startswith("END"):
                mode = None
            elif mode == "a":
                p = s.split()
                if len(p) >= 5:
                    chg = 0
                    for t in p[6:]:
                        if t.startswith("CHG="):
                            chg = int(t[4:])
                    atoms.append((p[1].upper(), float(p[2]), float(p[3]), float(p[4]), chg))
            elif mode == "b":
                p = s.split()
                if len(p) >= 4:
                    bonds.append((int(p[2]) - 1, int(p[3]) - 1, int(p[1])))
            if ln.startswith("M  END"):
                break
        return atoms, bonds
    try:
        na, nb = int(counts[0:3]), int(counts[3:6])
    except ValueError:
        return atoms, bonds
    for ln in lines[4:4 + na]:
        try:
            atoms.append([ln[31:34].strip().upper(), float(ln[0:10]), float(ln[10:20]), float(ln[20:30]),
                          {1: 3, 2: 2, 3: 1, 5: -1, 6: -2, 7: -3}.get(int(ln[36:39] or 0), 0)])
        except (ValueError, IndexError):
            pass
    for ln in lines[4 + na:4 + na + nb]:
        try:
            bonds.append((int(ln[0:3]) - 1, int(ln[3:6]) - 1, int(ln[6:9])))
        except ValueError:
            pass
    chg_seen = False
    for ln in lines[4 + na + nb:]:
        if ln.startswith("M  CHG"):
            if not chg_seen:
                for a in atoms:
                    a[4] = 0
                chg_seen = True
            p = ln.split()[3:]
            for k in range(0, len(p) - 1, 2):
                i = int(p[k]) - 1
                if 0 <= i < len(atoms):
                    atoms[i][4] = int(p[k + 1])
        if ln.startswith("M  END"):
            break
    return [tuple(a) for a in atoms], bonds


def read_ligand(data: bytes, ext: str):
    """-> {atoms: [(el,x,y,z,charge)], bonds, molecules, has_bonds}"""
    text = data.decode("utf-8", "replace")
    if ext in (".sdf", ".mol"):
        blocks = [b for b in re.split(r"^\$\$\$\$\s*$", text, flags=re.M) if b.strip()]
        atoms, bonds = _read_mol_block(blocks[0].splitlines() if blocks else [])
        if blocks and not atoms:  # stray blank lines before the header
            atoms, bonds = _read_mol_block(blocks[0].lstrip("\r\n").splitlines())
        return {"atoms": atoms, "bonds": bonds, "molecules": max(len(blocks), 1), "has_bonds": True}
    if ext == ".mol2":
        mols = text.count("@<TRIPOS>MOLECULE")
        first = text.split("@<TRIPOS>MOLECULE")[1] if "@<TRIPOS>MOLECULE" in text else text
        atoms, bonds, mode = [], [], None
        for ln in first.splitlines():
            if ln.startswith("@<TRIPOS>"):
                mode = ln[9:].strip()
                continue
            p = ln.split()
            if mode == "ATOM" and len(p) >= 6:
                el = p[5].split(".")[0].upper()
                try:
                    atoms.append((el, float(p[2]), float(p[3]), float(p[4]), 0))
                except ValueError:
                    pass
            elif mode == "BOND" and len(p) >= 4:
                try:
                    bonds.append((int(p[1]) - 1, int(p[2]) - 1, {"ar": 4, "am": 1}.get(p[3], int(p[3]) if p[3].isdigit() else 1)))
                except ValueError:
                    pass
        return {"atoms": atoms, "bonds": bonds, "molecules": max(mols, 1), "has_bonds": True}
    # PDB / PDBQT: first model only, no bonds
    models = text.count("\nMODEL") + (1 if text.startswith("MODEL") else 0)
    st = read_pdb(text)
    atoms = []
    for a in st["atoms"]:
        el = a["el"]
        if ext == ".pdbqt":
            el = {"A": "C", "OA": "O", "NA": "N", "SA": "S", "HD": "H", "HS": "H", "NS": "N", "OS": "O"}.get(el, el)
        atoms.append((el.upper(), a["x"], a["y"], a["z"], 0))
    return {"atoms": atoms, "bonds": [], "molecules": max(models, 1), "has_bonds": False}


SMILES_ATOM = re.compile(r"\[[^\]]+\]|Br|Cl|B|C|N|O|P|S|F|I|b|c|n|o|p|s")


def smiles_heavy_atoms(smi: str):
    n = 0
    for tok in SMILES_ATOM.findall(smi.split()[0] if smi.strip() else ""):
        if tok.startswith("["):
            sym = re.sub(r"^\[\d*", "", tok)
            if re.match(r"(H|D|T)(?![a-z])", sym) and not sym.startswith(("Hg", "Ho", "Hf", "He")):
                continue
        n += 1
    return n


def _components(n, bonds):
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j, _ in bonds:
        if 0 <= i < n and 0 <= j < n:
            parent[find(i)] = find(j)
    return len({find(i) for i in range(n)})


def check_ligand(data: bytes, ext: str, *, smiles="", engine="openmm", protein_heavy=None):
    found = []
    try:
        lig = read_ligand(data, ext)
    except Exception:
        lig = {"atoms": [], "bonds": [], "molecules": 1, "has_bonds": True}
    atoms = lig["atoms"]
    if not atoms:
        return [_f("block", "lig_unreadable", "No atoms were found in the ligand file",
                   "The file could not be read as a ligand with 3D coordinates.",
                   "Save the docked pose again as SDF (Open Babel: obabel pose.pdbqt -O pose.sdf -h).")], {}
    heavy = [a for a in atoms if a[0] not in ("H", "D")]
    n_h = len(atoms) - len(heavy)
    info = {"atoms": len(atoms), "heavy": len(heavy), "hydrogens": n_h,
            "charge": sum(a[4] for a in atoms) if lig["has_bonds"] else None}
    elements = {a[0] for a in heavy}
    bad = sorted(elements - LIGAND_OK - LIGAND_HARD)
    if bad:
        found.append(_f("block", "lig_metal", f"The ligand contains {', '.join(e.title() for e in bad)}",
                        "OpenFF and GAFF2 have no parameters for metals or these elements, so the ligand set-up "
                        "would fail.", "Metal complexes cannot be simulated here yet. Remove the metal only if "
                        "your study does not depend on it."))
    hard = sorted(elements & LIGAND_HARD)
    if hard:
        found.append(_f("warn", "lig_rare", f"The ligand contains {', '.join(e.title() for e in hard)}",
                        "These elements have only rough parameters, and the set-up can fail.", ""))
    if len(atoms) >= 3 and all(abs(a[3]) < 1e-3 for a in atoms):
        found.append(_f("block", "lig_2d", "The ligand is a flat 2D drawing",
                        "All its z coordinates are 0, so it is not a docked 3D pose and would start in the wrong "
                        "place.", "Upload the pose written by your docking program (Vina, Glide, GOLD, PyRx)."))
    if lig["molecules"] > 1:
        found.append(_f("warn", "lig_many", f"The file has {lig['molecules']} poses or molecules; only the first is used",
                        "Docking programs usually write the best-scored pose first.",
                        "If you wanted another pose, save just that one."))
    if lig["has_bonds"] and len(atoms) > 1 and _components(len(atoms), lig["bonds"]) > 1:
        found.append(_f("warn", "lig_pieces", "The ligand is in more than one piece",
                        "Some atoms are not bonded to the rest, for example a salt (Na⁺, Cl⁻) or a solvent "
                        "molecule saved with it. The set-up treats everything as one molecule and can fail.",
                        "Delete the counter-ion or solvent and save the ligand again."))
    close = 0
    for i in range(len(heavy)):
        for j in range(i + 1, len(heavy)):
            a, b = heavy[i], heavy[j]
            if (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2 + (a[3] - b[3]) ** 2 < 0.25:
                close += 1
    if close:
        found.append(_f("block", "lig_overlap", "Some ligand atoms sit on top of each other",
                        f"{close} pair{'s' if close > 1 else ''} of atoms are less than 0.5 Å apart, which no real "
                        "molecule has; the set-up would fail.", "Export the pose again from the docking program."))

    smi = (smiles or "").strip()
    if smi:
        n_smi = smiles_heavy_atoms(smi)
        if n_smi and n_smi != len(heavy):
            found.append(_f("block", "smiles_mismatch", "The SMILES does not match the ligand file",
                            f"The SMILES has {n_smi} heavy atoms, the file has {len(heavy)}. The bond orders "
                            "are copied from the SMILES atom by atom, so this run would fail at set-up.",
                            "Paste the SMILES of exactly this molecule (same protonation, no salt), or leave the "
                            "box empty for an SDF or MOL2 file."))
    if n_h == 0:
        if ext == ".pdb" and not smi:
            found.append(_f("block", "lig_pdb_noH", "This PDB ligand has no hydrogens and no SMILES",
                            "A PDB file stores no double bonds or charges. Without hydrogens or a SMILES the "
                            "bond orders cannot be worked out, so the run would fail.",
                            "Paste the ligand's SMILES (from PubChem) in the SMILES box, or upload it as SDF/MOL2."))
        else:
            found.append(_f("warn", "lig_noH", "The ligand has no hydrogens",
                            "MD Lab adds them at their ideal positions, keeping the charges written in the file "
                            "(neutral unless the file says otherwise). Amines and acids may then not be in their "
                            "usual charged form at pH 7.",
                            "For a correct protonation state, add hydrogens yourself first, for example "
                            "obabel ligand.sdf -O ligand_h.sdf -p 7.4."))
    elif ext == ".pdb" and not smi:
        found.append(_f("info", "lig_pdb_guess", "Bond orders will be worked out from the geometry",
                        "A PDB file has no double bonds, so they are guessed from the atom positions and "
                        "hydrogens. That works for most drug-like molecules.",
                        "Adding the SMILES makes it exact."))
    if info["charge"] is not None and abs(info["charge"]) >= 3:
        found.append(_f("warn", "lig_charge", f"The ligand's net charge is {info['charge']:+d}",
                        "That is unusual for a drug-like molecule and often means a protonation mistake.",
                        "Check the formal charges in the file."))
    if len(heavy) > 120:
        found.append(_f("warn", "lig_large", f"The ligand is large ({len(heavy)} heavy atoms)",
                        "Charges for big molecules take long and can fail"
                        + (" (ACPYPE/AM1-BCC)" if engine == "gromacs" else "") + ". Peptides are better "
                        "uploaded as part of the protein file.", ""))

    # Where it sits relative to the protein
    if protein_heavy and heavy:
        best, clashes = 1e9, 0
        ph = protein_heavy
        for a in heavy:
            m = 1e9
            for p in ph:
                dx = a[1] - p["x"]
                if dx > m or -dx > m:
                    continue
                d = math.sqrt(dx * dx + (a[2] - p["y"]) ** 2 + (a[3] - p["z"]) ** 2)
                if d < m:
                    m = d
            best = min(best, m)
            if m < 1.2:
                clashes += 1
        info["min_dist_A"] = round(best, 1)
        if best > 6.0:
            found.append(_f("warn", "lig_far", f"The ligand is {best:.1f} Å away from the protein",
                            "In a docked pose the ligand touches the protein (within about 4 Å). This one does "
                            "not, so the protein and ligand files probably come from different coordinate frames.",
                            "Use the receptor file and the pose from the same docking run."))
        elif clashes >= 3:
            found.append(_f("warn", "lig_clash", f"{clashes} ligand atoms overlap the protein",
                            "They are closer than 1.2 Å to a protein atom. Minimization usually pushes them apart, "
                            "but a pose this tight often means the wrong receptor file.",
                            "Check that the receptor is the one used for docking."))
    return found, info


def worst(findings):
    levels = [f["level"] for f in findings]
    return "block" if "block" in levels else "warn" if "warn" in levels else "info" if levels else "ok"


def block_message(findings):
    """One line for the submit page when the server refuses the run."""
    b = [f for f in findings if f["level"] == "block"]
    if not b:
        return ""
    f = b[0]
    return f"{f['title']}. {f['detail']} {f['fix']}".strip()
