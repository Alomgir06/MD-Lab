<p align="center">
  <img src="server/static/mdlab-logo-lg.webp" alt="MD Lab" width="420">
</p>

<h3 align="center">Computational Structural Biology &amp; Molecular Simulation Platform</h3>
<p align="center"><em>From Molecular Simulation to Scientific Discovery</em></p>

<p align="center">
  <a href="https://doi.org/10.5281/zenodo.25522440"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.25522440.svg" alt="DOI"></a>
</p>

<p align="center">
  <a href="https://www.mdlabbd.com">Live site</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/deployment.md">Deployment</a> ·
  <a href="docs/gpu-worker.md">GPU worker</a> ·
  <a href="docs/cost-and-domain-plan.md">Cost plan</a>
</p>

---

**MD Lab** is a free, browser-based molecular dynamics (MD) web server built for students and early-career
researchers in Bangladesh and beyond. Upload a protein or a docked protein–ligand complex and get a finished
simulation with publication-ready analysis: no Linux, no command line and no GPU of your own needed.
Runs go to OpenMM or GROMACS on a GPU, and every run ships the input files and a ready-to-run script so you
can repeat it yourself.

Every account gets **25 ns of free simulation each month**. Longer runs use paid credit
(100 ns pack, 1,000 BDT; 30% off the first pack), payable by card or mobile banking once paid packs are switched on.

## Features

- **MD engines:** OpenMM and GROMACS, both for protein and protein–ligand systems on a GPU. GROMACS ligands
  get GAFF2/AM1-BCC parameters from ACPYPE and MM-GBSA from gmx_MMPBSA. The submit form only offers what a
  connected worker has registered.
- **Force fields:** AMBER ff14SB, ff19SB, CHARMM36 (OpenMM); AMBER99SB-ILDN, CHARMM27, AMBER03, OPLS-AA (GROMACS).
  Water models TIP3P, OPC, TIP3P-FB, SPC/E, TIP4P. Ligands parameterised with OpenFF 2.1 or GAFF 2.11 (OpenMM)
  or GAFF2 with AM1-BCC charges via ACPYPE (GROMACS, with AMBER99SB-ILDN or AMBER03).
- **Many input formats:** protein PDB, ENT, mmCIF/CIF, PQR, GRO, PDBQT; ligand SDF, MOL, MOL2, PDBQT, PDB
  (+ optional SMILES). Everything is converted to a clean protein and a protonated ligand automatically.
- **Automatic analysis (20+ plots at 300 dpi)** with CSV data and a PDF report: RMSD, RMSF, radius of gyration,
  SASA, hydrogen bonds, pairwise RMSD, clustering, PCA, free energy landscapes, DCCM, DSSP secondary structure,
  contact map, energy, temperature, density, box volume and a convergence check (block averaging, drift and
  the honest error bar on the mean). Protein–ligand runs add ligand RMSD, contacts, distance, a per-residue
  interaction fingerprint (hydrogen bond, hydrophobic, ionic, π-stacking occupancy), per-residue interaction
  energies and MM-GBSA with a block-averaged error.
- **Publication formats on demand:** figures as PNG, JPG, TIFF, PDF, SVG, EPS; data as CSV, TSV, Excel, XVG, TXT;
  structures (average, representative, cluster centres, multi-model PDB, topology + XTC).
- **Compare runs and make the figure:** up to six finished runs on one plot, each with its own colour and
  legend name (remembered in the browser), replicates grouped into a mean line with a ± SD band, an optional
  moving average over faint raw data, set axis limits, figure size, font and line width, and a download as a
  300 dpi PNG, an SVG or a CSV of exactly what is plotted. All of it runs in the browser on data the run
  already produced, so it needs no GPU time.
- **Student accounts:** projects, job queue, live status, results pages, downloads as one zip, email
  confirmation, password reset and an optional email when a run finishes.
- **Replicates in one click:** a finished run can be repeated with a new random seed and the same inputs, force
  field, box and length, so a real effect can be told apart from one trajectory's luck.
- **Your own protonation:** hydrogens are added at the chosen pH by default, or kept as they are in the uploaded
  file for structures already prepared with H++, PDB2PQR or Maestro (OpenMM; GROMACS rebuilds them with pdb2gmx).
- **Share a result:** a read-only link per job (`/s/<token>`) that anyone can open, switched on and off by its
  owner. Shared pages show the figures and downloads, never the account or the controls.
- **Repeat it yourself:** `inputs.zip` per job, with the prepared structure, every parameter, a `run_openmm.py`
  that mirrors the server's own protocol, and GROMACS `.mdp` files.
- **Admin dashboard:** usage, limits, prices, payments (SSLCommerz, bKash, Nagad, Rocket) and approvals,
  plus a storage panel that lists finished runs by size and frees space on demand: *trim* drops the
  trajectory and keeps the figures and report, *clear* removes every stored file. The run stays listed
  with its settings and summary numbers either way.
  `/admin` returns 404 for everyone except the admin.
- **Learning material:** a guide that explains every figure (what it is, how it is calculated, how to read it,
  what to watch out for), a [Bengali guide](https://www.mdlabbd.com/help/bn), sample results and a full worked
  example on `/samples`.
- **Keeps its own house:** per-user rate limits, failed-login throttling, storage caps with two-stage
  trimming of old trajectories, and a storage and email panel on `/admin`.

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
│   ├── changelog.json the entries of the public What's new page (/changelog)
│   ├── templates/     Jinja2 pages
│   └── static/        CSS, JS, logos, icons, sample results (static/samples/), team photo
├── deploy-vercel/     what Vercel runs: a small loader that starts the approved code bundle
├── worker/            GPU worker: OpenMM + GROMACS pipelines, MDTraj analysis, Modal launcher
├── tools/             make_code_bundle.py: packs server/ into the zip the Vercel loader runs
├── brand/             make_logo_assets.py: builds logo, icons and social preview from the master logo
├── tests/             tests: web layer and analysis maths in CI, plus end-to-end tests that need a GPU stack
├── docs/              architecture, deployment, GPU worker, cost and domain plan
└── .github/workflows/ CI: compiles everything, parses every template, runs the web and analysis tests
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

GROMACS: pdb2gmx → optional ligand (ACPYPE: GAFF2 + AM1-BCC, heavy-atom restraints) → dodecahedron box →
solvate → genion → steepest-descent EM → NVT 100 ps (position restraints) → NPT (C-rescale) → production
(V-rescale, C-rescale, PME, LINCS; 4 fs with HMR on GROMACS 2024+) → for complexes, MM-GBSA with gmx_MMPBSA
(GB igb 5, per-residue decomposition within 6 Å). Runs on the GPU when the build has CUDA.

## Default limits (editable on the admin page)

| Setting | Default |
|---|---|
| Free production per job / per month | 25 ns / 25 ns |
| One paid pack | 100 ns for 1,000 BDT (first pack 700 BDT) |
| Max production per job | 100 ns |
| Jobs waiting or running per student | 2 |
| Safety cap per student per month | 500 ns |
| Max atoms after solvation | 250,000 |
| Max upload | 4 MB (Vercel's request limit; 20 MB when self-hosted) |

## Status (December 2026)

- Live at **https://www.mdlabbd.com** (Vercel, region bom1; database on Supabase Postgres).
- GPU worker deployed on **Modal** (NVIDIA T4): checks the queue every 10 minutes, starts one GPU container,
  drains the queue and stops.
- Tested end to end on CPU (OpenMM 8.6.1; GROMACS 2025.4 with ACPYPE 2026.11 and gmx_MMPBSA 1.7.1, protein
  and protein–ligand); the Modal GPU worker is deployed. The GROMACS image on Modal is ready in the code and
  goes live with the next `modal deploy`.
- The code in `server/` is byte-for-byte the bundle running in production
  (`python3 tools/make_code_bundle.py out.zip` reproduces it).
- Paid packs are off (`MDLAB_PAID_PACKS=0`) until hosting moves off Vercel's non-commercial Hobby plan.

Next steps and costs are in [docs/cost-and-domain-plan.md](docs/cost-and-domain-plan.md).

### Search landing pages

`server/seo_pages.py` holds the pages people reach from Google searches such as "GROMACS online",
"protein-ligand MD simulation online", "MM-GBSA online", "MD simulation tutorial", "molecular dynamics
web servers" and a Bengali page, plus the questions on the home page. Each page is public (canonical tag
and sitemap entry), has FAQPage and breadcrumb data, and fills numbers such as the free ns from the live
settings. Write new pages in plain words; repeating a phrase does not help ranking.

## What's new page

The public page at `/changelog` (linked from the footer and the Status page) is built from
`server/changelog.json`. With every major change, add one line there in the same commit:

1. Put a new entry at the top of `entries` (newest first), or add to today's entry if it exists:
   `{"date": "YYYY-MM-DD", "title": "Short headline", "items": [...]}` (date in Bangladesh time).
2. Each item is `{"kind": "new" | "improved" | "fixed", "text": "One plain sentence for users", "link": "/page"}`;
   `link` is optional and must be a page on this site. No HTML in `text`.
3. List only major updates. Small fixes, menu, layout and wording changes stay out.
4. Run `python tests/test_web.py` (it checks the order and the fields), rebuild the code bundle and deploy as usual.

## Paying by bKash, Nagad or Rocket (manual check)

Until a payment gateway is set up, users buy packs with *Send Money* to the number in
`MDLAB_BKASH_NUMBER` / `MDLAB_NAGAD_NUMBER` / `MDLAB_ROCKET_NUMBER` (shown on /pricing and /billing; one
number may serve all three). On /billing they enter the method, packs, the amount they sent, the number they
paid from and the transaction ID. The payment is saved as pending, and the site emails the contact address
and `MDLAB_ADMIN_EMAIL`. In admin → Payments the owner compares it with the app, then presses Approve (adds the
pack's ns once and emails the buyer) or Reject (emails the buyer the reason). A transaction ID can be used
once, whatever the method; one account can have at most 3 payments waiting. Nothing is added without the
owner's approval. Buying is shown only when `MDLAB_PAID_PACKS` is not `0`.

## Tests

CI (`.github/workflows/ci.yml`) runs the first two on every push, on Python 3.11 and 3.12. They need no GPU,
no OpenMM and no MDTraj, so a run takes about a minute.

```bash
python tests/test_web.py                                       # 60+ checks: pages, auth, sharing, admin
python tests/test_payments_manual.py                           # bKash/Nagad/Rocket: form, TrxID reuse, admin check, emails
python tests/test_analysis.py                                  # 25 checks: convergence, fingerprint, energies
tests/run_local_test.sh path/to/small_protein.pdb              # full smoke test, one machine
python tests/test_tiers_payments.py http://127.0.0.1:8770 p.pdb  # 42 checks (start server in demo-payment mode)
python tests/test_tiers_payments.py --sslcommerz-only            # gateway validation with a fake gateway
python tests/test_storage.py http://127.0.0.1:8770 p.pdb         # 37 checks: uploads, results, export formats
python tests/test_formats.py p.pdb                               # 15 checks: every accepted upload format
```

## How to cite

If MD Lab ran the simulations behind your results, please cite it with its Zenodo DOI
(GitHub's "Cite this repository" button reads the same details from [`CITATION.cff`](CITATION.cff)):

> Hossain, A. (2026). *MD Lab BD: a free web server for GPU molecular dynamics of proteins and protein-ligand
> complexes* (Version v1.0.0) [Computer software]. Zenodo. https://doi.org/10.5281/zenodo.25522440

```bibtex
@software{hossain_2026_mdlab,
  author    = {Hossain, Alomgir},
  title     = {{MD Lab BD}: a free web server for {GPU} molecular dynamics of proteins and
               protein-ligand complexes},
  year      = {2026},
  version   = {v1.0.0},
  publisher = {Zenodo},
  doi       = {10.5281/zenodo.25522440},
  url       = {https://doi.org/10.5281/zenodo.25522440}
}
```

Please also cite the engine (OpenMM or GROMACS) and the analysis tools (MDTraj, DSSP); the full list is on
the site's [How to cite](https://www.mdlabbd.com/help#cite) section.

## Contact

**MD Lab**, founded by [Alomgir Hossain](https://alomgir-h.netlify.app/), University of Rajshahi, Bangladesh.
Email: contact@mdlabbd.com · Website: https://www.mdlabbd.com

## Input checks, failure reasons and worker-down alert

- **Before submit** (`server/input_checks.py`): the Submit page sends the chosen files to `/api/check-input`
  and shows what the worker's clean-up will do (chain breaks not rebuilt, metals, other molecules and
  waters removed, modified or unknown residues, several models, size against the atom limit; for ligands:
  hydrogens, 2D drawings, metals, salts, SMILES that does not match the file, distance from the protein).
  "Must fix" findings disable the Submit button and are checked again on the server; notes are saved
  with the run (`jobs.input_notes`) and shown on its page.
- **When a run fails** (`server/failure_reasons.py`): the run page and the failure email give a plain
  reason and what to do for the common OpenMM, PDBFixer, OpenFF/RDKit, GROMACS, ACPYPE and gmx_MMPBSA
  errors. The raw message and the end of the log stay under "Technical details".
- **Worker-down email**: one email to the contact address (and the admin login) when no machine has
  checked in for `worker_alert_minutes` (30) or runs have waited `queue_alert_minutes` (60) with none
  running, and one when it is fixed. The check runs at most every 5 minutes on ordinary requests; an
  outside timer can call `/api/health/workers`. Settings and a test button are in Admin.
- Tests: `python tests/test_input_checks.py`.
