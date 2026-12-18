"""Numerical tests for the analysis the worker runs after a simulation.

    python tests/test_analysis.py

Needs only numpy and matplotlib: MDTraj and OpenMM are replaced by small stand-ins, so this
runs in CI. It checks the maths of the convergence check, the interaction fingerprint and the
per-residue interaction energies against values worked out by hand.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _fake_mdtraj as fake_md  # noqa: E402

sys.modules["mdtraj"] = fake_md
_spec = importlib.util.spec_from_file_location("mdlab_analysis", os.path.join(HERE, "..", "worker", "analysis.py"))
an = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(an)

WORK = tempfile.mkdtemp(prefix="mdlab-analysis-test-")
fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


class Figs:
    """Stands in for analysis.Figs: saves the figure, remembers the caption."""

    def __init__(self, root):
        self.root, self.items, self.log = root, [], print

    def path(self, name):
        return os.path.join(self.root, name)

    def save(self, fig, name, title, group, caption, csv_name=None):
        fig.savefig(self.path(name), dpi=60)
        self.items.append({"file": name, "title": title, "caption": caption})


def ring(centre, normal, r=0.14, k=6, phase=0.0):
    """k points on a circle, for building a flat ring by hand."""
    normal = np.asarray(normal, float)
    normal /= np.linalg.norm(normal)
    e1 = np.cross(normal, [1.0, 0.0, 0.0])
    if np.linalg.norm(e1) < 1e-6:
        e1 = np.cross(normal, [0.0, 1.0, 0.0])
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(normal, e1)
    return np.array([centre + r * np.cos(2 * np.pi * i / k + phase) * e1
                     + r * np.sin(2 * np.pi * i / k + phase) * e2 for i in range(k)])


# ---------------------------------------------------------------------------
# Block averaging and the convergence check
# ---------------------------------------------------------------------------
print("-- convergence --")
rng = np.random.default_rng(7)
white = rng.normal(0, 1, 4000)
corr = np.convolve(rng.normal(0, 1, 4200), np.ones(200) / 200, mode="valid")[:4000]
naive = 1 / np.sqrt(4000)
sem_white = an._block_sem(white)[2]
sem_corr = an._block_sem(corr)[2]
check("uncorrelated data: the block error matches sd/sqrt(n)",
      0.5 * naive < sem_white < 3 * naive, f"{sem_white:.4f} vs {naive:.4f}")
check("correlated data: the block error is much larger than sd/sqrt(n)",
      sem_corr > 5 * corr.std() / np.sqrt(4000), f"{sem_corr:.4f}")
check("a series too short to block still gets an error", an._block_sem(np.array([1.0, 2.0, 3.0]))[2] > 0)
a, b, d = an._halves(np.concatenate([np.zeros(50), np.ones(50)]))
check("the two halves are measured separately", (a, b, d) == (0.0, 1.0, 1.0), (a, b, d))

t = np.linspace(0.02, 10, 500)
settled = 2.0 + rng.normal(0, 0.1, 500)
drifting = np.linspace(1.0, 6.0, 500) + rng.normal(0, 0.1, 500)

F, out = Figs(WORK), {}
an.a_convergence(F, t, settled, None, out)
check("a settled run is called settled", out["converged"] is True, out["convergence_note"][:45])
check("a settled run shows almost no drift", abs(out["rmsd_drift_A_per_ns"]) < 0.05, out["rmsd_drift_A_per_ns"])
check("the figure and its data are written",
      os.path.exists(F.path("convergence.png")) and os.path.exists(F.path("convergence.csv")))

F, out = Figs(WORK), {}
an.a_convergence(F, t, drifting, None, out)
check("a drifting run is called drifting", out["converged"] is False, out["rmsd_drift_A_per_ns"])
check("the drift is measured correctly", 0.4 < out["rmsd_drift_A_per_ns"] < 0.6, out["rmsd_drift_A_per_ns"])

F, out = Figs(WORK), {}
an.a_convergence(F, t[:5], settled[:5], None, out)
check("too few frames is handled without an error", out == {} and not F.items)

# ---------------------------------------------------------------------------
# The per-residue interaction fingerprint
# ---------------------------------------------------------------------------
print("-- interaction fingerprint --")
top = fake_md.Topology()
phe = top.add("PHE", 10, [("N", "N"), ("CA", "C"), ("C", "C"), ("O", "O"), ("CB", "C"),
                          ("CG", "C"), ("CD1", "C"), ("CD2", "C"), ("CE1", "C"), ("CE2", "C"), ("CZ", "C")])
arg = top.add("ARG", 20, [("N", "N"), ("CA", "C"), ("C", "C"), ("O", "O"),
                          ("NE", "N"), ("NH1", "N"), ("NH2", "N")])
ala = top.add("ALA", 30, [("N", "N"), ("CA", "C"), ("C", "C"), ("O", "O"), ("CB", "C")])
gly = top.add("GLY", 40, [("N", "N"), ("CA", "C"), ("C", "C"), ("O", "O")])  # far away: must not appear
lig = top.add("LIG", 1, [("C1", "C"), ("C2", "C"), ("C3", "C"), ("C4", "C"), ("C5", "C"), ("C6", "C"),
                         ("O1", "O"), ("H1", "H")])
li = {a.name: a.index for a in lig.atoms}
for x, y in [("C1", "C2"), ("C2", "C3"), ("C3", "C4"), ("C4", "C5"), ("C5", "C6"), ("C6", "C1"),
             ("C1", "O1"), ("O1", "H1")]:
    top.bond(li[x], li[y])

n_atoms = len(list(top.atoms))
xyz = np.zeros((n_atoms, 3))
for a in phe.atoms:
    xyz[a.index] = [0.0, 0.0, -0.5]
for name, pos in zip(["CG", "CD1", "CE1", "CZ", "CE2", "CD2"], ring(np.array([0.0, 0.0, 0.0]), [0, 0, 1])):
    xyz[[a.index for a in phe.atoms if a.name == name][0]] = pos
for name, pos in zip(["C1", "C2", "C3", "C4", "C5", "C6"], ring(np.array([0.0, 0.0, 0.42]), [0, 0, 1])):
    xyz[li[name]] = pos                                   # ligand ring 4.2 A above the Phe ring
xyz[li["O1"]] = [0.30, 0.0, 0.42]
xyz[li["H1"]] = [0.34, 0.0, 0.42]
for a in arg.atoms:
    xyz[a.index] = [1.5, 1.5, 1.5]
xyz[[a.index for a in arg.atoms if a.name == "NH1"][0]] = [0.57, 0.0, 0.42]   # 2.7 A from O1
for a in ala.atoms:
    xyz[a.index] = [2.5, 2.5, 2.5]
xyz[[a.index for a in ala.atoms if a.name == "CB"][0]] = [0.14, 0.14, 0.75]   # ~3.6 A from a ring carbon
for a in gly.atoms:
    xyz[a.index] = [5.0, 5.0, 5.0]

traj = fake_md.Traj(np.repeat(xyz[None, :, :], 20, axis=0), top)
fake_md.set_hbonds([[li["O1"], li["H1"], [a.index for a in arg.atoms if a.name == "NE"][0]]])

rings = an._ligand_rings(top, top.select("resname LIG and not element H"))
check("the ligand's ring is found from its bonds", len(rings) == 1 and len(rings[0]) == 6,
      [list(map(int, r)) for r in rings])
check("the ring is seen as flat", bool(rings) and an._flat(xyz, rings[0]))

F, out = Figs(WORK), {}
an.a_interactions(F, traj, out)
check("the figure is written", os.path.exists(F.path("interactions.png")))
rows = open(F.path("interactions.csv")).read().strip().splitlines()
table = {r.split(",")[0]: [float(v) for v in r.split(",")[1:]] for r in rows[1:]}
check("Phe is recorded as pi-stacking", table.get("PHE10", [0, 0, 0, 0])[3] == 100.0, table.get("PHE10"))
check("Arg is recorded as hydrogen-bonded and ionic",
      table.get("ARG20", [0, 0, 0])[0] == 100.0 and table["ARG20"][2] == 100.0, table.get("ARG20"))
check("Ala is recorded as a hydrophobic contact", table.get("ALA30", [0, 0])[1] == 100.0, table.get("ALA30"))
check("a residue far from the ligand is left out", "GLY40" not in table, list(table))
check("the summary counts the residues", out.get("interaction_residues") == 3, out)

# ---------------------------------------------------------------------------
# Per-residue interaction energies (in the pipeline, so loaded from source)
# ---------------------------------------------------------------------------
print("-- per-residue interaction energy --")


class _Quantity:
    def __init__(self, v):
        self.v = v

    def value_in_unit(self, _unit):
        return self.v


class NonbondedForce:
    """Only what residue_interaction_energies reads: charge, sigma and epsilon per atom."""

    def __init__(self, params):
        self.params = params

    def getParticleParameters(self, i):
        q, s, e = self.params[i]
        return _Quantity(q), _Quantity(s), _Quantity(e)


class System:
    def __init__(self, forces):
        self.forces = forces

    def getNumForces(self):
        return len(self.forces)

    def getForce(self, i):
        return self.forces[i]


class OmmResidue:
    """An OpenMM residue, where atoms() is a method rather than a property."""

    def __init__(self, r):
        self._r, self.name, self.id, self.index = r, r.name, r.id, r.index

    def atoms(self):
        return list(self._r._atoms)


class OmmTopology:
    def __init__(self, t):
        self._t = t

    def atoms(self):
        return list(self._t._atoms)

    def residues(self):
        return [OmmResidue(r) for r in self._t._res]


_mm = types.SimpleNamespace(NonbondedForce=NonbondedForce)
_u = types.SimpleNamespace(elementary_charge=1, nanometer=1, kilojoule_per_mole=1)
_src = open(os.path.join(HERE, "..", "worker", "pipeline.py"), encoding="utf-8").read()
_start = _src.index("def residue_interaction_energies(")
_ns = {"mm": _mm, "u": _u, "os": os, "np": np, "Ctx": object}
exec(compile(_src[_start:_src.index("\n# ---", _start)], "pipeline.py", "exec"), _ns)
residue_interaction_energies = _ns["residue_interaction_energies"]

small = fake_md.Topology()
small.add("ALA", 5, [("CB", "C")])
small.add("GLY", 6, [("CA", "C")])
small.add("LIG", 1, [("C1", "C")])


class _Ctx:
    def __init__(self, root):
        self.root, self.log = root, print

    def path(self, _name):
        return self.root


ctx = _Ctx(WORK)

# Charges +1, -1, +1 with no Lennard-Jones: only Coulomb, at 0.5 nm.
coulomb = 138.935456 * 1.0 * 1.0 / 0.5
xyz = np.array([[0.0, 0, 0], [0.0, 0, 0], [0.5, 0, 0]])
residue_interaction_energies(ctx, System([NonbondedForce({0: (1.0, 0.3, 0.0), 1: (-1.0, 0.3, 0.0),
                                                          2: (1.0, 0.3, 0.0)})]),
                             OmmTopology(small), fake_md.Traj(np.repeat(xyz[None], 3, axis=0), small))
lines = open(os.path.join(WORK, "residue_energy.csv")).read().strip().splitlines()
vals = {r.split(",")[0]: float(r.split(",")[1]) for r in lines[1:]}
check("a like charge gives a positive energy", abs(vals["ALA5"] - coulomb) < 0.01,
      f"{vals['ALA5']:.3f} vs {coulomb:.3f}")
check("an opposite charge gives a negative energy", abs(vals["GLY6"] + coulomb) < 0.01, vals["GLY6"])
check("the most favourable residue is listed first", lines[1].startswith("GLY6"), lines[1])

# Lennard-Jones alone, at its minimum: the energy must be exactly -epsilon.
rmin = 0.34 * 2 ** (1 / 6)
xyz = np.array([[0.0, 0, 0], [9.0, 0, 0], [rmin, 0, 0]])
residue_interaction_energies(ctx, System([NonbondedForce({0: (0.0, 0.34, 0.5), 1: (0.0, 0.34, 0.0),
                                                          2: (0.0, 0.34, 0.5)})]),
                             OmmTopology(small), fake_md.Traj(np.repeat(xyz[None], 2, axis=0), small))
vals = {r.split(",")[0]: float(r.split(",")[1])
        for r in open(os.path.join(WORK, "residue_energy.csv")).read().strip().splitlines()[1:]}
check("Lennard-Jones at its minimum equals minus epsilon", abs(vals["ALA5"] + 0.5) < 1e-6, vals.get("ALA5"))
check("a residue 9 nm away is dropped as negligible", "GLY6" not in vals, list(vals))

# The chart of those energies
with open(os.path.join(WORK, "residue_energy.csv"), "w") as fh:
    fh.write("residue,mean_kJmol,sd_kJmol\n")
    for i, v in enumerate([-42.1, -18.7, -9.2, 3.4, -55.9]):
        fh.write(f"PHE{i + 10},{v},{abs(v) / 5:.2f}\n")
F, out = Figs(WORK), {}
an.a_residue_energy(F, out)
check("the per-residue chart is written", os.path.exists(F.path("residue_energy.png")))
check("the strongest residue is reported", out.get("residue_energy_best") == "PHE14", out)
check("the default caption describes the gas-phase interaction energy", "gas-phase" in F.items[0]["caption"])
with open(os.path.join(WORK, "energy_method.json"), "w") as fh:
    fh.write('{"residue_name": "Per-residue energy decomposition", "residue_caption": "From gmx_MMPBSA.", '
             '"mmgbsa_caption": "MM-GBSA from gmx_MMPBSA."}')
with open(os.path.join(WORK, "mmgbsa.csv"), "w") as fh:
    fh.write("time_ns,dG_bind_kJmol\n0.1,-40\n0.2,-44\n0.3,-38\n0.4,-42\n")
F, out = Figs(WORK), {}
an.a_residue_energy(F, out)
an.a_mmgbsa(F, out)
check("another engine's method replaces the per-residue caption",
      F.items[0]["caption"] == "From gmx_MMPBSA." and F.items[0]["title"] == "Per-residue energy decomposition")
check("another engine's method replaces the MM-GBSA caption", F.items[1]["caption"] == "MM-GBSA from gmx_MMPBSA.")
check("the MM-GBSA mean is the same either way", abs(out.get("mmgbsa_dG_mean_kJmol", 0) + 41) < 1e-9, out)
os.remove(os.path.join(WORK, "energy_method.json"))
os.remove(os.path.join(WORK, "mmgbsa.csv"))
os.remove(os.path.join(WORK, "residue_energy.csv"))
F, out = Figs(WORK), {}
an.a_residue_energy(F, out)
check("a missing file is handled without an error", out == {} and not F.items)

print()
print("FAILURES:", ", ".join(fails) if fails else "none")
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(1 if fails else 0)
