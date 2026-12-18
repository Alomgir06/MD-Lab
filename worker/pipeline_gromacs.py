"""MD Lab simulation pipeline (GROMACS).

Same stages and the same results folder as the OpenMM pipeline, so the analysis step and the
website treat both engines alike:
  pdb2gmx -> editconf -> solvate -> genion -> EM (steepest descent) -> NVT (position restraints)
  -> NPT (position restraints, C-rescale) -> production (NPT) -> trjconv / energy -> analysis

Needs the `gmx` binary (GROMACS 2022 or newer) on PATH. Uses the GPU automatically when the
GROMACS build supports it. Protein-only for now; protein-ligand jobs run with OpenMM.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

from pipeline import Cancelled, Ctx, prepare_protein

GMX = os.environ.get("MDLAB_GMX", "gmx")

# key: (pdb2gmx force field, {water: (pdb2gmx water, solvent box)})
FORCEFIELDS = {
    "amber99sb-ildn": ("amber99sb-ildn", {"tip3p": ("tip3p", "spc216.gro"), "spce": ("spce", "spc216.gro"),
                                          "tip4p": ("tip4p", "tip4p.gro")}),
    "charmm27": ("charmm27", {"tip3p": ("tip3p", "spc216.gro"), "tip4p": ("tip4p", "tip4p.gro")}),
    "amber03": ("amber03", {"tip3p": ("tip3p", "spc216.gro"), "spce": ("spce", "spc216.gro")}),
    "oplsaa": ("oplsaa", {"tip4p": ("tip4p", "tip4p.gro"), "spce": ("spce", "spc216.gro"),
                          "tip3p": ("tip3p", "spc216.gro")}),
}

DEFAULTS = {
    "system_type": "protein", "forcefield": "amber99sb-ildn", "water": "tip3p", "padding_nm": 1.0,
    "ionic_strength_M": 0.15, "temperature_K": 300.0, "pressure_bar": 1.0, "timestep_fs": 2.0,
    "min_steps": 5000, "equil_ns": 0.2, "prod_ns": 10.0, "save_ps": 10.0, "ph": 7.0, "seed": 0,
}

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


def mdrun(ctx: Ctx, stage: str, deffnm: str, nsteps: int, dt_fs: float):
    """Run mdrun in the background, report progress from the log, stop on cancel."""
    log = ctx.path("gmx", f"{deffnm}.log")
    threads = os.environ.get("MDLAB_GMX_THREADS")
    cmd = [GMX, "-quiet", "-nobackup", "mdrun", "-deffnm", deffnm]
    if threads:
        cmd += ["-nt", threads]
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
    if proc.returncode != 0:
        raise RuntimeError(f"gmx mdrun ({stage}) failed:\n{out[-2500:]}")
    perf = re.findall(r"Performance:\s+([\d.]+)", open(log, errors="ignore").read()) if os.path.exists(log) else []
    return float(perf[-1]) if perf else None


def run(workdir: str, params: dict, progress, platform_name=None):
    p = {**DEFAULTS, **(params or {})}
    if p["system_type"] != "protein":
        raise ValueError("The GROMACS engine runs protein-only systems for now. Choose OpenMM for protein-ligand.")
    if p["forcefield"] not in FORCEFIELDS:
        raise ValueError(f"Unknown GROMACS force field {p['forcefield']}")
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
    inp, _ = prepare_inputs(ctx.path("input"), ctx.log)
    prepare_protein(ctx, inp)  # PDBFixer: fill gaps and missing atoms; pdb2gmx rebuilds hydrogens
    shutil.copy(ctx.path("protein_fixed.pdb"), ctx.path("gmx", "protein.pdb"))
    ver = gmx(ctx, ["--version"]).split("GROMACS version:")[-1].split("\n")[0].strip()
    year = int(re.match(r"(\d{4})", ver).group(1)) if re.match(r"\d{4}", ver) else 0
    if dt_fs > 2.5 and year < 2024:
        # mass-repartition-factor (hydrogen mass repartitioning) needs GROMACS 2024 or newer.
        ctx.log(f"GROMACS {ver} has no hydrogen mass repartitioning; using a 2 fs time step instead of {dt_fs} fs")
        dt_fs, dt_ps, hmr = 2.0, 0.002, ""
    ctx.log(f"GROMACS {ver}: pdb2gmx with {ff} / {water}")
    gmx(ctx, ["pdb2gmx", "-f", "protein.pdb", "-o", "processed.gro", "-p", "topol.top", "-ff", ff,
              "-water", water, "-ignh"])
    gmx(ctx, ["editconf", "-f", "processed.gro", "-o", "box.gro", "-c", "-d", str(p["padding_nm"]), "-bt",
              "dodecahedron"])
    gmx(ctx, ["solvate", "-cp", "box.gro", "-cs", box, "-o", "solv.gro", "-p", "topol.top"])
    write_mdp(ctx, "ions.mdp", "integrator = steep\nnsteps = 0\n")
    gmx(ctx, ["grompp", "-f", "ions.mdp", "-c", "solv.gro", "-p", "topol.top", "-o", "ions.tpr", "-maxwarn", "1"])
    gmx(ctx, ["genion", "-s", "ions.tpr", "-o", "ions.gro", "-p", "topol.top", "-pname", "NA", "-nname", "CL",
              "-neutral", "-conc", str(p["ionic_strength_M"])], stdin="SOL\n")
    n_atoms = int(open(ctx.path("gmx", "ions.gro")).readlines()[1])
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
    mdrun(ctx, "minimize", "em", int(p["min_steps"]), dt_fs)
    if progress("minimize", 1.0):
        raise Cancelled()

    steps_per_ns = int(round(1e6 / dt_fs))
    eq_half = max(1, int(p["equil_ns"] * steps_per_ns) // 2)
    thermo = f"tcoupl = V-rescale\ntc-grps = System\ntau-t = 0.1\nref-t = {T}\n"
    # ---- NVT
    write_mdp(ctx, "nvt.mdp", f"define = -DPOSRES\nintegrator = md\nnsteps = {eq_half}\ndt = {dt_ps}\n{hmr}"
                              f"constraints = h-bonds\nconstraint-algorithm = lincs\ncontinuation = no\n"
                              f"gen-vel = yes\ngen-temp = {T}\ngen-seed = {seed}\n{thermo}pcoupl = no\n"
                              f"nstenergy = 500\nnstlog = 500\n")
    gmx(ctx, ["grompp", "-f", "nvt.mdp", "-c", "em.gro", "-r", "em.gro", "-p", "topol.top", "-o", "nvt.tpr"])
    ctx.log(f"Random seed {seed}")
    ctx.log(f"NVT equilibration {eq_half / steps_per_ns:.3f} ns with position restraints")
    mdrun(ctx, "nvt", "nvt", eq_half, dt_fs)
    # ---- NPT
    write_mdp(ctx, "npt.mdp", f"define = -DPOSRES\nintegrator = md\nnsteps = {eq_half}\ndt = {dt_ps}\n{hmr}"
                              f"constraints = h-bonds\nconstraint-algorithm = lincs\ncontinuation = yes\n"
                              f"gen-vel = no\n{thermo}pcoupl = C-rescale\npcoupltype = isotropic\ntau-p = 2.0\n"
                              f"ref-p = {P}\ncompressibility = 4.5e-5\nrefcoord-scaling = com\n"
                              f"nstenergy = 500\nnstlog = 500\n")
    gmx(ctx, ["grompp", "-f", "npt.mdp", "-c", "nvt.gro", "-r", "nvt.gro", "-t", "nvt.cpt", "-p", "topol.top",
              "-o", "npt.tpr"])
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
                             f"nstxout-compressed = {save_every}\ncompressed-x-grps = Protein\n"
                             f"nstenergy = {log_every}\nnstlog = {log_every}\nnstcalcenergy = 100\n")
    gmx(ctx, ["grompp", "-f", "md.mdp", "-c", "npt.gro", "-t", "npt.cpt", "-p", "topol.top", "-o", "md.tpr"])
    ctx.log(f"Production {p['prod_ns']} ns ({prod_steps} steps, {dt_fs} fs, frame every {p['save_ps']} ps)")
    t_prod = time.time()
    ns_day = mdrun(ctx, "production", "md", prod_steps, dt_fs)
    if not ns_day:
        ns_day = p["prod_ns"] / max(time.time() - t_prod, 1e-6) * 86400

    # ---- export in the shared results layout
    res = ctx.path("results")
    gmx(ctx, ["trjconv", "-s", "md.tpr", "-f", "md.xtc", "-o", os.path.join(res, "trajectory_solute.xtc"),
              "-pbc", "mol", "-center"], stdin="Protein\nProtein\n")
    gmx(ctx, ["trjconv", "-s", "md.tpr", "-f", os.path.join(res, "trajectory_solute.xtc"),
              "-o", os.path.join(res, "topology_solute.pdb"), "-dump", "0"], stdin="Protein\n")
    gmx(ctx, ["editconf", "-f", "md.gro", "-o", os.path.join(res, "final_system.pdb")])
    terms = ["Potential", "Total-Energy", "Temperature", "Volume", "Density"]
    gmx(ctx, ["energy", "-f", "md.edr", "-o", "energy.xvg"], stdin="\n".join(terms) + "\n0\n")
    rows = [l.split() for l in open(ctx.path("gmx", "energy.xvg")) if l and l[0] not in "#@"]
    with open(os.path.join(res, "production_log.csv"), "w") as f:
        f.write('#"Time (ps)","Potential Energy (kJ/mole)","Total Energy (kJ/mole)","Temperature (K)",'
                '"Box Volume (nm^3)","Density (g/mL)"\n')
        for r in rows:
            t, pot, tot, temp, vol, dens = (float(x) for x in r[:6])
            f.write(f"{t},{pot},{tot},{temp},{vol},{dens / 1000.0}\n")
    for fn in ("md.tpr", "topol.top", "md.mdp", "md.log"):
        shutil.copy(ctx.path("gmx", fn), os.path.join(res, f"gromacs_{fn}"))
    ctx.log(f"Production finished at {ns_day:.1f} ns/day")

    # ---- analysis
    progress("analysis", 0.0)
    from analysis import analyse
    summary = analyse(res, has_ligand=False, log=ctx.log)
    summary.update({"atoms_total": n_atoms, "engine": "GROMACS", "gromacs": ver, "platform": "GROMACS mdrun",
                    "ns_per_day": round(ns_day, 1), "wall_time_h": round((time.time() - t_start) / 3600, 3),
                    "seed": seed, "params": p})
    with open(os.path.join(res, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    progress("analysis", 1.0)
    return summary
