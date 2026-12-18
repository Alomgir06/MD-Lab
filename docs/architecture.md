# Architecture

```
 browser ──HTTPS──► Vercel (region bom1)
                      deploy-vercel/app.py  (loader)
                        └─ loads the approved code bundle from Postgres and runs it
                             mdlab_site.py = server/app.py + templates + static
                      │
                      ▼
                    Supabase Postgres (schema mdlab)
                      users, jobs, payments, settings, files (inputs, results, media), code_bundles

 GPU worker ──HTTPS (outgoing only)──► /api/worker/*   (bearer MDLAB_WORKER_TOKEN)
   register → claim next job → download inputs → run → upload results in 3 MB parts → finish
```

## Why a loader on Vercel?

Vercel runs `deploy-vercel/app.py`, a ~100-line FastAPI app. The real site is packed by
`tools/make_code_bundle.py` into one zip, uploaded once at `/setup/code` and stored in Postgres.
The loader only runs a bundle whose sha256 equals `MDLAB_CODE_SHA256` in the Vercel settings, so
nothing else can be executed this way. Before a bundle is loaded, every page shows
"MD Lab is starting".

Sample results, the team photo and other large media are uploaded the same way at `/setup/assets`
(accepted only when their sha256 is listed in `MDLAB_ASSET_SHA256`) and served from the `files` table.

## Website (server/app.py)

- FastAPI + Jinja2, one file. Runs on SQLite + local files (`MDLAB_DATA_DIR`) when `DATABASE_URL` is not
  set, or on Postgres when it is (Vercel).
- Accounts with salted password hashes, signed session cookies, CSRF token on every form.
- Job form validates inputs, counts free and paid nanoseconds, and queues the job.
- Paid jobs are claimed first; GROMACS jobs only go to workers that report GROMACS.
- Failed runs are refunded in full; cancelled runs get the unused share back.
- Results are kept 30 days (`result_retention_days`), the free database holds 500 MB.
- Export routes make JPG/TIFF/XLSX/TSV/XVG/TXT on request from the stored PNG/CSV.

## Worker (worker/)

| File | Role |
|---|---|
| `worker.py` | Main loop: register, claim, download inputs, run, upload results, report capabilities |
| `convert.py` | Turns any accepted upload format into `protein.pdb`/`.cif` and a protonated `ligand.sdf` |
| `pipeline.py` | OpenMM protocol (PDBFixer, OpenFF/GAFF ligands, solvation, NVT, NPT, production) |
| `pipeline_gromacs.py` | GROMACS protocol (pdb2gmx → EM → NVT → NPT → production) |
| `analysis.py` | MDTraj analysis: 20+ plots (PNG/PDF/SVG/EPS), CSV data, structures, PDF report |
| `modal_worker.py` | Runs the worker on Modal GPUs, started automatically when jobs are queued |
| `environment.yml` | Conda environment for a self-hosted worker |
