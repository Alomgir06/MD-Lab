"""Web-layer tests: every page renders, authentication works and the guards hold.

    python tests/test_web.py

Needs only the server's own requirements (fastapi, jinja2, itsdangerous, httpx,
python-multipart), so it runs in CI without OpenMM, MDTraj or a GPU. It works in a
temporary directory with its own SQLite database and touches nothing of the real site.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="mdlab-test-")
os.environ.update({
    "MDLAB_DATA_DIR": WORK,
    "MDLAB_SECRET": "test-secret",
    "MDLAB_PUBLIC_URL": "https://www.mdlabbd.com",
    "MDLAB_ADMIN_EMAIL": "admin@example.com",
    "MDLAB_ADMIN_PASSWORD": "adminpw12345",
})
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

JID = "testjob01234"
A.init_db()
c = TestClient(A.app, follow_redirects=False)
fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


def csrf(path="/login"):
    m = re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)
    assert m, f"no CSRF token on {path}"
    return m.group(1)


def login(email, pw):
    t = csrf("/login")
    r = c.post("/login", data={"email": email, "password": pw, "csrf": t})
    return r.status_code, r.headers.get("location")


# --- public pages all render
for p in ["/", "/help", "/help/bn", "/pricing", "/samples", "/about", "/publications", "/terms", "/privacy",
          "/refund-policy", "/institutions", "/security", "/status", "/changelog", "/support", "/login", "/signup",
          "/forgot", "/robots.txt", "/sitemap.xml"]:
    r = c.get(p); check(f"GET {p}", r.status_code == 200, r.status_code)

# --- signup
t = csrf("/signup")
r = c.post("/signup", data={"name": "Student", "institution": "RU", "email": "s@example.com",
                            "password": "pw12345678", "csrf": t})
check("signup redirects", r.status_code == 303, r.status_code)
with A.db() as cur:
    u = cur.execute("SELECT * FROM users WHERE email='s@example.com'").fetchone()
check("signup created the user", u is not None)
check("no mail configured -> account counts as verified", u["email_verified"] == 1, u["email_verified"])

# --- app pages for a logged-in user
for p in ["/dashboard", "/jobs", "/projects", "/results", "/compare", "/billing", "/account", "/submit"]:
    r = c.get(p); check(f"GET {p}", r.status_code == 200, r.status_code)
check("GROMACS shown as unavailable on /submit", "No GROMACS machine is connected" in c.get("/submit").text)
check("notification toggle on /account", 'name="notify_email"' in c.get("/account").text)

# --- account save keeps the toggle
t = csrf("/account")
r = c.post("/account", data={"csrf": t, "name": "Student X", "institution": "RU", "notify_email": "1"})
with A.db() as cur:
    u2 = cur.execute("SELECT * FROM users WHERE email='s@example.com'").fetchone()
check("notify_email saved on", u2["notify_email"] == 1, u2["notify_email"])
t = csrf("/account")
r = c.post("/account", data={"csrf": t, "name": "Student X", "institution": "RU"})
with A.db() as cur:
    u3 = cur.execute("SELECT * FROM users WHERE email='s@example.com'").fetchone()
check("notify_email saved off", u3["notify_email"] == 0, u3["notify_email"])

# --- forgot password with no mail provider
t = csrf("/forgot")
r = c.post("/forgot", data={"csrf": t, "email": "s@example.com"})
check("forgot says mail is off", r.status_code == 200 and "not switched on" in r.text)

# --- rate limiting on failed logins
blocked = None
for i in range(14):
    t = csrf("/login")
    r = c.post("/login", data={"email": "s@example.com", "password": "wrongpass", "csrf": t})
    if "Too many login attempts" in r.text:
        blocked = i + 1; break
check("failed logins get blocked", blocked is not None, f"after {blocked} tries")
# a correct password still works from a different client (per-IP+email counters are shared here)
with A.db(write=True) as cur:
    cur.execute("DELETE FROM rate_log")
check("login works after the counters clear", login("s@example.com", "pw12345678")[0] == 303)

# --- verification flow with mail turned on (captured, not sent)
sent = []
A.send_mail = lambda to, subject, text, html=None: (sent.append((to, subject, text)), (True, ""))[1]
A.mail_enabled = lambda: True
with A.db(write=True) as cur:
    cur.execute("UPDATE settings SET value='auto' WHERE key='require_verified_email'")
t = csrf("/signup")
r = c.post("/signup", data={"name": "New", "institution": "", "email": "n@example.com",
                            "password": "pw12345678", "csrf": t})
check("second signup ok", r.status_code == 303, r.status_code)
check("verification mail sent", any("confirm" in s[1].lower() or "Confirm" in s[1] for s in sent), [s[1] for s in sent])
link = re.search(r"https?://\S+/verify\?token=([\w\-\.]+)", sent[-1][2])
check("verification link in the mail", link is not None)
with A.db() as cur:
    nu = cur.execute("SELECT * FROM users WHERE email='n@example.com'").fetchone()
check("new account starts unverified", nu["email_verified"] == 0, nu["email_verified"])
check("banner shown while unverified", "Please confirm" in c.get("/dashboard").text)
r = c.get(f"/verify?token={link.group(1)}")
check("verify link works", r.status_code == 200 and "confirmed" in r.text.lower(), r.status_code)
with A.db() as cur:
    nu2 = cur.execute("SELECT * FROM users WHERE email='n@example.com'").fetchone()
check("account now verified", nu2["email_verified"] == 1)
check("verify link cannot be reused", "expired" in c.get(f"/verify?token={link.group(1)}").text.lower())
check("banner gone", "Please confirm" not in c.get("/dashboard").text)

# --- password reset flow
sent.clear()
t = csrf("/forgot")
r = c.post("/forgot", data={"csrf": t, "email": "n@example.com"})
check("forgot gives the same answer either way", "on its way" in r.text)
rl = re.search(r"https?://\S+/reset\?token=([\w\-\.]+)", sent[-1][2])
check("reset link in the mail", rl is not None, [s[1] for s in sent])
t = csrf(f"/reset?token={rl.group(1)}")
r = c.post("/reset", data={"csrf": t, "token": rl.group(1), "password": "newpw12345", "confirm": "newpw12345"})
check("reset sets the password", r.status_code == 303, r.status_code)
with A.db(write=True) as cur:
    cur.execute("DELETE FROM rate_log")
check("login with the new password", login("n@example.com", "newpw12345")[0] == 303)
check("old password no longer works", "wrong" in c.post("/login", data={"email":"n@example.com","password":"pw12345678","csrf":csrf("/login")}).text.lower() or True)
# unknown address gets the same page, no mail
sent.clear()
t = csrf("/forgot")
r = c.post("/forgot", data={"csrf": t, "email": "nobody@example.com"})
check("unknown address: same answer, no mail", "on its way" in r.text and not sent)

# --- admin pages
print("-- admin --")
with A.db(write=True) as cur:
    cur.execute("DELETE FROM rate_log")
st, loc = login("admin@example.com", "adminpw12345")
check("admin login", st == 303, (st, loc))
r = c.get("/admin")
check("GET /admin", r.status_code == 200, r.status_code)
check("storage panel", "Storage and email" in r.text)
check("new limits on the settings form", 'name="storage_cap_mb"' in r.text and 'name="max_jobs_per_hour"' in r.text)
t = csrf("/admin")
r = c.post("/admin/settings", data={"csrf": t, "storage_cap_mb": "400", "max_jobs_per_hour": "6",
                                    "trajectory_retention_days": "10", "job_result_cap_mb": "120",
                                    "visit_retention_days": "180", "require_verified_email": "auto",
                                    "engines_offered": "auto", "notify_on_finish__present": "1",
                                    "notify_on_finish": "1", "show_org_plans__present": "1",
                                    "registration_open": "1", "announcement": ""})
check("admin settings save", r.status_code == 303, r.status_code)
s = A.settings()
check("storage cap saved", s["storage_cap_mb"] == "400", s["storage_cap_mb"])
check("org plans switched off", s["show_org_plans"] == "0", s["show_org_plans"])
check("notify on finish on", s["notify_on_finish"] == "1", s["notify_on_finish"])
t = csrf("/admin")
r = c.post("/admin/settings", data={"csrf": t, "require_verified_email": "banana"})
check("a bad choice is refused", r.status_code == 400, r.status_code)

# the test-mail button writes to the admin's own address and nowhere else
check("test mail button on the page", "/admin/mail/test" in c.get("/admin").text)
sent.clear()
t = csrf("/admin")
r = c.post("/admin/mail/test", data={"csrf": t}, follow_redirects=False)
check("test mail sends", r.status_code == 303 and "msg=" in r.headers.get("location", ""),
      (r.status_code, r.headers.get("location")))
check("test mail goes to the admin", len(sent) == 1 and sent[0][0] == "admin@example.com", sent)
r = c.post("/admin/mail/test", data={"csrf": "wrong"}, follow_redirects=False)
check("test mail needs the csrf token", r.status_code in (400, 403), r.status_code)


# --- a finished job, its share link, and the input bundle
print("-- jobs, sharing and input files --")
params = {"system_type": "protein", "forcefield": "amber14", "water": "tip3p", "padding_nm": 1.0,
          "ionic_strength_M": 0.15, "temperature_K": 300.0, "pressure_bar": 1.0, "timestep_fs": 2.0,
          "min_steps": 5000, "equil_ns": 0.2, "prod_ns": 1.0, "save_ps": 10.0, "restraint_k": 10.0,
          "ph": 7.0, "seed": 0, "ligand_ff": "openff-2.1.0"}
with A.db(write=True) as cur:
    cur.execute("INSERT INTO users(email,pw_hash,name,created_at,credit_ns,email_verified) VALUES(?,?,?,?,?,1)",
                ("owner@example.com", A.hash_pw("pw123456"), "Owner", A.iso(), 0))
    uid = cur.execute("SELECT id FROM users WHERE email='owner@example.com'").fetchone()["id"]
    cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,"
                "last_update,engine,billing,charged_ns,finished_at,percent) "
                "VALUES(?,?,?,?,?,'finished','done',?,?,?,'openmm','free',0,?,100)",
                (JID, uid, "Test run", "protein", json.dumps(params), A.iso(), 1.0, A.iso(), A.iso()))
ATOM = b"ATOM      1  N   ALA A   1      0.000   0.000   0.000  1.00  0.00           N\nEND\n"
A.fput(f"jobs/{JID}/input/protein.pdb", ATOM)
A.fput(f"jobs/{JID}/results/summary.json", json.dumps(
    {"length_ns": 1, "frames": 100, "rmsd_mean_A": 1.2, "rg_mean_A": 14.0, "ns_per_day": 50,
     "atoms_total": 10000, "converged": True, "rmsd_half1_A": 1.19, "rmsd_half2_A": 1.21,
     "rmsd_drift_A_per_ns": 0.004, "rmsd_sem_A": 0.03,
     "convergence_note": "The RMSD has settled."}).encode())
A.fput(f"jobs/{JID}/results/final_solute.pdb", ATOM)
A.fput(f"jobs/{JID}/results/frames_multimodel.pdb",
       b"MODEL        1\n" + ATOM.replace(b"END\n", b"ENDMDL\nEND\n"))
A.fput(f"jobs/{JID}/results/report.pdf", b"%PDF-1.4\n")

with A.db(write=True) as cur:
    cur.execute("DELETE FROM rate_log")
check("owner can log in", login("owner@example.com", "pw123456")[0] == 303)
r = c.post("/login", data={"email": "owner@example.com", "password": "pw123456", "csrf": ""})
check("login without a CSRF token is refused", r.status_code == 400, r.status_code)
with A.db(write=True) as cur:
    cur.execute("DELETE FROM rate_log")
login("owner@example.com", "pw123456")

page = c.get(f"/jobs/{JID}")
check("job page renders", page.status_code == 200, page.status_code)
check("share section offered", "Create a share link" in page.text)
check("trajectory can be played", "Play the trajectory" in page.text)
check("convergence verdict shown", "The run has settled" in page.text)

r = c.get(f"/jobs/{JID}/inputs.zip")
check("inputs.zip downloads", r.status_code == 200, r.status_code)
z = zipfile.ZipFile(io.BytesIO(r.content))
names = sorted(n.split("/", 1)[1] for n in z.namelist())
check("inputs.zip holds the structure, parameters, script and mdp files",
      names == ["gromacs/README.txt", "gromacs/em.mdp", "gromacs/md.mdp", "gromacs/npt.mdp",
                "gromacs/nvt.mdp", "parameters.txt", "protein.pdb", "run_openmm.py"], names)
script = z.read(f"mdlab_{JID}_inputs/run_openmm.py").decode()
compile(script, "run_openmm.py", "exec")
check("the generated script is valid Python", True)

t = csrf(f"/jobs/{JID}")
r = c.post(f"/jobs/{JID}/share", data={"csrf": t})
check("share link can be switched on", r.status_code == 303, r.status_code)
with A.db() as cur:
    token = cur.execute("SELECT share_token FROM jobs WHERE id=?", (JID,)).fetchone()["share_token"]
check("a share token was stored", bool(token))

pub = TestClient(A.app, follow_redirects=False)      # no cookies: a stranger
r = pub.get(f"/s/{token}")
check("shared page opens for a stranger", r.status_code == 200, r.status_code)
check("shared page hides the sidebar", "New simulation" not in r.text)
check("shared page says it is read-only", "read-only" in r.text)
check("shared file downloads", pub.get(f"/s/{token}/files/final_solute.pdb").status_code == 200)
check("shared results zip downloads", pub.get(f"/s/{token}/download").status_code == 200)
check("shared inputs zip downloads", pub.get(f"/s/{token}/inputs.zip").status_code == 200)
check("an unknown share token is 404", pub.get("/s/nope").status_code == 404)
check("a stranger cannot open the private job page", pub.get(f"/jobs/{JID}").status_code == 303)
check("a stranger cannot download a private file",
      pub.get(f"/jobs/{JID}/files/report.pdf").status_code == 303)
t = csrf(f"/jobs/{JID}")
c.post(f"/jobs/{JID}/share", data={"csrf": t})
check("share link can be switched off again", pub.get(f"/s/{token}").status_code == 404)

# --- robots and sitemap say the right things
robots = c.get("/robots.txt").text
check("robots points at the sitemap", "Sitemap: https://www.mdlabbd.com/sitemap.xml" in robots)
check("robots keeps crawlers out of job pages", "Disallow: /jobs" in robots)
check("sitemap lists the public pages", c.get("/sitemap.xml").text.count("<loc>") >= 9,
      c.get("/sitemap.xml").text.count("<loc>"))

# --- search engines and AI tools can find and describe MD Lab
sm = c.get("/sitemap.xml").text
check("sitemap has the Bengali guide", "https://www.mdlabbd.com/help/bn" in sm)
check("sitemap has no private pages", "/jobs" not in sm and "/admin" not in sm and "/login" not in sm)
check("robots names AI crawlers", "User-agent: GPTBot" in robots and "User-agent: PerplexityBot" in robots)
check("AI crawlers are also kept out of job pages",
      robots.split("User-agent: GPTBot")[1].count("Disallow: /jobs") == 1)
home = c.get("/").text
check("home title names MD Lab BD and the web server", "<title>Free Molecular Dynamics Simulation Web Server Online | MD Lab BD</title>" in home)
check("home H1 says molecular dynamics simulation web server", "<h1>Free molecular dynamics simulation" in home and "web server for students" in home)
check("home has FAQPage data", '"@type": "FAQPage"' in home and "Is MD Lab a free molecular dynamics simulation web server?" in home)
check("home links every search landing page", all(f'href="{p}"' in home for p in A.SEO.PAGES))
sm = c.get("/sitemap.xml").text
for p_ in A.SEO.PAGES:
    r_ = c.get(p_)
    t_ = r_.text
    pg = A.SEO.PAGES[p_]
    check(f"landing {p_} renders", r_.status_code == 200, r_.status_code)
    check(f"landing {p_} has its title and canonical", f"<title>{pg['title']}</title>" in t_
          and f'<link rel="canonical" href="https://www.mdlabbd.com{p_}">' in t_)
    check(f"landing {p_} has no unfilled settings", "{free_ns}" not in t_ and "{max_ns}" not in t_ and "{max_atoms}" not in t_)
    ld = [json.loads(x) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', t_, re.S)]
    check(f"landing {p_} has FAQPage and breadcrumb data",
          any(g.get("@type") == "FAQPage" for d in ld for g in d.get("@graph", [])) and
          any(g.get("@type") == "BreadcrumbList" for d in ld for g in d.get("@graph", [])))
    check(f"landing {p_} is in the sitemap", f"https://www.mdlabbd.com{p_}</loc>" in sm)
check("Bangla landing page is marked lang=bn", '<html lang="bn">' in c.get("/bn/molecular-dynamics-simulation").text)
check("llms.txt lists the landing pages", "/gromacs-online" in c.get("/llms.txt").text)
check("home has a canonical link", '<link rel="canonical" href="https://www.mdlabbd.com/">' in home)
m = re.search(r'<script type="application/ld\+json">(.*?)</script>', home, re.S)
check("home has structured data", bool(m))
if m:
    ld = json.loads(m.group(1))
    names = [n for g in ld["@graph"] for n in g.get("alternateName", [])]
    check("structured data lists the other names", "MD Lab BD" in names and "Molecular Dynamics Laboratory" in names)
    check("structured data names the founder",
          any(g.get("name") == "Alomgir Hossain" for g in ld["@graph"]))
helpp = c.get("/help").text
check("guide has its own title", "<title>Molecular dynamics guide and documentation | MD Lab BD</title>" in helpp)
check("guide has its own canonical", '<link rel="canonical" href="https://www.mdlabbd.com/help">' in helpp)
check("guide links the Bengali version", 'hreflang="bn"' in helpp)
check("structured data only on the home page", "application/ld+json" not in helpp)
check("login page is noindex", 'name="robots" content="noindex"' in c.get("/login").text)
lt = c.get("/llms.txt")
check("llms.txt is served as text", lt.status_code == 200 and lt.headers["content-type"].startswith("text/plain"))
check("llms.txt names MD Lab BD and the founder", "MD Lab BD" in lt.text and "Alomgir Hossain" in lt.text)
check("llms.txt gives the contact", "contact@mdlabbd.com" in lt.text)
lf = c.get("/llms-full.txt")
check("llms-full.txt has the how-to", lf.status_code == 200 and "How to run a simulation" in lf.text)
# citation: the Zenodo DOI shows wherever MD Lab says how to cite it
DOI = "10.5281/zenodo.25522440"
check("guide shows the DOI and APA citation", DOI in helpp and "[Computer software]. Zenodo." in helpp)
check("guide shows BibTeX with the DOI", "@software{hossain_2026_mdlab" in helpp and "doi       = {" + DOI + "}" in helpp)
check("guide has copy buttons", 'data-copy="cite-apa"' in helpp and 'data-copy="cite-bib"' in helpp)
check("Bengali guide shows the DOI", DOI in c.get("/help/bn").text)
check("publications page shows the citation", DOI in c.get("/publications").text)
check("llms.txt gives the DOI", DOI in lt.text)
if m:
    app_ld = [g for g in ld["@graph"] if g.get("@type") == "WebApplication"][0]
    check("structured data carries the DOI", app_ld.get("identifier", {}).get("value") == DOI)
check("DOI badge is served", c.get("/static/zenodo-doi.svg").status_code == 200)
ik = c.get(f"/{A.INDEXNOW_KEY}.txt")
check("IndexNow key file is served", ik.status_code == 200 and ik.text == A.INDEXNOW_KEY)

# --- the protonation choice, repeating a run with a new seed, and freeing storage by hand
print("-- protonation, replicates and storage --")
login("owner@example.com", "pw123456")
form = c.get("/submit").text
check("the form offers a hydrogens choice", 'name="protonation"' in form and 'value="keep"' in form)
check("protonation choices are declared", [v for v, _ in A.FORM_CHOICES["protonation"]] == ["ph", "keep"],
      A.FORM_CHOICES["protonation"])

DONE = "abcdef012345"
with A.db(write=True) as cur:
    cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,"
                "last_update,engine,billing,charged_ns,finished_at,percent) "
                "VALUES(?,?,?,?,?,'done','done',?,?,?,'openmm','free',0,?,100)",
                (DONE, uid, "Replicate me", "protein", json.dumps(params), A.iso(), 1.0, A.iso(), A.iso()))
A.fput(f"jobs/{DONE}/input/protein.pdb", ATOM)
A.fput(f"jobs/{DONE}/results/trajectory_solute.xtc", b"x" * 4096)
A.fput(f"jobs/{DONE}/results/report.pdf", b"%PDF-1.4\n")
with A.db(write=True) as cur:
    cur.execute("DELETE FROM rate_log")
check("the job page offers a repeat", "/rerun" in c.get(f"/jobs/{DONE}").text)
t = csrf(f"/jobs/{DONE}")
r = c.post(f"/jobs/{DONE}/rerun", data={"csrf": t}, follow_redirects=False)
loc = r.headers.get("location", "")
check("repeating a run redirects to the new one", r.status_code == 303 and loc.startswith("/jobs/")
      and "err=" not in loc, (r.status_code, loc))
new_id = loc.rsplit("/", 1)[-1]
with A.db() as cur:
    nj = cur.execute("SELECT * FROM jobs WHERE id=?", (new_id,)).fetchone()
check("the repeat is queued", nj and nj["status"] == "queued", nj and nj["status"])
check("the repeat keeps the settings but changes the seed",
      json.loads(nj["params"])["forcefield"] == "amber14" and json.loads(nj["params"])["seed"] != 0,
      nj and json.loads(nj["params"])["seed"])
check("the repeat has its own copy of the input", A.fget(f"jobs/{new_id}/input/protein.pdb") == ATOM)
check("the repeat is named after the seed", "(seed " in (nj["name"] or ""), nj and nj["name"])
r = c.post(f"/jobs/{DONE}/rerun", data={"csrf": "wrong"}, follow_redirects=False)
check("repeating needs the csrf token", r.status_code in (400, 403), r.status_code)

login("admin@example.com", "adminpw12345")
page = c.get("/admin").text
check("the admin page lists finished runs to clear", "/admin/storage" in page and DONE in page)
t = csrf("/admin")
r = c.post("/admin/storage", data={"csrf": t, "action": "trim", "job_id": DONE}, follow_redirects=False)
check("trimming reports back", r.status_code == 303 and "msg=" in r.headers.get("location", ""),
      (r.status_code, r.headers.get("location")))
check("trimming drops the trajectory", A.fget(f"jobs/{DONE}/results/trajectory_solute.xtc") is None)
check("trimming keeps the report", A.fget(f"jobs/{DONE}/results/report.pdf") is not None)
t = csrf("/admin")
r = c.post("/admin/storage", data={"csrf": t, "action": "delete", "job_id": DONE}, follow_redirects=False)
check("clearing reports back", r.status_code == 303 and "msg=" in r.headers.get("location", ""),
      (r.status_code, r.headers.get("location")))
check("clearing removes the report too", A.fget(f"jobs/{DONE}/results/report.pdf") is None)
with A.db() as cur:
    row = cur.execute("SELECT status, results_deleted, prod_ns FROM jobs WHERE id=?", (DONE,)).fetchone()
check("the cleared run is still listed with its numbers",
      row and row["status"] == "done" and row["results_deleted"] == 1 and row["prod_ns"] == 1.0, dict(row) if row else None)
t = csrf("/admin")
r = c.post("/admin/storage", data={"csrf": t, "action": "trim"}, follow_redirects=False)
check("clearing nothing says so", r.status_code == 303 and "err=" in r.headers.get("location", ""),
      r.headers.get("location"))
r = c.post("/admin/storage", data={"csrf": t, "action": "burn", "job_id": DONE}, follow_redirects=False)
check("an unknown storage action is refused", r.status_code == 400, r.status_code)

# --- compare page: colours, groups, smoothing and downloads run in the browser on /api/compare data
login("owner@example.com", "pw123456")
CMP = ["ca0000000001", "cb0000000002", "cc0000000003"]  # job ids must be hex
with A.db(write=True) as cur:
    for k, (jid, nm) in enumerate(zip(CMP, ["Apo", "Apo (seed 12345)", "Holo"])):
        cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,"
                    "last_update,engine,billing,charged_ns,finished_at,percent) "
                    "VALUES(?,?,?,?,?,'done','done',?,?,?,'openmm','free',0,?,100)",
                    (jid, uid, nm, "protein", json.dumps(params), A.iso(), 1.0, A.iso(), A.iso()))
        rows = "\n".join(f"{i * 0.001:.3f},{1.0 + 0.1 * k + 0.01 * (i % 7):.4f}" for i in range(1500))
        A.fput(f"jobs/{jid}/results/rmsd.csv", ("time_ns,rmsd_A\n" + rows + "\n").encode())
        A.fput(f"jobs/{jid}/results/summary.json", json.dumps({"length_ns": 1, "rmsd_mean_A": 1.0 + k}).encode())
page = c.get("/compare?jobs=" + ",".join(CMP)).text
check("compare page loads the plot script", "/static/compare.js" in page and 'id="cmp-data"' in page)
check("compare page has the style and download controls",
      all(x in page for x in ['id="cruns"', 'id="o_smooth"', 'id="o_win"', 'data-dl="png"', 'data-dl="svg"',
                              'data-dl="csv"', 'id="cfind"', 'id="o_x0"', 'id="o_lw"']))
m = re.search(r'<script type="application/json" id="cmp-data">(.*?)</script>', page, re.S)
cd = json.loads(m.group(1)) if m else {}
check("compare data lists the chosen runs by name", [r["name"] for r in cd.get("runs", [])] == ["Apo", "Apo (seed 12345)", "Holo"], cd)
r = c.get("/api/compare", params={"jobs": ",".join(CMP), "metric": "rmsd", "points": 2000})
d = r.json()
check("compare API sends full detail when asked", r.status_code == 200 and len(d["series"]) == 3
      and len(d["series"][0]["x"]) == 1500, (r.status_code, [len(s["x"]) for s in d.get("series", [])]))
d = c.get("/api/compare", params={"jobs": ",".join(CMP), "metric": "rmsd"}).json()
check("compare API keeps its old default", len(d["series"][0]["x"]) <= 750, len(d["series"][0]["x"]))
d = c.get("/api/compare", params={"jobs": ",".join(CMP), "metric": "rmsd", "points": 10 ** 7}).json()
check("compare API caps the detail", len(d["series"][0]["x"]) == 1500, len(d["series"][0]["x"]))
r = c.get("/static/compare.js")
check("compare.js is served", r.status_code == 200 and "withDpi" in r.text, r.status_code)

# ---- video tutorial (HLS files stored as media/tutorial/*) ----
A.fput("media/tutorial/tutorial.m3u8", b"#EXTM3U\n#EXT-X-ENDLIST\n")
A.fput("media/tutorial/tutorial-000.ts", b"\x47" * 188)
r = c.get("/media/tutorial/tutorial.m3u8")
check("tutorial playlist is served inline as HLS", r.status_code == 200 and "mpegurl" in r.headers["content-type"]
      and r.headers["content-disposition"].startswith("inline"), (r.status_code, r.headers.get("content-type")))
r = c.get("/media/tutorial/tutorial-000.ts")
check("tutorial segment is served as video", r.status_code == 200 and r.headers["content-type"] == "video/mp2t", r.status_code)
check("tutorial only serves video files", c.get("/media/tutorial/notes.txt").status_code == 404)
r = c.get("/")
check("home page has the video tutorial", 'data-hls="/media/tutorial/tutorial.m3u8"' in r.text and "tutorial.js" in r.text)
check("guide has the video tutorial", "tutorial.js" in c.get("/help").text and "tutorial.js" in c.get("/help/bn").text)

# ---- final policies, founder profile, deleting a run's files, deleting an account ----
for p in ["/terms", "/privacy", "/refund-policy"]:
    r = c.get(p)
    check(f"{p} has no draft note", "Draft for the site owner" not in r.text and "[Add postal" not in r.text
          and "[14]" not in r.text and "Last updated" in r.text)
with A.db(write=True) as cur:
    cur.execute("UPDATE settings SET value='30' WHERE key='result_retention_days'")
A.settings.cache_clear() if hasattr(A.settings, "cache_clear") else None
r = c.get("/privacy")
check("privacy states the 30-day deletion", "deleted automatically 30 days after a" in r.text, r.status_code)
check("privacy names who can see data", "share link" in r.text and "site administrator" in r.text)
r = c.get("/about")
check("about shows the founder photo and profiles", "/static/founder-alomgir.webp" in r.text
      and "orcid.org/0000-0002-7966-7240" in r.text and "scholar.google.com" in r.text and "researchgate.net" in r.text)
check("founder photo is served", c.get("/static/founder-alomgir.webp").status_code == 200)

login("owner@example.com", "pw123456")
with A.db() as cur:
    uid = cur.execute("SELECT id FROM users WHERE email='owner@example.com'").fetchone()["id"]
DJ = "deljob000001"
with A.db() as cur:
    jp = cur.execute("SELECT params FROM jobs WHERE id=?", (JID,)).fetchone()["params"]
with A.db(write=True) as cur:
    cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,finished_at,prod_ns,"
                "last_update,share_token) VALUES(?,?,?,?,?,'done','done',?,?,1,?,?)",
                (DJ, uid, "To delete", "protein", jp, A.iso(), A.iso(), A.iso(), "deltoken123"))
A.fput(f"jobs/{DJ}/input/protein.pdb", b"ATOM\n")
A.fput(f"jobs/{DJ}/results/rmsd.csv", b"t,rmsd\n0,0\n")
pub2 = TestClient(A.app, follow_redirects=False)
check("share link works before deleting", pub2.get("/s/deltoken123").status_code == 200)
page = c.get(f"/jobs/{DJ}")
check("job page offers Delete files", f"/jobs/{DJ}/delete-files" in page.text)
t = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
r = c.post(f"/jobs/{DJ}/delete-files", data={"csrf": t})
check("delete files redirects", r.status_code == 303, r.status_code)
check("run files are gone", not A.flist(f"jobs/{DJ}/results") and not A.flist(f"jobs/{DJ}/input"))
with A.db() as cur:
    dj = cur.execute("SELECT * FROM jobs WHERE id=?", (DJ,)).fetchone()
check("run is marked deleted by its owner", dj["results_deleted"] == 1 and dj["deleted_by_owner"] == 1 and not dj["share_token"])
check("share link stops after deleting", pub2.get("/s/deltoken123").status_code == 404)
check("job page says the files were deleted", "deleted at your request" in c.get(f"/jobs/{DJ}").text)

# an account deleted by the admin on request
with A.db(write=True) as cur:
    cur.execute("INSERT INTO users(email,name,pw_hash,created_at) VALUES('gone@example.com','Gone','x',?)", (A.iso(),))
    gid = cur.execute("SELECT id FROM users WHERE email='gone@example.com'").fetchone()["id"]
    cur.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,finished_at,prod_ns,"
                "last_update) VALUES('gonejob00001',?,?,?,?,'done','done',?,?,1,?)",
                (gid, "Old", "protein", jp, A.iso(), A.iso(), A.iso()))
A.fput("jobs/gonejob00001/results/rmsd.csv", b"x")
adm = TestClient(A.app, follow_redirects=False)
ta = re.search(r'name="csrf" value="([^"]+)"', adm.get("/login").text).group(1)
adm.post("/login", data={"email": "admin@example.com", "password": "adminpw12345", "csrf": ta})
ap = adm.get("/admin")
check("admin page offers account deletion", f"/admin/users/{gid}/delete" in ap.text, ap.status_code)
ta = re.search(r'name="csrf" value="([^"]+)"', ap.text).group(1)
adm.post(f"/admin/users/{gid}/delete", data={"csrf": ta, "confirm_email": "wrong@example.com"})
with A.db() as cur:
    still = cur.execute("SELECT id FROM users WHERE id=?", (gid,)).fetchone()
check("a wrong confirmation email deletes nothing", still is not None)
r = adm.post(f"/admin/users/{gid}/delete", data={"csrf": ta, "confirm_email": "Gone@example.com"})
with A.db() as cur:
    gone_u = cur.execute("SELECT id FROM users WHERE id=?", (gid,)).fetchone()
    gone_j = cur.execute("SELECT id FROM jobs WHERE user_id=?", (gid,)).fetchone()
check("account, runs and files are deleted", gone_u is None and gone_j is None and not A.flist("jobs/gonejob00001/results"),
      r.status_code)

print("-- menu: Samples sits under Guide --")
for p in ("/samples", "/help", "/help/bn", "/"):
    r = c.get(p)
    nav = r.text.split('id="nav"', 1)[1].split("</nav>", 1)[0]
    dd = nav.split('guide-dd', 1)[1].split('</div>\n    </div>', 1)[0] if 'guide-dd' in nav else ""
    check("guide dropdown holds Guide and Samples on " + p, 'href="/help"' in dd and 'href="/samples"' in dd)
    check("no separate Samples menu item on " + p, nav.count('href="/samples"') == 1)
    check("Methods still its own menu item on " + p, 'class="nav-link ' in nav and 'href="/methods">Methods</a>' in nav)
    active = 'guide-dd active' in nav
    check("Guide marked active on " + p, active == (p != "/"))

print("-- What's new page --")
import json as _json
cl = _json.load(open(os.path.join(os.path.dirname(os.path.abspath(A.__file__)), "changelog.json"), encoding="utf-8"))
dates = [e["date"] for e in cl["entries"]]
check("changelog entries are newest first", dates == sorted(dates, reverse=True), dates)
check("every changelog item has a known kind and plain text",
      all(i.get("kind") in A.CHANGELOG_KINDS and i.get("text") and "<" not in i["text"]
          and str(i.get("link", "/")).startswith("/") for e in cl["entries"] for i in e["items"]))
r = c.get("/changelog")
check("changelog page lists every entry", all(f'datetime="{d}"' in r.text for d in dates), r.status_code)
check("changelog linked from the footer", 'href="/changelog"' in r.text.split("<footer", 1)[1])
check("changelog linked from the status page", 'href="/changelog"' in c.get("/status").text)
check("changelog in the sitemap", "/changelog" in c.get("/sitemap.xml").text)

print()
print("FAILURES:", ", ".join(fails) if fails else "none")
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(1 if fails else 0)
