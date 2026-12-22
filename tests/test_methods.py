"""The Methods page and the per-run methods must say what the worker really does.

    python tests/test_methods.py

Reads worker/pipeline.py, worker/pipeline_gromacs.py and worker/modal_worker.py as text and checks
that every fixed number the site prints (cutoffs, thermostat, barostat, restraints, MM-GBSA
settings, pinned versions) is still in the code. Then renders /methods, a finished run's methods
box and its methods.txt. Needs only the server's requirements.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
WORK = tempfile.mkdtemp(prefix="mdlab-methods-")
os.environ.update({"MDLAB_DATA_DIR": WORK, "MDLAB_SECRET": "test-secret", "MDLAB_PUBLIC_URL": "https://www.mdlabbd.com",
                   "MDLAB_ADMIN_EMAIL": "admin@example.com", "MDLAB_ADMIN_PASSWORD": "adminpw12345"})
sys.path.insert(0, os.path.join(ROOT, "server"))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


def code(name):
    return open(os.path.join(ROOT, "worker", name)).read()


omm, gmx, modal = code("pipeline.py"), code("pipeline_gromacs.py"), code("modal_worker.py")
O, G = A.OMM_FIXED, A.GMX_FIXED

print("-- OpenMM numbers match worker/pipeline.py --")
check("PME and 1.0 nm cutoff", f"nonbondedMethod=app.PME,\n                             nonbondedCutoff={O['cutoff_nm']} * u.nanometer" in omm)
check("bonds to H constrained, rigid water", "constraints=app.HBonds" in omm and "rigidWater=True" in omm)
check("Langevin middle friction", f"LangevinMiddleIntegrator(T, {O['friction_ps']} / u.picosecond" in omm)
check("Monte Carlo barostat every 25 steps", f"T, {O['baro_every']})" in omm and f"barostat.setFrequency({O['baro_every']})" in omm)
check("restraint force constant", f'"restraint_k": {O["restraint_k"]},' in omm)
check("restraints released 100/50/10/0 %", "for i, frac in enumerate([1.0, 0.5, 0.1, 0.0])" in omm and O["taper"] == (100, 50, 10, 0))
check("HMR hydrogen mass", f"hmass = {O['hmr_amu']} * u.amu if dt_fs > 2.5" in omm)
check("internal gaps up to 10 residues", f"len(residues) <= {O['max_gaps']}" in omm)
check("MM-GBSA on about 100 frames", f"max_frames: int = {O['mmgbsa_frames']}" in omm and "traj[::max(1, traj.n_frames // max_frames)]" in omm)
check("MM-GBSA uses GBn2 and no cutoff", '"implicit/gbn2.xml"' in omm and "nonbondedMethod=app.NoCutoff" in omm)
check("MM-GBSA only with AMBER", 'p["forcefield"] not in ("amber14", "amber19")' in omm)
check("mixed precision on GPU", '{"Precision": "mixed"}' in omm)
check("cubic box (Modeller default, no boxShape given)", "boxShape" not in omm)
check("ewald tolerance not set (OpenMM default 5e-4)", "ewaldErrorTolerance" not in omm and O["ewald_tol"] == 0.0005)
check("minimizer tolerance not set (OpenMM default 10 kJ/mol/nm)", "minimizeEnergy(maxIterations=" in omm and "tolerance=" not in omm)
check("half NVT, half NPT", "eq_steps // 2" in omm and "npt_steps = eq_steps - eq_steps // 2" in omm)
check("OpenMM force field keys", set(A.OMM_FF) == {k for k, _ in A.FORM_CHOICES["forcefield"]})
check("OpenMM ligand force fields", set(A.OMM_LIGAND_FF) == {k for k, _ in A.FORM_CHOICES["ligand_ff"]})
check("every water has a name", {k for k, _ in A.FORM_CHOICES["water"] + A.FORM_CHOICES["gmx_water"]} <= set(A.WATER_NAMES))

print("-- GROMACS numbers match worker/pipeline_gromacs.py --")
check("PME, rcoulomb and rvdw", "coulombtype         = PME" in gmx and f"rcoulomb            = {G['rc_nm']}" in gmx
      and f"rvdw                = {G['rc_nm']}" in gmx)
check("Verlet, nstlist", "cutoff-scheme       = Verlet" in gmx and f"nstlist             = {G['nstlist']}" in gmx)
check("dispersion correction", "DispCorr            = EnerPres" in gmx)
check("V-rescale tau-t", f"tcoupl = V-rescale\\ntc-grps = System\\ntau-t = {G['tau_t']}" in gmx)
check("C-rescale tau-p and compressibility", f"pcoupl = C-rescale\\npcoupltype = isotropic\\ntau-p = {G['tau_p']}" in gmx
      and f"compressibility = {G['compress']:.1e}".replace("e-05", "e-5") in gmx)
check("refcoord-scaling com in NPT", "refcoord-scaling = com" in gmx)
check("steepest descent emtol, emstep", f"emtol = {G['emtol']}" in gmx and f"emstep = {G['emstep']}" in gmx)
check("LINCS on bonds to H", "constraints = h-bonds\\nconstraint-algorithm = lincs" in gmx)
check("HMR factor", f"mass-repartition-factor = {G['hmr_factor']}" in gmx)
check("ligand posres k", f"def heavy_atom_posres(itp_molecule: str, k: int = {G['posre_k']})" in gmx)
check("no -posrefc given to pdb2gmx (default 1000)", "posrefc" not in gmx)
check("dodecahedron box", '"-bt", "dodecahedron"' in gmx)
check("NA and CL ions", '"-pname", "NA", "-nname", "CL"' in gmx)
check("pdb2gmx -ignh", '"-ignh"' in gmx)
check("gmx_MMPBSA igb 5 with salt", "igb=5, saltcon=" in gmx)
check("gmx_MMPBSA 100 frames, decomp within 6 A", f'"mmpbsa_frames": {G["mmpbsa_frames"]}' in gmx
      and f'print_res=\\"within {G["decomp_A"]}\\"' in gmx and "idecomp=2" in gmx)
check("ld-seed not set (thermostat seed random)", "ld-seed" not in gmx and "gen-seed = {seed}" in gmx)
check("GROMACS force field keys", set(A.GMX_FF) == {k for k, _ in A.FORM_CHOICES["gmx_forcefield"]})

print("-- versions match worker/modal_worker.py --")
check("GROMACS 2025.2", '"gromacs=2025.2=nompi_cuda*"' in modal)
check("gmx_MMPBSA 1.7.1", '"gmx_mmpbsa=1.7.1"' in modal)
check("AmberTools range", '"ambertools>=24.8,<27"' in modal)
check("Python 3.11 and 3.12", 'micromamba(python_version="3.11")' in modal and 'micromamba(python_version="3.12")' in modal)
check("CUDA 12.6 for GROMACS", 'GMX_CUDA = "12.6"' in modal)
check("T4 by default", 'os.environ.get("MDLAB_MODAL_GPU", "T4")' in modal)
check("worker records versions", "software_versions()" in omm and "software_versions()" in gmx)

print("-- frames used by MM-GBSA --")
check("OpenMM 50 frames -> 50", A.mmgbsa_frames_used("openmm", 50) == 50)
check("OpenMM 1000 frames -> 100", A.mmgbsa_frames_used("openmm", 1000) == 100)
check("OpenMM 150 frames -> 150 (stride 1)", A.mmgbsa_frames_used("openmm", 150) == 150)
check("GROMACS 51 frames -> 51", A.mmgbsa_frames_used("gromacs", 51) == 51)
check("GROMACS 1001 frames -> 101", A.mmgbsa_frames_used("gromacs", 1001) == 101)

print("-- paragraphs --")
params = {"engine": "openmm", "system_type": "protein_ligand", "forcefield": "amber14", "water": "tip3p",
          "ligand_ff": "openff-2.1.0", "padding_nm": 1.0, "ionic_strength_M": 0.15, "temperature_K": 300.0,
          "pressure_bar": 1.0, "timestep_fs": 2.0, "min_steps": 5000, "equil_ns": 0.1, "prod_ns": 0.5,
          "save_ps": 10.0, "seed": 0, "ph": 7.0, "protonation": "ph"}
summary = {"frames": 50, "length_ns": 0.5, "atoms_total": 12103, "platform": "CUDA", "openmm": "8.6.1",
           "ns_per_day": 316.6, "seed": 1401145191, "mmgbsa_dG_mean_kJmol": -9.6}
log = "08:55:00 Ligand ready: 9 heavy atoms, 14 atoms with hydrogens, net charge -1\n"
m = A.methods_for_run("openmm", "protein_ligand", params, summary, log, "x")
t = m["text"]
check("OpenMM version from the run", "OpenMM 8.6.1" in t, t[:200])
check("real seed", "random seed 1401145191" in t)
check("ligand charge from the log", "net charge was −1" in t)
check("atoms", "12,103 atoms" in t)
check("equilibration halves", "0.05 ns in the NVT ensemble and 0.05 ns in the NPT" in t)
check("MM-GBSA frames", "MM-GBSA on 50 evenly spaced" in t)
check("dispersion correction with AMBER", "dispersion correction" in t)
check("no HMR at 2 fs", "repartition" not in t)
check("no placeholders in a run's text", not re.search(r"\[[a-z][a-z ,]+\]", t), t)
check("versions not recorded are named", any("did not record" in n for n in m["notes"]))
p4 = dict(params, timestep_fs=4.0, forcefield="charmm36", system_type="protein")
t4 = A.methods_for_run("openmm", "protein", p4, dict(summary, seed=7), "Keeping the 301 hydrogens", "y")["text"]
check("HMR at 4 fs", "repartitioned to 3 amu" in t4)
check("CHARMM water named", "CHARMM-modified TIP3P" in t4)
check("no dispersion correction with CHARMM36", "dispersion correction" not in t4)
gp = dict(params, engine="gromacs", forcefield="amber99sb-ildn", ligand_ff="gaff-2.11", protonation="keep")
gs = {"frames": 51, "atoms_total": 10429, "gromacs": "2025.2-conda_forge", "seed": 1729361,
      "versions": {"gromacs": "2025.2", "acpype": "2023.10.27", "gpu": "Tesla T4"}}
gm = A.methods_for_run("gromacs", "protein_ligand", gp, gs, log, "z")
check("GROMACS version cleaned", "GROMACS 2025.2 (" in gm["text"], gm["text"][:160])
check("GPU named from the run", "NVIDIA Tesla T4 GPU" in gm["text"])
check("GROMACS hydrogens rebuilt", "rebuilt by pdb2gmx" in gm["text"])
check("gmx_MMPBSA frames", "on 51 evenly spaced" in gm["text"])
check("gmx_MMPBSA reference", any("gmx_MMPBSA" in r for r in gm["refs"]))
tm = A.methods_for_run("gromacs", "protein")
check("template has placeholders", "[production length]" in tm["text"] and "[seed]" in tm["text"])
check("MD Lab is cited first", tm["refs"][0] == A.CITATION["apa"])

print("-- pages --")
c = TestClient(A.app, follow_redirects=False)
A.init_db()
r = c.get("/methods")
check("/methods renders", r.status_code == 200, r.status_code)
for word in ("Ewald error tolerance", "C-rescale", "gmx_MMPBSA", "2025.2", "8.6.1", "Engine default", "Copy references",
             'class="ph"', "doi.org/10.1021/acs.jpcb.3c06662"):
    check(f"/methods shows {word}", word in r.text)
check("/methods in the sitemap", "https://www.mdlabbd.com/methods" in c.get("/sitemap.xml").text)
check("menu links to /methods", 'href="/methods">Methods</a>' in c.get("/").text)
check("guides link to /methods", 'href="/methods"' in c.get("/help").text and 'href="/methods"' in c.get("/help/bn").text)

JID = "methjob00001"
with A.db(write=True) as cur:
    cur.execute("INSERT INTO users(email,pw_hash,name,created_at,credit_ns,email_verified) VALUES(?,?,?,?,?,1)",
                ("m@example.com", A.hash_pw("pw123456"), "M", A.iso(), 0))
    uid = cur.execute("SELECT id FROM users WHERE email='m@example.com'").fetchone()["id"]
    cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,"
                "last_update,engine,billing,charged_ns,finished_at,percent,share_token) "
                "VALUES(?,?,?,?,?,'done','done',?,?,?,'openmm','free',0,?,100,'tok12345tok')",
                (JID, uid, "Complex", "protein_ligand", json.dumps(params), A.iso(), 0.5, A.iso(), A.iso()))
A.fput(f"jobs/{JID}/results/summary.json", json.dumps(dict(summary, rmsd_mean_A=1.4, rg_mean_A=9.8)).encode())
A.fput(f"jobs/{JID}/results/log.txt", log.encode())
tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
c.post("/login", data={"email": "m@example.com", "password": "pw123456", "csrf": tok})
page = c.get(f"/jobs/{JID}").text
check("job page has the methods box", "Methods for this run" in page and "random seed 1401145191" in page)
r = c.get(f"/jobs/{JID}/methods.txt")
check("methods.txt downloads", r.status_code == 200 and "attachment" in r.headers.get("content-disposition", ""), r.status_code)
check("methods.txt has settings and references", "SETTINGS OF THIS RUN" in r.text and "REFERENCES" in r.text
      and "Random seed" in r.text and "Eastman" in r.text)
pub = TestClient(A.app, follow_redirects=False)
check("shared link gives methods.txt", pub.get("/s/tok12345tok/methods.txt").status_code == 200)
check("a stranger can't get methods.txt", pub.get(f"/jobs/{JID}/methods.txt").status_code in (303, 401, 403, 404))

print()
print("FAILURES:", ", ".join(fails) if fails else "none")
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(1 if fails else 0)
