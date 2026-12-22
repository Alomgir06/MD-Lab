"""Software versions for summary.json, so every run's methods can name exactly what it used.

Reads the conda package records of the worker's environment first (they also cover non-Python
packages such as GROMACS, AmberTools and CUDA), then falls back to Python package metadata.
Never raises: a missing tool is simply left out.
"""
from __future__ import annotations

import glob
import json
import os
import platform
import subprocess
import sys

PACKAGES = ["openmm", "gromacs", "gmx_mmpbsa", "ambertools", "acpype", "openmmforcefields", "openff-toolkit",
            "pdbfixer", "rdkit", "mdtraj", "numpy", "scipy", "matplotlib", "cuda-version"]
PIP_NAMES = {"gmx_mmpbsa": "gmx_MMPBSA", "openff-toolkit": "openff-toolkit", "matplotlib": "matplotlib"}


def _conda_versions():
    out = {}
    for meta in glob.glob(os.path.join(sys.prefix, "conda-meta", "*.json")):
        try:
            with open(meta) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        name = str(d.get("name", "")).lower()
        if name in ("openff-toolkit-base", "matplotlib-base", "rdkit") or name in PACKAGES:
            key = {"openff-toolkit-base": "openff-toolkit", "matplotlib-base": "matplotlib"}.get(name, name)
            out.setdefault(key, str(d.get("version", "")))
    return out


def software_versions() -> dict:
    v = {}
    try:
        v.update({k: x for k, x in _conda_versions().items() if x})
    except Exception:
        pass
    try:
        from importlib import metadata
        for k in PACKAGES:
            if k not in v:
                try:
                    v[k] = metadata.version(PIP_NAMES.get(k, k))
                except Exception:
                    pass
    except Exception:
        pass
    v["python"] = platform.python_version()
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            v["gpu"] = r.stdout.strip().splitlines()[0].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return v
