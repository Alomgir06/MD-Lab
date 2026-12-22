"""MD Lab simulation pipeline (OpenMM).

Stages: prepare -> minimize -> NVT (restrained) -> NPT (restrained) -> production -> analysis.
Works on any OpenMM platform (CUDA > OpenCL > CPU). Protein-ligand systems need
openmmforcefields + openff-toolkit (installed by worker/environment.yml).
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass

import openmm as mm
import openmm.app as app
import openmm.unit as u

# ----------------------------------------------------------------------------
# Options exposed to users (keep in sync with server/app.py FORM_CHOICES)
# ----------------------------------------------------------------------------
FORCEFIELDS = {
    # key: (protein xml, {water: water xml})
    "amber14": ("amber14-all.xml", {
        "tip3p": "amber14/tip3p.xml", "tip3pfb": "amber14/tip3pfb.xml",
        "opc": "amber14/opc.xml", "spce": "amber14/spce.xml"}),
    "amber19": ("amber19-all.xml", {
        "tip3p": "amber19/tip3p.xml", "opc": "amber19/opc.xml",
        "tip3pfb": "amber19/tip3pfb.xml", "spce": "amber19/spce.xml"}),
    "charmm36": ("charmm36.xml", {
        "tip3p": "charmm36/water.xml", "spce": "charmm36/spce.xml"}),
}
WATER_MODEL_FOR_MODELLER = {"tip3p": "tip3p", "tip3pfb": "tip3p", "spce": "spce", "opc": "tip4pew"}
# Modeller has no 'opc' box; tip4pew box is the standard 4-site template OpenMM uses for OPC.

DEFAULTS = {
    "system_type": "protein",       # protein | protein_ligand
    "forcefield": "amber14",
    "water": "tip3p",
    "padding_nm": 1.0,
    "ionic_strength_M": 0.15,
    "temperature_K": 300.0,
    "pressure_bar": 1.0,
    "timestep_fs": 2.0,             # 4 fs uses hydrogen mass repartitioning
    "min_steps": 5000,
    "equil_ns": 0.2,
    "prod_ns": 10.0,
    "save_ps": 10.0,
    "restraint_k": 10.0,            # kcal/mol/A^2 on solute heavy atoms during equilibration
    "ph": 7.0,
    "protonation": "ph",
    "seed": 0,                      # 0 = random
    "ligand_ff": "openff-2.1.0",    # or gaff-2.11
}


class Cancelled(Exception):
    pass


@dataclass
class Ctx:
    workdir: str
    params: dict
    progress: callable  # progress(stage, fraction_0_1, ns_per_day=None, msg=None) -> bool cancel
    platform_name: str | None = None

    def path(self, *p):
        return os.path.join(self.workdir, *p)

    def log(self, msg):
        line = time.strftime("%H:%M:%S ") + msg
        print(line, flush=True)
        with open(self.path("log.txt"), "a") as f:
            f.write(line + "\n")


def pick_platform(preferred: str | None = None):
    names = [mm.Platform.getPlatform(i).getName() for i in range(mm.Platform.getNumPlatforms())]
    order = [preferred] if preferred else []
    order += ["CUDA", "HIP", "OpenCL", "CPU"]
    for n in order:
        if n and n in names:
            plat = mm.Platform.getPlatformByName(n)
            props = {"Precision": "mixed"} if n in ("CUDA", "HIP", "OpenCL") else {}
            return plat, props
    return mm.Platform.getPlatformByName("Reference"), {}


# ----------------------------------------------------------------------------
# Preparation
# ----------------------------------------------------------------------------
def prepare_protein(ctx: Ctx, pdb_path: str):
    from pdbfixer import PDBFixer

    p = ctx.params
    ctx.log("Cleaning structure with PDBFixer (removing heterogens and waters, adding missing atoms and hydrogens)")
    fixer = PDBFixer(filename=pdb_path)
    fixer.removeHeterogens(keepWater=False)
    fixer.findMissingResidues()
    # Only fill short internal gaps; do not build long missing termini.
    chains = list(fixer.topology.chains())
    keep = {}
    for (ci, ri), residues in fixer.missingResidues.items():
        nres = len(list(chains[ci].residues()))
        internal = 0 < ri < nres
        if internal and len(residues) <= 10:
            keep[(ci, ri)] = residues
    fixer.missingResidues = keep
    fixer.findNonstandardResidues()
    fixer.replaceNonstandardResidues()
    fixer.findMissingAtoms()
    fixer.addMissingAtoms()
    # "keep" leaves the hydrogens the user prepared (H++, PDB2PQR, Maestro) alone. A file with no
    # hydrogens would leave the force field with nothing to match, so fall back to adding them.
    own_h = sum(1 for a in fixer.topology.atoms() if a.element is not None and a.element.symbol == "H")
    if p.get("protonation") == "keep" and own_h >= fixer.topology.getNumResidues():
        ctx.log(f"Keeping the {own_h} hydrogens already in the file")
    else:
        if p.get("protonation") == "keep":
            ctx.log(f"The file has no hydrogens to keep, so they were added at pH {p['ph']:g}")
        fixer.addMissingHydrogens(p["ph"])
    with open(ctx.path("protein_fixed.pdb"), "w") as f:
        app.PDBFile.writeFile(fixer.topology, fixer.positions, f, keepIds=True)
    ctx.log(f"Protein: {fixer.topology.getNumResidues()} residues, {fixer.topology.getNumAtoms()} atoms after fixing")
    return fixer.topology, fixer.positions


def build_forcefield(ctx: Ctx, ligand_mol=None):
    p = ctx.params
    prot_xml, waters = FORCEFIELDS[p["forcefield"]]
    if p["water"] not in waters:
        raise ValueError(f"Water model {p['water']} is not available with {p['forcefield']}")
    ff = app.ForceField(prot_xml, waters[p["water"]])
    if ligand_mol is not None:
        try:
            from openmmforcefields.generators import GAFFTemplateGenerator, SMIRNOFFTemplateGenerator
        except ImportError as e:  # pragma: no cover - depends on worker env
            raise RuntimeError("Protein-ligand jobs need openmmforcefields and openff-toolkit on the worker "
                               "(see worker/environment.yml)") from e
        if p["ligand_ff"].startswith("gaff"):
            gen = GAFFTemplateGenerator(molecules=[ligand_mol], forcefield=p["ligand_ff"])
        else:
            gen = SMIRNOFFTemplateGenerator(molecules=[ligand_mol], forcefield=p["ligand_ff"])
        ff.registerTemplateGenerator(gen.generator)
    return ff


def load_ligand(ctx: Ctx, sdf_path: str):
    from openff.toolkit import Molecule

    mol = Molecule.from_file(sdf_path, allow_undefined_stereo=True)
    if isinstance(mol, list):
        mol = mol[0]
    if not any(a.atomic_number == 1 for a in mol.atoms):
        raise ValueError("Ligand SDF must contain explicit hydrogens (protonate it first, e.g. with Open Babel or Avogadro)")
    ctx.log(f"Ligand: {mol.n_atoms} atoms, formal charge {mol.total_charge}")
    top = mol.to_topology().to_openmm()
    for r in top.residues():
        r.name = "LIG"
    pos = mol.conformers[0].to_openmm()
    return mol, top, pos


def run_mmgbsa(ctx: Ctx, ligand_mol, max_frames: int = 100):
    """Single-trajectory MM-GBSA (GBn2 implicit solvent, no entropy) on up to `max_frames` frames.

    dG_bind = E(complex) - E(receptor) - E(ligand), each in implicit solvent, from the same frames.
    Written to results/mmgbsa.csv for the analysis step to plot.
    """
    import mdtraj as md
    import numpy as np

    p = ctx.params
    if p["forcefield"] not in ("amber14", "amber19"):
        ctx.log("MM-GBSA skipped: available with the AMBER force fields only")
        return
    res = ctx.path("results")
    traj = md.load(os.path.join(res, "trajectory_solute.xtc"), top=os.path.join(res, "topology_solute.pdb"))
    mols = traj.topology.find_molecules()
    anchors = [m for m in mols if any(a.residue.is_protein for a in m)][:1]
    traj.image_molecules(inplace=True, anchor_molecules=anchors, other_molecules=[m for m in mols if m not in anchors])
    traj = traj[::max(1, traj.n_frames // max_frames)]

    pdb = app.PDBFile(os.path.join(res, "topology_solute.pdb"))
    ff = app.ForceField(FORCEFIELDS[p["forcefield"]][0], "implicit/gbn2.xml")
    from openmmforcefields.generators import GAFFTemplateGenerator, SMIRNOFFTemplateGenerator
    gen = (GAFFTemplateGenerator(molecules=[ligand_mol], forcefield=p["ligand_ff"]) if p["ligand_ff"].startswith("gaff")
           else SMIRNOFFTemplateGenerator(molecules=[ligand_mol], forcefield=p["ligand_ff"]))
    ff.registerTemplateGenerator(gen.generator)
    plat = mm.Platform.getPlatformByName("CPU") if ctx.platform_name in (None, "CPU") else pick_platform(ctx.platform_name)[0]

    def part(keep_ligand: bool, keep_protein: bool):
        m = app.Modeller(pdb.topology, pdb.positions)
        m.delete([r for r in m.topology.residues() if not (keep_ligand if r.name == "LIG" else keep_protein)])
        idx = [a.index for a in pdb.topology.atoms() if (keep_ligand if a.residue.name == "LIG" else keep_protein)]
        system = ff.createSystem(m.topology, nonbondedMethod=app.NoCutoff, constraints=None)
        return mm.Context(system, mm.VerletIntegrator(0.001), plat), idx

    parts = {"complex": part(True, True), "receptor": part(False, True), "ligand": part(True, False)}
    rows = []
    for i in range(traj.n_frames):
        e = {}
        for name, (context, idx) in parts.items():
            context.setPositions(traj.xyz[i, idx])
            e[name] = context.getState(getEnergy=True).getPotentialEnergy().value_in_unit(u.kilojoule_per_mole)
        rows.append((traj.time[i] / 1000.0, e["complex"], e["receptor"], e["ligand"],
                     e["complex"] - e["receptor"] - e["ligand"]))
    with open(os.path.join(res, "mmgbsa.csv"), "w") as f:
        f.write("time_ns,E_complex_kJmol,E_receptor_kJmol,E_ligand_kJmol,dG_bind_kJmol\n")
        for r in rows:
            f.write(",".join(f"{v:.4f}" for v in r) + "\n")
    dg = np.array([r[4] for r in rows])
    ctx.log(f"MM-GBSA on {len(rows)} frames: {dg.mean():.1f} +/- {dg.std():.1f} kJ/mol")
    try:
        residue_interaction_energies(ctx, parts["complex"][0].getSystem(), pdb.topology, traj)
    except Exception as e:
        ctx.log(f"Per-residue energies skipped: {e}")


def residue_interaction_energies(ctx: Ctx, system, topology, traj):
    """Which residues hold the ligand, and how strongly, in kJ/mol.

    For every protein residue this sums the Coulomb and Lennard-Jones energy between its atoms
    and the ligand's, straight from the force field, and averages over the frames. It is a
    gas-phase interaction energy, not a split of the binding free energy: water screening and
    entropy are left out, so read it as a ranking of the pocket, not as per-residue affinities.
    """
    import numpy as np

    nb = next((system.getForce(i) for i in range(system.getNumForces())
               if isinstance(system.getForce(i), mm.NonbondedForce)), None)
    if nb is None:
        ctx.log("Per-residue energies skipped: no nonbonded force")
        return
    atoms = list(topology.atoms())
    q = np.empty(len(atoms))
    sig = np.empty(len(atoms))
    eps = np.empty(len(atoms))
    for i in range(len(atoms)):
        c, s_, e_ = nb.getParticleParameters(i)
        q[i] = c.value_in_unit(u.elementary_charge)
        sig[i] = s_.value_in_unit(u.nanometer)
        eps[i] = e_.value_in_unit(u.kilojoule_per_mole)

    lig = np.array([a.index for a in atoms if a.residue.name == "LIG"], dtype=int)
    if not len(lig):
        return
    residues = [r for r in topology.residues() if r.name != "LIG" and any(a.element is not None for a in r.atoms())]
    if not residues:
        return
    ONE_4PI_EPS0 = 138.935456  # kJ nm / (mol e^2)
    ql, sl, el = q[lig], sig[lig], eps[lig]

    totals = {r.index: [] for r in residues}
    for f in range(traj.n_frames):
        xyz = traj.xyz[f]
        pl = xyz[lig]
        for r in residues:
            idx = np.array([a.index for a in r.atoms()], dtype=int)
            d = np.linalg.norm(xyz[idx][:, None, :] - pl[None, :, :], axis=-1)
            np.clip(d, 1e-3, None, out=d)
            coul = ONE_4PI_EPS0 * np.outer(q[idx], ql) / d
            s_ij = (sig[idx][:, None] + sl[None, :]) / 2.0
            e_ij = np.sqrt(np.outer(eps[idx], el))
            sr6 = (s_ij / d) ** 6
            lj = 4.0 * e_ij * (sr6 * sr6 - sr6)
            totals[r.index].append(float(coul.sum() + lj.sum()))

    rows = []
    for r in residues:
        v = np.array(totals[r.index])
        if not len(v) or abs(v.mean()) < 0.05:
            continue
        rows.append((f"{r.name}{r.id}", float(v.mean()), float(v.std())))
    rows.sort(key=lambda t: t[1])
    with open(os.path.join(ctx.path("results"), "residue_energy.csv"), "w") as f:
        f.write("residue,mean_kJmol,sd_kJmol\n")
        for name, m, sd in rows:
            f.write(f"{name},{m:.3f},{sd:.3f}\n")
    ctx.log(f"Per-residue interaction energies for {len(rows)} residues")


# ----------------------------------------------------------------------------
# Simulation helpers
# ----------------------------------------------------------------------------
class ProgressReporter:
    """Calls ctx.progress every `interval` steps; raises Cancelled when asked."""

    def __init__(self, ctx, stage, total_steps, interval, dt_fs, start_step):
        self.ctx, self.stage, self.total, self.interval = ctx, stage, total_steps, interval
        self.dt_fs, self.start_step = dt_fs, start_step
        self.t0 = time.time()

    def describeNextReport(self, simulation):
        steps = self.interval - simulation.currentStep % self.interval
        return {"steps": steps, "periodic": None, "include": []}

    def report(self, simulation, state):
        done = simulation.currentStep - self.start_step
        el = max(time.time() - self.t0, 1e-6)
        ns_day = done * self.dt_fs * 1e-6 / el * 86400
        if self.ctx.progress(self.stage, min(done / self.total, 1.0), ns_day):
            raise Cancelled()


def add_restraints(system, positions, atom_indices, k_kcal):
    force = mm.CustomExternalForce("k_rest*periodicdistance(x, y, z, x0, y0, z0)^2")
    force.addGlobalParameter("k_rest", k_kcal * 418.4)  # kcal/mol/A^2 -> kJ/mol/nm^2
    for n in ("x0", "y0", "z0"):
        force.addPerParticleParameter(n)
    for i in atom_indices:
        x = positions[i].value_in_unit(u.nanometer)
        force.addParticle(i, [x[0], x[1], x[2]])
    system.addForce(force)


def run_steps(ctx, sim, stage, n_steps, dt_fs, chunk=None):
    if n_steps <= 0:
        return
    interval = max(50, min(5000, n_steps // 100 or 50))
    rep = ProgressReporter(ctx, stage, n_steps, interval, dt_fs, sim.currentStep)
    sim.reporters.append(rep)
    try:
        sim.step(n_steps)
    finally:
        sim.reporters.remove(rep)


# ----------------------------------------------------------------------------
# Main entry
# ----------------------------------------------------------------------------
def run(workdir: str, params: dict, progress, platform_name=None):
    p = {**DEFAULTS, **(params or {})}
    ctx = Ctx(workdir=workdir, params=p, progress=progress, platform_name=platform_name)
    os.makedirs(ctx.path("results"), exist_ok=True)
    t_start = time.time()

    # ---- prepare
    progress("prepare", 0.0)
    from convert import prepare_inputs
    inp, lig_sdf = prepare_inputs(ctx.path("input"), ctx.log)
    top, pos = prepare_protein(ctx, inp)
    modeller = app.Modeller(top, pos)
    ligand_mol = None
    if p["system_type"] == "protein_ligand":
        if lig_sdf is None:
            raise ValueError("Protein-ligand jobs need a ligand file")
        ligand_mol, ltop, lpos = load_ligand(ctx, lig_sdf)
        modeller.add(ltop, lpos)
    ff = build_forcefield(ctx, ligand_mol)
    ctx.log(f"Solvating: {p['water']} box, {p['padding_nm']} nm padding, {p['ionic_strength_M']} M NaCl")
    modeller.addSolvent(ff, model=WATER_MODEL_FOR_MODELLER[p["water"]],
                        padding=p["padding_nm"] * u.nanometer,
                        ionicStrength=p["ionic_strength_M"] * u.molar, neutralize=True)
    n_atoms = modeller.topology.getNumAtoms()
    ctx.log(f"System: {n_atoms} atoms")
    if n_atoms > int(p.get("max_atoms", 250000)):
        raise ValueError(f"System has {n_atoms} atoms after solvation; the limit is {p['max_atoms']}. "
                         "Use a smaller box padding or trim the protein.")
    progress("prepare", 1.0, None, f"atoms={n_atoms}")
    with open(ctx.path("results", "system_start.pdb"), "w") as f:
        app.PDBFile.writeFile(modeller.topology, modeller.positions, f)

    dt_fs = float(p["timestep_fs"])
    hmass = 3.0 * u.amu if dt_fs > 2.5 else None
    system = ff.createSystem(modeller.topology, nonbondedMethod=app.PME,
                             nonbondedCutoff=1.0 * u.nanometer, constraints=app.HBonds,
                             rigidWater=True, hydrogenMass=hmass)
    solvent_names = {"HOH", "WAT", "NA", "CL", "Na+", "Cl-", "SOD", "CLA"}
    solute = [a.index for a in modeller.topology.atoms() if a.residue.name not in solvent_names]
    heavy_solute = [a.index for a in modeller.topology.atoms()
                    if a.residue.name not in solvent_names and a.element is not None and a.element.symbol != "H"]
    add_restraints(system, modeller.positions, heavy_solute, p["restraint_k"])
    T = p["temperature_K"] * u.kelvin
    barostat = mm.MonteCarloBarostat(p["pressure_bar"] * u.bar, T, 25)
    barostat.setForceGroup(1)
    system.addForce(barostat)
    integrator = mm.LangevinMiddleIntegrator(T, 1.0 / u.picosecond, dt_fs * u.femtoseconds)
    seed = int(p["seed"]) or int.from_bytes(os.urandom(3), "little")
    integrator.setRandomNumberSeed(seed)
    ctx.log(f"Random seed {seed}")
    platform, props = pick_platform(platform_name)
    ctx.log(f"OpenMM {mm.__version__} on platform {platform.getName()}")
    sim = app.Simulation(modeller.topology, system, integrator, platform, props)
    sim.context.setPositions(modeller.positions)

    # ---- minimize
    progress("minimize", 0.0)
    ctx.log(f"Energy minimization (max {p['min_steps']} steps)")
    e0 = sim.context.getState(getEnergy=True).getPotentialEnergy()
    sim.minimizeEnergy(maxIterations=int(p["min_steps"]))
    e1 = sim.context.getState(getEnergy=True).getPotentialEnergy()
    ctx.log(f"Potential energy {e0.value_in_unit(u.kilojoule_per_mole):.0f} -> {e1.value_in_unit(u.kilojoule_per_mole):.0f} kJ/mol")
    if progress("minimize", 1.0):
        raise Cancelled()

    steps_per_ns = int(round(1e6 / dt_fs))
    eq_steps = int(p["equil_ns"] * steps_per_ns)
    # ---- NVT: barostat off, restraints on
    sim.context.setVelocitiesToTemperature(T, seed)
    barostat.setFrequency(0)  # 0 disables the barostat (NVT)
    sim.context.reinitialize(preserveState=True)
    ctx.log(f"NVT equilibration {p['equil_ns']/2:.3f} ns with solute restraints")
    run_steps(ctx, sim, "nvt", eq_steps // 2, dt_fs)

    # ---- NPT: barostat on, restraints tapered
    barostat.setFrequency(25)
    sim.context.reinitialize(preserveState=True)
    ctx.log(f"NPT equilibration {p['equil_ns']/2:.3f} ns, restraints tapered to zero")
    npt_steps = eq_steps - eq_steps // 2
    for i, frac in enumerate([1.0, 0.5, 0.1, 0.0]):
        sim.context.setParameter("k_rest", p["restraint_k"] * 418.4 * frac)
        run_steps(ctx, sim, "npt", npt_steps // 4, dt_fs)
    sim.context.setParameter("k_rest", 0.0)

    # ---- production
    prod_steps = int(p["prod_ns"] * steps_per_ns)
    save_every = max(1, int(round(p["save_ps"] * 1000 / dt_fs)))
    log_every = max(100, save_every)
    sim.currentStep = 0
    sim.context.setTime(0)
    sim.reporters.append(app.XTCReporter(ctx.path("results", "trajectory_solute.xtc"), save_every, atomSubset=solute))
    sim.reporters.append(app.StateDataReporter(ctx.path("results", "production_log.csv"), log_every, step=True,
                                               time=True, potentialEnergy=True, kineticEnergy=True,
                                               totalEnergy=True, temperature=True, volume=True, density=True,
                                               speed=True))
    sim.reporters.append(app.CheckpointReporter(ctx.path("checkpoint.chk"), max(save_every * 100, 50000)))
    ctx.log(f"Production {p['prod_ns']} ns ({prod_steps} steps, {dt_fs} fs, frame every {p['save_ps']} ps)")
    t_prod = time.time()
    run_steps(ctx, sim, "production", prod_steps, dt_fs)
    prod_time = time.time() - t_prod
    ns_day = p["prod_ns"] / max(prod_time, 1e-6) * 86400

    state = sim.context.getState(getPositions=True, enforcePeriodicBox=True)
    with open(ctx.path("results", "final_system.pdb"), "w") as f:
        app.PDBFile.writeFile(sim.topology, state.getPositions(), f)
    # solute-only topology for the trajectory
    sub = app.Modeller(sim.topology, state.getPositions())
    sub.delete([r for r in sim.topology.residues() if r.name in solvent_names])
    with open(ctx.path("results", "topology_solute.pdb"), "w") as f:
        app.PDBFile.writeFile(sub.topology, sub.positions, f)
    ctx.log(f"Production finished at {ns_day:.1f} ns/day")

    # ---- analysis
    progress("analysis", 0.0)
    if ligand_mol is not None:
        try:
            run_mmgbsa(ctx, ligand_mol)
        except Exception as e:  # never lose a finished trajectory over an optional estimate
            ctx.log(f"MM-GBSA skipped: {type(e).__name__}: {e}")
    from analysis import analyse
    summary = analyse(ctx.path("results"), has_ligand=ligand_mol is not None, log=ctx.log)
    summary.update({
        "atoms_total": n_atoms, "platform": platform.getName(), "openmm": mm.__version__,
        "ns_per_day": round(ns_day, 1), "wall_time_h": round((time.time() - t_start) / 3600, 3),
        "seed": seed, "params": p,
    })
    try:
        from versions import software_versions
        summary["versions"] = software_versions()
    except Exception as e:  # a missing version never stops a run
        ctx.log(f"Software versions not recorded: {e}")
    with open(ctx.path("results", "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    progress("analysis", 1.0)
    return summary
