"""End-to-end test of free/paid tiers, payments (test mode), refunds and the admin pages.

Start a server first, in test mode, for example:
    MDLAB_DATA_DIR=/tmp/mdl MDLAB_SECRET=s MDLAB_WORKER_TOKEN=wt \
    MDLAB_ADMIN_EMAIL=admin@test.local MDLAB_ADMIN_PASSWORD=adminpass123 \
    MDLAB_PAYMENTS_DEMO=1 MDLAB_BKASH_NUMBER=01700000000 \
    python -m uvicorn app:app --port 8770          (from server/)
then:  python tests/test_tiers_payments.py http://127.0.0.1:8770 path/to/protein.pdb [--run-gromacs]

The SSLCommerz validation logic is tested in-process with a fake gateway (no network).
"""
from __future__ import annotations

import http.cookiejar
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8770"
PDB = sys.argv[2] if len(sys.argv) > 2 else None
WORKER_TOKEN = os.environ.get("MDLAB_WORKER_TOKEN", "wt")
HERE = os.path.dirname(os.path.abspath(__file__))
ok_count = 0


def check(cond, msg):
    global ok_count
    if not cond:
        raise AssertionError(msg)
    ok_count += 1
    print("  ok:", msg)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), NoRedirect)

    def get(self, path):
        try:
            r = self.op.open(BASE + path)
            return r.status, r.read().decode(), r.headers.get("Location")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="ignore"), e.headers.get("Location")

    def csrf(self, path):
        _, body, _ = self.get(path)
        return re.search(r'name="csrf" value="([^"]+)"', body).group(1)

    def post(self, path, data, files=None, csrf_from=None):
        data = dict(data)
        data["csrf"] = self.csrf(csrf_from or path)
        if files:
            b = uuid.uuid4().hex
            buf = io.BytesIO()
            for k, v in data.items():
                buf.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
            for k, (fn, content) in files.items():
                buf.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\n\r\n'.encode())
                buf.write(content + b"\r\n")
            buf.write(f"--{b}--\r\n".encode())
            req = urllib.request.Request(BASE + path, data=buf.getvalue(),
                                         headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        else:
            req = urllib.request.Request(BASE + path, data=urllib.parse.urlencode(data).encode())
        try:
            r = self.op.open(req)
            return r.status, r.read().decode(), r.headers.get("Location")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="ignore"), e.headers.get("Location")


def worker_api(method, path, body=None, files=None):
    headers = {"Authorization": f"Bearer {WORKER_TOKEN}"}
    data = None
    if files:
        b = uuid.uuid4().hex
        buf = io.BytesIO()
        for k, v in (body or {}).items():
            buf.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (fn, content) in files.items():
            buf.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\n\r\n'.encode())
            buf.write(content + b"\r\n")
        buf.write(f"--{b}--\r\n".encode())
        data = buf.getvalue()
        headers["Content-Type"] = f"multipart/form-data; boundary={b}"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    r = urllib.request.urlopen(urllib.request.Request(BASE + path, data=data, method=method, headers=headers))
    raw = r.read()
    return json.loads(raw) if raw else None


def balance(c):
    _, body, _ = c.get("/billing")
    m = re.search(r'kpi accent"><div class="v">([\d.]+) ns', body)
    return float(m.group(1))


def submit(c, pdb_bytes, **kw):
    form = {"name": kw.pop("name", "t"), "system_type": "protein", "timestep_fs": "2", "equil_ns": "0.02",
            "min_steps": "500", "save_ps": "1", **{k: str(v) for k, v in kw.items()}}
    st, body, loc = c.post("/submit", form, files={"protein_file": ("p.pdb", pdb_bytes)})
    return (loc.rsplit("/", 1)[-1] if st == 303 and loc and "/jobs/" in loc else None), body


def main():
    pdb_bytes = open(PDB, "rb").read() if PDB else open(os.path.join(HERE, "..", "..", "mdtest", "1vii.pdb"), "rb").read()
    s = Client()
    email = f"student{uuid.uuid4().hex[:6]}@example.com"
    st, _, loc = s.post("/signup", {"email": email, "name": "Test Student", "institution": "Test U",
                                    "password": "studentpass1"})
    check(st == 303, "student signs up")
    check(balance(s) == 0, "new account has 0 ns paid balance")

    print("free tier")
    jid, body = submit(s, pdb_bytes, prod_ns=30, name="too-long")
    check(jid is None and "Free runs are up to 25 ns" in body, "30 ns without credit is refused with a clear message")

    print("test-mode card payment")
    st, _, loc = s.post("/billing/checkout", {"packs": "1"}, csrf_from="/billing")
    check(st == 303 and "/billing/demo/" in loc, "checkout opens the test gateway")
    tran = loc.rsplit("/", 1)[-1]
    st, body, _ = s.get(f"/billing/demo/{tran}")
    check(st == 200 and "TEST MODE" in body and "700 BDT" in body, "first purchase gets 30% off: gateway shows 700 BDT")
    st, _, loc = s.post(f"/billing/demo/{tran}", {"action": "pay", "channel": "bkash"})
    check(st == 303, "test payment completes")
    check(balance(s) == 100, "balance is 100 ns after one pack")
    s.post(f"/billing/demo/{tran}", {"action": "pay"})
    check(balance(s) == 100, "paying the same transaction twice adds nothing")
    st, _, loc = s.post("/billing/checkout", {"packs": "1"}, csrf_from="/billing")
    tran2 = loc.rsplit("/", 1)[-1]
    _, body, _ = s.get(f"/billing/demo/{tran2}")
    check("1000 BDT" in body and "700 BDT" not in body, "second purchase is full price (1000 BDT)")
    s.post(f"/billing/demo/{tran2}", {"action": "cancel"})
    check(balance(s) == 100, "cancelled test payment adds nothing")

    print("paid run, cancel refund")
    jid, body = submit(s, pdb_bytes, prod_ns=30, name="paid-30", engine="gromacs")
    check(jid is not None, "30 ns GROMACS run is accepted as paid")
    check(balance(s) == 70, "30 ns taken from balance")
    _, page, _ = s.get(f"/jobs/{jid}")
    check("GROMACS" in page and "Paid" in page, "job page shows engine and tier")
    s.post(f"/jobs/{jid}/cancel", {}, csrf_from=f"/jobs/{jid}")
    check(balance(s) == 100, "cancelling a queued paid run returns all 30 ns")

    print("paid run, failure refund")
    jid2, _ = submit(s, pdb_bytes, prod_ns=40, name="paid-fail")
    check(balance(s) == 60, "40 ns taken")
    wid = worker_api("POST", "/api/worker/register", {"name": "fake", "capabilities": {"engines": ["openmm"]}})["worker_id"]
    job = worker_api("POST", "/api/worker/claim", {"worker_id": wid, "engines": ["openmm"]})
    check(job and job["id"] == jid2 and job["engine"] == "openmm", "paid OpenMM job is claimed first by an OpenMM worker")
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("log.txt", "failed on purpose\n")
    worker_api("POST", f"/api/worker/jobs/{jid2}/finish", {"worker_id": wid, "status": "failed", "error": "test"},
               files={"results": ("r.zip", z.getvalue())})
    check(balance(s) == 100, "a failed paid run returns all 40 ns")

    print("gromacs job only goes to gromacs workers")
    jid3, _ = submit(s, pdb_bytes, prod_ns=0.02, name="gmx-free", engine="gromacs")
    check(jid3 is not None and balance(s) == 100, "0.02 ns GROMACS run is free")
    try:
        none = worker_api("POST", "/api/worker/claim", {"worker_id": wid, "engines": ["openmm"]})
    except urllib.error.HTTPError:
        none = None
    check(none is None, "an OpenMM-only worker does not take the GROMACS job")

    print("manual bKash")
    st, _, loc = s.post("/billing/manual", {"method": "bkash", "packs": "2", "sender": "01711111111",
                                            "trx_id": "TEST" + uuid.uuid4().hex[:6].upper()}, csrf_from="/billing")
    check(st == 303 and "msg=" in loc, "bKash transaction submitted")
    check(balance(s) == 100, "no credit before the admin approves")
    st, _, loc = s.post("/billing/manual", {"method": "bkash", "packs": "1", "sender": "01711111111",
                                            "trx_id": "BAD"}, csrf_from="/billing")
    check("err=" in loc, "too-short transaction ID is refused")

    a = Client()
    a.post("/login", {"email": "admin@test.local", "password": "adminpass123", "next": "/admin"}, csrf_from="/login")
    st, body, _ = a.get("/admin")
    check(st == 200 and "Payments" in body and "waiting for your check" in body, "admin sees pending bKash payment")
    pid = re.search(r'/admin/payments/(\d+)/approve', body).group(1)
    a.post(f"/admin/payments/{pid}/approve", {}, csrf_from="/admin")
    check(balance(s) == 300, "approved 2 packs add 200 ns")
    a.post(f"/admin/payments/{pid}/approve", {}, csrf_from="/admin")
    check(balance(s) == 300, "approving twice adds nothing")
    st, body, _ = a.get("/admin")
    check("2700 BDT" in body, "revenue shows on the dashboard (700 + 2000 BDT)")

    print("first-purchase discount by bKash")
    s2 = Client()
    s2.post("/signup", {"email": f"s2{uuid.uuid4().hex[:6]}@example.com", "name": "Second", "password": "studentpass2"})
    _, body, _ = s2.get("/billing")
    check("Welcome offer" in body and "700 BDT" in body, "new student sees the welcome offer")
    s2.post("/billing/manual", {"method": "bkash", "packs": "2", "sender": "01722222222",
                                "trx_id": "D1" + uuid.uuid4().hex[:6].upper()}, csrf_from="/billing")
    s2.post("/billing/manual", {"method": "bkash", "packs": "1", "sender": "01722222222",
                                "trx_id": "D2" + uuid.uuid4().hex[:6].upper()}, csrf_from="/billing")
    _, body, _ = a.get("/admin")
    check("1700 BDT" in body, "2 packs with first discount cost 1700 BDT")
    check(body.count("300 off") == 2, "one discount per student: the first student's and this one's first bKash only")

    print("admin settings")
    form = {"free_job_max_ns": "25", "free_monthly_ns": "50", "pack_ns": "100", "pack_price_bdt": "1000",
            "first_purchase_discount_pct": "30",
            "max_prod_ns": "100", "max_active_jobs_per_user": "3", "monthly_ns_per_user": "500", "max_upload_mb": "20",
            "max_atoms": "250000", "registration_open": "1", "announcement": ""}
    st, _, _ = a.post("/admin/settings", form, csrf_from="/admin")
    check(st == 303, "admin saves prices and limits")
    _, body, _ = s.get("/submit")
    check("50.0 ns</b> left" in body or "50 ns</b> left" in body or ">50" in body, "student sees new free allowance")
    check(s.get("/admin")[0] == 404, "student cannot open /admin")

    for p in ("/", "/about", "/pricing", "/samples", "/help", "/terms", "/privacy", "/refund-policy", "/jobs", "/billing"):
        check(s.get(p)[0] == 200, f"{p} renders")

    if "--run-gromacs" in sys.argv:
        print("running the GROMACS job with a real worker (CPU)")
        env = dict(os.environ, MDLAB_SERVER=BASE, MDLAB_WORKER_TOKEN=WORKER_TOKEN, MDLAB_GMX_THREADS="2")
        subprocess.run([sys.executable, os.path.join(HERE, "..", "worker", "worker.py"), "--name", "gmx-test",
                        "--platform", "CPU", "--once"], env=env, check=True)
        _, st_json, _ = s.get(f"/api/jobs/{jid3}/status")
        check(json.loads(st_json)["status"] == "done", "GROMACS job finished")
        _, page, _ = s.get(f"/jobs/{jid3}")
        check("Free energy" in page and "report.pdf" in page, "job page lists analysis groups and the PDF report")

    print(f"\nall {ok_count} checks passed")


def test_sslcommerz_validation():
    """In-process: fake the gateway's validation API and check that only an exact match adds credit."""
    import tempfile
    d = tempfile.mkdtemp()
    os.environ.update(MDLAB_DATA_DIR=d, MDLAB_SECRET="x", SSLCOMMERZ_STORE_ID="teststore",
                      SSLCOMMERZ_STORE_PASSWORD="testpass", SSLCOMMERZ_SANDBOX="1")
    sys.path.insert(0, os.path.join(HERE, "..", "server"))
    os.chdir(os.path.join(HERE, "..", "server"))
    import app as A
    A.init_db()
    with A.db() as c:
        c.execute("INSERT INTO users(email,name,pw_hash,created_at) VALUES('u@example.com','U','x',?)", (A.iso(),))
        uid = c.execute("SELECT id FROM users").fetchone()[0]
        for t in ("T1", "T2", "T3"):
            c.execute("INSERT INTO payments(user_id,tran_id,method,amount_bdt,ns,packs,status,created_at) "
                      "VALUES(?,?,'sslcommerz',1000,100,1,'pending',?)", (uid, t, A.iso()))
    replies = {}

    class Fake:
        def __init__(self, body):
            self.body = body

        def read(self):
            return json.dumps(self.body).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(url, timeout=0):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        assert url.startswith("https://sandbox.sslcommerz.com/validator/api/validationserverAPI.php?")
        return Fake(replies[q["val_id"][0]])

    A.urllib.request.urlopen = fake_urlopen
    replies["v1"] = {"status": "VALID", "tran_id": "T1", "currency_type": "BDT", "currency_amount": "1000.00"}
    replies["v2"] = {"status": "VALID", "tran_id": "T2", "currency_type": "BDT", "currency_amount": "10.00"}
    replies["v3"] = {"status": "INVALID_TRANSACTION", "tran_id": "T3"}
    print("sslcommerz validation (fake gateway)")
    check(A.sslc_validate("T1", "v1")[1] == "paid", "exact amount and currency is accepted")
    check(A.sslc_validate("T1", "v1")[1] == "paid", "repeat IPN is harmless")
    check(A.sslc_validate("T2", "v2")[1] == "invalid", "wrong amount is refused")
    check(A.sslc_validate("T3", "v3")[1] == "invalid", "invalid status is refused")
    with A.db() as c:
        credit = c.execute("SELECT credit_ns FROM users WHERE id=?", (uid,)).fetchone()[0]
    check(credit == 100, "only one pack credited")


if __name__ == "__main__":
    if "--sslcommerz-only" in sys.argv:
        test_sslcommerz_validation()
    else:
        main()
