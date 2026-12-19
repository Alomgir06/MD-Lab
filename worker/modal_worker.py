"""MD Lab worker on Modal GPUs (pay per second; Modal's monthly free credit covers early use).

How it works once deployed:
  * every CHECK_MINUTES a tiny CPU function asks the MD Lab website for a queued job;
  * if there is one, it starts a GPU container that runs it, then keeps taking queued jobs
    until the queue is empty, then the GPU container stops (so billing stops);
  * only one GPU container runs at a time, so a long queue cannot burn the credit in parallel;
  * a job that crashes the GPU container twice is marked failed (the student's ns are refunded),
    so one broken input cannot loop forever.

Setup (on your own computer, inside this folder):
    pip install modal
    modal setup                         # sign in to your Modal account in the browser
    # Modal dashboard -> Secrets -> Create new secret -> Custom, name: mdlab
    #   MDLAB_SERVER        = https://www.mdlabbd.com
    #   MDLAB_WORKER_TOKEN  = (value of MDLAB_WORKER_TOKEN in Vercel)
    modal deploy modal_worker.py        # turns on the automatic check
    modal run modal_worker.py           # optional: check the queue right now

Stop everything:  modal app stop mdlab-worker
Faster GPU: set MDLAB_MODAL_GPU=L4 (or A10) in your shell before `modal deploy`.

Engines: OpenMM and GROMACS (GPU build, with ACPYPE for ligands and gmx_MMPBSA for MM-GBSA) run in two
separate container images, so each stays small. Only OpenMM: set MDLAB_MODAL_ENGINES=openmm before deploying.
The first deploy after adding GROMACS builds its image once, which takes several minutes.
"""
import os
import sys

import modal

GPU = os.environ.get("MDLAB_MODAL_GPU", "T4")
CHECK_MINUTES = int(os.environ.get("MDLAB_MODAL_CHECK_MINUTES", "10"))
MAX_TRIES = 2
CODE = "/root/mdlab-worker"
HERE = os.path.dirname(os.path.abspath(__file__))
IGNORE = ["__pycache__", "*.pyc", "*.zip"]

gpu_image = (
    modal.Image.micromamba(python_version="3.11")
    .env({"CONDA_OVERRIDE_CUDA": "12.4"})  # no GPU while building, so tell conda which CUDA to target
    .micromamba_install(
        "openmm>=8.1", "cuda-version=12", "pdbfixer", "mdtraj", "matplotlib", "scipy",
        "openmmforcefields", "openff-toolkit", "ambertools", "rdkit",
        channels=["conda-forge"],
        env={"CONDA_OVERRIDE_CUDA": "12.4"},
    )
    .add_local_dir(HERE, CODE, ignore=IGNORE)
)
# GROMACS 2025.2 CUDA build from conda-forge (2025.3 and newer need a CUDA 12.9 driver), plus ACPYPE and
# AmberTools for GAFF2 ligands and gmx_MMPBSA (needs Python 3.12 or older and NumPy 1.x) for MM-GBSA.
GMX_CUDA = "12.6"
gmx_image = (
    modal.Image.micromamba(python_version="3.12")
    .env({"CONDA_OVERRIDE_CUDA": GMX_CUDA})
    .micromamba_install(
        "gromacs=2025.2=nompi_cuda*", f"cuda-version={GMX_CUDA}", "ambertools>=24.8,<27", "acpype",
        "gmx_mmpbsa=1.7.1", "mpich", "numpy<2", "openmm>=8.1", "pdbfixer", "mdtraj", "matplotlib-base", "scipy",
        "rdkit", "openbabel",
        channels=["conda-forge"],
        env={"CONDA_OVERRIDE_CUDA": GMX_CUDA},
    )
    .env({"MDLAB_GMX_THREADS": "4"})
    # The conda GROMACS package puts gmx-completion*.bash files in bin.*; Modal's startup check sources
    # them and crashes, so it can't read the Python version. Remove them (shell tab completion only).
    .dockerfile_commands('RUN ["/bin/bash", "-c", "rm -f /opt/conda/bin.*/gmx-completion*.bash"]')
    .add_local_dir(HERE, CODE, ignore=IGNORE)
)
light_image = modal.Image.debian_slim(python_version="3.11").add_local_dir(HERE, CODE, ignore=IGNORE)

app = modal.App("mdlab-worker")
state = modal.Dict.from_name("mdlab-worker-state", create_if_missing=True)
secret = modal.Secret.from_name("mdlab")

ENGINES = [e for e in os.environ.get("MDLAB_MODAL_ENGINES", "openmm,gromacs").replace(" ", "").split(",")
           if e in ("openmm", "gromacs")] or ["openmm"]
CAPS = {"platforms": ["CUDA"], "ligand": True, "ligand_engines": list(ENGINES), "gpu": f"Modal {GPU}",
        "engines": list(ENGINES), "host": "modal", "os": "Modal cloud"}
CAPS_SIG = ",".join(ENGINES) + "|" + GPU  # register again when the engines or the GPU change


def _worker():
    if CODE not in sys.path:
        sys.path.insert(0, CODE)
    import worker
    return worker


def _get(key, default=None):
    try:
        return state[key]
    except KeyError:
        return default


def _worker_id(w, fresh=False):
    wid = None if fresh or _get("caps_sig") != CAPS_SIG else _get("worker_id")
    if not wid:
        wid = w.api("POST", "/api/worker/register",
                    {"name": f"modal-{GPU.lower()}", "capabilities": CAPS})["worker_id"]
        state["worker_id"] = wid
        state["caps_sig"] = CAPS_SIG
    return wid


def _claim(w):
    """Ask the website for the next job. Returns (worker_id, job or None)."""
    import urllib.error
    wid = _worker_id(w)
    body = {"engines": CAPS["engines"], "ligand": True}
    try:
        job = w.api("POST", "/api/worker/claim", dict(body, worker_id=wid))
    except urllib.error.HTTPError as e:
        if e.code != 404:  # 404 = the website forgot this worker: register again
            raise
        wid = _worker_id(w, fresh=True)
        job = w.api("POST", "/api/worker/claim", dict(body, worker_id=wid))
    return wid, job


def _take(w, wid, job):
    """Count the attempt; a job that already crashed MAX_TRIES times is marked failed instead."""
    tries = dict(_get("tries", {}) or {})
    n = tries.get(job["id"], 0) + 1
    tries[job["id"]] = n
    state["tries"] = dict(list(tries.items())[-50:])
    if n > MAX_TRIES:
        w.api("POST", f"/api/worker/jobs/{job['id']}/finish",
              {"worker_id": wid, "status": "failed", "parts": 0,
               "error": "The simulation machine stopped unexpectedly twice on this input."}, files={})
        print(f"job {job['id']}: gave up after {MAX_TRIES} tries", flush=True)
        return False
    return True


def _engine(job) -> str:
    return job.get("engine") or "openmm"


def _gpu_loop(engine: str, worker_id: str, job: dict):
    import subprocess
    try:
        subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], check=False)
    except OSError:
        print("nvidia-smi not found", flush=True)
    w = _worker()
    while job:
        if _engine(job) != engine:
            # The next job needs the other engine's image: hand it over and stop this container.
            call = GPU_FUNCTIONS[_engine(job)].spawn(worker_id, job)
            state["running_call"] = call.object_id
            print(f"job {job['id']} needs {_engine(job)}: handed over ({call.object_id})", flush=True)
            return
        if _take(w, worker_id, job):
            w.run_job(worker_id, job, None)      # reports progress and uploads results itself
        worker_id, job = _claim(w)                 # keep going while the queue has work
    print("queue empty, GPU container stopping", flush=True)


@app.function(image=gpu_image, gpu=GPU, timeout=24 * 3600, secrets=[secret])
def gpu_worker(worker_id: str, job: dict):
    _gpu_loop("openmm", worker_id, job)


GPU_FUNCTIONS = {"openmm": gpu_worker}

if "gromacs" in ENGINES:
    @app.function(image=gmx_image, gpu=GPU, cpu=4.0, memory=8192, timeout=24 * 3600, secrets=[secret])
    def gpu_worker_gromacs(worker_id: str, job: dict):
        _gpu_loop("gromacs", worker_id, job)

    GPU_FUNCTIONS["gromacs"] = gpu_worker_gromacs


@app.function(image=light_image, secrets=[secret], timeout=300,
              schedule=modal.Period(minutes=CHECK_MINUTES))
def check_queue():
    call_id = _get("running_call")
    if call_id:
        try:
            modal.FunctionCall.from_id(call_id).get(timeout=0)
        except TimeoutError:
            print("a GPU job is still running", flush=True)
            return
        except Exception as e:  # the last GPU container crashed; its job is re-queued by the website
            print("previous GPU run ended with an error:", e, flush=True)
        state["running_call"] = ""
    w = _worker()
    wid, job = _claim(w)
    if not job:
        print("queue empty", flush=True)
        return
    fn = GPU_FUNCTIONS.get(_engine(job), gpu_worker)
    call = fn.spawn(wid, job)
    state["running_call"] = call.object_id
    print(f"started {_engine(job)} job {job['id']} on {GPU} ({call.object_id})", flush=True)


@app.local_entrypoint()
def main():
    check_queue.remote()
