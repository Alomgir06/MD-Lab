"""Plain-language reasons for failed runs.

The worker reports the Python exception ("ValueError: No template found for residue 45 (LIG)") and
the end of the run's log. explain() matches the common messages from OpenMM, PDBFixer, OpenFF/RDKit,
GROMACS (pdb2gmx, grompp, mdrun), ACPYPE/AmberTools and gmx_MMPBSA, and returns what happened and
what to fix in words a student can act on. The raw message stays available on the run page.
"""
from __future__ import annotations

import re

# (pattern, title, what happened, what to fix). The first match wins, so specific patterns come first.
RULES = [
    (r"System has ([\d,]+) atoms after solvation; the limit is ([\d,]+)",
     "The system was too big",
     "After adding water the system had {0} atoms, more than this server's limit of {1}.",
     ["Cut the protein to the domain or chains you need.", "Or lower the box padding (Force field and environment)."]),
    (r"Ligand SDF must contain explicit hydrogens|ligand has no hydrogens",
     "The ligand has no hydrogens",
     "The ligand force field needs every hydrogen, and they could not be added from this file.",
     ["Add hydrogens first, for example: obabel ligand.sdf -O ligand_h.sdf -p 7.4", "Then upload the new file."]),
    (r"Could not work out the ligand's bond orders|AssignBondOrdersFromTemplate|No matching found|"
     r"The ligand SMILES could not be read",
     "The ligand's bonds could not be worked out",
     "PDB and PDBQT files store no double bonds or charges. They are taken from the SMILES, and here the "
     "SMILES and the file did not match (or there was no SMILES).",
     ["Paste the SMILES of exactly this molecule (same protonation state, no salt).",
      "Or upload the ligand as SDF or MOL2, which keep the bonds."]),
    (r"Could not read the ligand|Could not read the prepared ligand",
     "The ligand file could not be read",
     "The ligand file was not a valid SDF, MOL, MOL2, PDBQT or PDB molecule.",
     ["Save the pose again from your docking program or with Open Babel: obabel pose.pdbqt -O pose.sdf -h"]),
    (r"UndefinedStereochemistryError|undefined stereo",
     "The ligand's stereochemistry is unclear",
     "The ligand set-up could not tell the 3D arrangement (R/S or E/Z) of some atoms.",
     ["Upload the ligand as SDF or MOL2 with 3D coordinates, so the stereo is read from the pose."]),
    (r"Explicit valence|valence for atom|Sanitization|sanitize",
     "The ligand's chemistry looks wrong",
     "An atom in the ligand has too many bonds or a wrong charge (for example a nitrogen with four bonds and "
     "no + charge), so the molecule could not be read.",
     ["Open the ligand in Avogadro or ChemDraw, fix the charge or bonds, and save it again as SDF."]),
    (r"(?i)antechamber|sqm|ACPYPE could not parameterise|AM1-?BCC|Unable to assign charges|ChargeCalculationError|"
     r"charge.{0,40}(failed|converge)",
     "The ligand charges could not be calculated",
     "The AM1-BCC charge calculation for the ligand failed. This usually means a wrong net charge or missing "
     "hydrogens, and sometimes a very large or strained molecule.",
     ["Check the ligand's hydrogens and formal charges (for example with Avogadro).",
      "If it still fails, try the other engine or the other ligand force field (OpenFF / GAFF2)."]),
    (r"No template found for residue (\d+) \((\w+)\)",
     "A residue has no force-field parameters",
     "Residue {1} (number {0}) does not match anything in the force field. This happens with unusual or "
     "modified residues, residues with missing or extra atoms, and ligands left inside the protein file.",
     ["Rename it to the standard amino acid if that is what it is, or remove it.",
      "Upload a small molecule in the ligand box, not inside the protein file."]),
    (r"Residue '?(\w+)'? not found in residue topology database",
     "GROMACS does not know a residue",
     "pdb2gmx found residue {0}, which the chosen GROMACS force field has no entry for.",
     ["Rename or remove that residue, then submit again.", "Or run the same input with OpenMM."]),
    (r"Atom (\S+) in residue (\S+) .{0,30}was not found in rtp entry|was not found in rtp entry",
     "An atom name does not fit the force field",
     "An atom name in the protein file does not match the GROMACS force field (often a hydrogen or terminal "
     "atom named by another program).",
     ["Leave Hydrogens on \"Add at the pH\" (default), or rename the atom to the standard PDB name."]),
    (r"(?i)chain identifier.{0,60}non-sequential|non-sequential blocks",
     "A chain is split into pieces in the file",
     "The same chain letter appears in two separate places in the protein file.",
     ["Give each chain its own letter, or sort the file so each chain is in one block."]),
    (r"(?i)Long bonds and/or missing atoms|missing atoms.{0,40}residue",
     "Atoms are missing in the protein",
     "GROMACS found residues with missing atoms or a broken chain it could not join.",
     ["Model the missing part first (MODELLER, SWISS-MODEL), or run the same input with OpenMM."]),
    (r"(?i)net charge.{0,40}not.{0,10}integer|non-integer charge",
     "The total charge is not a whole number",
     "The system's charges do not add up to a whole number, which points to a broken residue or ligand.",
     ["Check the ligand's formal charges and the protein's terminal residues."]),
    (r"Particle coordinate is [Nn]a[Nn]|\bNaN\b|is not finite|LINCS WARNING|SETTLE warning|Segmentation fault|"
     r"(?i:blowing up|exploded)",
     "The simulation became unstable",
     "Atoms moved too fast and the coordinates became meaningless. Common causes are overlapping atoms in the "
     "start structure, a ligand placed inside the protein, or a 4 fs time step with an unusual structure.",
     ["Use the 2 fs time step.", "Check the ligand pose sits in the pocket and not inside protein atoms.",
      "Fill or remove chain breaks before uploading."]),
    (r"There (were|was) \d+ errors? in input file|Fatal error",
     "GROMACS stopped with an error",
     "One of the GROMACS steps reported an error (shown in the technical details below).",
     ["Look at the line after \"Fatal error\" in the details.", "Running the same input with OpenMM often works."]),
    (r"(?i)out of memory|cudaMalloc|CUDA_ERROR_OUT_OF_MEMORY|cudaErrorMemoryAllocation|std::bad_alloc|MemoryError",
     "The machine ran out of memory",
     "The system was too large for the GPU or the memory of the simulation machine.",
     ["Remove chains you do not need or lower the box padding."]),
    (r"(?i)CUDA|OpenCL|No compatible CUDA|GPU|driver",
     "A problem with the GPU",
     "The simulation machine's graphics card reported an error. This is on our side, not in your files.",
     ["Submit the run again. If it fails the same way, write to us and we will look at it."]),
    (r"stopped unexpectedly twice",
     "The simulation machine stopped twice on this input",
     "The machine running your job shut down unexpectedly two times while working on it, so it was not tried "
     "a third time.",
     ["Submit it again once. If it stops again, write to us with the run link."]),
    (r"(?i)gmx_MMPBSA failed|MMPBSA",
     "The binding-energy step failed",
     "The simulation finished, but the MM-GBSA binding-energy calculation at the end did not.",
     ["Download the trajectory from this page; the binding energy can be calculated again from it."]),
    (r"(?i)Protein-ligand jobs need a ligand file|No protein file",
     "An input file was missing",
     "The run started without one of its input files.",
     ["Submit the run again with both files."]),
    (r"(?i)timed? ?out|Timeout|deadline",
     "The run took too long",
     "The run passed the machine's time limit before it finished.",
     ["Try a shorter production time, or split it into two runs."]),
]

LOG_SKIP = {"A problem with the GPU", "The run took too long", "An input file was missing",
            "GROMACS stopped with an error"}

GENERIC = ("The run stopped with an error we have no plain explanation for yet",
           "The technical message below says what the software reported.",
           ["Check the input notes from the submit page, if any.",
            "Submit again once. If it fails the same way, write to us with the run link."])


def explain(error: str | None, log_tail: str | None = "", engine: str = "openmm") -> dict:
    """-> {title, what, fix: [..], matched: bool}"""
    text = f"{error or ''}\n{log_tail or ''}"
    # The error message first; the log only when the error says nothing we know, and without the
    # broad rules, because a normal log mentions CUDA, time limits and so on.
    for source, skip in ((error or "", set()), (log_tail or "", LOG_SKIP)):
        for pat, title, what, fix in RULES:
            m = None if title in skip else re.search(pat, source)
            if m:
                try:
                    what = what.format(*[g for g in m.groups() if g is not None])
                except (IndexError, KeyError):
                    pass
                return {"title": title, "what": what, "fix": list(fix), "matched": True}
    if not text.strip():
        return {"title": "The run stopped without saying why", "what": "No error message was recorded.",
                "fix": GENERIC[2][1:], "matched": False}
    return {"title": GENERIC[0], "what": GENERIC[1], "fix": list(GENERIC[2]), "matched": False}


def short_error(error: str | None, limit: int = 600) -> str:
    """The raw error without the Python class name in front, cut to a readable length."""
    e = (error or "").strip()
    e = re.sub(r"^[A-Za-z_.]+(Error|Exception|Exit)?: ", "", e, count=1) if len(e) < 4000 else e
    return e[:limit] + ("…" if len(e) > limit else "")
