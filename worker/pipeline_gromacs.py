"""MD Lab simulation pipeline (GROMACS).

Same stages and the same results folder as the OpenMM pipeline, so the analysis step and the
website treat both engines alike:

  PDBFixer -> pdb2gmx -> (ligand: ACPYPE, GAFF2 + AM1-BCC) -> editconf -> solvate -> genion
  -> EM (steepest descent) -> NVT (position restraints) -> NPT (position restraints, C-rescale)
  -> production (NPT) -> trjconv / energy -> (ligand: gmx_MMPBSA, GB) -> analysis

Needs the `gmx` binary (GROMACS 2022 or newer) on PATH; GROMACS 2024 or newer for the 4 fs
step. Protein-ligand runs also need `acpype` (with AmberTools) and, for the binding energy,
`gmx_MMPBSA`. Uses the GPU when the GROMACS build supports one.
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import subprocess
import time

from pipeline import Cancelled, Ctx, prepare_protein

GMX = os.environ.get("MDLAB_GMX", "gmx")
ACPYPE = os.environ.get("MDLAB_ACPYPE", "acpype")
GMX_MMPBSA = os.environ.get("MDLAB_GMX_MMPBSA", "gmx_MMPBSA")

# key: (pdb2gmx force field, {water: (pdb2gmx water, solvent box)})
FORCEFIELDS = {
    "amber99sb-ildn": ("amber99sb-ildn", {"tip3p": ("tip3p", "spc216.gro"), "spce": ("spce", "spc216.gro"),
                                          "tip4p": ("tip4p", "tip4p.gro")}),
    "charmm27": ("charmm27", {"tip3p": ("tip3p", "spc216.gro"), "tip4p": ("tip4p", "tip4p.gro")}),
    "amber03": ("amber03", {"tip3p": ("tip3p", "spc216.gro"), "spce": ("spce", "spc216.gro")}),
    "oplsaa": ("oplsaa", {"tip4p": ("tip4p", "tip4p.gro"), "spce": ("spce", "spc216.gro"),
                          "tip3p": ("tip3p", "spc216.gro")}),
}
# GAFF2 ligands are made for the AMBER protein force fields; CHARMM and OPLS would need CGenFF or LigParGen.
LIGAND_FORCEFIELDS = ("amber99sb-ildn", "amber03")

DEFAULTS = {
    "system_type": "protein", "forcefield": "amber99sb-ildn", "water": "tip3p", "padding_nm": 1.0,
    "ionic_strength_M": 0.15, "temperature_K": 300.0, "pressure_bar": 1.0, "timestep_fs": 2.0,
    "min_steps": 5000, "equil_ns": 0.2, "prod_ns": 10.0, "save_ps": 10.0, "ph": 7.0, "seed": 0,
    "mmpbsa_frames": 100,
}

SOLVENT_RESIDUES = {"SOL", "HOH", "WAT", "TIP3", "TIP4", "NA", "CL", "K", "NA+", "CL-", "SOD", "CLA"}

MDP_COMMON = """
cutoff-scheme       = Verlet
nstlist             = 20
coulombtype         = PME
rcoulomb            = 1.0
rvdw                = 1.0
DispCorr            = EnerPres
pbc                 = xyz
"""


def available() -> bool:
    return shutil.which(GMX) is not None


def ligand_tools_available() -> bool:
    return available() and shutil.which(ACPYPE) is not None


def mmpbsa_available() -> bool:
    return shutil.which(GMX_MMPBSA) is not None


def has_nvidia_gpu() -> bool:
    if os.environ.get("MDLAB_GMX_CPU_ONLY") == "1":
        return False
    try:
        r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=20)
        return r.returncode == 0 and "GPU" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def gmx_threads() -> int:
    env = os.environ.get("MDLAB_GMX_THREADS")
    if env and env.isdigit():
        return max(1, int(env))
    try:
        n = len(os.sched_getaffinity(0))
    except AttributeError:  # pragma: no cover - not Linux
        n = os.cpu_count() or 1
    return max(1, min(n, 8))


# ----------------------------------------------------------------------------
# Text helpers (no GROMACS needed; tested in tests/test_gromacs.py)
# ----------------------------------------------------------------------------
def split_ligand_itp(text: str, resname: str = "LIG"):
    """ACPYPE's LIG_GMX.itp holds [ atomtypes ] and then the molecule. GROMACS needs every atom type
    before the first molecule, so return (atomtypes block, molecule block) with the residue renamed."""
    parts = re.split(r"(?m)^(?=\s*\[\s*moleculetype\s*\])", text, maxsplit=1)
    if len(parts) != 2:
        raise ValueError("ACPYPE topology has no [ moleculetype ] section")
    head, mol = parts
    m = re.search(r"(?ms)^\s*\[\s*atomtypes\s*\].*", head)
    types = m.group(0).strip() + "\n" if m else ""
    out, section, named = [], "", False
    for ln in mol.splitlines():
        s = ln.strip()
        if s.startswith("["):
            section = s.strip("[] ").lower()
        elif section == "moleculetype" and s and not s.startswith(";") and not named:
            f = s.split()
            ln = f" {resname:<16} {f[1] if len(f) > 1 else 3}"
            named = True
        elif section == "atoms" and s and not s.startswith(";"):
            f = ln.split()
            if len(f) >= 5:
                ln = re.sub(rf"^(\s*\S+\s+\S+\s+\S+\s+){re.escape(f[3])}(\s)", rf"\g<1>{resname}\g<2>", ln, count=1)
        out.append(ln)
    return types, "\n".join(out) + "\n"


def rename_gro_residue(text: str, resname: str = "LIG") -> str:
    lines = text.splitlines()
    n = int(lines[1].split()[0])
    for i in range(2, 2 + n):
        ln = lines[i]
        lines[i] = ln[:5] + f"{resname:<5}" + ln[10:]
    return "\n".join(lines) + "\n"


def heavy_atom_posres(itp_molecule: str, k: int = 1000) -> str:
    """Position restraints on the ligand's heavy atoms (mass above 1.5)."""
    rows, section = [], ""
    for ln in itp_molecule.splitlines():
        s = ln.strip()
        if s.startswith("["):
            section = s.strip("[] ").lower()
            continue
        if section == "atoms" and s and not s.startswith(";"):
            f = s.split(";")[0].split()
            if len(f) >= 8 and float(f[7]) > 1.5:
                rows.append(int(f[0]))
    body = "\n".join(f"{i:6d}     1  {k}  {k}  {k}" for i in rows)
    return "[ position_restraints ]\n; atom  type      fx      fy      fz\n" + body + "\n"


def add_ligand_to_topology(top: str, resname: str = "LIG") -> str:
    """Include the ligand's atom types after the force field, its molecule before the water model,
    and one copy of it in [ molecules ] right after the protein (the order of the coordinates)."""
    lines = top.splitlines()
    ff_i = next((i for i, l in enumerate(lines) if re.match(r'\s*#include\s+".*forcefield\.itp"', l)), None)
    if ff_i is None:
        raise ValueError("topol.top has no force field include")
    lines.insert(ff_i + 1, f'\n; Ligand atom types (GAFF2, from ACPYPE)\n#include "{resname}_atomtypes.itp"')
    water_i = next((i for i, l in enumerate(lines) if "Include water topology" in l), None)
    if water_i is None:
        water_i = next((i for i, l in enumerate(lines)
                        if re.match(r'\s*#include\s+".*\.ff/(tip|spc)\S*\.itp"', l)), None)
    if water_i is None:
        raise ValueError("topol.top has no water model include")
    lines.insert(water_i, f'; Ligand\n#include "{resname}.itp"\n#ifdef POSRES\n#include "posre_{resname}.itp"\n'
                          f'#endif\n')
    text = "\n".join(lines).rstrip() + "\n"
    if not re.search(r"(?m)^\s*\[\s*molecules\s*\]", text):
        raise ValueError("topol.top has no [ molecules ] section")
    return text + f"{resname:<20}1\n"


def merge_gro(protein_gro: str, ligand_gro: str, title: str = "Protein-ligand complex") -> str:
    p = protein_gro.splitlines()
    lg = ligand_gro.splitlines()
    np_, nl = int(p[1].split()[0]), int(lg[1].split()[0])
    atoms = p[2:2 + np_] + lg[2:2 + nl]
    renum = []
    for i, ln in enumerate(atoms, 1):
        renum.append(ln[:15] + f"{i % 100000:5d}" + ln[20:])
    return "\n".join([title, f"{np_ + nl:5d}"] + renum + [p[2 + np_]]) + "\n"


def read_gro_residues(path: str):
    """[(atom number from 1, residue name)] for every atom of a .gro file."""
    lines = open(path).read().splitlines()
    n = int(lines[1].split()[0])
    return [(i + 1, lines[2 + i][5:10].strip()) for i in range(n)]


def _ndx_group(name, idx):
    rows = [" ".join(f"{i:d}" for i in idx[k:k + 15]) for k in range(0, len(idx), 15)]
    return f"[ {name} ]\n" + "\n".join(rows) + "\n"


def write_index(atoms, path: str, resname: str = "LIG"):
    """Index groups by residue name: System, Protein, LIG (if any), Solute (protein + ligand),
    Water_and_ions. Returns the group names in file order (gmx_MMPBSA asks for group numbers)."""
    every = [i for i, _ in atoms]
    lig = [i for i, r in atoms if r == resname]
    solv = [i for i, r in atoms if r.upper() in SOLVENT_RESIDUES]
    prot = [i for i, r in atoms if r != resname and r.upper() not in SOLVENT_RESIDUES]
    solute = sorted(prot + lig)
    groups = [("System", every), ("Protein", prot)]
    if lig:
        groups.append((resname, lig))
    groups.append(("Solute", solute))
    if solv:
        groups.append(("Water_and_ions", solv))
    with open(path, "w") as f:
        for name, idx in groups:
            f.write(_ndx_group(name, idx))
    return [g[0] for g in groups]


def solute_topology(top: str) -> str:
    """The same topology with the water and ion molecules taken out of [ molecules ]."""
    out, section = [], ""
    for ln in top.splitlines():
        s = ln.strip()
        if s.startswith("["):
            section = s.strip("[] ").lower()
        elif section == "molecules" and s and not s.startswith(";"):
            if s.split()[0].upper() in SOLVENT_RESIDUES:
                continue
        out.append(ln)
    return "\n".join(out) + "\n"


def net_charge_of_sdf(path: str) -> int:
    from rdkit import Chem
    mol = next((m for m in Chem.SDMolSupplier(path, removeHs=False) if m is not None), None)
    if mol is None:
        raise ValueError("Could not read the prepared ligand")
    return int(Chem.GetFormalCharge(mol))


def mmpbsa_input(n_frames: int, max_frames: int, temperature_K: float, salt_M: float, decomp: bool = True) -> str:
    interval = max(1, n_frames // max(1, max_frames))
    text = (f"&general\n  sys_name=\"MDLab\", startframe=1, endframe={n_frames}, interval={interval},\n"
            f"  temperature={temperature_K:.2f}, verbose=1, keep_files=0,\n/\n"
            f"&gb\n  igb=5, saltcon={salt_M:.3f},\n/\n")
    if decomp:  # per-residue split for residues within 6 A of the ligand
        text += "&decomp\n  idecomp=2, dec_verbose=0, print_res=\"within 6\",\n/\n"
    return text


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_mmpbsa_frames(path: str):
    """gmx_MMPBSA -eo CSV -> [(frame, complex, receptor, ligand, delta)] TOTAL energies in kcal/mol.

    The file has one block per part ("Complex Energy Terms", "Receptor Energy Terms", "Ligand Energy
    Terms", "Delta Energy Terms"), each with a header row that starts with "Frame #"."""
    blocks, cur, header = {}, None, None
    for row in csv.reader(open(path)):
        if not row or not any(c.strip() for c in row):
            continue
        first = row[0].strip()
        low = first.lower()
        if len(row) == 1 or low.endswith("terms"):
            name = low.split()[0] if low else ""
            if name in ("complex", "receptor", "ligand", "delta"):
                cur, header = name, None
                blocks.setdefault(cur, {})
            continue
        if cur is None:
            continue
        if low.startswith("frame"):
            header = [c.strip().upper() for c in row]
            continue
        if header and "TOTAL" in header:
            fr = _num(first)
            k = header.index("TOTAL")
            tot = _num(row[k]) if len(row) > k else None
            if fr is not None and tot is not None:
                blocks[cur][int(fr)] = tot
    if "delta" not in blocks or not blocks["delta"]:
        raise ValueError("No per-frame binding energies in the gmx_MMPBSA output")
    frames = sorted(blocks["delta"])
    get = lambda part, f: blocks.get(part, {}).get(f, float("nan"))  # noqa: E731
    return [(f, get("complex", f), get("receptor", f), get("ligand", f), blocks["delta"][f]) for f in frames]


def parse_decomp(path: str):
    """gmx_MMPBSA -do CSV (idecomp 2) -> [(residue label like TRP24, total, sd)] in kcal/mol,
    from the DELTAS block, protein residues only.

    Each energy term has seven columns (Avg., SD(Prop.), SD, SEM(Prop.), SEM, Block SD, Block SEM)
    named on the second header row; TOTAL is the last term."""
    rows, in_delta, sub = [], False, None
    for row in csv.reader(open(path)):
        if not row or not any(c.strip() for c in row):
            continue
        first = row[0].strip()
        up = first.upper().rstrip(":")
        if up.startswith("DELTA"):
            in_delta, sub = True, None
            continue
        if up in ("COMPLEX", "RECEPTOR", "LIGAND"):
            in_delta = False
            continue
        if not in_delta or first.lower() == "residue":
            continue
        if not first and any(c.strip().lower().startswith("avg") for c in row):
            sub = [c.strip().lower() for c in row]
            continue
        if sub and ":" in first:
            # residue labels look like R:A:TRP:24 or R::TRP:24 (receptor) and L::LIG:37 (ligand)
            bits = first.split(":")
            if bits[0].upper() != "R" or len(bits) < 4:
                continue
            avg = [i for i, h in enumerate(sub) if h.startswith("avg")][-1]
            sd_i = next((i for i in range(avg + 1, len(sub)) if sub[i] == "sd"), avg + 1)
            mean = _num(row[avg]) if len(row) > avg else None
            sd = _num(row[sd_i]) if len(row) > sd_i else 0.0
            if mean is None:
                continue
            rows.append((f"{bits[2]}{bits[3]}", mean, sd or 0.0))
    return rows


ELEMENT_BY_MASS = [(1.008, "H"), (12.01, "C"), (14.01, "N"), (16.00, "O"), (19.00, "F"), (30.97, "P"),
                   (32.06, "S"), (35.45, "CL"), (79.90, "BR"), (126.90, "I"), (10.81, "B"), (28.09, "SI")]


def ligand_elements(itp_molecule: str):
    """Element symbols of the ligand atoms, in order, from the masses in its topology."""
    out, section = [], ""
    for ln in itp_molecule.splitlines():
        s = ln.strip()
        if s.startswith("["):
            section = s.strip("[] ").lower()
            continue
        if section == "atoms" and s and not s.startswith(";"):
            f = s.split(";")[0].split()
            if len(f) >= 8:
                m = float(f[7])
                out.append(min(ELEMENT_BY_MASS, key=lambda e: abs(e[0] - m))[1])
    return out


def set_pdb_elements(pdb_text: str, resname: str, elements) -> str:
    """Write the element column (77-78) for the atoms of one residue name, in order. GROMACS leaves
    it empty for GAFF atom types, and guessing from names like CL1 can turn chlorine into carbon."""
    out, k = [], 0
    for ln in pdb_text.splitlines():
        if ln.startswith(("ATOM", "HETATM")) and ln[17:21].strip() == resname and k < len(elements):
            ln = ln.ljust(80)
            ln = ln[:76] + f"{elements[k]:>2}" + ln[78:]
            ln = ln.rstrip()
            k += 1
        out.append(ln)
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------------
# Running GROMACS
# ----------------------------------------------------------------------------
def gmx(ctx: Ctx, args, stdin: str | None = None, cwd=None):
    cmd = [GMX, "-quiet", "-nobackup"] + args
    r = subprocess.run(cmd, input=stdin, text=True, capture_output=True, cwd=cwd or ctx.path("gmx"))
    if r.returncode != 0:
        tail = (r.stderr or r.stdout)[-2500:]
        raise RuntimeError(f"gmx {args[0]} failed:\n{tail}")
    return r.stdout + r.stderr


def write_mdp(ctx: Ctx, name: str, body: str):
    with open(ctx.path("gmx", name), "w") as f:
        f.write(body + MDP_COMMON)


def _mdrun_once(ctx: Ctx, stage: str, deffnm: str, nsteps: int, dt_fs: float, extra):
    log = ctx.path("gmx", f"{deffnm}.log")
    cmd = [GMX, "-quiet", "-nobackup", "mdrun", "-deffnm", deffnm, "-ntmpi", "1", "-ntomp", str(gmx_threads())]
    cmd += extra
    proc = subprocess.Popen(cmd, cwd=ctx.path("gmx"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    t0 = time.time()
    step_re = re.compile(r"^\s+Step\s+Time\s*\n\s+(\d+)", re.M)
    while proc.poll() is None:
        time.sleep(5)
        step = 0
        if os.path.exists(log):
            m = step_re.findall(open(log, errors="ignore").read()[-20000:])
            step = int(m[-1]) if m else 0
        el = max(time.time() - t0, 1e-6)
        ns_day = step * dt_fs * 1e-6 / el * 86400 if step else None
        if ctx.progress(stage, min(step / max(nsteps, 1), 1.0), ns_day):
            proc.terminate()
            proc.wait(30)
            raise Cancelled()
    out = proc.stdout.read() if proc.stdout else ""
    perf = re.findall(r"Performance:\s+([\d.]+)", open(log, errors="ignore").read()) if os.path.exists(log) else []
    return proc.returncode, out, (float(perf[-1]) if perf else None)


def mdrun(ctx: Ctx, stage: str, deffnm: str, nsteps: int, dt_fs: float, dynamics: bool = True):
    """Run mdrun in the background, report progress from the log, stop on cancel.

    On an NVIDIA GPU, dynamics run fully on the GPU (non-bonded, PME, bonded and the update);
    if this GROMACS build or this system cannot do that, it falls back to GROMACS' own choice."""
    gpu = has_nvidia_gpu()
    tries = []
    if gpu and dynamics and os.environ.get("MDLAB_GMX_GPU_UPDATE", "1") == "1":
        tries.append(["-nb", "gpu", "-pme", "gpu", "-bonded", "gpu", "-update", "gpu"])
    if gpu:
        tries.append(["-nb", "gpu"] + (["-pme", "gpu"] if dynamics else []))
    tries.append([])
    last = ""
    for i, extra in enumerate(tries):
        code, out, perf = _mdrun_once(ctx, stage, deffnm, nsteps, dt_fs, extra)
        if code == 0:
            if i:
                ctx.log(f"mdrun ({stage}) ran with {' '.join(extra) or 'GROMACS default settings'}")
            return perf
        last = out
        if i + 1 < len(tries):
            ctx.log(f"mdrun ({stage}) could not run with {' '.join(extra)}; trying again")
    raise RuntimeError(f"gmx mdrun ({stage}) failed:\n{last[-2500:]}")


def parametrize_ligand(ctx: Ctx, sdf: str, resname: str = "LIG"):
    """GAFF2 with AM1-BCC charges through ACPYPE. Writes LIG_atomtypes.itp, LIG.itp, posre_LIG.itp
    and LIG.gro into the gmx folder (coordinates stay at the uploaded pose)."""
    if shutil.which(ACPYPE) is None:
        raise RuntimeError("Protein-ligand GROMACS runs need ACPYPE and AmberTools on the worker")
    charge = net_charge_of_sdf(sdf)
    ctx.log(f"Ligand parameters: GAFF2 with AM1-BCC charges (ACPYPE, net charge {charge:+d})")
    work = ctx.path("gmx", "acpype")
    os.makedirs(work, exist_ok=True)
    shutil.copy(sdf, os.path.join(work, "ligand.sdf"))
    r = subprocess.run([ACPYPE, "-i", "ligand.sdf", "-b", resname, "-c", "bcc", "-a", "gaff2",
                        "-n", str(charge), "-o", "gmx"], cwd=work, capture_output=True, text=True, timeout=3 * 3600)
    out_dir = os.path.join(work, f"{resname}.acpype")
    itp = os.path.join(out_dir, f"{resname}_GMX.itp")
    gro = os.path.join(out_dir, f"{resname}_GMX.gro")
    if r.returncode != 0 or not (os.path.exists(itp) and os.path.exists(gro)):
        tail = (r.stdout + r.stderr)[-2000:]
        raise RuntimeError("ACPYPE could not parameterise the ligand (check its hydrogens and charge):\n" + tail)
    types, mol = split_ligand_itp(open(itp).read(), resname)
    with open(ctx.path("gmx", f"{resname}_atomtypes.itp"), "w") as f:
        f.write("; GAFF2 atom types for the ligand, written by ACPYPE\n" + types)
    with open(ctx.path("gmx", f"{resname}.itp"), "w") as f:
        f.write("; Ligand topology: GAFF2 + AM1-BCC charges, written by ACPYPE\n" + mol)
    with open(ctx.path("gmx", f"posre_{resname}.itp"), "w") as f:
        f.write(heavy_atom_posres(mol))
    with open(ctx.path("gmx", f"{resname}.gro"), "w") as f:
        f.write(rename_gro_residue(open(gro).read(), resname))
    return charge


def mmpbsa_processes(n_frames: int, max_frames: int) -> int:
    """MPI processes for gmx_MMPBSA: one per thread (MDLAB_MMPBSA_NP to override), never more than frames."""
    if not shutil.which("mpirun"):
        return 1
    try:
        n = int(os.environ.get("MDLAB_MMPBSA_NP", "0")) or gmx_threads()
    except ValueError:
        n = 1
    return max(1, min(n, min(n_frames, max_frames)))


ENERGY_METHOD = {
    "mmgbsa_title": "MM-GBSA binding energy (gmx_MMPBSA, GB igb 5, no entropy)",
    "mmgbsa_caption": "Single-trajectory MM-GBSA from gmx_MMPBSA (generalised Born, igb 5), per frame. "
                      "Use it to compare ligands, not as an absolute affinity.",
    "residue_name": "Per-residue energy decomposition",
    "residue_title": "Per-residue contribution to binding (gmx_MMPBSA)",
    "residue_ylabel": "Contribution to ΔG bind (kJ/mol)",
    "residue_caption": "Per-residue decomposition of the MM-GBSA binding energy from gmx_MMPBSA (idecomp 2: "
                       "van der Waals, electrostatics and solvation of each residue within 6 Å of the ligand), "
                       "averaged over the frames with the spread as error bars. More negative means the residue "
                       "helps binding more.",
}


def run_gmx_mmpbsa(ctx: Ctx, n_frames: int, groups, T: float, salt: float, max_frames: int):
    """Single-trajectory MM-GBSA with gmx_MMPBSA (GB, igb 5, no entropy) and a per-residue split.
    Writes mmgbsa.csv and residue_energy.csv in the same layout as the OpenMM pipeline (kJ/mol)."""
    if not mmpbsa_available():
        ctx.log("MM-GBSA skipped: gmx_MMPBSA is not installed on this worker")
        return
    res = ctx.path("results")
    work = ctx.path("gmx", "mmpbsa")
    os.makedirs(work, exist_ok=True)
    rec, lig = groups.index("Protein"), groups.index("LIG")
    np_ = mmpbsa_processes(n_frames, max_frames)
    ctx.log(f"MM-GBSA with gmx_MMPBSA (GB, igb 5, no entropy){f' on {np_} processes' if np_ > 1 else ''}")
    for decomp in (True, False):
        for old in ("frames.csv", "FINAL_DECOMP_MMPBSA.csv", "FINAL_RESULTS_MMPBSA.dat"):
            if os.path.exists(os.path.join(work, old)):
                os.remove(os.path.join(work, old))
        with open(os.path.join(work, "mmpbsa.in"), "w") as f:
            f.write(mmpbsa_input(n_frames, max_frames, T, salt, decomp))
        cmd = [GMX_MMPBSA, "-O", "-i", "mmpbsa.in", "-cs", "../solute.tpr", "-ci", "../solute.ndx",
               "-cg", str(rec), str(lig), "-ct", os.path.join(res, "trajectory_solute.xtc"),
               "-cp", "../topol_solute.top", "-o", "FINAL_RESULTS_MMPBSA.dat", "-eo", "frames.csv", "-nogui"]
        if decomp:
            cmd[-1:-1] = ["-do", "FINAL_DECOMP_MMPBSA.csv"]
        if np_ > 1:
            cmd = [shutil.which("mpirun"), "-np", str(np_)] + cmd
        r = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=6 * 3600)
        with open(os.path.join(work, "gmx_MMPBSA.stdout"), "a") as f:
            f.write(r.stdout + r.stderr)
        if r.returncode == 0 and os.path.exists(os.path.join(work, "frames.csv")):
            break
        if decomp:
            # Usually no residue is within 6 A of the ligand in the first frame (the ligand left the
            # pocket). The binding energy can still be computed without the per-residue split.
            ctx.log("gmx_MMPBSA could not do the per-residue split; computing the binding energy without it")
    else:
        raise RuntimeError("gmx_MMPBSA failed:\n" + (r.stdout + r.stderr)[-2000:])
    KJ = 4.184
    rows = parse_mmpbsa_frames(os.path.join(work, "frames.csv"))
    interval = max(1, n_frames // max(1, max_frames))
    save_ns = float(ctx.params["save_ps"]) / 1000.0
    with open(os.path.join(res, "mmgbsa.csv"), "w") as f:
        f.write("time_ns,E_complex_kJmol,E_receptor_kJmol,E_ligand_kJmol,dG_bind_kJmol\n")
        for fr, c, rc, lg, d in rows:
            # gmx_MMPBSA numbers frames by their place in the trajectory (1-based, frame 1 = time 0)
            t_ns = (fr - 1) * save_ns
            f.write(",".join(f"{v:.4f}" for v in (t_ns, c * KJ, rc * KJ, lg * KJ, d * KJ)) + "\n")
    dg = [r_[4] * KJ for r_ in rows]
    ctx.log(f"MM-GBSA on {len(dg)} frames (every {interval}): mean {sum(dg) / len(dg):.1f} kJ/mol")
    shutil.copy(os.path.join(work, "FINAL_RESULTS_MMPBSA.dat"), os.path.join(res, "gmx_MMPBSA_results.dat"))
    dec = os.path.join(work, "FINAL_DECOMP_MMPBSA.csv")
    if os.path.exists(dec):
        try:
            per = parse_decomp(dec)
        except Exception as e:
            per = []
            ctx.log(f"Per-residue energies skipped: {e}")
        per = [p for p in per if abs(p[1]) * KJ >= 0.05]
        per.sort(key=lambda t: t[1])
        if per:
            with open(os.path.join(res, "residue_energy.csv"), "w") as f:
                f.write("residue,mean_kJmol,sd_kJmol\n")
                for name, m, sd in per:
                    f.write(f"{name},{m * KJ:.3f},{sd * KJ:.3f}\n")
            ctx.log(f"Per-residue binding energies for {len(per)} residues")
        shutil.copy(dec, os.path.join(res, "gmx_MMPBSA_decomp.csv"))
    with open(os.path.join(res, "energy_method.json"), "w") as f:
        json.dump(ENERGY_METHOD, f, indent=1)


# ----------------------------------------------------------------------------
# Main entry
# ----------------------------------------------------------------------------
def run(workdir: str, params: dict, progress, platform_name=None):
    p = {**DEFAULTS, **(params or {})}
    has_ligand = p["system_type"] == "protein_ligand"
    if p["system_type"] not in ("protein", "protein_ligand"):
        raise ValueError(f"Unknown system type {p['system_type']}")
    if p["forcefield"] not in FORCEFIELDS:
        raise ValueError(f"Unknown GROMACS force field {p['forcefield']}")
    if has_ligand and p["forcefield"] not in LIGAND_FORCEFIELDS:
        raise ValueError("GROMACS protein-ligand runs use GAFF2 for the ligand, which fits the AMBER force fields. "
                         "Choose AMBER99SB-ILDN or AMBER03.")
    ff, waters = FORCEFIELDS[p["forcefield"]]
    if p["water"] not in waters:
        raise ValueError(f"Water model {p['water']} is not available with {p['forcefield']}")
    water, box = waters[p["water"]]
    ctx = Ctx(workdir=workdir, params=p, progress=progress, platform_name=platform_name)
    os.makedirs(ctx.path("results"), exist_ok=True)
    os.makedirs(ctx.path("gmx"), exist_ok=True)
    t_start = time.time()
    dt_fs = float(p["timestep_fs"])
    dt_ps = dt_fs / 1000.0
    T, P = float(p["temperature_K"]), float(p["pressure_bar"])
    seed = int(p["seed"]) or int.from_bytes(os.urandom(3), "little")
    hmr = "mass-repartition-factor = 3\n" if dt_fs > 2.5 else ""

    # ---- prepare
    progress("prepare", 0.0)
    from convert import prepare_inputs
    inp, lig_sdf = prepare_inputs(ctx.path("input"), ctx.log)
    prepare_protein(ctx, inp)  # PDBFixer: fill gaps and missing atoms; pdb2gmx rebuilds hydrogens
    shutil.copy(ctx.path("protein_fixed.pdb"), ctx.path("gmx", "protein.pdb"))
    ver = gmx(ctx, ["--version"]).split("GROMACS version:")[-1].split("\n")[0].strip()
    year = int(re.match(r"(\d{4})", ver).group(1)) if re.match(r"\d{4}", ver) else 0
    if dt_fs > 2.5 and year < 2024:
        # mass-repartition-factor (hydrogen mass repartitioning) needs GROMACS 2024 or newer.
        ctx.log(f"GROMACS {ver} has no hydrogen mass repartitioning; using a 2 fs time step instead of {dt_fs} fs")
        dt_fs, dt_ps, hmr = 2.0, 0.002, ""
    gpu = has_nvidia_gpu()
    ctx.log(f"GROMACS {ver} on {'an NVIDIA GPU' if gpu else 'the CPU'} ({gmx_threads()} threads): "
            f"pdb2gmx with {ff} / {water}")
    if ctx.params.get("protonation") == "keep":
        # pdb2gmx needs hydrogen names from its own .rtp files, and a file prepared elsewhere rarely
        # uses them, so GROMACS rebuilds hydrogens whatever the choice. Say so rather than pretend.
        ctx.log("GROMACS rebuilds hydrogens with pdb2gmx, so the ones in the file are replaced. "
                "Choose OpenMM to keep your own protonation.")
    gmx(ctx, ["pdb2gmx", "-f", "protein.pdb", "-o", "processed.gro", "-p", "topol.top", "-ff", ff,
              "-water", water, "-ignh"])
    start = "processed.gro"
    if has_ligand:
        if lig_sdf is None:
            raise ValueError("Protein-ligand jobs need a ligand file")
        parametrize_ligand(ctx, lig_sdf)
        with open(ctx.path("gmx", "complex.gro"), "w") as f:
            f.write(merge_gro(open(ctx.path("gmx", "processed.gro")).read(), open(ctx.path("gmx", "LIG.gro")).read()))
        with open(ctx.path("gmx", "topol.top")) as f:
            top = f.read()
        with open(ctx.path("gmx", "topol.top"), "w") as f:
            f.write(add_ligand_to_topology(top))
        start = "complex.gro"
    gmx(ctx, ["editconf", "-f", start, "-o", "box.gro", "-c", "-d", str(p["padding_nm"]), "-bt", "dodecahedron"])
    gmx(ctx, ["solvate", "-cp", "box.gro", "-cs", box, "-o", "solv.gro", "-p", "topol.top"])
    write_mdp(ctx, "ions.mdp", "integrator = steep\nnsteps = 0\n")
    gmx(ctx, ["grompp", "-f", "ions.mdp", "-c", "solv.gro", "-p", "topol.top", "-o", "ions.tpr", "-maxwarn", "1"])
    gmx(ctx, ["genion", "-s", "ions.tpr", "-o", "ions.gro", "-p", "topol.top", "-pname", "NA", "-nname", "CL",
              "-neutral", "-conc", str(p["ionic_strength_M"])], stdin="SOL\n")
    atoms = read_gro_residues(ctx.path("gmx", "ions.gro"))
    write_index(atoms, ctx.path("gmx", "index.ndx"))
    n_atoms = len(atoms)
    ctx.log(f"Solvated in a dodecahedron box, {p['padding_nm']} nm padding, {p['ionic_strength_M']} M NaCl")
    ctx.log(f"System: {n_atoms} atoms")
    if n_atoms > int(p.get("max_atoms", 250000)):
        raise ValueError(f"System has {n_atoms} atoms after solvation; the limit is {p['max_atoms']}.")
    progress("prepare", 1.0, None, f"atoms={n_atoms}")
    shutil.copy(ctx.path("gmx", "ions.gro"), ctx.path("results", "system_start.gro"))

    # ---- minimize
    progress("minimize", 0.0)
    write_mdp(ctx, "em.mdp", f"integrator = steep\nemtol = 1000.0\nemstep = 0.01\nnsteps = {int(p['min_steps'])}\n")
    gmx(ctx, ["grompp", "-f", "em.mdp", "-c", "ions.gro", "-p", "topol.top", "-o", "em.tpr"])
    ctx.log(f"Energy minimization (steepest descent, max {p['min_steps']} steps)")
    mdrun(ctx, "minimize", "em", int(p["min_steps"]), dt_fs, dynamics=False)
    if progress("minimize", 1.0):
        raise Cancelled()

    steps_per_ns = int(round(1e6 / dt_fs))
    eq_half = max(1, int(p["equil_ns"] * steps_per_ns) // 2)
    thermo = f"tcoupl = V-rescale\ntc-grps = System\ntau-t = 0.1\nref-t = {T}\n"
    nst_eq = max(50, min(500, eq_half // 10))
    # ---- NVT
    write_mdp(ctx, "nvt.mdp", f"define = -DPOSRES\nintegrator = md\nnsteps = {eq_half}\ndt = {dt_ps}\n{hmr}"
                              f"constraints = h-bonds\nconstraint-algorithm = lincs\ncontinuation = no\n"
                              f"gen-vel = yes\ngen-temp = {T}\ngen-seed = {seed}\n{thermo}pcoupl = no\n"
                              f"nstenergy = {nst_eq}\nnstlog = {nst_eq}\nnstcalcenergy = {math.gcd(nst_eq, 100)}\n")
    gmx(ctx, ["grompp", "-f", "nvt.mdp", "-c", "em.gro", "-r", "em.gro", "-p", "topol.top", "-o", "nvt.tpr",
              "-maxwarn", "1"])
    ctx.log(f"Random seed {seed}")
    ctx.log(f"NVT equilibration {eq_half / steps_per_ns:.3f} ns with position restraints")
    mdrun(ctx, "nvt", "nvt", eq_half, dt_fs)
    # ---- NPT
    write_mdp(ctx, "npt.mdp", f"define = -DPOSRES\nintegrator = md\nnsteps = {eq_half}\ndt = {dt_ps}\n{hmr}"
                              f"constraints = h-bonds\nconstraint-algorithm = lincs\ncontinuation = yes\n"
                              f"gen-vel = no\n{thermo}pcoupl = C-rescale\npcoupltype = isotropic\ntau-p = 2.0\n"
                              f"ref-p = {P}\ncompressibility = 4.5e-5\nrefcoord-scaling = com\n"
                              f"nstenergy = {nst_eq}\nnstlog = {nst_eq}\nnstcalcenergy = {math.gcd(nst_eq, 100)}\n")
    gmx(ctx, ["grompp", "-f", "npt.mdp", "-c", "nvt.gro", "-r", "nvt.gro", "-t", "nvt.cpt", "-p", "topol.top",
              "-o", "npt.tpr", "-maxwarn", "1"])
    ctx.log(f"NPT equilibration {eq_half / steps_per_ns:.3f} ns with position restraints")
    mdrun(ctx, "npt", "npt", eq_half, dt_fs)

    # ---- production
    prod_steps = int(p["prod_ns"] * steps_per_ns)
    save_every = max(1, int(round(p["save_ps"] / dt_ps)))
    log_every = max(100, save_every)
    write_mdp(ctx, "md.mdp", f"integrator = md\nnsteps = {prod_steps}\ndt = {dt_ps}\n{hmr}"
                             f"constraints = h-bonds\nconstraint-algorithm = lincs\ncontinuation = yes\n"
                             f"gen-vel = no\n{thermo}pcoupl = C-rescale\npcoupltype = isotropic\ntau-p = 2.0\n"
                             f"ref-p = {P}\ncompressibility = 4.5e-5\n"
                             f"nstxout-compressed = {save_every}\ncompressed-x-grps = Solute\n"
                             f"nstenergy = {log_every}\nnstlog = {log_every}\n"
                             f"nstcalcenergy = {math.gcd(log_every, 100)}\n")
    gmx(ctx, ["grompp", "-f", "md.mdp", "-c", "npt.gro", "-t", "npt.cpt", "-p", "topol.top", "-n", "index.ndx",
              "-o", "md.tpr"])
    ctx.log(f"Production {p['prod_ns']} ns ({prod_steps} steps, {dt_fs} fs, frame every {p['save_ps']} ps)")
    t_prod = time.time()
    ns_day = mdrun(ctx, "production", "md", prod_steps, dt_fs)
    if not ns_day:
        ns_day = p["prod_ns"] / max(time.time() - t_prod, 1e-6) * 86400

    # ---- export in the shared results layout
    res = ctx.path("results")
    # A run input and an index for the solute alone, numbered like the saved frames.
    gmx(ctx, ["convert-tpr", "-s", "md.tpr", "-n", "index.ndx", "-o", "solute.tpr"], stdin="Solute\n")
    solute_atoms = [(i + 1, r) for i, (_, r) in enumerate(a for a in atoms if a[1].upper() not in SOLVENT_RESIDUES)]
    groups = write_index(solute_atoms, ctx.path("gmx", "solute.ndx"))
    with open(ctx.path("gmx", "topol_solute.top"), "w") as f:
        f.write(solute_topology(open(ctx.path("gmx", "topol.top")).read()))
    gmx(ctx, ["trjconv", "-s", "solute.tpr", "-f", "md.xtc", "-n", "solute.ndx",
              "-o", os.path.join(res, "trajectory_solute.xtc"), "-pbc", "mol", "-center", "-ur", "compact"],
        stdin="Protein\nSolute\n")
    gmx(ctx, ["trjconv", "-s", "solute.tpr", "-f", os.path.join(res, "trajectory_solute.xtc"), "-n", "solute.ndx",
              "-o", os.path.join(res, "topology_solute.pdb"), "-dump", "0"], stdin="Solute\n")
    if has_ligand:
        tp = os.path.join(res, "topology_solute.pdb")
        els = ligand_elements(open(ctx.path("gmx", "LIG.itp")).read())
        with open(tp) as f:
            text = f.read()
        with open(tp, "w") as f:
            f.write(set_pdb_elements(text, "LIG", els))
    gmx(ctx, ["editconf", "-f", "md.gro", "-o", os.path.join(res, "final_system.pdb")])
    terms = ["Potential", "Total-Energy", "Temperature", "Volume", "Density"]
    gmx(ctx, ["energy", "-f", "md.edr", "-o", "energy.xvg"], stdin="\n".join(terms) + "\n0\n")
    rows = [l.split() for l in open(ctx.path("gmx", "energy.xvg")) if l.strip() and l[0] not in "#@"]
    with open(os.path.join(res, "production_log.csv"), "w") as f:
        f.write('#"Time (ps)","Potential Energy (kJ/mole)","Total Energy (kJ/mole)","Temperature (K)",'
                '"Box Volume (nm^3)","Density (g/mL)"\n')
        for r in rows:
            t, pot, tot, temp, vol, dens = (float(x) for x in r[:6])
            f.write(f"{t},{pot},{tot},{temp},{vol},{dens / 1000.0}\n")
    for fn in ("md.tpr", "topol.top", "md.mdp", "md.log"):
        shutil.copy(ctx.path("gmx", fn), os.path.join(res, f"gromacs_{fn}"))
    if has_ligand:
        for fn in ("LIG.itp", "LIG_atomtypes.itp", "posre_LIG.itp"):
            shutil.copy(ctx.path("gmx", fn), os.path.join(res, f"gromacs_{fn}"))
    ctx.log(f"Production finished at {ns_day:.1f} ns/day")

    # ---- analysis
    progress("analysis", 0.0)
    if has_ligand:
        n_frames = prod_steps // save_every + 1
        try:
            run_gmx_mmpbsa(ctx, n_frames, groups, T, float(p["ionic_strength_M"]), int(p["mmpbsa_frames"]))
        except Exception as e:  # never lose a finished trajectory over an optional estimate
            ctx.log(f"MM-GBSA skipped: {type(e).__name__}: {e}")
    from analysis import analyse
    summary = analyse(res, has_ligand=has_ligand, log=ctx.log)
    summary.update({"atoms_total": n_atoms, "engine": "GROMACS", "gromacs": ver,
                    "platform": "GROMACS mdrun (GPU)" if gpu else "GROMACS mdrun (CPU)",
                    "ns_per_day": round(ns_day, 1), "wall_time_h": round((time.time() - t_start) / 3600, 3),
                    "seed": seed, "params": p})
    if has_ligand:
        summary["ligand_ff"] = "GAFF2 + AM1-BCC (ACPYPE)"
    try:
        from versions import software_versions
        summary["versions"] = software_versions()
    except Exception as e:  # a missing version never stops a run
        ctx.log(f"Software versions not recorded: {e}")
    with open(os.path.join(res, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    progress("analysis", 1.0)
    return summary
