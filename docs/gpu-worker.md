# GPU worker

## Modal (current setup)

`worker/modal_worker.py` runs the normal worker inside Modal containers.

- Every `MDLAB_MODAL_CHECK_MINUTES` (default 10) a small CPU function asks the site for a queued job.
- If there is one, it starts **one** GPU container (`MDLAB_MODAL_GPU`, default T4) that keeps taking jobs
  until the queue is empty, then stops, so billing stops.
- Only one GPU container runs at a time, so a long queue cannot spend the credit in parallel.
- A job that crashes the container twice is marked failed and the student's nanoseconds are refunded.
- OpenMM only on Modal (protein and protein–ligand).

```bash
pip install modal
modal setup                          # sign in in the browser
# Modal dashboard → Secrets → Create → Custom, name: mdlab
#   MDLAB_SERVER       = https://www.mdlabbd.com
#   MDLAB_WORKER_TOKEN = (same value as in Vercel)
cd worker
modal deploy modal_worker.py         # turns on the automatic check
modal run modal_worker.py            # optional: check the queue now
modal app stop mdlab-worker          # stop everything
```

Faster GPU: `export MDLAB_MODAL_GPU=L4` (or `A10`) before `modal deploy`.

**After changing anything in `worker/`, run `modal deploy modal_worker.py` again.** The site and the worker
are deployed separately, so a new analysis or protocol reaches running jobs only once the worker is
redeployed. Jobs already finished keep the figures they were analysed with.

Figures: each one is written as a 300 dpi PNG plus vector copies, `pdf,svg` by default. EPS is left out
because it is large (about 11 MB a run) and the website builds it from the PNG on request; set
`MDLAB_VECTOR_FORMATS=pdf,svg,eps` in the `mdlab` secret to store it as well.

## Self-hosted (university GPU, lab PC, rented GPU)

```bash
cd worker
conda env create -f environment.yml && conda activate mdlab-worker
export MDLAB_SERVER=https://www.mdlabbd.com
export MDLAB_WORKER_TOKEN=<same token as the site>
python worker.py --name lab-rtx3060          # runs forever, one job at a time
```

- One worker per GPU: `CUDA_VISIBLE_DEVICES=0 python worker.py --name gpu0`, `=1` for the next, and so on.
- If `gmx` is on `PATH` the worker also takes GROMACS jobs (`MDLAB_GMX` for another binary,
  `MDLAB_GMX_THREADS` for threads, `MDLAB_DISABLE_GROMACS=1` to turn it off).
- Without `openmmforcefields`/`openff-toolkit` the worker only takes protein-only jobs.
- The worker needs outgoing HTTPS only; no public IP or open port.
- `--once` exits when the queue is empty (for testing); `--platform CPU` forces CPU (`CUDA`, `OpenCL` also accepted).
