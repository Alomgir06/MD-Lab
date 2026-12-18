"""Just enough of MDTraj to exercise the analysis code without installing it.

Used by test_analysis.py only. Atoms and residues are MDTraj-style here (``atoms`` is a
property); the one function that takes an OpenMM topology instead wraps these in the test.
"""
import numpy as np


class Element:
    def __init__(self, sym): self.symbol = sym


class Atom:
    def __init__(self, index, name, sym, residue):
        self.index, self.name, self.element, self.residue = index, name, Element(sym), residue
    def __str__(self): return f"{self.residue}-{self.name}"


class Residue:
    def __init__(self, index, name, rid):
        self.index, self.name, self.id, self.resSeq, self._atoms = index, name, rid, rid, []
        self.is_protein = name != "LIG"
    @property
    def atoms(self): return iter(self._atoms)
    def __str__(self): return f"{self.name}{self.id}"


class Topology:
    def __init__(self):
        self._atoms, self._res, self._bonds = [], [], []
    def add(self, resname, rid, atoms):
        r = Residue(len(self._res), resname, rid)
        self._res.append(r)
        for name, sym in atoms:
            a = Atom(len(self._atoms), name, sym, r)
            self._atoms.append(a); r._atoms.append(a)
        return r
    def bond(self, i, j): self._bonds.append((self._atoms[i], self._atoms[j]))
    @property
    def atoms(self): return iter(self._atoms)
    @property
    def residues(self): return iter(self._res)
    @property
    def bonds(self): return iter(self._bonds)
    def atom(self, i): return self._atoms[i]
    def residue(self, i): return self._res[i]
    def select(self, q):
        if q == "resname LIG":
            return np.array([a.index for a in self._atoms if a.residue.name == "LIG"])
        if q == "resname LIG and not element H":
            return np.array([a.index for a in self._atoms
                             if a.residue.name == "LIG" and a.element.symbol != "H"])
        raise ValueError(q)


class Traj:
    def __init__(self, xyz, top):
        self.xyz, self.topology = np.asarray(xyz, dtype=np.float32), top
        self.n_frames = len(self.xyz)
        self.time = np.arange(self.n_frames, dtype=float) * 1000.0


def compute_distances(traj, pairs):
    pairs = np.asarray(pairs, dtype=int)
    d = traj.xyz[:, pairs[:, 0], :] - traj.xyz[:, pairs[:, 1], :]
    return np.linalg.norm(d, axis=-1)


_HB = []


def set_hbonds(triples):
    """Every frame will report these (donor, hydrogen, acceptor) triples."""
    _HB[:] = list(triples)


def wernet_nilsson(traj):
    return [np.array(_HB, dtype=int) if _HB else np.zeros((0, 3), dtype=int)
            for _ in range(traj.n_frames)]
