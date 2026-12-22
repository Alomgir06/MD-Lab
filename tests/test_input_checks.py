"""Input checks before submit, plain failure reasons and the worker-down alert.

    python tests/test_input_checks.py

Needs only the server's own requirements (like test_web.py). Works in a temporary directory with its
own SQLite database.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="mdlab-checks-")
os.environ.update({"MDLAB_DATA_DIR": WORK, "MDLAB_SECRET": "test-secret", "MDLAB_PUBLIC_URL": "https://www.mdlabbd.com",
                   "MDLAB_ADMIN_EMAIL": "admin@example.com", "MDLAB_ADMIN_PASSWORD": "adminpw12345"})
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import app as A  # noqa: E402
import failure_reasons as FR  # noqa: E402
import input_checks as IC  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


def codes(findings):
    return {f["code"] for f in findings}


# ---------------------------------------------------------------- fixtures
def atom(i, name, res, chain, seq, x, y, z, el, rec="ATOM"):
    return f"{rec:<6}{i:>5} {name:<4} {res:>3} {chain}{seq:>4}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00          {el:>2}"


def peptide(n=12, chain="A", start=1, skip=(), x0=0.0, res="ALA"):
    """A straight chain with N CA C O CB, 3.8 Å per residue so neighbouring C and N are bonded."""
    lines, k = [], 1
    for r in range(start, start + n):
        if r in skip:
            continue
        x = x0 + 3.8 * (r - start)
        for nm, dx, el in (("N", 0.0, "N"), ("CA", 1.45, "C"), ("C", 2.5, "C"), ("O", 2.6, "O"), ("CB", 1.5, "C")):
            dy = 1.2 if nm in ("O", "CB") else 0.0
            lines.append(atom(k, nm, res, chain, r, x + dx, dy, 0.0, el))
            k += 1
    return lines


CLEAN = "\n".join(peptide()) + "\nEND\n"
SEQRES = "SEQRES   1 A   30  ALA ALA ALA ALA ALA ALA ALA ALA ALA ALA ALA ALA ALA\n"


def sdf(atoms, bonds, charges=()):
    out = ["lig", "  test 3D", "", f"{len(atoms):>3}{len(bonds):>3}  0  0  0  0  0  0  0  0999 V2000"]
    for el, x, y, z in atoms:
        out.append(f"{x:10.4f}{y:10.4f}{z:10.4f} {el:<3} 0  0  0  0  0  0  0  0  0  0  0  0")
    for i, j, o in bonds:
        out.append(f"{i:>3}{j:>3}{o:>3}  0")
    for i, ch in charges:
        out.append(f"M  CHG  1 {i:>3} {ch:>3}")
    out += ["M  END", "$$$$"]
    return "\n".join(out) + "\n"


ETHANOL = sdf([("C", 5.0, 4.0, 0.5), ("C", 6.5, 4.0, 0.6), ("O", 7.0, 5.3, 0.4), ("H", 4.6, 3.0, 0.5),
               ("H", 4.6, 4.5, 1.4), ("H", 4.6, 4.5, -0.4), ("H", 6.9, 3.4, 1.4), ("H", 6.9, 3.4, -0.2), ("H", 7.9, 5.3, 0.4)],
              [(1, 2, 1), (2, 3, 1), (1, 4, 1), (1, 5, 1), (1, 6, 1), (2, 7, 1), (2, 8, 1), (3, 9, 1)])

# ---------------------------------------------------------------- protein checks
f, info, heavy = IC.check_protein(CLEAN.encode(), ".pdb")
check("clean peptide: nothing to warn about", not [x for x in f if x["level"] != "info"], codes(f))
check("clean peptide: counts", info["residues"] == 12 and info["chains"] == 1, info)

f, _, _ = IC.check_protein(("\n".join(peptide(skip=(5, 6, 7)))).encode(), ".pdb")
check("gap without SEQRES -> not rebuilt (warn)", "long_gaps" in codes(f), codes(f))
f, _, _ = IC.check_protein((SEQRES + "\n".join(peptide(skip=(5, 6, 7)))).encode(), ".pdb")
check("short gap with SEQRES -> rebuilt (info)", "short_gaps" in codes(f) and "long_gaps" not in codes(f), codes(f))
f, _, _ = IC.check_protein((SEQRES + "\n".join(peptide(n=30, skip=range(5, 20)))).encode(), ".pdb")
check("15-residue gap -> warn even with SEQRES", "long_gaps" in codes(f), codes(f))

messy = peptide() + [atom(900, "ZN", "ZN", "A", 201, 3, 3, 3, "ZN", "HETATM"),
                     atom(901, "O", "HOH", "A", 301, 9, 9, 9, "O", "HETATM"),
                     atom(902, "C1", "NAG", "A", 401, 12, 3, 3, "C", "HETATM")]
messy += [atom(950 + k, nm, "XYZ", "A", 13, 50 + k, 0, 0, "C") for k, nm in enumerate(("N", "CA", "C"))]
messy += [atom(960 + k, nm, "MSE", "A", 14, 54 + k, 0, 0, el) for k, (nm, el) in enumerate((("N", "N"), ("CA", "C"), ("SE", "SE")))]
f, info, _ = IC.check_protein("\n".join(messy).encode(), ".pdb", system_type="protein_ligand")
for code in ("metals", "heterogens", "waters", "nonstandard", "modified"):
    check(f"messy protein flags {code}", code in codes(f), codes(f))
check("metals are a warning, not a block", all(x["level"] != "block" for x in f))

ca = "\n".join(l for l in peptide() if " CA " in l)
check("CA-only trace is blocked", "ca_only" in codes(IC.check_protein(ca.encode(), ".pdb")[0]))
two = "MODEL        1\n" + CLEAN + "ENDMDL\nMODEL        2\n" + CLEAN + "ENDMDL\n"
check("two models -> warn", "models" in codes(IC.check_protein(two.encode(), ".pdb")[0]))
only_het = atom(1, "C1", "LIG", "A", 1, 1, 2, 3, "C", "HETATM")
check("only a ligand in the protein box is blocked", "no_protein" in codes(IC.check_protein(only_het.encode(), ".pdb")[0]))
f, info, _ = IC.check_protein(CLEAN.encode(), ".pdb", max_atoms=1000)
check("system far over the atom limit is blocked", "too_big" in codes(f), info)
f, info, _ = IC.check_protein(CLEAN.encode(), ".pdb", max_atoms=25000)
check("system near the atom limit -> warn, not block", "big" in codes(f) and "too_big" not in codes(f), info)
cif = ("data_x\nloop_\n_atom_site.group_PDB\n_atom_site.id\n_atom_site.type_symbol\n_atom_site.label_atom_id\n"
       "_atom_site.label_alt_id\n_atom_site.label_comp_id\n_atom_site.auth_asym_id\n_atom_site.auth_seq_id\n"
       "_atom_site.pdbx_PDB_ins_code\n_atom_site.Cartn_x\n_atom_site.Cartn_y\n_atom_site.Cartn_z\n"
       "_atom_site.pdbx_PDB_model_num\n"
       + "".join(f"ATOM {i} C CA . ALA A {i} ? {3.8 * i:.3f} 0.000 0.000 1\n" for i in range(1, 6))
       + "HETATM 9 ZN ZN . ZN A 99 ? 1.0 1.0 1.0 1\n#\n")
f, info, _ = IC.check_protein(cif.encode(), ".cif")
check("mmCIF read (5 residues, zinc found)", info.get("residues") == 5 and "metals" in codes(f), (info, codes(f)))
gro = "t\n3\n    1ALA      N    1   0.100   0.100   0.100\n    1ALA     CA    2   0.245   0.100   0.100\n    1ALA      C    3   0.350   0.100   0.100\n   1.0   1.0   1.0\n"
check("GRO read", IC.check_protein(gro.encode(), ".gro")[1].get("atoms") == 3)

# ---------------------------------------------------------------- ligand checks
f, info = IC.check_ligand(ETHANOL.encode(), ".sdf", protein_heavy=heavy)
check("ethanol: no blocks or warnings", not [x for x in f if x["level"] in ("block", "warn")], codes(f))
check("ethanol: 3 heavy atoms, 6 H, charge 0", (info["heavy"], info["hydrogens"], info["charge"]) == (3, 6, 0), info)
flat = sdf([("C", 5, 4, 0), ("C", 6.5, 4, 0), ("O", 7, 5.3, 0), ("H", 4.6, 3, 0), ("H", 7.9, 5.3, 0)],
           [(1, 2, 1), (2, 3, 1), (1, 4, 1), (3, 5, 1)])
check("flat 2D ligand blocked", "lig_2d" in codes(IC.check_ligand(flat.encode(), ".sdf")[0]))
noh = sdf([("C", 5, 4, 0.5), ("C", 6.5, 4, 0.6), ("O", 7, 5.3, 0.4)], [(1, 2, 1), (2, 3, 1)])
check("SDF without H -> warn (added for you)", "lig_noH" in codes(IC.check_ligand(noh.encode(), ".sdf")[0]))
pdb_lig = "\n".join(atom(i + 1, f"C{i}", "LIG", "A", 1, 1.5 * i, 0.3 * i, 1, "C", "HETATM") for i in range(6))
check("PDB ligand without H or SMILES blocked", "lig_pdb_noH" in codes(IC.check_ligand(pdb_lig.encode(), ".pdb")[0]))
check("PDB ligand without H but with SMILES runs", "lig_pdb_noH" not in codes(IC.check_ligand(pdb_lig.encode(), ".pdb", smiles="CCCCCC")[0]))
fe = sdf([("C", 5, 4, 0.5), ("FE", 6.5, 4, 0.6), ("O", 7, 5.3, 0.4)], [(1, 2, 1), (2, 3, 1)])
check("metal in the ligand blocked", "lig_metal" in codes(IC.check_ligand(fe.encode(), ".sdf")[0]))
check("SMILES heavy atoms don't match the file -> blocked", "smiles_mismatch" in codes(IC.check_ligand(ETHANOL.encode(), ".sdf", smiles="CCCO")[0]))
check("matching SMILES accepted", "smiles_mismatch" not in codes(IC.check_ligand(ETHANOL.encode(), ".sdf", smiles="CCO")[0]))
check("SMILES counting (aspirin 13, glycine salt 6, [2H]C 1)",
      (IC.smiles_heavy_atoms("CC(=O)Oc1ccccc1C(=O)O"), IC.smiles_heavy_atoms("[NH3+]CC([O-])=O.[Na+]"),
       IC.smiles_heavy_atoms("[2H]C")) == (13, 6, 1))
far = ETHANOL.replace("    5.0000", "   65.0000").replace("    6.5000", "   66.5000").replace("    7.0000", "   67.0000")
f, info = IC.check_ligand(far.encode(), ".sdf", protein_heavy=heavy)
check("ligand far from the protein -> warn", "lig_far" in codes(f), info)
salt = sdf([("C", 5, 4, 0.5), ("O", 6.4, 4, 0.6), ("NA", 9, 9, 0.4)], [(1, 2, 1)], charges=[(3, 1)])
f, info = IC.check_ligand(salt.encode(), ".sdf")
check("ligand with a counter-ion -> warn", "lig_pieces" in codes(f), codes(f))
check("M  CHG read", info["charge"] == 1, info)
two = ETHANOL + ETHANOL
check("two molecules in one SDF -> warn", "lig_many" in codes(IC.check_ligand(two.encode(), ".sdf")[0]))
mol2 = ("@<TRIPOS>MOLECULE\nx\n 2 1\nSMALL\n\n@<TRIPOS>ATOM\n 1 C1 0.0 0.0 1.0 C.3 1 LIG 0\n"
        " 2 O1 1.4 0.0 1.0 O.3 1 LIG 0\n@<TRIPOS>BOND\n 1 1 2 1\n")
check("MOL2 read", IC.check_ligand(mol2.encode(), ".mol2")[1]["heavy"] == 2)
real = "/mnt/project-files/md-lab-test"
if os.path.isdir(real):
    _, _, h = IC.check_protein(open(f"{real}/protein.pdb", "rb").read(), ".pdb")
    f, info = IC.check_ligand(open(f"{real}/ligand.sdf", "rb").read(), ".sdf", protein_heavy=h)
    check("real test complex: ligand within 4 Å, no warnings", info["min_dist_A"] < 4 and IC.worst(f) in ("ok", "info"), (info, codes(f)))

# ---------------------------------------------------------------- failure reasons
cases = {
    "ValueError: No template found for residue 45 (LIG).  The set of atoms": "A residue has no force-field parameters",
    "ValueError: System has 312450 atoms after solvation; the limit is 250000.": "The system was too big",
    "RuntimeError: gmx pdb2gmx failed:\nFatal error:\nResidue 'MSE' not found in residue topology database": "GROMACS does not know a residue",
    "OpenMMException: Particle coordinate is NaN.  For more information": "The simulation became unstable",
    "RuntimeError: ACPYPE could not parameterise the ligand (check its hydrogens and charge):\nsqm": "The ligand charges could not be calculated",
    "The simulation machine stopped unexpectedly twice on this input.": "The simulation machine stopped twice on this input",
    "RuntimeError: gmx mdrun (production) failed:\nLINCS WARNING step 100": "The simulation became unstable",
}
for err, title in cases.items():
    got = FR.explain(err, "", "gromacs" if "gmx" in err else "openmm")
    check(f"failure reason: {title}", got["title"] == title and got["fix"], got["title"])
got = FR.explain("KeyError: 'x'", "Platform CUDA\nUsing 2 fs, production 10 ns (5,000,000 steps)")
check("a normal log mentioning CUDA does not count as a GPU error", not got["matched"], got["title"])
check("residue number filled in", "Residue LIG (number 45)" in FR.explain(list(cases)[0])["what"])
check("short_error drops the class name", FR.short_error("ValueError: bad thing") == "bad thing")

# ---------------------------------------------------------------- web: check API, submit block, run page, mail
A.init_db()
c = TestClient(A.app, follow_redirects=False)


def csrf(path):
    m = re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)
    return m.group(1)


t = csrf("/signup")
c.post("/signup", data={"name": "Student", "institution": "RU", "email": "s@example.com", "password": "pw12345678", "csrf": t})
with A.db() as cur:
    cur.execute("INSERT INTO workers(id,name,capabilities,first_seen,last_seen) VALUES(?,?,?,?,?)",
                ("w1", "test", json.dumps({"engines": ["openmm"], "ligand": True, "ligand_engines": ["openmm"]}),
                 A.iso(), A.iso()))
t = csrf("/submit")
check("submit page has the input-check panel", 'id="checks"' in c.get("/submit").text)
r = c.post("/api/check-input", data={"csrf": t, "system_type": "protein_ligand", "engine": "openmm"},
           files={"protein_file": ("p.pdb", "\n".join(messy).encode()), "ligand_file": ("l.sdf", flat.encode())})
j = r.json()
check("check API answers", r.status_code == 200 and j["worst"] == "block", r.text[:200])
check("check API: ligand block + protein warnings", "lig_2d" in codes(j["findings"]) and "metals" in codes(j["findings"]))
r = c.post("/api/check-input", data={"csrf": "wrong"}, files={"protein_file": ("p.pdb", CLEAN.encode())})
check("check API needs the form token", r.status_code == 400, r.status_code)
c2 = TestClient(A.app, follow_redirects=False)
r = c2.post("/api/check-input", data={"csrf": t}, files={"protein_file": ("p.pdb", CLEAN.encode())})
check("check API needs a login", r.status_code in (303, 401, 403), r.status_code)

base = {"csrf": t, "name": "t1", "engine": "openmm", "system_type": "protein_ligand", "prod_ns": "1"}
r = c.post("/submit", data=base, files={"protein_file": ("p.pdb", "\n".join(messy).encode()),
                                       "ligand_file": ("l.sdf", flat.encode())})
check("submit with a blocking problem is refused", r.status_code == 200 and "flat 2D drawing" in r.text, r.status_code)
with A.db() as cur:
    n = cur.execute("SELECT COUNT(*) n FROM jobs").fetchone()["n"]
check("no job was created", n == 0, n)
r = c.post("/submit", data=base, files={"protein_file": ("p.pdb", "\n".join(messy).encode()),
                                       "ligand_file": ("l.sdf", ETHANOL.encode())})
check("submit with only warnings goes ahead", r.status_code == 303, r.status_code)
jid = r.headers["location"].rsplit("/", 1)[-1]
with A.db() as cur:
    notes = json.loads(cur.execute("SELECT input_notes FROM jobs WHERE id=?", (jid,)).fetchone()["input_notes"])
check("warnings saved with the run", any("Metal" in x["title"] for x in notes), notes)
check("run page shows the input notes", "Notes from the input check" in c.get(f"/jobs/{jid}").text)

with A.db() as cur:
    cur.execute("UPDATE jobs SET status='failed', error=?, log_tail=? WHERE id=?",
                ("ValueError: No template found for residue 12 (XYZ).", "Minimizing...", jid))
page = c.get(f"/jobs/{jid}").text
check("failed run page: plain reason", "A residue has no force-field parameters" in page and "What to do" in page)
check("failed run page: raw error kept below", "Technical details" in page and "No template found for residue 12" in page)

sent = []
A.mail_enabled = lambda: True
A.send_mail = lambda to, subj, text, html=None: (sent.append((to, subj, text, html)) or (True, ""))
with A.db() as cur:
    cur.execute("UPDATE settings SET value='1' WHERE key='notify_on_finish'")
A.notify_job_finished(jid, "failed", "ValueError: No template found for residue 12 (XYZ).")
check("failure mail has the plain reason", sent and "A residue has no force-field parameters" in sent[-1][1]
      and "What to do" in sent[-1][2] and "Technical message" in sent[-1][2], sent[-1][1] if sent else "")

# ---------------------------------------------------------------- worker-down alert
sent.clear()
with A.db() as cur:
    cur.execute("UPDATE jobs SET status='done'")
    cur.execute("DELETE FROM alerts")  # the first requests above ran before any worker existed
check("machines fine -> no mail", A.check_worker_alert(force=True) is None and not sent)
old = A.iso(A.now() - dt.timedelta(minutes=45))
with A.db() as cur:
    cur.execute("UPDATE workers SET last_seen=?", (old,))
check("worker silent 45 min -> down mail", A.check_worker_alert(force=True) == "down" and sent, sent[-1][1] if sent else "")
check("down mail to the contact address", sent and sent[0][0] == "contact@mdlabbd.com", sent[0][0] if sent else "")
check("down mail says what and what to check", sent and "45 minutes" in sent[0][2] and "Modal" in sent[0][2])
n1 = len(sent)
K = len(A.payment_admin_emails())  # one mail per owner address (contact@ and the admin login)
check("still down -> no second mail", A.check_worker_alert(force=True) is None and len(sent) == n1)
with A.db() as cur:
    cur.execute("UPDATE workers SET last_seen=?", (A.iso(),))
check("worker back -> one 'back' mail", A.check_worker_alert(force=True) == "back" and len(sent) == n1 + K
      and "working again" in sent[-1][1])
check("back again -> quiet", A.check_worker_alert(force=True) is None and len(sent) == n1 + K)
with A.db() as cur:
    cur.execute("UPDATE workers SET last_seen=?", (old,))
check("down again within 2 h -> state changes, no new mail", A.check_worker_alert(force=True) is None
      and A.alert_state()["state"] == "down" and len(sent) == n1 + K)
with A.db() as cur:
    cur.execute("UPDATE workers SET last_seen=?", (A.iso(),))
    cur.execute("UPDATE alerts SET last_mail=?", (A.iso(A.now() - dt.timedelta(hours=3)),))
A.check_worker_alert(force=True)
with A.db() as cur:
    cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,last_update) "
                "VALUES('q00000000001',1,'q','protein','{}','queued','queued',?,1,?)",
                (A.iso(A.now() - dt.timedelta(minutes=90)),) * 2)
before = len(sent)
check("queue waiting 90 min with none running -> down mail", A.check_worker_alert(force=True) == "down"
      and len(sent) == before + K and "waiting in the queue" in sent[-1][2], sent[-1][2][:200] if sent else "")
with A.db() as cur:
    cur.execute("UPDATE jobs SET status='running', last_update=? WHERE id='q00000000001'", (A.iso(),))
check("a run moving again -> back mail", A.check_worker_alert(force=True) == "back")
with A.db() as cur:
    cur.execute("UPDATE settings SET value='0' WHERE key='worker_alerts'")
    cur.execute("UPDATE workers SET last_seen=?", (old,))
check("alerts switched off -> nothing", A.check_worker_alert(force=True) is None)
check("health endpoint is public and short", set(c2.get("/api/health/workers").json()) == {"ok"})

print("\nFAILURES: " + (", ".join(fails) if fails else "none"))
sys.exit(1 if fails else 0)
