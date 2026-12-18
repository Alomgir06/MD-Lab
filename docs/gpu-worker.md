# GPU worker

## Modal (current setup)

`worker/modal_worker.py` runs the normal worker inside Modal containers.

- Every `MDLAB_MODAL_CHECK_MINUTES` (default 10) a small CPU function asks the site for a queued job.
- If there is one, it starts **one** GPU container (`MDLAB_MODAL_GPU`, default T4) that keeps taking jobs
  until the queue is empty, then stops, so billing stops.
- Only one GPU container runs at a time, so a long queue cannot spend the credit in parallel.
- A job that crashes the container twice is marked failed and the student's nanoseconds are refunded.
- OpenMM and GROMACS, protein and protein–ligand. Each engine has its own image (`gpu_worker` for OpenMM,
  `gpu_worker_gromacs` for GROMACS 2025.2 CUDA + ACPYPE + gmx_MMPBSA, 4 CPU cores). The check function claims
  any job and starts the container for its engine; a container that meets a job for the other engine hands it
  over and stops, so there is still only one GPU container at a time.
- `MDLAB_MODAL_ENGINES=openmm` before `modal deploy` turns GROMACS off. The first deploy with GROMACS builds its
  image once (several minutes); later deploys reuse it. The worker registers again by itself when its
  engines change, and the site shows GROMACS from then on.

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
  `MDLAB_GMX_THREADS` for threads, `MDLAB_DISABLE_GROMACS=1` to turn it off). With `acpype` (and AmberTools)
  it also takes GROMACS protein–ligand jobs, and with `gmx_MMPBSA` it adds MM-GBSA to them
  (`MDLAB_MMPBSA_NP` sets its MPI processes). One way:
  `conda create -n mdlab-gmx -c conda-forge python=3.12 "gromacs=2025.2=nompi_cuda*" "ambertools>=24.8,<27" acpype gmx_mmpbsa=1.7.1 mpich "numpy<2" openmm pdbfixer mdtraj matplotlib-base scipy rdkit openbabel`.
- Without `openmmforcefields`/`openff-toolkit` the worker only takes protein-only jobs.
- The worker needs outgoing HTTPS only; no public IP or open port.
- `--once` exits when the queue is empty (for testing); `--platform CPU` forces CPU (`CUDA`, `OpenCL` also accepted).
