"""Landing pages for the words people type when they look for a molecular dynamics server.

Each page answers one search ("GROMACS online", "protein-ligand MD simulation online",
"MM-GBSA online", ...) in plain words, links to the others and ends with a short FAQ that is
also sent to search engines as FAQPage data. The text is ours and describes what MD Lab really
does; numbers that live in the settings table ({free_ns}, {max_ns}) are filled in when the page
is shown, so the pages never disagree with Pricing.

Every page here is public: app.py adds each slug to PUBLIC_PAGES, so it gets a canonical tag
and a sitemap entry. Keep the words natural. Repeating a phrase many times does not help
ranking and can hurt it.
"""
from __future__ import annotations

# Questions shown on the home page and sent as FAQPage data there.
HOME_FAQ = [
    ("Is MD Lab a free molecular dynamics simulation web server?",
     "Yes. Every account gets {free_ns} ns of molecular dynamics simulation every month at no cost, with free "
     "runs of up to {max_ns} ns. You only pay if you want longer runs."),
    ("Do I need to install GROMACS, OpenMM or anything else?",
     "No. MD Lab runs the whole simulation on a GPU server. You upload a structure in your web browser and download "
     "the results, so you can run an MD simulation online from any computer, even a phone."),
    ("Can I run a protein-ligand MD simulation online?",
     "Yes. Upload the protein and your docked ligand as an SDF, MOL2 or AutoDock Vina PDBQT file. MD Lab builds the ligand parameters "
     "(OpenFF or GAFF2), solvates the complex, runs it and gives ligand RMSD, contacts, hydrogen bonds and "
     "MM-GBSA binding free energy."),
    ("Which MD engines and force fields are available?",
     "OpenMM with AMBER ff14SB, ff19SB or CHARMM36, and GROMACS with AMBER99SB-ILDN, CHARMM27, AMBER03 or "
     "OPLS-AA/L. Water, ions, box size, temperature, time step and run length can be changed on the form."),
    ("What results do I get after the simulation?",
     "The trajectory and topology, final and representative structures, more than 20 analyses (RMSD, RMSF, "
     "radius of gyration, SASA, hydrogen bonds, PCA, free energy landscape, DCCM, DSSP, clustering), figures "
     "at 300 dpi, the data as CSV or Excel, a PDF report and a methods paragraph for your paper."),
    ("Can I use MD Lab results in a publication?",
     "Yes. The Methods page lists every setting and software version, each run has its own methods paragraph, "
     "and MD Lab has a DOI so you can cite it."),
]

# Shown under "Run molecular dynamics online" on the home page and at the foot of each landing page.
TOOL_LINKS = [
    ("/gromacs-online", "GROMACS online", "Run GROMACS in the browser, with gmx_MMPBSA for complexes"),
    ("/openmm-online", "OpenMM online", "OpenMM on a GPU with AMBER or CHARMM force fields"),
    ("/protein-ligand-md-simulation", "Protein-ligand MD simulation", "Test whether a docked ligand stays bound"),
    ("/mm-gbsa-online", "MM-GBSA online", "Binding free energy and per-residue energy from your trajectory"),
    ("/md-simulation-tutorial", "MD simulation tutorial", "Step by step, from a PDB file to a finished report"),
    ("/molecular-dynamics-web-servers", "MD web servers compared", "Free and paid ways to run MD without a cluster"),
    ("/bn/molecular-dynamics-simulation", "বাংলায় MD সিমুলেশন", "অনলাইনে ফ্রি মলিকুলার ডাইনামিক্স সিমুলেশন"),
]

PAGES: dict[str, dict] = {}


def _page(slug, **kw):
    kw.setdefault("lang", "en")
    kw["slug"] = slug
    PAGES[slug] = kw


_page(
    "/gromacs-online",
    title="GROMACS Online: Free GROMACS MD Simulation Web Server | MD Lab",
    description="Run GROMACS online for free. Upload a protein or protein-ligand complex and MD Lab runs pdb2gmx, "
                "solvation, ions, minimization, NVT, NPT and production MD on a GPU, then gmx_MMPBSA and 20+ analyses.",
    crumb="GROMACS online",
    eyebrow="GROMACS online",
    h1='Run GROMACS online, <span class="grad-text">without installing it.</span>',
    lead="MD Lab runs a complete GROMACS molecular dynamics simulation in the cloud on a GPU. You upload a structure "
         "and choose the force field, water and length. MD Lab writes the .mdp files, runs every gmx step and hands "
         "back the trajectory, the plots and a report.",
    sections=[
        dict(h2="The GROMACS steps MD Lab runs for you",
             steps=["Clean the protein with PDBFixer and build the topology with gmx pdb2gmx",
                    "For a complex, make GAFF2 ligand parameters with AM1-BCC charges through ACPYPE",
                    "Put the system in a rhombic dodecahedron box, add water and 0.15 M NaCl with gmx solvate and genion",
                    "Minimize with steepest descent, then equilibrate under NVT and NPT with position restraints",
                    "Run unrestrained NPT production MD with gmx mdrun on the GPU",
                    "Analyse the trajectory and, for complexes, run gmx_MMPBSA for the binding free energy"]),
        dict(h2="Force fields and settings",
             paras=["Protein force fields: AMBER99SB-ILDN (default), CHARMM27, AMBER03 or OPLS-AA/L (complexes use "
                    "AMBER). Water: TIP3P, SPC/E or TIP4P depending on the force field. Temperature, pressure, salt, "
                    "box padding, time step (2 fs, or 4 fs with hydrogen mass repartitioning) and run length are "
                    "yours to choose. The full GROMACS protocol, with every value, is on the "
                    '<a href="/methods#gromacs">Methods page</a>.']),
        dict(h2="What you download",
             bullets=["Trajectory (XTC) and topology, final and representative structures as PDB",
                      "RMSD, RMSF, radius of gyration, SASA, hydrogen bonds, DSSP, PCA, free energy landscape, DCCM, "
                      "contact map and clustering, as figures and CSV",
                      "For complexes: ligand RMSD, interactions, gmx_MMPBSA ΔG and per-residue decomposition",
                      "A PDF report, a methods paragraph and the GROMACS input files to rerun the job yourself"]),
        dict(h2="GROMACS or OpenMM?",
             paras=['Both give a standard all-atom simulation. Choose GROMACS if your lab or your supervisor already '
                    'uses it or you want gmx_MMPBSA; choose <a href="/openmm-online">OpenMM</a> for the newer AMBER '
                    'ff19SB or CHARMM36 force fields and OpenFF ligand parameters.']),
    ],
    faq=[
        ("Can I run GROMACS online for free?",
         "Yes. MD Lab gives {free_ns} ns of GROMACS or OpenMM simulation free every month, with runs of up to "
         "{max_ns} ns."),
        ("Can I upload my own .mdp or .top files?",
         "Not at the moment. MD Lab builds the topology and parameter files from your structure with a fixed, "
         "documented protocol, so results are comparable and the methods are easy to report."),
        ("Does GROMACS online support protein-ligand complexes?",
         "Yes. The ligand gets GAFF2 parameters through ACPYPE, and the binding free energy is calculated with "
         "gmx_MMPBSA."),
    ],
)

_page(
    "/openmm-online",
    title="OpenMM Online: Free OpenMM Molecular Dynamics on GPU | MD Lab",
    description="Run OpenMM molecular dynamics online for free on a GPU. AMBER ff14SB, ff19SB or CHARMM36, ligands "
                "with OpenFF 2.1 or GAFF2, MM-GBSA and 20+ automatic analyses, all from your web browser.",
    crumb="OpenMM online",
    eyebrow="OpenMM online",
    h1='OpenMM molecular dynamics, <span class="grad-text">online and on a GPU.</span>',
    lead="MD Lab sets up and runs OpenMM simulations for you: PDBFixer cleans the protein, openmmforcefields "
         "parameterizes the ligand, and the production run uses the CUDA platform. You only fill in a form.",
    sections=[
        dict(h2="How an OpenMM run is set up",
             steps=["PDBFixer removes heterogens and crystal waters, rebuilds short gaps and missing atoms, and adds "
                    "hydrogens at your pH (or keeps the hydrogens in your file)",
                    "The ligand is read with RDKit and parameterized with OpenFF 2.1 Sage or GAFF2, AM1-BCC charges",
                    "The system is solvated in a cubic box with Na⁺/Cl⁻ to 0.15 M",
                    "L-BFGS minimization, then restrained NVT and NPT equilibration with the restraints lowered in steps",
                    "Unrestrained NPT production with the Langevin middle integrator and a Monte Carlo barostat",
                    "Analysis with MDTraj and, for complexes, MM-GBSA with the GBn2 implicit solvent model"]),
        dict(h2="Force fields and water models",
             paras=["Proteins: AMBER ff14SB (default), AMBER ff19SB or CHARMM36. Water: TIP3P, TIP3P-FB, OPC or "
                    "SPC/E with AMBER, CHARMM TIP3P or SPC/E with CHARMM36. Ligands: OpenFF 2.1.0 Sage or GAFF 2.11. "
                    'Each value is listed on the <a href="/methods#openmm">Methods page</a>.']),
        dict(h2="Why run OpenMM as a web service",
             paras=["OpenMM is fast on GPUs, but installing it with CUDA, PDBFixer, openmmforcefields and AmberTools "
                    "takes time and a suitable graphics card. MD Lab already has all of it on GPU machines, records "
                    "every software version with your run, and gives you the scripts to repeat it later."]),
    ],
    faq=[
        ("Is OpenMM online free on MD Lab?",
         "Yes, within the free monthly allowance of {free_ns} ns, with runs of up to {max_ns} ns."),
        ("Can I use ff19SB with OPC water?",
         "Yes. Pick AMBER ff19SB and the OPC water model on the submit form."),
        ("How does MD Lab calculate MM-GBSA with OpenMM?",
         "Single-trajectory MM-GBSA on evenly spaced frames with OpenMM's GBn2 model, plus per-residue interaction "
         'energies. See <a href="/mm-gbsa-online">MM-GBSA online</a>.'),
    ],
)

_page(
    "/protein-ligand-md-simulation",
    title="Protein-Ligand MD Simulation Online, Free | MD Lab",
    description="Run a protein-ligand MD simulation online for free: upload your docked complex, and MD Lab builds "
                "ligand parameters, runs GROMACS or OpenMM on a GPU and reports ligand RMSD, interactions and "
                "MM-GBSA binding free energy.",
    crumb="Protein-ligand MD simulation",
    eyebrow="Protein-ligand MD simulation",
    h1='Does your docked ligand stay bound? <span class="grad-text">Run the MD and see.</span>',
    lead="Docking gives one frozen pose. A protein-ligand molecular dynamics simulation shows whether that pose "
         "holds in water at body temperature. MD Lab runs it online from your docking output, with the ligand "
         "parameters built for you.",
    sections=[
        dict(h2="What to upload",
             bullets=["The protein as PDB or mmCIF, or a PDB ID",
                      "The docked ligand as SDF, MOL, MOL2 or AutoDock Vina PDBQT (first pose), in the same coordinate frame as the "
                      "protein; missing hydrogens are added for you",
                      "A SMILES string for PDBQT or PDB ligands, so bond orders and charge are copied exactly",
                      "MD Lab checks the files before the run and tells you in plain words if something will fail"]),
        dict(h2="What the analysis tells you",
             bullets=["<b>Ligand RMSD</b> after fitting the protein: a flat line means the pose is stable",
                      "<b>Contacts</b>: hydrogen bonds, hydrophobic, ionic and π-stacking contacts, and which residues "
                      "hold the ligand",
                      "<b>MM-GBSA ΔG</b> and <b>per-residue energy</b>: which residues contribute most to binding",
                      "<b>Protein stability</b>: backbone RMSD, RMSF, Rg, SASA and secondary structure"]),
        dict(h2="Good practice",
             paras=["Run at least two replicates with different seeds before drawing a conclusion, and compare them "
                    "on the Compare page. Compare your ligand with a known binder or the co-crystal ligand run the "
                    'same way. The <a href="/md-simulation-tutorial">step-by-step tutorial</a> walks through a '
                    "complete complex run."]),
    ],
    faq=[
        ("Is a protein-ligand MD simulation free on MD Lab?",
         "Yes. Complexes are included in the free {free_ns} ns per month, with OpenMM or GROMACS."),
        ("Which ligand file format is best?",
         "SDF straight from your docking program. MOL and MOL2 work the same way. PDBQT from AutoDock Vina also "
         "works if you add the ligand's SMILES, because PDBQT does not store double bonds or charges."),
        ("How long should a protein-ligand simulation be?",
         "Many student papers report 50 to 100 ns per replicate. A short free run is a good first check that the "
         "system is set up well before you spend time on longer runs."),
    ],
)

_page(
    "/mm-gbsa-online",
    title="MM-GBSA Online: Free Binding Free Energy Calculation | MD Lab",
    description="Calculate MM-GBSA binding free energy online from a protein-ligand MD simulation. MD Lab runs the "
                "simulation, then gmx_MMPBSA (GROMACS) or OpenMM GBn2, with per-residue energy decomposition.",
    crumb="MM-GBSA online",
    eyebrow="MM-GBSA online",
    h1='MM-GBSA binding free energy, <span class="grad-text">calculated for you.</span>',
    lead="MM-GBSA estimates how strongly a ligand binds from the frames of a molecular dynamics simulation. "
         "On MD Lab it runs automatically at the end of every protein-ligand simulation, with no scripts to write.",
    sections=[
        dict(h2="How MD Lab calculates it",
             paras=["MD Lab uses the single-trajectory approach: ΔG<sub>bind</sub> = G(complex) − G(receptor) − "
                    "G(ligand), averaged over evenly spaced frames of the production run, without an entropy term.",
                    "With <b>GROMACS</b>, the calculation is done by gmx_MMPBSA with the OBC II generalized Born model "
                    "and per-residue decomposition for residues near the ligand. With <b>OpenMM</b>, MD Lab uses the "
                    "GBn2 model and reports Coulomb and Lennard-Jones energies between each residue and the ligand."]),
        dict(h2="Reading the numbers",
             bullets=["A more negative ΔG means stronger predicted binding",
                      "MM-GBSA is best for ranking similar ligands on the same protein, not for exact affinities",
                      "Check that the ligand RMSD is stable before you trust the average",
                      "Per-residue energies show the hot-spot residues to discuss in your paper"]),
    ],
    faq=[
        ("Can I calculate MM-GBSA online for free?",
         "Yes. MM-GBSA comes with every protein-ligand run, including free runs."),
        ("Is it MM-GBSA or MM-PBSA?",
         "MD Lab reports generalized Born (MM-GBSA). The Poisson-Boltzmann variant is slower and is not run."),
        ("Can I upload my own trajectory for MM-GBSA?",
         "Not at the moment. MM-GBSA runs on simulations made on MD Lab, so the topology and trajectory always match."),
    ],
)

_page(
    "/md-simulation-tutorial",
    title="MD Simulation Tutorial: Run Molecular Dynamics Online | MD Lab",
    description="A step-by-step molecular dynamics simulation tutorial for beginners: run a protein or protein-ligand "
                "MD simulation online on MD Lab's web server and learn to read RMSD, RMSF, Rg and MM-GBSA results.",
    crumb="MD simulation tutorial",
    eyebrow="Tutorial",
    h1='Your first MD simulation, <span class="grad-text">step by step.</span>',
    lead="This tutorial takes you from a PDB file to a finished molecular dynamics report on MD Lab's free web "
         "server. It takes about ten minutes of your time; the simulation itself runs on our GPU.",
    sections=[
        dict(h2="Before you start",
             bullets=["A free MD Lab account (email and password)",
                      "A protein: a PDB ID such as 1AKI, or your own PDB or mmCIF file",
                      "For a complex: the docked ligand as SDF, MOL2 or PDBQT"]),
        dict(h2="Run the simulation",
             steps=['Sign up and open <b>New simulation</b> from the menu',
                    "Choose <b>Protein</b> or <b>Protein-ligand</b>, then upload your files or type a PDB ID",
                    "Read the automatic input check and fix anything marked as blocking",
                    "Pick the engine (OpenMM or GROMACS); keep the default force field and water if you are unsure",
                    "Set the production length (up to {max_ns} ns on the free plan) and press Submit",
                    "Follow the job page as it moves through preparation, minimization, NVT, NPT and production",
                    "When it is done, open the results, the PDF report and the downloads"]),
        dict(h2="Read the results",
             bullets=["<b>RMSD</b> levels off when the protein has settled; keep rising means it is still changing",
                      "<b>RMSF</b> shows flexible loops and termini as peaks",
                      "<b>Radius of gyration</b> stays steady for a compact, folded protein",
                      "<b>Ligand RMSD and contacts</b> tell you whether the pose held",
                      "<b>MM-GBSA</b> ranks ligands by predicted binding strength",
                      'Every plot is explained in the <a href="/help">guide</a>; real examples are on the '
                      '<a href="/samples">samples page</a>']),
        dict(h2="Write it up",
             paras=['Copy the run\'s methods paragraph from its page, cite MD Lab and the engines listed on the '
                    '<a href="/methods">Methods page</a>, and export the figures at 300 dpi. Prefer video? Watch the '
                    '<a href="/#tutorial">three-and-a-half-minute tutorial</a>, or read the '
                    '<a href="/help/bn">বাংলা গাইড</a>.']),
    ],
    faq=[
        ("Is this tutorial suitable for beginners?",
         "Yes. It assumes no Linux or programming knowledge. Everything happens in the browser."),
        ("Which protein is good for a first test?",
         "Hen egg-white lysozyme (PDB 1AKI) or villin headpiece (PDB 1VII). Both are small and run quickly."),
        ("Can I repeat the run on my own computer later?",
         "Yes. Each run includes the input files and a script for OpenMM or GROMACS."),
    ],
)

_page(
    "/molecular-dynamics-web-servers",
    title="Best Free Molecular Dynamics Simulation Web Servers (2026) | MD Lab",
    description="Ways to run molecular dynamics without a cluster: free MD web servers such as MD Lab, WebGro and "
                "MDWeb, input builders such as CHARMM-GUI, Google Colab notebooks and paid cloud GPU platforms.",
    crumb="MD web servers compared",
    eyebrow="MD web servers compared",
    h1='Where to run molecular dynamics <span class="grad-text">without a cluster.</span>',
    lead="If you search for a molecular dynamics simulation web server, you will find tools that do very different "
         "jobs. Some run the simulation for you, some only prepare input files, and some are paid cloud services. "
         "This page sorts them so you can pick the right one.",
    sections=[
        dict(h2="Servers that run the whole simulation",
             bullets=['<b>MD Lab</b> (this site): OpenMM or GROMACS on GPU, proteins and protein-ligand complexes, '
                      '20+ analyses, MM-GBSA and a PDF report; {free_ns} ns free each month, guides in English and '
                      'Bengali',
                      "<b>WebGro</b> (University of Arkansas for Medical Sciences): an automated GROMACS tool for "
                      "proteins alone or with ligands, after registration",
                      "<b>MDWeb</b> (IRB Barcelona): prepares systems from PDB structures and runs short simulations, "
                      "with setups for AMBER, NAMD and GROMACS"]),
        dict(h2="Tools that prepare inputs for you to run",
             bullets=["<b>CHARMM-GUI</b>: builds input files for GROMACS, AMBER, NAMD, OpenMM and CHARMM, including "
                      "membranes; you run the simulation on your own computer or cluster",
                      "<b>Google Colab notebooks</b> such as Making it Rain: free GPUs in a notebook, but sessions are "
                      "time-limited and you work in Python cells",
                      "<b>Self-hosted apps</b> such as VisualDynamics: open-source web interfaces for GROMACS that you "
                      "install on your own server"]),
        dict(h2="Paid cloud platforms",
             paras=["Commercial services such as Neurosnap, Tamarind Bio, MDSim360 and BioDockify run GROMACS or "
                    "OpenMM on cloud GPUs and usually charge in credits or per nanosecond, often with some free "
                    "credit at sign-up. Check each site's current pricing."]),
        dict(h2="How to choose",
             bullets=["<b>Student with no GPU</b>: a server that runs everything and has a free tier, such as MD Lab",
                      "<b>Membrane or unusual systems</b>: CHARMM-GUI inputs on a cluster",
                      "<b>Need full control of every file</b>: a Colab notebook or your own GROMACS install",
                      "<b>Large screening projects with a budget</b>: a paid cloud platform"],
             paras=["Information about other services was checked in December 2026 and may change."]),
    ],
    faq=[
        ("What is the best free molecular dynamics web server?",
         "It depends on your system. For proteins and protein-ligand complexes with analysis done for you, MD Lab "
         "and WebGro both run the simulation for free. For membranes, CHARMM-GUI builds the inputs."),
        ("Is CHARMM-GUI a simulation server?",
         "No. CHARMM-GUI prepares input files; the simulation itself runs on your own computer or cluster."),
        ("Can I run molecular dynamics online with no installation at all?",
         "Yes. MD Lab and the other servers on this page work entirely in the web browser."),
    ],
)

_page(
    "/bn/molecular-dynamics-simulation",
    lang="bn",
    title="অনলাইনে ফ্রি মলিকুলার ডাইনামিক্স সিমুলেশন (MD Simulation) | MD Lab BD",
    description="MD Lab BD বাংলাদেশের একটি ফ্রি মলিকুলার ডাইনামিক্স সিমুলেশন ওয়েব সার্ভার। কোনো সফটওয়্যার ইনস্টল ছাড়াই "
                "GROMACS বা OpenMM দিয়ে প্রোটিন ও প্রোটিন-লিগ্যান্ড MD সিমুলেশন চালান, সাথে MM-GBSA আর PDF রিপোর্ট।",
    crumb="বাংলায় MD সিমুলেশন",
    eyebrow="মলিকুলার ডাইনামিক্স সিমুলেশন",
    h1='অনলাইনে ফ্রি মলিকুলার ডাইনামিক্স সিমুলেশন, <span class="grad-text">বাংলায়।</span>',
    lead="MD Lab BD একটি মলিকুলার ডাইনামিক্স সিমুলেশন ওয়েব সার্ভার। ব্রাউজারে প্রোটিন বা প্রোটিন-লিগ্যান্ড কমপ্লেক্স আপলোড "
         "করলে GPU সার্ভারে পুরো MD সিমুলেশন চলে, আর বিশ্লেষণসহ ফলাফল আপনি ডাউনলোড করেন। প্রতি মাসে {free_ns} ns ফ্রি।",
    sections=[
        dict(h2="মলিকুলার ডাইনামিক্স সিমুলেশন কী",
             paras=["মলিকুলার ডাইনামিক্স (MD) সিমুলেশনে পানির মধ্যে প্রোটিনের প্রতিটি অ্যাটম সময়ের সাথে কীভাবে নড়ে তা হিসাব করা হয়। "
                    "এতে বোঝা যায় প্রোটিন কতটা স্থিতিশীল, কোন অংশ বেশি নড়ে, আর ডকিং করা লিগ্যান্ড পকেটে টিকে থাকে কিনা।",
                    "সাধারণত এর জন্য GROMACS বা OpenMM ইনস্টল করতে হয়, GPU লাগে, আর কমান্ড লাইনে কাজ করতে হয়। MD Lab-এ "
                    "এসব কিছুই লাগে না।"]),
        dict(h2="MD Lab-এ যা করতে পারবেন",
             bullets=["<b>প্রোটিন সিমুলেশন</b>: RMSD, RMSF, Rg, SASA, হাইড্রোজেন বন্ড, PCA, FEL, DSSP",
                      "<b>প্রোটিন-লিগ্যান্ড সিমুলেশন</b>: লিগ্যান্ড RMSD, ইন্টারঅ্যাকশন আর MM-GBSA বাইন্ডিং ফ্রি এনার্জি",
                      "<b>দুটি ইঞ্জিন</b>: OpenMM বা GROMACS, GPU-তে",
                      "<b>পেপারের জন্য প্রস্তুত</b>: ৩০০ dpi ছবি, CSV/Excel ডাটা, PDF রিপোর্ট আর methods প্যারাগ্রাফ"]),
        dict(h2="কীভাবে চালাবেন",
             steps=["ফ্রি অ্যাকাউন্ট খুলুন",
                    "New simulation-এ গিয়ে প্রোটিন ফাইল বা PDB ID দিন, কমপ্লেক্স হলে লিগ্যান্ডের SDF ফাইলও দিন",
                    "ইঞ্জিন আর সিমুলেশনের দৈর্ঘ্য বেছে নিন (ফ্রি প্ল্যানে {max_ns} ns পর্যন্ত)",
                    "জব পেজে লাইভ অগ্রগতি দেখুন",
                    "শেষ হলে ফলাফল, ছবি আর রিপোর্ট ডাউনলোড করুন"],
             paras=['বিস্তারিত জানতে <a href="/help/bn">বাংলা গাইড</a> পড়ুন, আর ইংরেজিতে '
                    '<a href="/md-simulation-tutorial">step-by-step টিউটোরিয়াল</a> আছে।']),
    ],
    faq=[
        ("MD Lab কি সত্যিই ফ্রি?",
         "হ্যাঁ। প্রতিটি অ্যাকাউন্ট প্রতি মাসে {free_ns} ns ফ্রি পায়, একেকটি ফ্রি রান {max_ns} ns পর্যন্ত। বড় রানের জন্য কম দামের প্যাক "
         "আছে, বিস্তারিত Pricing পেজে।"),
        ("কম্পিউটারে কিছু ইনস্টল করতে হবে?",
         "না। সব কাজ ব্রাউজারে হয়, ফোন থেকেও জব দেখা যায়।"),
        ("থিসিস বা পেপারে ব্যবহার করা যাবে?",
         "হ্যাঁ। Methods পেজে সব সেটিং আর সফটওয়্যার ভার্সন আছে, প্রতিটি রানের নিজস্ব methods প্যারাগ্রাফ আছে, আর MD Lab-এর DOI দিয়ে "
         "সাইট করা যায়।"),
    ],
)


def fill(text: str, values: dict) -> str:
    """Put the live settings into a page's text. Unknown {names} are left as they are."""
    class _Keep(dict):
        def __missing__(self, k):
            return "{" + k + "}"
    return text.format_map(_Keep(values))


def filled_page(slug: str, values: dict) -> dict:
    p = PAGES[slug]
    out = dict(p)
    for k in ("title", "description", "h1", "lead"):
        out[k] = fill(p[k], values)
    out["sections"] = [{k: ([fill(x, values) for x in v] if isinstance(v, list) else fill(v, values))
                        for k, v in s.items()} for s in p["sections"]]
    out["faq"] = [(fill(q, values), fill(a, values)) for q, a in p["faq"]]
    return out


def filled_faq(faq, values: dict):
    return [(fill(q, values), fill(a, values)) for q, a in faq]
