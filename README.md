<p align="center">
  <img src="server/static/mdlab-logo-lg.webp" alt="MD Lab" width="420">
</p>

<h3 align="center">Computational Structural Biology &amp; Molecular Simulation Platform</h3>
<p align="center"><em>From Molecular Simulation to Scientific Discovery</em></p>

<p align="center">
  <a href="https://mdlab-bd.vercel.app">Live site</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/deployment.md">Deployment</a> ·
  <a href="docs/gpu-worker.md">GPU worker</a> ·
  <a href="docs/cost-and-domain-plan.md">Cost plan</a>
</p>

---

**MD Lab** is a free, browser-based molecular dynamics (MD) web server built for students and early-career
researchers in Bangladesh and beyond. Upload a protein or a docked protein–ligand complex, pick OpenMM or
GROMACS, and get a finished simulation with publication-ready analysis: no Linux, no command line and no
GPU of your own needed.

Every account gets **25 ns of free simulation each month**. Longer runs use paid credit
(100 ns pack, 1,000 BDT; 30% off the first pack), payable by card or mobile banking once paid packs are switched on.

## Features

- **Two MD engines:** OpenMM (protein and protein–ligand) and GROMACS (protein).
- **Force fields:** AMBER ff14SB, ff19SB, CHARMM36 (OpenMM); AMBER99SB-ILDN, CHARMM27, AMBER03, OPLS-AA (GROMACS).
  Water models TIP3P, OPC, TIP3P-FB, SPC/E. Ligands parameterised with OpenFF 2.1 or GAFF 2.11.
- **Many input formats:** protein PDB, ENT, mmCIF/CIF, PQR, GRO, PDBQT; ligand SDF, MOL, MOL2, PDBQT, PDB
  (+ optional SMILES). Everything is converted to a clean protein and a protonated ligand automatically.
- **Automatic analysis (20+ plots at 300 dpi)** with CSV data and a PDF report: RMSD, RMSF, radius of gyration,
  SASA, hydrogen bonds, pairwise RMSD, clustering, PCA, free energy landscapes, DCCM, DSSP secondary structure,
  contact map, energy, temperature, density and box volume. Protein–ligand runs add ligand RMSD, contacts,
  distance and MM-GBSA.
- **Publication formats on demand:** figures as PNG, JPG, TIFF, PDF, SVG, EPS; data as CSV, TSV, Excel, XVG, TXT;
  structures (average, representative, cluster centres, multi-model PDB, topology + XTC).
- **Student accounts:** projects, job queue, live status, results pages, downloads as one zip.
- **Admin dashboard:** usage, limits, prices, payments (SSLCommerz, bKash, Nagad, Rocket) and approvals.
  `/admin` returns 404 for everyone except the admin.
- **Learning material:** guided help, sample results and a full worked example on `/samples`.

## How it fits together

```
 students ──HTTPS──► website (FastAPI on Vercel, Postgres on Supabase)
                          ▲
                          │ HTTPS, outgoing only (pull next job, upload results in 3 MB pieces)
                          │
                    GPU worker(s): Modal T4 (auto start/stop), university GPU, lab PC or rented GPU
```

The website never runs simulations. Any number of GPU machines run `worker/worker.py` (or
`worker/modal_worker.py` on Modal), ask the website for the next queued job, run it and upload the results.
A worker needs no public IP address. See [docs/architecture.md](docs/architecture.md).

## Repository layout

```
md-lab/
├── server/            FastAPI website: accounts, job form, queue, results, admin, worker API
│   ├── app.py         the whole site (deployed as mdlab_site.py inside the code bundle)
│   ├── templates/     Jinja2 pages
│   └── static/        CSS, JS, logos, icons, sample results (static/samples/), team photo
├── deploy-vercel/     what Vercel runs: a small loader that starts the approved code bundle
├── worker/            GPU worker: OpenMM + GROMACS pipelines, MDTraj analysis, Modal launcher
├── tools/             make_code_bundle.py: packs server/ into the zip the Vercel loader runs
├── brand/             make_logo_assets.py: builds logo, icons and social preview from the master logo
├── tests/             end-to-end tests (tiers, payments, storage, upload formats)
└── docs/              architecture, deployment, GPU worker, cost and domain plan
```

## Quick start (local, CPU is fine)

```bash
cd server
pip install -r requirements.txt
export MDLAB_SECRET=$(python3 -c "import secrets;print(secrets.token_hex(32))")
export MDLAB_WORKER_TOKEN=$(python3 -c "import secrets;print(secrets.token_hex(24))")
export MDLAB_ADMIN_EMAIL=you@example.com MDLAB_ADMIN_PASSWORD='a long password'
export MDLAB_DATA_DIR=./data
uvicorn app:app --port 8000          # open http://127.0.0.1:8000
```

In a second terminal, run a worker against it:

```bash
cd worker
conda env create -f environment.yml && conda activate mdlab-worker
export MDLAB_SERVER=http://127.0.0.1:8000 MDLAB_WORKER_TOKEN=<same token>
python worker.py --name my-pc --platform CPU      # use CUDA on an NVIDIA GPU
```

All settings are listed in [`.env.example`](.env.example). **Never commit real secrets.**

## Simulation protocol (OpenMM)

PDBFixer clean-up (removes heterogens, fills internal gaps ≤10 residues, adds missing atoms and hydrogens at
pH) → optional ligand (OpenFF 2.1 or GAFF 2.11) → solvation (padding, NaCl, neutralised) → minimisation →
NVT with heavy-atom restraints (10 kcal/mol/Å²) → NPT with restraints tapered to zero → unrestrained NPT
production (LangevinMiddle 1/ps, MC barostat, PME, 1.0 nm cutoff, HBond constraints; optional 4 fs with
hydrogen mass repartitioning).

GROMACS: pdb2gmx → dodecahedron box → solvate → genion → steepest-descent EM → NVT 100 ps (position
restraints) → NPT (C-rescale) → production (V-rescale, C-rescale, PME, LINCS; 4 fs with HMR on GROMACS 2024+).

## Default limits (editable on the admin page)

| Setting | Default |
|---|---|
| Free production per job / per month | 25 ns / 25 ns |
| One paid pack | 100 ns for 1,000 BDT (first pack 700 BDT) |
| Max production per job | 100 ns |
| Jobs waiting or running per student | 2 |
| Safety cap per student per month | 500 ns |
| Max atoms after solvation | 250,000 |
| Max upload | 20 MB |

## Status (December 2026)

- Live at **https://mdlab-bd.vercel.app** (Vercel, region bom1; database on Supabase Postgres).
- GPU worker deployed on **Modal** (NVIDIA T4): checks the queue every 10 minutes, starts one GPU container,
  drains the queue and stops.
- Tested end to end on CPU (OpenMM 8.6.1, GROMACS 2023.3); the Modal GPU worker is deployed.
- The code in `server/` is byte-for-byte the bundle running in production
  (`python3 tools/make_code_bundle.py out.zip` reproduces it).
- Paid packs are off (`MDLAB_PAID_PACKS=0`) until hosting moves off Vercel's non-commercial Hobby plan.

Next steps and costs are in [docs/cost-and-domain-plan.md](docs/cost-and-domain-plan.md).

## Tests

```bash
tests/run_local_test.sh path/to/small_protein.pdb              # full smoke test, one machine
python tests/test_tiers_payments.py http://127.0.0.1:8770 p.pdb  # 42 checks (start server in demo-payment mode)
python tests/test_tiers_payments.py --sslcommerz-only            # gateway validation with a fake gateway
python tests/test_storage.py http://127.0.0.1:8770 p.pdb         # 37 checks: uploads, results, export formats
python tests/test_formats.py p.pdb                               # 15 checks: every accepted upload format
```

## Contact

**MD Lab**, founded by [Alomgir Hossain](https://alomgir-h.netlify.app/), University of Rajshahi, Bangladesh.
Email: mdlabbd3@gmail.com · Website: https://mdlab-bd.vercel.app
