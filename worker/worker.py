"""MD Lab GPU worker.

Run this on any machine with a GPU (your lab PC, a university server, or a rented
cloud GPU). It asks the MD Lab website for queued jobs over HTTPS, runs them with
OpenMM or GROMACS and uploads the results. The machine needs no public IP: it only makes
outgoing requests.

    export MDLAB_SERVER=https://mdlab.example.org
    export MDLAB_WORKER_TOKEN=...   # same value as on the server
    python worker.py --name lab-rtx3060
"""
from __future__ import annotations

import argparse
import io
import json
import os
import platform
import shutil
import socket
import sys
import time
import traceback
import urllib.error
import urllib.request
import uuid
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SERVER = os.environ.get("MDLAB_SERVER", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.environ.get("MDLAB_WORKER_TOKEN", "")
WORK = os.environ.get("MDLAB_WORKER_DIR", os.path.expanduser("~/mdlab-worker"))


def api(method, path, data=None, raw=False, files=None, timeout=60):
    url = SERVER + path
    headers = {"Authorization": f"Bearer {TOKEN}"}
    body = None
    if files is not None:
        boundary = uuid.uuid4().hex
        buf = io.BytesIO()
        for k, v in (data or {}).items():
            buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
        for k, (fname, content) in files.items():
            buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fname}\"\r\n"
                      f"Content-Type: application/octet-stream\r\n\r\n".encode())
            buf.write(content)
            buf.write(b"\r\n")
        buf.write(f"--{boundary}--\r\n".encode())
        body = buf.getvalue()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status == 204:
            return None
        payload = r.read()
        return payload if raw else json.loads(payload or b"null")


def capabilities():
    import openmm as mm
    plats = [mm.Platform.getPlatform(i).getName() for i in range(mm.Platform.getNumPlatforms())]
    try:
        import openff.toolkit  # noqa: F401
        import openmmforcefields  # noqa: F401
        ligand = True
    except ImportError:
        ligand = False
    gpu = "CPU only"
    if "CUDA" in plats:
        try:
            import subprocess
            gpu = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                 capture_output=True, text=True, timeout=10).stdout.strip().splitlines()[0]
        except Exception:
            gpu = "NVIDIA GPU"
    engines = ["openmm"]
    ligand_engines = ["openmm"] if ligand else []
    gmx = os.environ.get("MDLAB_GMX", "gmx")
    if shutil.which(gmx) and os.environ.get("MDLAB_DISABLE_GROMACS") != "1":
        engines.append("gromacs")
        import pipeline_gromacs
        if pipeline_gromacs.ligand_tools_available():  # ACPYPE (with AmberTools) for GAFF2 ligands
            ligand_engines.append("gromacs")
    return {"platforms": plats, "ligand": ligand, "ligand_engines": ligand_engines, "gpu": gpu,
            "openmm": mm.__version__, "engines": engines, "host": socket.gethostname(), "os": platform.platform()}


def run_job(worker_id, job, platform_name):
    import pipeline

    jid = job["id"]
    wd = os.path.join(WORK, jid)
    shutil.rmtree(wd, ignore_errors=True)
    os.makedirs(os.path.join(wd, "input"))
    for fname in job["inputs"]:
        content = api("GET", f"/api/worker/jobs/{jid}/input/{fname}", raw=True)
        with open(os.path.join(wd, "input", fname), "wb") as f:
            f.write(content)

    last = {"t": 0.0}
    stage_weights = {"prepare": (0, 3), "minimize": (3, 5), "nvt": (5, 9), "npt": (9, 13),
                     "production": (13, 96), "analysis": (96, 100)}

    def progress(stage, frac, ns_day=None, msg=None):
        a, b = stage_weights.get(stage, (0, 100))
        pct = a + (b - a) * frac
        now = time.time()
        if now - last["t"] < 20 and frac not in (0.0, 1.0):
            return False
        last["t"] = now
        tail = ""
        lp = os.path.join(wd, "log.txt")
        if os.path.exists(lp):
            tail = "".join(open(lp).readlines()[-15:])
        try:
            r = api("POST", f"/api/worker/jobs/{jid}/progress",
                    {"worker_id": worker_id, "stage": stage, "percent": round(pct, 1),
                     "ns_per_day": round(ns_day, 1) if ns_day else None, "log": tail, "note": msg})
            return bool(r and r.get("cancel"))
        except Exception as e:
            print("progress report failed:", e, flush=True)
            return False

    status, error = "done", None
    engine = (job.get("engine") or job["params"].get("engine") or "openmm").lower()
    try:
        if engine == "gromacs":
            import pipeline_gromacs
            pipeline_gromacs.run(wd, job["params"], progress, platform_name)
        else:
            pipeline.run(wd, job["params"], progress, platform_name)
    except pipeline.Cancelled:
        status, error = "cancelled", "Cancelled"
    except Exception as e:
        status, error = "failed", f"{type(e).__name__}: {e}"
        with open(os.path.join(wd, "log.txt"), "a") as f:
            f.write(traceback.format_exc())
        traceback.print_exc()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if os.path.exists(os.path.join(wd, "log.txt")):
            z.write(os.path.join(wd, "log.txt"), "log.txt")
        rdir = os.path.join(wd, "results")
        if os.path.isdir(rdir):
            for fn in sorted(os.listdir(rdir)):
                z.write(os.path.join(rdir, fn), fn)
    # Upload in pieces of 3 MB: some hosts (e.g. Vercel) refuse requests larger than 4.5 MB.
    blob = buf.getvalue()
    piece = 3 * 1024 * 1024
    pieces = [blob[i:i + piece] for i in range(0, len(blob), piece)]
    for i, chunk in enumerate(pieces):
        for attempt in range(4):
            try:
                api("POST", f"/api/worker/jobs/{jid}/part", {"worker_id": worker_id, "index": i},
                    files={"part": (f"part{i}.bin", chunk)}, timeout=600)
                break
            except Exception as e:  # network hiccup: wait and try again
                if attempt == 3:
                    raise
                print(f"upload of part {i} failed ({e}); retrying", flush=True)
                time.sleep(10 * (attempt + 1))
    api("POST", f"/api/worker/jobs/{jid}/finish", {"worker_id": worker_id, "status": status, "error": error or "",
                                                     "parts": len(pieces)}, files={}, timeout=600)
    if os.environ.get("MDLAB_KEEP_WORKDIR") != "1":
        shutil.rmtree(wd, ignore_errors=True)
    print(f"job {jid} -> {status}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default=socket.gethostname())
    ap.add_argument("--platform", default=None, help="CUDA, OpenCL or CPU (default: best available)")
    ap.add_argument("--once", action="store_true", help="exit when the queue is empty (for testing)")
    ap.add_argument("--poll", type=int, default=15)
    a = ap.parse_args()
    if not TOKEN:
        sys.exit("Set MDLAB_WORKER_TOKEN")
    caps = capabilities()
    print("worker capabilities:", caps, flush=True)
    worker_id = api("POST", "/api/worker/register", {"name": a.name, "capabilities": caps})["worker_id"]
    while True:
        try:
            job = api("POST", "/api/worker/claim", {"worker_id": worker_id, "engines": caps["engines"],
                                                    "ligand": caps["ligand"]})
        except urllib.error.URLError as e:
            print("server unreachable:", e, flush=True)
            time.sleep(a.poll)
            continue
        if job:
            run_job(worker_id, job, a.platform)
            continue
        if a.once:
            break
        time.sleep(a.poll)


if __name__ == "__main__":
    main()
