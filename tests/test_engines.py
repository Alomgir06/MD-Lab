"""Which engine can run which job: the GROMACS option, protein-ligand GROMACS runs and the queue.

    python tests/test_engines.py

Needs only the server's own requirements (like tests/test_web.py) and works in a temporary
directory with its own database.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="mdlab-engines-test-")
os.environ.update({
    "MDLAB_DATA_DIR": WORK,
    "MDLAB_SECRET": "test-secret",
    "MDLAB_WORKER_TOKEN": "wt",
    "MDLAB_PUBLIC_URL": "https://www.mdlabbd.com",
    "MDLAB_ADMIN_EMAIL": "admin@example.com",
    "MDLAB_ADMIN_PASSWORD": "adminpw12345",
})
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

A.init_db()
c = TestClient(A.app, follow_redirects=False)
W = {"Authorization": "Bearer wt"}
PDB = open(os.path.join(HERE, "..", "server", "static", "samples", "topology_solute.pdb"), "rb").read()
SDF = open(os.path.join(HERE, "fixtures", "gromacs", "benzoate.sdf"), "rb").read()
fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


def csrf(path):
    m = re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)
    assert m, f"no CSRF token on {path}"
    return m.group(1)


def register(caps):
    A.engine_availability(force=True)
    wid = c.post("/api/worker/register", headers=W, json={"name": "t", "capabilities": caps}).json()["worker_id"]
    A.engine_availability(force=True)
    return wid


def submit(**form):
    data = {"csrf": csrf("/submit"), "name": "t", "prod_ns": "0.05", "equil_ns": "0.02", "save_ps": "1",
            "timestep_fs": "2", **form}
    files = {"protein_file": ("p.pdb", PDB)}
    if form.get("system_type") == "protein_ligand":
        files["ligand_file"] = ("lig.sdf", SDF)
    r = c.post("/submit", data=data, files=files)
    if r.status_code == 303:
        return r.headers["location"].rsplit("/", 1)[-1], None
    m = re.search(r'<div class="err">(.*?)</div>', r.text, re.S)
    return None, (html.unescape(m.group(1)) if m else r.status_code)


def claim(wid):
    r = c.post("/api/worker/claim", headers=W, json={"worker_id": wid})
    return None if r.status_code == 204 else r.json()


t = csrf("/signup")
c.post("/signup", data={"name": "S", "institution": "RU", "email": "s@example.com", "password": "pw12345678", "csrf": t})

# --- nothing connected
check("no GROMACS machine: the option is off", "No GROMACS machine is connected" in c.get("/submit").text)
jid, err = submit(engine="gromacs", system_type="protein")
check("no GROMACS machine: a GROMACS run is refused", jid is None and "not available" in str(err), err)

# --- an older worker (GROMACS protein-only; "ligand" meant OpenMM)
old = register({"engines": ["openmm", "gromacs"], "ligand": True})
av = A.engine_availability(force=True)
check("an older worker offers GROMACS", av["gromacs"]["offered"])
check("an older worker does not offer GROMACS ligands", not av["gromacs"]["ligand"] and av["openmm"]["ligand"], av)
page = c.get("/submit").text
check("the form offers GROMACS protein systems", 'value="gromacs"' in page and "const GMX_LIG=false" in page)
jid, err = submit(engine="gromacs", system_type="protein_ligand", gmx_forcefield="amber99sb-ildn")
check("GROMACS ligand run refused while no machine can set up ligands", jid is None and "can't set up ligands"
      in str(err), err)

# --- a worker with ACPYPE / gmx_MMPBSA
new = register({"engines": ["openmm", "gromacs"], "ligand": True, "ligand_engines": ["openmm", "gromacs"]})
av = A.engine_availability(force=True)
check("a new worker offers GROMACS ligands", av["gromacs"]["ligand"])
page = c.get("/submit").text
check("the form allows GROMACS complexes", "const GMX_LIG=true" in page and "ACPYPE" in page)
check("the guide says GROMACS is available", "Pick <b>OpenMM</b> or <b>GROMACS</b>" in c.get("/help").text)
check("the Bengali guide says GROMACS is available", "GROMACS বেছে নিন" in c.get("/help/bn").text)
jid, err = submit(engine="gromacs", system_type="protein_ligand", gmx_forcefield="charmm27", gmx_water="tip3p")
check("CHARMM27 with a GAFF2 ligand is refused", jid is None and "AMBER" in str(err), err)
jid, err = submit(engine="gromacs", system_type="protein_ligand", gmx_forcefield="amber99sb-ildn",
                  gmx_water="tip3p", ligand_ff="openff-2.1.0")
check("an AMBER99SB-ILDN complex is queued", jid is not None, err)
with A.db() as cur:
    row = cur.execute("SELECT engine, system_type, params FROM jobs WHERE id=?", (jid,)).fetchone()
p = json.loads(row["params"])
check("the job is a GROMACS protein-ligand job", row["engine"] == "gromacs" and row["system_type"] == "protein_ligand")
check("GROMACS ligands are recorded as GAFF2", p["ligand_ff"] == "gaff-2.11" and p["forcefield"] == "amber99sb-ildn", p)

# --- the queue
check("the older worker does not take the GROMACS complex", claim(old) is None)
only_omm = register({"engines": ["openmm"], "ligand": True, "ligand_engines": ["openmm"]})
check("an OpenMM-only worker does not take it", claim(only_omm) is None)
j = claim(new)
check("the new worker takes it, with its ligand", j is not None and j["id"] == jid and j["engine"] == "gromacs"
      and "ligand.sdf" in " ".join(j["inputs"]), j)

pid, err = submit(engine="gromacs", system_type="protein", gmx_forcefield="charmm27", gmx_water="tip3p")
check("a GROMACS protein run with CHARMM27 is still fine", pid is not None, err)
check("an older worker can still take GROMACS protein runs", (claim(old) or {}).get("id") == pid)

# --- the protonation choice reaches the worker's parameters
with A.db(write=True) as cur:   # clear the queue so the per-account active limit does not bite
    cur.execute("UPDATE jobs SET status='done', finished_at=? WHERE status IN ('queued','running')", (A.iso(),))
    cur.execute("DELETE FROM rate_log")
jid, err = submit(engine="openmm", system_type="protein", protonation="keep")
check("a run can keep the file's own hydrogens", jid is not None, err)
if jid:
    with A.db() as cur:
        prm = json.loads(cur.execute("SELECT params FROM jobs WHERE id=?", (jid,)).fetchone()["params"])
    check("the choice is stored with the run", prm.get("protonation") == "keep", prm.get("protonation"))
jid2, err2 = submit(engine="openmm", system_type="protein", protonation="banana")
check("an unknown protonation choice is refused", jid2 is None and "protonation" in str(err2).lower(), err2)
jid3, err3 = submit(engine="openmm", system_type="protein")
if jid3:
    with A.db() as cur:
        prm = json.loads(cur.execute("SELECT params FROM jobs WHERE id=?", (jid3,)).fetchone()["params"])
    check("the default is to add hydrogens at the chosen pH", prm.get("protonation") == "ph", prm.get("protonation"))

print()
print("FAILURES:", ", ".join(fails) if fails else "none")
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(1 if fails else 0)
