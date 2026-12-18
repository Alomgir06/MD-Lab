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
    #   MDLAB_SERVER        = https://mdlab-bd.vercel.app
    #   MDLAB_WORKER_TOKEN  = (value of MDLAB_WORKER_TOKEN in Vercel)
    modal deploy modal_worker.py        # turns on the automatic check
    modal run modal_worker.py           # optional: check the queue right now

Stop everything:  modal app stop mdlab-worker
Faster GPU: set MDLAB_MODAL_GPU=L4 (or A10) in your shell before `modal deploy`.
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
light_image = modal.Image.debian_slim(python_version="3.11").add_local_dir(HERE, CODE, ignore=IGNORE)

app = modal.App("mdlab-worker")
state = modal.Dict.from_name("mdlab-worker-state", create_if_missing=True)
secret = modal.Secret.from_name("mdlab")

CAPS = {"platforms": ["CUDA"], "ligand": True, "gpu": f"Modal {GPU}", "engines": ["openmm"],
        "host": "modal", "os": "Modal cloud"}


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
    wid = None if fresh else _get("worker_id")
    if not wid:
        wid = w.api("POST", "/api/worker/register",
                    {"name": f"modal-{GPU.lower()}", "capabilities": CAPS})["worker_id"]
        state["worker_id"] = wid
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


@app.function(image=gpu_image, gpu=GPU, timeout=24 * 3600, secrets=[secret])
def gpu_worker(worker_id: str, job: dict):
    import subprocess
    try:
        subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], check=False)
    except OSError:
        print("nvidia-smi not found", flush=True)
    w = _worker()
    while job:
        if _take(w, worker_id, job):
            w.run_job(worker_id, job, None)      # reports progress and uploads results itself
        worker_id, job = _claim(w)                 # keep going while the queue has work
    print("queue empty, GPU container stopping", flush=True)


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
    call = gpu_worker.spawn(wid, job)
    state["running_call"] = call.object_id
    print(f"started job {job['id']} on {GPU} ({call.object_id})", flush=True)


@app.local_entrypoint()
def main():
    check_queue.remote()
