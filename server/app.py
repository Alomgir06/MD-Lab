"""MD Lab web server: accounts, job submission, queue, results, free and paid tiers, payments,
admin dashboard and the worker API.

Run:  uvicorn app:app --host 0.0.0.0 --port 8000   (from the server/ folder)
Configuration is read from environment variables (see README.md).
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import time
import sqlite3
import urllib.parse
import urllib.request
import uuid
import zipfile
from contextlib import contextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response,
                               StreamingResponse)
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("MDLAB_DATA_DIR", os.path.join(HERE, "..", "data"))
SECRET = os.environ.get("MDLAB_SECRET") or secrets.token_hex(32)
WORKER_TOKEN = os.environ.get("MDLAB_WORKER_TOKEN", "")
ADMIN_EMAIL = os.environ.get("MDLAB_ADMIN_EMAIL", "").strip().lower()
ADMIN_PASSWORD = os.environ.get("MDLAB_ADMIN_PASSWORD", "")
TRUST_PROXY = os.environ.get("MDLAB_TRUST_PROXY") == "1"
SECURE_COOKIE = os.environ.get("MDLAB_SECURE_COOKIE", "0") == "1"
PUBLIC_URL = os.environ.get("MDLAB_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
# Payments. SSLCommerz takes cards and mobile banking; leave unset until the merchant account exists.
SSLC_STORE_ID = os.environ.get("SSLCOMMERZ_STORE_ID", "")
SSLC_STORE_PASS = os.environ.get("SSLCOMMERZ_STORE_PASSWORD", "")
SSLC_SANDBOX = os.environ.get("SSLCOMMERZ_SANDBOX", "1") != "0"
PAYMENTS_DEMO = os.environ.get("MDLAB_PAYMENTS_DEMO") == "1"   # simulated gateway for testing only
BKASH_NUMBER = os.environ.get("MDLAB_BKASH_NUMBER", "")          # manual "Send Money" with admin approval
NAGAD_NUMBER = os.environ.get("MDLAB_NAGAD_NUMBER", "")
ROCKET_NUMBER = os.environ.get("MDLAB_ROCKET_NUMBER", "")
# MDLAB_PAID_PACKS=0 hides buying paid packs (used on free hosting plans that do not allow selling).
PAID_OPEN = os.environ.get("MDLAB_PAID_PACKS", "1") != "0"
# Postgres (e.g. Supabase) instead of SQLite + local files. Files then live in the database too.
DATABASE_URL = os.environ.get("DATABASE_URL", "")
PG = bool(DATABASE_URL)
ON_VERCEL = bool(os.environ.get("VERCEL"))
# Largest request body the host accepts (Vercel: 4.5 MB). Uploads are capped below it.
MAX_BODY_MB = float(os.environ.get("MDLAB_MAX_BODY_MB", "4" if ON_VERCEL else "0") or 0)
# sha256 values of setup bundles (sample figures, photos) that /setup/assets will accept.
ASSET_HASHES = {h.strip().lower() for h in os.environ.get("MDLAB_ASSET_SHA256", "").split(",") if h.strip()}
DB_PATH = os.path.join(DATA, "mdlab.sqlite3")
if not PG:
    os.makedirs(os.path.join(DATA, "jobs"), exist_ok=True)

DEFAULT_SETTINGS = {
    "free_job_max_ns": "25",         # free tier: longest free run
    "free_monthly_ns": "25",         # free tier: free ns per user per calendar month
    "pack_ns": "100",                # paid tier: ns in one access pack
    "pack_price_bdt": "1000",        # paid tier: price of one pack in BDT
    "first_purchase_discount_pct": "30",  # % off one pack in a user's first purchase (0 turns it off)
    "max_prod_ns": "100",            # hard cap per job (paid runs)
    "group_price_bdt": "5000",       # Research group plan (placeholder): price per month in BDT
    "group_ns": "1000",              # Research group plan: shared ns per month
    "group_members": "10",           # Research group plan: member accounts
    "uni_price_bdt": "30000",        # University plan (placeholder): price per semester (6 months) in BDT
    "uni_ns": "8000",                # University plan: shared ns per semester
    "uni_members": "100",            # University plan: student and staff accounts
    "usd_bdt_rate": "122",           # BDT per 1 USD, for the approximate dollar prices shown next to taka
    "max_active_jobs_per_user": "2",  # queued + running at once
    "monthly_ns_per_user": "500",    # safety cap on all production ns per user per month (free + paid)
    "max_upload_mb": "4" if ON_VERCEL else "20",
    "max_atoms": "250000",
    "registration_open": "1",
    "result_retention_days": "30" if PG else "0",  # delete finished jobs' result files after N days (0 = keep)
    "announcement": "",
}

FORM_CHOICES = {
    "engine": [("openmm", "OpenMM"), ("gromacs", "GROMACS")],
    "gmx_forcefield": [("amber99sb-ildn", "AMBER99SB-ILDN"), ("charmm27", "CHARMM27"), ("amber03", "AMBER03"),
                       ("oplsaa", "OPLS-AA/L")],
    "gmx_water": [("tip3p", "TIP3P"), ("spce", "SPC/E"), ("tip4p", "TIP4P")],
    "forcefield": [("amber14", "AMBER ff14SB"), ("amber19", "AMBER ff19SB"), ("charmm36", "CHARMM36")],
    "water": [("tip3p", "TIP3P"), ("opc", "OPC (4-site, slower)"), ("tip3pfb", "TIP3P-FB"), ("spce", "SPC/E")],
    "ligand_ff": [("openff-2.1.0", "OpenFF 2.1 (Sage)"), ("gaff-2.11", "GAFF 2.11")],
    "timestep_fs": [("2", "2 fs (standard)"), ("4", "4 fs (hydrogen mass repartitioning, ~2× faster)")],
}
WATER_OK = {"amber14": {"tip3p", "opc", "tip3pfb", "spce"}, "amber19": {"tip3p", "opc", "tip3pfb", "spce"},
            "charmm36": {"tip3p", "spce"}}
GMX_WATER_OK = {"amber99sb-ildn": {"tip3p", "spce", "tip4p"}, "charmm27": {"tip3p", "tip4p"},
                "amber03": {"tip3p", "spce"}, "oplsaa": {"tip4p", "spce", "tip3p"}}

app = FastAPI(title="MD Lab", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))
# Public contact details shown in the footer, About, Guide and policy pages.
CONTACT = {"email": "contact@mdlabbd.com", "phone": "+8801734545673", "phone_display": "+880 1734-545673",
           "whatsapp": "https://wa.me/8801734545673"}
templates.env.globals["contact"] = CONTACT
templates.env.globals["public_url"] = PUBLIC_URL
def usd(bdt, rate=None) -> str:
    """Approximate US dollar price for an amount in BDT, e.g. 1000 -> "$8.20", 30000 -> "$246"."""
    try:
        r = float(rate or DEFAULT_SETTINGS["usd_bdt_rate"])
        v = float(bdt) / r if r > 0 else 0.0
    except (TypeError, ValueError):
        return ""
    return f"${v:,.2f}" if v < 20 else f"${v:,.0f}"


def bdt(v) -> str:
    try:
        return f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return str(v)


templates.env.globals["usd"] = usd
templates.env.globals["bdt"] = bdt
templates.env.globals["asset_v"] = "7.0"  # bump when static/style.css or static/motion.js change
signer = URLSafeTimedSerializer(SECRET, salt="mdlab-session")


# ----------------------------------------------------------------------------
# Database
# ----------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT, institution TEXT,
  pw_hash TEXT NOT NULL, is_admin INTEGER DEFAULT 0, is_banned INTEGER DEFAULT 0,
  created_at TEXT NOT NULL, last_login TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT, system_type TEXT, params TEXT,
  status TEXT NOT NULL, stage TEXT, percent REAL DEFAULT 0, ns_per_day REAL, worker_id TEXT,
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, error TEXT, prod_ns REAL,
  atoms INTEGER, cancel_requested INTEGER DEFAULT 0, log_tail TEXT, last_update TEXT);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS jobs_user ON jobs(user_id);
CREATE TABLE IF NOT EXISTS visits(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, day TEXT NOT NULL, path TEXT, visitor TEXT,
  user_id INTEGER, referrer TEXT, country TEXT);
CREATE INDEX IF NOT EXISTS visits_day ON visits(day);
CREATE TABLE IF NOT EXISTS workers(
  id TEXT PRIMARY KEY, name TEXT, capabilities TEXT, first_seen TEXT, last_seen TEXT,
  current_job TEXT, jobs_done INTEGER DEFAULT 0, busy_seconds REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, tran_id TEXT UNIQUE NOT NULL, method TEXT NOT NULL,
  amount_bdt REAL NOT NULL, ns REAL NOT NULL, packs INTEGER, status TEXT NOT NULL, sender TEXT, trx_id TEXT,
  val_id TEXT, card_type TEXT, note TEXT, created_at TEXT NOT NULL, paid_at TEXT);
CREATE INDEX IF NOT EXISTS payments_user ON payments(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS payments_trx ON payments(method, trx_id) WHERE trx_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL, description TEXT, target TEXT,
  status TEXT DEFAULT 'active', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS projects_user ON projects(user_id);
CREATE TABLE IF NOT EXISTS inquiries(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, user_id INTEGER, name TEXT, email TEXT, organization TEXT,
  group_name TEXT, topic TEXT, job_ref TEXT, message TEXT, status TEXT DEFAULT 'new', ip_hash TEXT,
  created_at TEXT NOT NULL);
"""
MIGRATIONS = [("users", "credit_ns", "REAL DEFAULT 0"), ("jobs", "engine", "TEXT DEFAULT 'openmm'"),
              ("jobs", "billing", "TEXT DEFAULT 'free'"), ("jobs", "charged_ns", "REAL DEFAULT 0"),
              ("jobs", "refunded_ns", "REAL DEFAULT 0"), ("payments", "discount_bdt", "REAL DEFAULT 0"),
              ("jobs", "results_deleted", "INTEGER DEFAULT 0"), ("jobs", "project_id", "INTEGER")]


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t=None):
    return (t or now()).isoformat()


IntegrityErrors = (sqlite3.IntegrityError,)
POOL = None
if PG:
    import decimal

    import psycopg
    from psycopg_pool import ConnectionPool

    IntegrityErrors = (sqlite3.IntegrityError, psycopg.IntegrityError)

    class Row(tuple):
        """Row that works like sqlite3.Row: row[0], row["name"], dict(row)."""
        __slots__ = ()
        _names = ()

        def __getitem__(self, k):
            if isinstance(k, str):
                return tuple.__getitem__(self, self._names.index(k))
            return tuple.__getitem__(self, k)

        def keys(self):
            return list(self._names)

    def _row_factory(cursor):
        names = tuple(c.name for c in (cursor.description or ()))
        cls = type("R", (Row,), {"_names": names, "__slots__": ()})

        def make(values):
            return cls(float(v) if isinstance(v, decimal.Decimal) else v for v in values)
        return make

    _SQL_CACHE = {}

    def pg_sql(sql: str) -> str:
        out = _SQL_CACHE.get(sql)
        if out is None:
            out = sql.replace("%", "%%").replace("?", "%s")
            if out.lstrip().upper().startswith("INSERT OR IGNORE"):
                out = re.sub(r"INSERT OR IGNORE", "INSERT", out, count=1, flags=re.I) + " ON CONFLICT DO NOTHING"
            _SQL_CACHE[sql] = out
        return out

    class PGConn:
        def __init__(self, con):
            self.con = con

        def execute(self, sql, params=()):
            cur = self.con.cursor(row_factory=_row_factory)
            cur.execute(pg_sql(sql), tuple(params))
            return cur

        def executescript(self, sql):
            self.con.execute(sql)

    def get_pool():
        global POOL
        if POOL is None:
            POOL = ConnectionPool(DATABASE_URL, min_size=1, max_size=int(os.environ.get("MDLAB_DB_POOL", "4")),
                                  max_idle=120, open=True, check=ConnectionPool.check_connection,
                                  kwargs={"prepare_threshold": None, "connect_timeout": 15})
        return POOL


@contextmanager
def db(write=False):
    if PG:
        with get_pool().connection() as con:   # commits on success, rolls back on error
            if write:
                # one writer at a time, like SQLite's BEGIN IMMEDIATE (credit checks rely on it)
                con.execute("SELECT pg_advisory_xact_lock(4242)")
            yield PGConn(con)
        return
    con = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    try:
        if write:
            con.execute("BEGIN IMMEDIATE")
        yield con
        if write:
            con.execute("COMMIT")
    except Exception:
        if write:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def pg_schema(sql: str) -> str:
    sql = sql.replace("INTEGER PRIMARY KEY", "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
    return re.sub(r"\bREAL\b", "DOUBLE PRECISION", sql)


FILES_SCHEMA = """
CREATE TABLE IF NOT EXISTS files(key TEXT PRIMARY KEY, data BYTEA NOT NULL, size BIGINT NOT NULL,
  created_at TEXT NOT NULL);
"""
_INIT_DONE = False


def init_db():
    global _INIT_DONE
    with db(write=PG) as c:
        if PG:
            c.executescript(pg_schema(SCHEMA) + FILES_SCHEMA)
        else:
            c.executescript(SCHEMA)
        for table, col, decl in MIGRATIONS:
            if PG:
                cols = {r[0] for r in c.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() "
                    "AND table_name=?", (table,))}
                decl = pg_schema(decl)
            else:
                cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        if ADMIN_EMAIL and ADMIN_PASSWORD:
            row = c.execute("SELECT id, pw_hash FROM users WHERE email=?", (ADMIN_EMAIL,)).fetchone()
            if row:
                if not check_pw(ADMIN_PASSWORD, row["pw_hash"]):
                    c.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_pw(ADMIN_PASSWORD), row["id"]))
                c.execute("UPDATE users SET is_admin=1 WHERE id=?", (row["id"],))
            else:
                c.execute("INSERT INTO users(email,name,pw_hash,is_admin,created_at) VALUES(?,?,?,1,?)",
                          (ADMIN_EMAIL, "Admin", hash_pw(ADMIN_PASSWORD), iso()))
    _INIT_DONE = True


# ----------------------------------------------------------------------------
# File storage: local folder, or the "files" table when running on Postgres
# ----------------------------------------------------------------------------
def _fpath(key):
    return os.path.join(DATA, *key.split("/"))


GZ_EXTS = (".eps", ".svg", ".pdb", ".csv", ".xvg", ".log", ".json", ".txt", ".mdp", ".top", ".itp", ".gro")


def _pack(key, data):
    """Text-like files are stored gzip-compressed in the database (EPS and PDB shrink 5-50x)."""
    if key.lower().endswith(GZ_EXTS) and len(data) > 2048:
        z = gzip.compress(data, 6)
        if len(z) < len(data):
            return z
    return data


def _unpack(key, data):
    if data[:2] == b"\x1f\x8b" and not key.lower().endswith((".gz", ".zip", ".tgz")):
        try:
            return gzip.decompress(data)
        except Exception:
            return data
    return data


def fput(key: str, data: bytes):
    if PG:
        data = _pack(key, data)
        with db() as c:
            c.execute("INSERT INTO files(key,data,size,created_at) VALUES(?,?,?,?) ON CONFLICT (key) DO UPDATE "
                      "SET data=EXCLUDED.data, size=EXCLUDED.size, created_at=EXCLUDED.created_at",
                      (key, data, len(data), iso()))
        return
    p = _fpath(key)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)


def fget(key: str):
    if PG:
        with db() as c:
            r = c.execute("SELECT data FROM files WHERE key=?", (key,)).fetchone()
        return _unpack(key, bytes(r[0])) if r else None
    p = _fpath(key)
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        return f.read()


def flist(prefix: str):
    """Names directly under prefix/ (no sub-folders)."""
    prefix = prefix.rstrip("/") + "/"
    if PG:
        with db() as c:
            rows = c.execute("SELECT key FROM files WHERE starts_with(key, ?) ORDER BY key", (prefix,)).fetchall()
        return sorted(k[len(prefix):] for (k,) in rows if "/" not in k[len(prefix):])
    d = _fpath(prefix.rstrip("/"))
    return sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))) if os.path.isdir(d) else []


def fdelete(prefix: str):
    """Delete everything under prefix/."""
    prefix = prefix.rstrip("/") + "/"
    if PG:
        with db() as c:
            c.execute("DELETE FROM files WHERE starts_with(key, ?)", (prefix,))
        return
    shutil.rmtree(_fpath(prefix.rstrip("/")), ignore_errors=True)


def storage_mb():
    if not PG:
        return None
    with db() as c:
        return round(c.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0] / 1048576, 1)


def send_bytes(data: bytes, filename: str, download=True, cache=None):
    """Stream bytes (streamed responses avoid the host's response size limit)."""
    import mimetypes
    mt = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if mt in ("text/csv", "text/plain") or filename.endswith((".pdb", ".log")):
        mt = "text/plain; charset=utf-8" if not filename.endswith(".csv") else "text/csv; charset=utf-8"

    def gen():
        for i in range(0, len(data), 512 * 1024):
            yield data[i:i + 512 * 1024]
    disp = "attachment" if download else "inline"
    headers = {"Content-Disposition": f'{disp}; filename="{filename}"', "Content-Length": str(len(data))}
    if cache:
        headers["Cache-Control"] = cache
    return StreamingResponse(gen(), media_type=mt, headers=headers)


_LAST_CLEANUP = 0.0


def cleanup_old_results(force=False):
    """Remove result files of jobs that finished more than result_retention_days ago."""
    global _LAST_CLEANUP
    import time
    if not force and time.time() - _LAST_CLEANUP < 3600:
        return 0
    _LAST_CLEANUP = time.time()
    try:
        days = float(settings().get("result_retention_days", "0") or 0)
    except ValueError:
        days = 0
    if days <= 0:
        return 0
    cutoff = (now() - dt.timedelta(days=days)).isoformat()
    with db() as c:
        old = [r[0] for r in c.execute("SELECT id FROM jobs WHERE status IN ('done','failed','cancelled') "
                                       "AND finished_at<? AND COALESCE(results_deleted,0)=0", (cutoff,))]
    for jid in old:
        fdelete(f"jobs/{jid}")
        with db() as c:
            c.execute("UPDATE jobs SET results_deleted=1 WHERE id=?", (jid,))
    return len(old)


def settings():
    with db() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings")}


# ----------------------------------------------------------------------------
# Auth helpers
# ----------------------------------------------------------------------------
def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + "$" + h.hex()


def check_pw(pw: str, stored: str) -> bool:
    try:
        salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def session(request: Request) -> dict:
    raw = request.cookies.get("mdlab_session")
    if not raw:
        return {}
    try:
        return signer.loads(raw, max_age=30 * 86400)
    except BadSignature:
        return {}


def current_user(request: Request):
    s = session(request)
    if not s.get("uid"):
        return None
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE id=?", (s["uid"],)).fetchone()
    if not u or u["is_banned"]:
        return None
    return u


def csrf_token(request: Request) -> str:
    return session(request).get("csrf", "")


def check_csrf(request: Request, token: str):
    good = csrf_token(request)
    if not good or not hmac.compare_digest(good, token or ""):
        raise HTTPException(400, "Form expired. Please reload the page and try again.")


def set_session(resp: Response, data: dict):
    resp.set_cookie("mdlab_session", signer.dumps(data), max_age=30 * 86400, httponly=True,
                    samesite="lax", secure=SECURE_COOKIE)


def ensure_session(request: Request, resp: Response):
    if not session(request).get("csrf"):
        set_session(resp, {"csrf": secrets.token_urlsafe(16)})


def render(request: Request, name: str, **ctx):
    user = current_user(request)
    s = session(request)
    if not s.get("csrf"):
        s = {**s, "csrf": secrets.token_urlsafe(16)}
    resp = templates.TemplateResponse(request, name, {"user": user, "csrf": s["csrf"],
                                                      "settings": settings(), **ctx})
    if not request.cookies.get("mdlab_session") or not session(request).get("csrf"):
        set_session(resp, s)
    return resp


def require_user(request: Request):
    u = current_user(request)
    if not u:
        raise HTTPException(303, headers={"Location": "/login?next=" + request.url.path})
    return u


def require_admin(request: Request):
    u = require_user(request)
    if not u["is_admin"]:
        raise HTTPException(404)
    return u


# ----------------------------------------------------------------------------
# Visit tracking (admin-only analytics; no third-party trackers)
# ----------------------------------------------------------------------------
@app.middleware("http")
async def track_visits(request: Request, call_next):
    if not _INIT_DONE:
        init_db()
    resp = await call_next(request)
    p = request.url.path
    if (request.method == "GET" and not p.startswith(("/static", "/api", "/favicon"))
            and "/files/" not in p and resp.status_code < 400
            and "text/html" in resp.headers.get("content-type", "")):
        ip = request.client.host if request.client else ""
        if TRUST_PROXY:
            ip = request.headers.get("x-forwarded-for", ip).split(",")[0].strip()
        ua = request.headers.get("user-agent", "")
        if not re.search(r"bot|crawl|spider|slurp|preview", ua, re.I):
            day = now().date().isoformat()
            visitor = hashlib.sha256(f"{day}|{ip}|{ua}|{SECRET}".encode()).hexdigest()[:16]
            ref = request.headers.get("referer", "")[:200]
            country = (request.headers.get("cf-ipcountry") or request.headers.get("x-vercel-ip-country") or "")[:4]
            uid = session(request).get("uid")
            with db() as c:
                c.execute("INSERT INTO visits(ts,day,path,visitor,user_id,referrer,country) VALUES(?,?,?,?,?,?,?)",
                          (iso(), day, p[:200], visitor, uid, ref, country))
    return resp


@app.exception_handler(HTTPException)
async def http_exc(request: Request, exc: HTTPException):
    if exc.status_code in (301, 302, 303) and exc.headers and "Location" in exc.headers:
        return RedirectResponse(exc.headers["Location"], status_code=303)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    resp = render(request, "message.html", title="Not found" if exc.status_code == 404 else "Something went wrong",
                  message=exc.detail if exc.status_code != 404 else "Page not found.")
    resp.status_code = exc.status_code
    return resp


@app.on_event("startup")
def _startup():
    if not _INIT_DONE:
        init_db()


# ----------------------------------------------------------------------------
# Public pages and accounts
# ----------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return render(request, "home.html")


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    return render(request, "help.html")


@app.get("/guide")
@app.get("/docs")
def guide_alias():
    return RedirectResponse("/help", status_code=301)


@app.get("/contact")
def contact_alias():
    return RedirectResponse("/help#contact", status_code=301)


@app.get("/signup", response_class=HTMLResponse)
def signup_form(request: Request):
    return render(request, "auth.html", mode="signup")


@app.post("/signup")
def signup(request: Request, csrf: str = Form(""), email: str = Form(...), name: str = Form(...),
           institution: str = Form(""), password: str = Form(...)):
    check_csrf(request, csrf)
    if settings().get("registration_open") != "1":
        return render(request, "auth.html", mode="signup", error="Registration is closed right now.")
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(password) < 8:
        return render(request, "auth.html", mode="signup", error="Use a valid email and a password of 8+ characters.")
    try:
        with db() as c:
            uid = c.execute("INSERT INTO users(email,name,institution,pw_hash,created_at,last_login) "
                            "VALUES(?,?,?,?,?,?) RETURNING id",
                            (email, name.strip()[:80], institution.strip()[:120], hash_pw(password), iso(),
                             iso())).fetchone()[0]
    except IntegrityErrors:
        return render(request, "auth.html", mode="signup", error="An account with this email already exists.")
    resp = RedirectResponse("/dashboard", status_code=303)
    set_session(resp, {"uid": uid, "csrf": secrets.token_urlsafe(16)})
    return resp


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/dashboard"):
    return render(request, "auth.html", mode="login", next=next)


@app.post("/login")
def login(request: Request, csrf: str = Form(""), email: str = Form(...), password: str = Form(...),
          next: str = Form("/dashboard")):
    check_csrf(request, csrf)
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if not u or not check_pw(password, u["pw_hash"]):
            return render(request, "auth.html", mode="login", next=next, error="Wrong email or password.")
        if u["is_banned"]:
            return render(request, "auth.html", mode="login", next=next, error="This account is disabled.")
        c.execute("UPDATE users SET last_login=? WHERE id=?", (iso(), u["id"]))
    dest = next if next.startswith("/") and not next.startswith("//") else "/dashboard"
    resp = RedirectResponse(dest, status_code=303)
    set_session(resp, {"uid": u["id"], "csrf": secrets.token_urlsafe(16)})
    return resp


@app.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    check_csrf(request, csrf)
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie("mdlab_session")
    return resp


# ----------------------------------------------------------------------------
# Jobs
# ----------------------------------------------------------------------------
def month_usage(c, uid):
    start = now().replace(day=1, hour=0, minute=0, second=0).isoformat()
    r = c.execute("SELECT COALESCE(SUM(prod_ns),0) s FROM jobs WHERE user_id=? AND created_at>=? "
                  "AND status NOT IN ('failed','cancelled','rejected')", (uid, start)).fetchone()
    return float(r["s"])


def month_start():
    return now().replace(day=1, hour=0, minute=0, second=0).isoformat()


def free_usage(c, uid):
    r = c.execute("SELECT COALESCE(SUM(prod_ns),0) s FROM jobs WHERE user_id=? AND created_at>=? AND billing='free' "
                  "AND status NOT IN ('failed','cancelled','rejected')", (uid, month_start())).fetchone()
    return float(r["s"])


def quota_info(uid):
    st = settings()
    with db() as c:
        active = c.execute("SELECT COUNT(*) n FROM jobs WHERE user_id=? AND status IN ('queued','running')",
                           (uid,)).fetchone()["n"]
        used = month_usage(c, uid)
        free_used = free_usage(c, uid)
        credit = c.execute("SELECT COALESCE(credit_ns,0) c FROM users WHERE id=?", (uid,)).fetchone()["c"]
    free_monthly = float(st["free_monthly_ns"])
    return {"active": active, "max_active": int(st["max_active_jobs_per_user"]), "used_ns": round(used, 2),
            "monthly_ns": float(st["monthly_ns_per_user"]), "max_prod_ns": float(st["max_prod_ns"]),
            "free_job_max_ns": float(st["free_job_max_ns"]), "free_monthly_ns": free_monthly,
            "free_used_ns": round(free_used, 2), "free_left_ns": round(max(free_monthly - free_used, 0), 2),
            "credit_ns": round(float(credit or 0), 2), "pack_ns": float(st["pack_ns"]),
            "pack_price_bdt": float(st["pack_price_bdt"]), **first_offer(uid, st)}


def first_discount(c, uid, st):
    """BDT off one pack if this user has never paid and has no discounted manual payment waiting."""
    pct = max(0.0, min(float(st.get("first_purchase_discount_pct") or 0), 100.0))
    if pct <= 0:
        return 0.0
    used = c.execute("SELECT 1 FROM payments WHERE user_id=? AND method!='admin_grant' AND (status='paid' "
                     "OR (status='pending' AND method LIKE '%_manual' AND discount_bdt>0)) LIMIT 1", (uid,)).fetchone()
    return 0.0 if used else round(float(st["pack_price_bdt"]) * pct / 100.0, 2)


def price_for(c, uid, packs, st):
    """(amount, discount) in BDT for buying this many packs now."""
    disc = first_discount(c, uid, st)
    return round(packs * float(st["pack_price_bdt"]) - disc, 2), disc


def first_offer(uid, st):
    with db() as c:
        disc = first_discount(c, uid, st)
    return {"first_discount_bdt": disc, "first_discount_pct": float(st.get("first_purchase_discount_pct") or 0),
            "first_pack_price_bdt": float(st["pack_price_bdt"]) - disc}


def billing_for(q, prod_ns):
    """Decide how a run is paid for: ('free', 0) or ('paid', ns) or raise ValueError with a clear message."""
    if prod_ns <= q["free_job_max_ns"] and prod_ns <= q["free_left_ns"] + 1e-9:
        return "free", 0.0
    if q["credit_ns"] + 1e-9 >= prod_ns:
        return "paid", prod_ns
    why = (f"Free runs are up to {q['free_job_max_ns']:g} ns" if prod_ns > q["free_job_max_ns"]
           else f"You have {q['free_left_ns']:g} ns of free time left this month")
    raise ValueError(f"{why}. This run needs {prod_ns:g} ns of paid credit and your balance is "
                     f"{q['credit_ns']:g} ns. Buy a {q['pack_ns']:g} ns pack ({q['pack_price_bdt']:g} BDT) "
                     f"on the Billing page.")


def refund(c, jid, fraction=1.0):
    """Give back unused paid credit for a job (fraction of what was charged)."""
    j = c.execute("SELECT user_id, charged_ns, refunded_ns FROM jobs WHERE id=?", (jid,)).fetchone()
    if not j or not j["charged_ns"]:
        return 0.0
    amount = round(max(min(fraction, 1.0), 0.0) * j["charged_ns"] - (j["refunded_ns"] or 0), 3)
    if amount <= 0:
        return 0.0
    c.execute("UPDATE jobs SET refunded_ns=COALESCE(refunded_ns,0)+? WHERE id=?", (amount, jid))
    c.execute("UPDATE users SET credit_ns=COALESCE(credit_ns,0)+? WHERE id=?", (amount, j["user_id"]))
    return amount


@app.get("/submit", response_class=HTMLResponse)
def submit_form(request: Request, project: str = ""):
    u = require_user(request)
    with db() as c:
        projects = c.execute("SELECT id, name FROM projects WHERE user_id=? AND status!='archived' ORDER BY updated_at DESC",
                             (u["id"],)).fetchall()
    return render(request, "submit.html", choices=FORM_CHOICES, quota=quota_info(u["id"]), projects=projects,
                  form={"name": "my-simulation", "project_id": project})


def _num(v, lo, hi, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if not (lo <= x <= hi):
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return x


def fetch_rcsb(pdb_id: str) -> bytes:
    url = f"https://files.rcsb.org/download/{pdb_id.upper()}.pdb"
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


@app.post("/submit")
async def submit(request: Request, csrf: str = Form(""), name: str = Form("my-simulation"),
                 engine: str = Form("openmm"), gmx_forcefield: str = Form("amber99sb-ildn"),
                 gmx_water: str = Form("tip3p"),
                 system_type: str = Form("protein"), pdb_id: str = Form(""),
                 protein_file: UploadFile | None = File(None), ligand_file: UploadFile | None = File(None),
                 ligand_smiles: str = Form(""),
                 forcefield: str = Form("amber14"), water: str = Form("tip3p"), ligand_ff: str = Form("openff-2.1.0"),
                 padding_nm: str = Form("1.0"), ionic_strength_M: str = Form("0.15"),
                 temperature_K: str = Form("300"), pressure_bar: str = Form("1"), timestep_fs: str = Form("2"),
                 min_steps: str = Form("5000"), equil_ns: str = Form("0.2"), prod_ns: str = Form("10"),
                 save_ps: str = Form("10"), seed: str = Form("0"), ph: str = Form("7.0"), project_id: str = Form("")):
    u = require_user(request)
    check_csrf(request, csrf)
    st = settings()
    q = quota_info(u["id"])
    with db() as c:
        projects = c.execute("SELECT id, name FROM projects WHERE user_id=? AND status!='archived' ORDER BY updated_at DESC",
                             (u["id"],)).fetchall()
    pid = int(project_id) if project_id.isdigit() and any(r["id"] == int(project_id) for r in projects) else None
    max_mb = float(st["max_upload_mb"])
    if MAX_BODY_MB:
        max_mb = min(max_mb, MAX_BODY_MB)
    max_bytes = int(max_mb * 1024 * 1024)

    def fail(msg):
        return render(request, "submit.html", choices=FORM_CHOICES, quota=q, error=msg, form=locals_form,
                      projects=projects)

    locals_form = {"name": name, "pdb_id": pdb_id, "prod_ns": prod_ns, "system_type": system_type,
                   "ligand_smiles": ligand_smiles[:400], "project_id": str(pid or "")}
    try:
        if system_type not in ("protein", "protein_ligand"):
            raise ValueError("Unknown system type")
        if engine not in ("openmm", "gromacs"):
            raise ValueError("Unknown engine")
        if engine == "gromacs":
            if system_type != "protein":
                raise ValueError("GROMACS runs protein-only systems for now. Choose OpenMM for protein-ligand.")
            if gmx_forcefield not in GMX_WATER_OK or gmx_water not in GMX_WATER_OK[gmx_forcefield]:
                raise ValueError("This water model is not available with the chosen GROMACS force field")
            forcefield, water = gmx_forcefield, gmx_water
        elif forcefield not in WATER_OK or water not in WATER_OK[forcefield]:
            raise ValueError("This water model is not available with the chosen force field")
        if ligand_ff not in dict(FORM_CHOICES["ligand_ff"]):
            raise ValueError("Unknown ligand force field")
        params = {
            "engine": engine, "system_type": system_type, "forcefield": forcefield, "water": water, "ligand_ff": ligand_ff,
            "padding_nm": _num(padding_nm, 0.6, 2.0, "Box padding"),
            "ionic_strength_M": _num(ionic_strength_M, 0, 1, "Ion concentration"),
            "temperature_K": _num(temperature_K, 250, 400, "Temperature"),
            "pressure_bar": _num(pressure_bar, 0.5, 10, "Pressure"),
            "timestep_fs": float(timestep_fs) if timestep_fs in ("2", "4") else 2.0,
            "min_steps": int(_num(min_steps, 100, 50000, "Minimization steps")),
            "equil_ns": _num(equil_ns, 0.01, 5, "Equilibration time"),
            "prod_ns": _num(prod_ns, 0.01, float(st["max_prod_ns"]), "Production time"),
            "save_ps": _num(save_ps, 1, 1000, "Save interval"),
            "seed": int(_num(seed or 0, 0, 2**31 - 1, "Seed")),
            "ph": _num(ph, 2, 12, "pH"),
            "max_atoms": int(st["max_atoms"]),
        }
    except ValueError as e:
        return fail(str(e))
    if q["active"] >= q["max_active"]:
        return fail(f"You already have {q['active']} job(s) waiting or running. Please wait for one to finish.")
    if q["used_ns"] + params["prod_ns"] > q["monthly_ns"]:
        return fail(f"This job would pass the monthly safety limit of {q['monthly_ns']:g} ns per account "
                    f"(used {q['used_ns']:g} ns this month). Contact us if you need more.")
    try:
        billing, charge = billing_for(q, params["prod_ns"])
    except ValueError as e:
        return fail(str(e))

    inputs = {}
    if protein_file is not None and protein_file.filename:
        data = await protein_file.read(max_bytes + 1)
        if len(data) > max_bytes:
            return fail("Protein file is too large")
        ext = os.path.splitext(protein_file.filename.lower())[1]
        if ext not in PROTEIN_EXTS:
            return fail("The protein file must be PDB, ENT, mmCIF/CIF, PQR, GRO or PDBQT")
        problem = check_structure(data, ext)
        if problem:
            return fail(problem)
        inputs["protein" + {".ent": ".pdb", ".mmcif": ".cif"}.get(ext, ext)] = data
    elif re.fullmatch(r"[0-9][A-Za-z0-9]{3}", pdb_id.strip()):
        try:
            inputs["protein.pdb"] = fetch_rcsb(pdb_id.strip())
        except Exception:
            return fail("Could not download this PDB ID from RCSB. Please upload the file instead.")
    else:
        return fail("Upload a protein structure or enter a 4-character PDB ID")
    if system_type == "protein_ligand":
        if ligand_file is None or not ligand_file.filename:
            return fail("Protein-ligand jobs need the ligand file in its docked pose (SDF, MOL, MOL2, PDBQT or PDB)")
        data = await ligand_file.read(max_bytes + 1)
        if len(data) > max_bytes:
            return fail("Ligand file is too large")
        ext = os.path.splitext(ligand_file.filename.lower())[1]
        if ext not in LIGAND_EXTS:
            return fail("The ligand file must be SDF, MOL, MOL2, PDBQT or PDB")
        problem = check_structure(data, ext)
        if problem:
            return fail(problem)
        inputs["ligand" + ext] = data
        smi = ligand_smiles.strip()
        if smi:
            if len(smi) > 400 or not SMILES_RE.fullmatch(smi):
                return fail("The ligand SMILES has characters that are not allowed")
            inputs["ligand.smi"] = smi.encode()
        elif ext == ".pdbqt":
            return fail("A PDBQT ligand keeps only polar hydrogens and no bond orders, so please also paste the "
                        "ligand's SMILES (from PubChem or your docking input) in the SMILES box")

    jid = uuid.uuid4().hex[:12]
    for fn, data in inputs.items():
        fput(f"jobs/{jid}/input/{fn}", data)
    clean_name = re.sub(r"[^\w\- .]", "", name)[:60] or "simulation"
    with db(write=True) as c:
        if billing == "paid":
            cur = c.execute("UPDATE users SET credit_ns=credit_ns-? WHERE id=? AND credit_ns>=?",
                            (charge, u["id"], charge - 1e-9))
            if cur.rowcount != 1:
                fdelete(f"jobs/{jid}")
                return fail("Your paid balance changed. Please check the Billing page and try again.")
        c.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,last_update,"
                  "engine,billing,charged_ns,project_id) VALUES(?,?,?,?,?,'queued','queued',?,?,?,?,?,?,?)",
                  (jid, u["id"], clean_name, system_type, json.dumps(params), iso(), params["prod_ns"], iso(),
                   engine, billing, charge, pid))
        if pid:
            c.execute("UPDATE projects SET updated_at=? WHERE id=?", (iso(), pid))
    return RedirectResponse(f"/jobs/{jid}", status_code=303)



PROTEIN_EXTS = (".pdb", ".ent", ".cif", ".mmcif", ".pqr", ".gro", ".pdbqt")
LIGAND_EXTS = (".sdf", ".mol", ".mol2", ".pdbqt", ".pdb")
SMILES_RE = re.compile(r"[A-Za-z0-9@+\-\[\]()=#$%/\\.:*~]+")


def check_structure(data: bytes, ext: str):
    """Quick sanity check of an uploaded structure file. Returns an error message or None."""
    head = data[:2_000_000]
    if ext in (".pdb", ".ent", ".pqr", ".pdbqt"):
        if b"ATOM" not in head and b"HETATM" not in head:
            return f"The {ext[1:].upper()} file has no ATOM or HETATM records"
    elif ext in (".cif", ".mmcif"):
        if b"_atom_site" not in head:
            return "The mmCIF file has no _atom_site table"
    elif ext == ".gro":
        lines = head.split(b"\n", 2)
        if len(lines) < 3 or not lines[1].strip().isdigit():
            return "The GRO file does not start with a title line and an atom count"
    elif ext in (".sdf", ".mol"):
        if b"V2000" not in head and b"V3000" not in head:
            return "The ligand SDF/MOL file has no V2000 or V3000 atom block"
    elif ext == ".mol2":
        if b"@<TRIPOS>ATOM" not in head:
            return "The ligand MOL2 file has no @<TRIPOS>ATOM section"
    return None


def get_job(request, jid):
    u = require_user(request)
    with db() as c:
        j = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not j or (j["user_id"] != u["id"] and not u["is_admin"]):
        raise HTTPException(404)
    return u, j


@app.get("/jobs", response_class=HTMLResponse)
def my_jobs(request: Request):
    u = require_user(request)
    with db() as c:
        jobs = c.execute("SELECT * FROM jobs WHERE user_id=? ORDER BY created_at DESC LIMIT 200", (u["id"],)).fetchall()
    return render(request, "jobs.html", jobs=jobs, quota=quota_info(u["id"]))


def queue_position(c, j):
    if j["status"] != "queued":
        return None
    return c.execute("SELECT COUNT(*) n FROM jobs WHERE status='queued' AND created_at<=?",
                     (j["created_at"],)).fetchone()["n"]


PLOTS = [("rmsd.png", "Backbone RMSD"), ("rmsf.png", "RMSF"), ("rg.png", "Radius of gyration"),
         ("hbonds.png", "Hydrogen bonds"), ("sasa.png", "SASA"), ("rmsd2d.png", "2D RMSD"),
         ("ligand.png", "Ligand stability"), ("energy.png", "Energies"), ("temperature.png", "Temperature"),
         ("density.png", "Density")]


@app.get("/jobs/{jid}", response_class=HTMLResponse)
def job_page(request: Request, jid: str):
    u, j = get_job(request, jid)
    files = flist(f"jobs/{jid}/results")
    summary = {}
    if "summary.json" in files:
        try:
            summary = json.loads(fget(f"jobs/{jid}/results/summary.json") or b"{}")
        except Exception:
            summary = {}
    figures = []
    if "figures.json" in files:
        try:
            figures = [f for f in json.loads(fget(f"jobs/{jid}/results/figures.json") or b"[]")
                       if f.get("file") in files]
        except Exception:
            figures = []
    if not figures:
        figures = [{"file": f, "title": t, "group": "Results", "caption": "", "data": f.replace(".png", ".csv")}
                   for f, t in PLOTS if f in files]
    groups = []
    for f in figures:
        if f["group"] not in groups:
            groups.append(f["group"])
    with db() as c:
        pos = queue_position(c, j)
    structures = [s for s in STRUCTURES if s[0] in files]
    return render(request, "job.html", job=j, params=json.loads(j["params"]), files=files,
                  figures=figure_downloads(figures, files), groups=groups, summary=summary, queue_pos=pos,
                  structures=structures, image_formats=IMAGE_FORMATS, data_formats=DATA_FORMATS)


@app.get("/api/jobs/{jid}/status")
def job_status(request: Request, jid: str):
    _, j = get_job(request, jid)
    with db() as c:
        pos = queue_position(c, j)
    return {k: j[k] for k in ("status", "stage", "percent", "ns_per_day", "error", "log_tail")} | {"queue_pos": pos}


@app.post("/jobs/{jid}/cancel")
def cancel_job(request: Request, jid: str, csrf: str = Form("")):
    u, j = get_job(request, jid)
    check_csrf(request, csrf)
    with db(write=True) as c:
        if j["status"] == "queued":
            cur = c.execute("UPDATE jobs SET status='cancelled', finished_at=?, error='Cancelled before start' "
                            "WHERE id=? AND status='queued'", (iso(), jid))
            if cur.rowcount:
                refund(c, jid, 1.0)
        elif j["status"] == "running":
            c.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (jid,))
    back = "/admin" if u["is_admin"] and j["user_id"] != u["id"] else f"/jobs/{jid}"
    return RedirectResponse(back, status_code=303)


SAFE_NAME = re.compile(r"^[\w.\-]+$")


@app.get("/jobs/{jid}/files/{fname}")
def job_file(request: Request, jid: str, fname: str):
    get_job(request, jid)
    if not SAFE_NAME.match(fname):
        raise HTTPException(404)
    data = fget(f"jobs/{jid}/results/{fname}")
    if data is None:
        raise HTTPException(404)
    return send_bytes(data, fname, download=not fname.endswith((".png", ".pdf")))


@app.get("/jobs/{jid}/download")
def job_zip(request: Request, jid: str):
    get_job(request, jid)
    names = flist(f"jobs/{jid}/results")
    if not names:
        raise HTTPException(404)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nm in names:
            z.writestr(f"mdlab_{jid}/{nm}", fget(f"jobs/{jid}/results/{nm}") or b"")
    return send_bytes(buf.getvalue(), f"mdlab_{jid}.zip")


# ----------------------------------------------------------------------------
# Figure and data downloads in publication formats
# ----------------------------------------------------------------------------
IMAGE_FORMATS = [("png", "PNG"), ("jpg", "JPG"), ("tiff", "TIFF"), ("pdf", "PDF"), ("svg", "SVG"), ("eps", "EPS")]
DATA_FORMATS = [("csv", "CSV"), ("tsv", "TSV"), ("xlsx", "Excel"), ("xvg", "XVG"), ("txt", "TXT")]
EXPORT_FMTS = {f for f, _ in IMAGE_FORMATS} | {f for f, _ in DATA_FORMATS}
NO_XVG = ("dssp",)  # text cells (secondary structure letters) have no XVG form
STRUCTURES = [
    ("final_solute.pdb", "Final frame", "Protein (and ligand) at the end of the run"),
    ("first_frame.pdb", "First frame", "Starting point of the production run"),
    ("average_structure.pdb", "Average structure", "Mean coordinates over the run, after fitting"),
    ("closest_to_average.pdb", "Closest to average", "Real frame nearest to the average, the usual choice for a figure"),
    ("frames_multimodel.pdb", "Frames (multi-model PDB)", "10 frames spread evenly over the run, one MODEL each"),
    ("cluster1_representative.pdb", "Cluster 1 representative", "Most populated conformation"),
    ("cluster2_representative.pdb", "Cluster 2 representative", "Second cluster"),
    ("cluster3_representative.pdb", "Cluster 3 representative", "Third cluster"),
    ("topology_solute.pdb", "Topology (PDB)", "Use with the trajectory below"),
    ("trajectory_solute.xtc", "Trajectory (XTC)", "Solute only, for VMD, PyMOL, ChimeraX or MDAnalysis"),
    ("final_system.pdb", "Full final system", "With water and ions"),
]


# "Learn" links under each figure: figure stem -> (anchor in the Guide, short name)
LEARN = {
    "rmsd": ("rmsd", "RMSD"), "rmsf": ("rmsf", "RMSF"), "rg": ("rg", "Rg"), "sasa": ("sasa", "SASA"),
    "hbonds": ("hbonds", "H-bonds"), "rmsd2d": ("rmsd2d", "2D RMSD"), "clusters": ("clusters", "clustering"),
    "pca_variance": ("pca", "PCA"), "pca_projection": ("pca", "PCA"), "pc1_contribution": ("pca", "PCA"),
    "fel_pca": ("fel", "FEL"), "fel_rmsd_rg": ("fel", "FEL"), "dccm": ("dccm", "DCCM"),
    "dssp": ("dssp", "DSSP"), "ss_content": ("dssp", "DSSP"), "contact_map": ("contact-map", "contact maps"),
    "energy": ("energy", "energy"), "temperature": ("temperature", "temperature"), "density": ("density", "density"),
    "volume": ("volume", "box volume"), "ligand_rmsd": ("ligand-rmsd", "ligand RMSD"),
    "ligand_distance": ("ligand-distance", "ligand distance"), "ligand_contacts": ("ligand-contacts", "binding residues"),
    "ligand_hbonds": ("ligand-hbonds", "ligand H-bonds"), "ligand_sasa": ("ligand-sasa", "ligand SASA"),
    "mmgbsa": ("mmgbsa", "MM-GBSA"),
}


def figure_downloads(figures, names):
    """Adds image and data download choices to each figure, based on the files that exist."""
    names = set(names)
    out = []
    for f in figures:
        stem = f["file"].rsplit(".", 1)[0]
        imgs = [(k, lab) for k, lab in IMAGE_FORMATS
                if (k in ("png", "jpg", "tiff") and f["file"] in names) or f"{stem}.{k}" in names]
        data = []
        if f.get("data") and f["data"] in names:
            dstem = f["data"].rsplit(".", 1)[0]
            data = [(k, lab) for k, lab in DATA_FORMATS if not (k == "xvg" and dstem in NO_XVG)]
        learn = LEARN.get(stem)
        out.append(dict(f, stem=stem, dstem=f["data"].rsplit(".", 1)[0] if f.get("data") else "",
                        images=imgs, datafmts=data,
                        learn_url=f"/help#learn-{learn[0]}" if learn else "", learn_name=learn[1] if learn else ""))
    return out


def _read_table(raw: bytes):
    import csv
    text = raw.decode("utf-8", "replace")
    return [r for r in csv.reader(io.StringIO(text)) if r and not r[0].startswith("#")]


def _fnum(x):
    try:
        return float(x)
    except ValueError:
        return None


def table_to_xvg(rows, title):
    head, body = rows[0], rows[1:]
    lines = [f"# {title}", "# Made by MD Lab",
             f'@    title "{title}"']
    if head and head[0] == "":  # matrix: write x, y, value triples
        cols = [_fnum(c) for c in head[1:]]
        lines += ['@    xaxis  label "x"', '@    yaxis  label "y"', "# columns: x  y  value (matrix as triples)",
                  "@TYPE xyz"]
        for r in body:
            y = _fnum(r[0])
            for j, v in enumerate(r[1:]):
                xv, vv = cols[j] if j < len(cols) else None, _fnum(v)
                if None in (xv, y, vv):
                    raise ValueError("text cells")
                lines.append(f"{xv:g} {y:g} {vv:g}")
        return "\n".join(lines) + "\n"
    lines += [f'@    xaxis  label "{head[0]}"', f'@    yaxis  label "{head[1] if len(head) == 2 else "value"}"',
              "@TYPE xy", "@ legend on"]
    for i, h in enumerate(head[1:]):
        lines.append(f'@ s{i} legend "{h}"')
    for i, r in enumerate(body, 1):
        x = _fnum(r[0])
        if x is None:
            x = float(i)  # labelled rows (e.g. cluster C1, C2) become 1, 2, ...
        vals = [_fnum(v) for v in r[1:]]
        if None in vals:
            raise ValueError("text cells")
        lines.append(" ".join(f"{v:g}" for v in [x] + vals))
    return "\n".join(lines) + "\n"


def table_to_xlsx(rows, sheet):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", "_", sheet)[:31] or "data"
    for r in rows:
        ws.append([_fnum(v) if _fnum(v) is not None and abs(_fnum(v)) < 1e300 else v for v in r])
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def png_to(raw: bytes, fmt: str) -> bytes:
    from PIL import Image
    im = Image.open(io.BytesIO(raw))
    dpi = tuple(int(round(d)) for d in im.info.get("dpi", (300, 300)))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    else:
        im = im.convert("RGB")
    buf = io.BytesIO()
    if fmt == "jpg":
        im.save(buf, "JPEG", quality=95, subsampling=0, dpi=dpi)
    else:
        im.save(buf, "TIFF", compression="tiff_lzw", dpi=dpi)
    return buf.getvalue()


def export_one(get, stem: str, fmt: str, title: str = ""):
    """get(name) -> bytes or None. Returns (bytes, filename) or raises HTTPException."""
    if fmt not in EXPORT_FMTS or not SAFE_NAME.match(stem):
        raise HTTPException(404)
    if fmt in ("png", "pdf", "svg", "eps", "csv"):
        data = get(f"{stem}.{fmt}")
    elif fmt in ("jpg", "tiff"):
        raw = get(f"{stem}.png")
        data = png_to(raw, fmt) if raw else None
    else:
        raw = get(f"{stem}.csv")
        if raw is None:
            raise HTTPException(404)
        rows = _read_table(raw)
        if not rows:
            raise HTTPException(404)
        if fmt == "tsv":
            data = "\n".join("\t".join(r) for r in rows).encode() + b"\n"
        elif fmt == "txt":
            w = [max(len(r[i]) if i < len(r) else 0 for r in rows) for i in range(len(rows[0]))]
            data = ("\n".join("  ".join(c.rjust(w[i]) if i < len(w) else c for i, c in enumerate(r))
                              for r in rows) + "\n").encode()
        elif fmt == "xlsx":
            data = table_to_xlsx(rows, stem)
        else:
            try:
                data = table_to_xvg(rows, title or stem).encode()
            except (ValueError, IndexError):
                raise HTTPException(415, "This table holds text (for example secondary-structure letters), "
                                         "so it has no XVG form. Please use CSV, TSV or Excel.")
    if data is None:
        raise HTTPException(404)
    return data, f"{stem}.{fmt}"


def _split_export(fname):
    if "." not in fname:
        raise HTTPException(404)
    stem, fmt = fname.rsplit(".", 1)
    return stem, fmt.lower()


def export_zip(get, figures, kind: str, prefix: str):
    """All figures in one image format, or all tables in one data format."""
    buf = io.BytesIO()
    n = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in figures:
            if kind in dict(DATA_FORMATS):
                if not f.get("data"):
                    continue
                stem = f["data"].rsplit(".", 1)[0]
            else:
                stem = f["file"].rsplit(".", 1)[0]
            try:
                data, name = export_one(get, stem, kind, f.get("title", ""))
            except HTTPException:
                continue
            z.writestr(f"{prefix}/{name}", data)
            n += 1
    if not n:
        raise HTTPException(404)
    return buf.getvalue()


def _job_figures(jid, files):
    try:
        return [f for f in json.loads(fget(f"jobs/{jid}/results/figures.json") or b"[]") if f.get("file") in files]
    except Exception:
        return []


@app.get("/jobs/{jid}/export/{fname}")
def job_export(request: Request, jid: str, fname: str):
    get_job(request, jid)
    stem, fmt = _split_export(fname)
    titles = {f["file"].rsplit(".", 1)[0]: f.get("title", "") for f in _job_figures(jid, set(flist(f"jobs/{jid}/results")))}
    data, name = export_one(lambda n: fget(f"jobs/{jid}/results/{n}"), stem, fmt, titles.get(stem, ""))
    return send_bytes(data, name)


@app.get("/jobs/{jid}/export-all/{fmt}")
def job_export_all(request: Request, jid: str, fmt: str):
    get_job(request, jid)
    fmt = fmt.lower().removesuffix(".zip")
    if fmt not in EXPORT_FMTS:
        raise HTTPException(404)
    files = set(flist(f"jobs/{jid}/results"))
    data = export_zip(lambda n: fget(f"jobs/{jid}/results/{n}"), _job_figures(jid, files), fmt, f"mdlab_{jid}_{fmt}")
    return send_bytes(data, f"mdlab_{jid}_{fmt}.zip")


# ----------------------------------------------------------------------------
# Admin dashboard (only accounts with is_admin=1)
# ----------------------------------------------------------------------------
def series(c, sql, days, *args):
    start = (now().date() - dt.timedelta(days=days - 1))
    rows = {r[0]: r[1] for r in c.execute(sql, (start.isoformat(), *args))}
    out = []
    for i in range(days):
        d = (start + dt.timedelta(days=i)).isoformat()
        out.append({"day": d, "n": rows.get(d, 0)})
    return out


def admin_stats():
    today = now().date().isoformat()
    week = (now().date() - dt.timedelta(days=6)).isoformat()
    with db() as c:
        s = {
            "visits_today": c.execute("SELECT COUNT(*) FROM visits WHERE day=?", (today,)).fetchone()[0],
            "visitors_today": c.execute("SELECT COUNT(DISTINCT visitor) FROM visits WHERE day=?", (today,)).fetchone()[0],
            "visits_7d": c.execute("SELECT COUNT(*) FROM visits WHERE day>=?", (week,)).fetchone()[0],
            "visitors_7d": c.execute("SELECT COUNT(DISTINCT visitor||day) FROM visits WHERE day>=?", (week,)).fetchone()[0],
            "visits_total": c.execute("SELECT COUNT(*) FROM visits").fetchone()[0],
            "users_total": c.execute("SELECT COUNT(*) FROM users WHERE is_admin=0").fetchone()[0],
            "users_7d": c.execute("SELECT COUNT(*) FROM users WHERE is_admin=0 AND created_at>=?", (week,)).fetchone()[0],
            "users_active_7d": c.execute("SELECT COUNT(DISTINCT user_id) FROM jobs WHERE created_at>=?", (week,)).fetchone()[0],
            "jobs_total": c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            "ns_done": c.execute("SELECT COALESCE(SUM(prod_ns),0) FROM jobs WHERE status='done'").fetchone()[0],
            "gpu_hours": c.execute("SELECT COALESCE(SUM(busy_seconds),0)/3600.0 FROM workers").fetchone()[0],
            "revenue_total": c.execute("SELECT COALESCE(SUM(amount_bdt),0) FROM payments WHERE status='paid'").fetchone()[0],
            "revenue_month": c.execute("SELECT COALESCE(SUM(amount_bdt),0) FROM payments WHERE status='paid' AND paid_at>=?",
                                       (month_start(),)).fetchone()[0],
            "payments_pending": c.execute("SELECT COUNT(*) FROM payments WHERE status='pending' AND method LIKE '%_manual'").fetchone()[0],
            "storage_mb": None,
            "paying_users": c.execute("SELECT COUNT(DISTINCT user_id) FROM payments WHERE status='paid' AND amount_bdt>0").fetchone()[0],
            "free_jobs_month": c.execute("SELECT COUNT(*) FROM jobs WHERE billing='free' AND created_at>=?", (month_start(),)).fetchone()[0],
            "paid_jobs_month": c.execute("SELECT COUNT(*) FROM jobs WHERE billing='paid' AND created_at>=?", (month_start(),)).fetchone()[0],
        }
        s["revenue_series"] = series(c, "SELECT substr(paid_at,1,10) d, SUM(amount_bdt) FROM payments "
                                        "WHERE status='paid' AND substr(paid_at,1,10)>=? GROUP BY d", 30)
        for st in ("queued", "running", "done", "failed", "cancelled"):
            s["jobs_" + st] = c.execute("SELECT COUNT(*) FROM jobs WHERE status=?", (st,)).fetchone()[0]
        s["visits_series"] = series(c, "SELECT day, COUNT(DISTINCT visitor) FROM visits WHERE day>=? GROUP BY day", 30)
        s["jobs_series"] = series(c, "SELECT substr(created_at,1,10) d, COUNT(*) FROM jobs WHERE substr(created_at,1,10)>=? GROUP BY d", 30)
        s["top_pages"] = [dict(r) for r in c.execute(
            "SELECT path, COUNT(*) n FROM visits WHERE day>=? GROUP BY path ORDER BY n DESC LIMIT 8", (week,))]
        s["top_referrers"] = [dict(r) for r in c.execute(
            "SELECT referrer, COUNT(*) n FROM visits WHERE day>=? AND referrer!='' GROUP BY referrer "
            "ORDER BY n DESC LIMIT 8", (week,))]
    s["storage_mb"] = storage_mb()
    return s


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request):
    require_admin(request)
    cleanup_old_results()
    with db() as c:
        jobs = c.execute("SELECT j.*, u.email, u.name uname FROM jobs j JOIN users u ON u.id=j.user_id "
                         "ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, "
                         "j.created_at DESC LIMIT 100").fetchall()
        users = c.execute("SELECT u.*, (SELECT COUNT(*) FROM jobs WHERE user_id=u.id) njobs, "
                          "(SELECT COALESCE(SUM(prod_ns),0) FROM jobs WHERE user_id=u.id AND status='done') ns "
                          "FROM users u ORDER BY u.created_at DESC LIMIT 300").fetchall()
        workers = c.execute("SELECT * FROM workers ORDER BY last_seen DESC").fetchall()
        payments = c.execute("SELECT p.*, u.email FROM payments p JOIN users u ON u.id=p.user_id "
                             "ORDER BY CASE p.status WHEN 'pending' THEN 0 ELSE 1 END, p.created_at DESC "
                             "LIMIT 100").fetchall()
        inquiries = c.execute("SELECT * FROM inquiries ORDER BY CASE status WHEN 'new' THEN 0 ELSE 1 END, "
                              "created_at DESC LIMIT 100").fetchall()
    cutoff = (now() - dt.timedelta(minutes=3)).isoformat()
    wk = [dict(w) | {"online": (w["last_seen"] or "") >= cutoff,
                     "caps": json.loads(w["capabilities"] or "{}")} for w in workers]
    return render(request, "admin.html", s=admin_stats(), jobs=jobs, users=users, workers=wk, payments=payments,
                  pay_cfg=payment_config(), inquiries=inquiries)


@app.get("/api/admin/stats")
def admin_stats_api(request: Request):
    require_admin(request)
    return admin_stats()


NUMERIC_SETTINGS = ["free_job_max_ns", "free_monthly_ns", "pack_ns", "pack_price_bdt", "first_purchase_discount_pct",
                    "max_prod_ns", "group_price_bdt", "group_ns", "group_members", "uni_price_bdt", "uni_ns", "uni_members",
                    "usd_bdt_rate",
                    "max_active_jobs_per_user", "monthly_ns_per_user", "max_upload_mb", "max_atoms", "result_retention_days"]


@app.post("/admin/settings")
async def admin_settings(request: Request):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    vals = {}
    for k in NUMERIC_SETTINGS:
        if k not in form:
            continue  # field not on the form: keep the current value
        try:
            v = float(form.get(k, ""))
        except ValueError:
            raise HTTPException(400, f"{k} must be a number")
        if v < 0:
            raise HTTPException(400, f"{k} cannot be negative")
        vals[k] = f"{v:g}"
    registration_open = form.get("registration_open", "0")
    announcement = str(form.get("announcement", ""))
    vals["registration_open"] = "1" if registration_open == "1" else "0"
    vals["announcement"] = announcement.strip()[:300]
    with db() as c:
        for k, v in vals.items():
            c.execute("UPDATE settings SET value=? WHERE key=?", (str(v), k))
    return RedirectResponse("/admin#settings", status_code=303)


@app.post("/admin/users/{uid}/ban")
def admin_ban(request: Request, uid: int, csrf: str = Form(""), banned: str = Form("1")):
    me = require_admin(request)
    check_csrf(request, csrf)
    if uid != me["id"]:
        with db() as c:
            c.execute("UPDATE users SET is_banned=? WHERE id=?", (1 if banned == "1" else 0, uid))
    return RedirectResponse("/admin#users", status_code=303)


# ----------------------------------------------------------------------------
# Pricing, billing and payments
#   * SSLCommerz (cards, bKash and other mobile banking) when SSLCOMMERZ_* are set
#   * manual bKash / Nagad "Send Money" with a transaction ID, approved by the admin
#   * a simulated gateway when MDLAB_PAYMENTS_DEMO=1 (testing only, no money moves)
# Credit is added only when a payment moves from pending to paid, exactly once.
# ----------------------------------------------------------------------------
def payment_config():
    return {"sslcommerz": bool(SSLC_STORE_ID and SSLC_STORE_PASS), "sandbox": SSLC_SANDBOX,
            "demo": PAYMENTS_DEMO and not (SSLC_STORE_ID and SSLC_STORE_PASS),
            "bkash": BKASH_NUMBER, "nagad": NAGAD_NUMBER, "rocket": ROCKET_NUMBER, "open": PAID_OPEN,
            "mobile": [{"key": k, "name": n, "number": v} for k, n, v in
                       (("bkash", "bKash", BKASH_NUMBER), ("nagad", "Nagad", NAGAD_NUMBER),
                        ("rocket", "Rocket", ROCKET_NUMBER)) if v]}


def require_paid_open():
    if not PAID_OPEN:
        raise HTTPException(400, "Paid packs are coming soon. The free monthly time is open now.")


def sslc_host():
    return "https://sandbox.sslcommerz.com" if SSLC_SANDBOX else "https://securepay.sslcommerz.com"


def new_tran_id():
    return "MDL" + now().strftime("%y%m%d") + secrets.token_hex(5).upper()


def mark_paid(c, pay_id, **extra):
    """pending -> paid and add the credit, once. Returns True if this call changed it."""
    sets = ", ".join(f"{k}=?" for k in extra)
    cur = c.execute(f"UPDATE payments SET status='paid', paid_at=?{', ' + sets if sets else ''} "
                    f"WHERE id=? AND status='pending'", (iso(), *extra.values(), pay_id))
    if cur.rowcount != 1:
        return False
    p = c.execute("SELECT user_id, ns FROM payments WHERE id=?", (pay_id,)).fetchone()
    c.execute("UPDATE users SET credit_ns=COALESCE(credit_ns,0)+? WHERE id=?", (p["ns"], p["user_id"]))
    return True


@app.get("/pricing", response_class=HTMLResponse)
def pricing(request: Request):
    return render(request, "pricing.html", pay_cfg=payment_config())


@app.get("/billing", response_class=HTMLResponse)
def billing_page(request: Request, msg: str = "", err: str = ""):
    u = require_user(request)
    with db() as c:
        pays = c.execute("SELECT * FROM payments WHERE user_id=? ORDER BY created_at DESC LIMIT 50", (u["id"],)).fetchall()
        runs = c.execute("SELECT id,name,prod_ns,billing,charged_ns,refunded_ns,status,created_at FROM jobs "
                         "WHERE user_id=? AND billing='paid' ORDER BY created_at DESC LIMIT 50", (u["id"],)).fetchall()
    return render(request, "billing.html", quota=quota_info(u["id"]), payments=pays, runs=runs,
                  pay_cfg=payment_config(), msg=msg[:200], err=err[:200])


def _packs(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = 0
    if not 1 <= n <= 10:
        raise HTTPException(400, "Choose between 1 and 10 packs")
    return n


@app.post("/billing/checkout")
async def billing_checkout(request: Request):
    u = require_user(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    require_paid_open()
    cfg = payment_config()
    st = settings()
    packs = _packs(form.get("packs"))
    with db() as c:
        amount, disc = price_for(c, u["id"], packs, st)
    ns = packs * float(st["pack_ns"])
    tran = new_tran_id()
    if cfg["sslcommerz"]:
        phone = re.sub(r"[^\d+]", "", str(form.get("phone", "")))[:20]
        if len(phone) < 10:
            return RedirectResponse("/billing?err=" + urllib.parse.quote("Enter your mobile number for the receipt."),
                                    status_code=303)
        with db() as c:
            c.execute("INSERT INTO payments(user_id,tran_id,method,amount_bdt,ns,packs,status,sender,created_at,discount_bdt) "
                      "VALUES(?,?,'sslcommerz',?,?,?,'pending',?,?,?)", (u["id"], tran, amount, ns, packs, phone, iso(), disc))
        data = {
            "store_id": SSLC_STORE_ID, "store_passwd": SSLC_STORE_PASS, "total_amount": f"{amount:.2f}",
            "currency": "BDT", "tran_id": tran,
            "success_url": PUBLIC_URL + "/payments/sslcommerz/return", "fail_url": PUBLIC_URL + "/payments/sslcommerz/return",
            "cancel_url": PUBLIC_URL + "/payments/sslcommerz/return", "ipn_url": PUBLIC_URL + "/payments/sslcommerz/ipn",
            "product_name": f"MD Lab simulation time {ns:g} ns", "product_category": "Simulation",
            "product_profile": "non-physical-goods", "shipping_method": "NO", "num_of_item": str(packs),
            "cus_name": (u["name"] or "MD Lab user")[:50], "cus_email": u["email"],
            "cus_add1": (u["institution"] or "Bangladesh")[:50], "cus_city": str(form.get("city", "Dhaka"))[:50] or "Dhaka",
            "cus_postcode": str(form.get("postcode", "1000"))[:10] or "1000", "cus_country": "Bangladesh",
            "cus_phone": phone, "value_a": str(u["id"]),
        }
        try:
            req = urllib.request.Request(sslc_host() + "/gwprocess/v4/api.php", data=urllib.parse.urlencode(data).encode())
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read() or b"{}")
            gw = res.get("GatewayPageURL") or ""
            host = urllib.parse.urlparse(gw).hostname or ""
            if res.get("status") != "SUCCESS" or not gw.startswith("https://") or not (
                    host == "sslcommerz.com" or host.endswith(".sslcommerz.com")):
                raise RuntimeError(res.get("failedreason") or "the payment gateway did not open a session")
        except Exception as e:
            with db() as c:
                c.execute("UPDATE payments SET status='failed', note=? WHERE tran_id=?", (str(e)[:200], tran))
            return RedirectResponse("/billing?err=" + urllib.parse.quote(f"Payment could not start: {e}"[:180]),
                                    status_code=303)
        return RedirectResponse(gw, status_code=303)
    if cfg["demo"]:
        with db() as c:
            c.execute("INSERT INTO payments(user_id,tran_id,method,amount_bdt,ns,packs,status,note,created_at,discount_bdt) "
                      "VALUES(?,?,'demo',?,?,?,'pending','Test payment, no money moved',?,?)",
                      (u["id"], tran, amount, ns, packs, iso(), disc))
        return RedirectResponse(f"/billing/demo/{tran}", status_code=303)
    return RedirectResponse("/billing?err=" + urllib.parse.quote("Online payment is not available yet."), status_code=303)


@app.get("/billing/demo/{tran}", response_class=HTMLResponse)
def demo_gateway(request: Request, tran: str):
    u = require_user(request)
    if not payment_config()["demo"]:
        raise HTTPException(404)
    with db() as c:
        p = c.execute("SELECT * FROM payments WHERE tran_id=? AND user_id=? AND method='demo'", (tran, u["id"])).fetchone()
    if not p:
        raise HTTPException(404)
    return render(request, "demo_gateway.html", p=p)


@app.post("/billing/demo/{tran}")
async def demo_gateway_post(request: Request, tran: str):
    u = require_user(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    if not payment_config()["demo"]:
        raise HTTPException(404)
    with db(write=True) as c:
        p = c.execute("SELECT * FROM payments WHERE tran_id=? AND user_id=? AND method='demo'", (tran, u["id"])).fetchone()
        if not p:
            raise HTTPException(404)
        if form.get("action") == "pay":
            mark_paid(c, p["id"], card_type=str(form.get("channel", "test"))[:20])
            msg = f"Test payment complete: {p['ns']:g} ns added to your balance."
        else:
            c.execute("UPDATE payments SET status='cancelled' WHERE id=? AND status='pending'", (p["id"],))
            msg = "Payment cancelled."
    return RedirectResponse("/billing?msg=" + urllib.parse.quote(msg), status_code=303)


@app.post("/billing/manual")
async def billing_manual(request: Request):
    u = require_user(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    cfg = payment_config()
    method = str(form.get("method", ""))
    require_paid_open()
    if method not in ("bkash", "nagad", "rocket") or not cfg[method]:
        raise HTTPException(400, "This payment method is not available")
    packs = _packs(form.get("packs"))
    sender = re.sub(r"[^\d]", "", str(form.get("sender", "")))
    trx = re.sub(r"[^A-Za-z0-9]", "", str(form.get("trx_id", ""))).upper()
    if len(sender) == 12 and method == "rocket":
        sender = sender[:11]   # Rocket account numbers carry a check digit
    if not re.fullmatch(r"01\d{9}", sender) or not 6 <= len(trx) <= 20:
        return RedirectResponse("/billing?err=" + urllib.parse.quote(
            "Enter the 11-digit number you paid from and the transaction ID from your SMS."), status_code=303)
    st = settings()
    try:
        with db(write=True) as c:
            amount, disc = price_for(c, u["id"], packs, st)
            c.execute("INSERT INTO payments(user_id,tran_id,method,amount_bdt,ns,packs,status,sender,trx_id,created_at,"
                      "discount_bdt) VALUES(?,?,?,?,?,?,'pending',?,?,?,?)",
                      (u["id"], new_tran_id(), method + "_manual", amount,
                       packs * float(st["pack_ns"]), packs, sender, trx, iso(), disc))
    except IntegrityErrors:
        return RedirectResponse("/billing?err=" + urllib.parse.quote("This transaction ID was already submitted."),
                                status_code=303)
    return RedirectResponse("/billing?msg=" + urllib.parse.quote(
        "Thanks! We will check the transaction and add your credit, usually within a few hours."), status_code=303)


def sslc_validate(tran: str, val_id: str):
    """Ask SSLCommerz whether this val_id is a valid payment for our transaction."""
    q = urllib.parse.urlencode({"val_id": val_id, "store_id": SSLC_STORE_ID, "store_passwd": SSLC_STORE_PASS,
                                "format": "json"})
    with urllib.request.urlopen(sslc_host() + "/validator/api/validationserverAPI.php?" + q, timeout=30) as r:
        v = json.loads(r.read() or b"{}")
    with db(write=True) as c:
        p = c.execute("SELECT * FROM payments WHERE tran_id=? AND method='sslcommerz'", (tran,)).fetchone()
        if not p:
            return None, "unknown transaction"
        ok_status = v.get("status") in ("VALID", "VALIDATED")
        cur = (v.get("currency_type") or v.get("currency") or "").upper()
        try:
            amt = float(v.get("currency_amount") or v.get("amount") or 0)
        except ValueError:
            amt = 0.0
        if ok_status and v.get("tran_id") == tran and cur == "BDT" and abs(amt - p["amount_bdt"]) < 0.01:
            mark_paid(c, p["id"], val_id=val_id[:60], card_type=str(v.get("card_type", ""))[:40])
            return p, "paid"
        c.execute("UPDATE payments SET note=? WHERE id=? AND status='pending'",
                  (f"validation failed: {v.get('status')} {cur} {amt}"[:200], p["id"]))
        return p, "invalid"


@app.post("/payments/sslcommerz/ipn")
async def sslc_ipn(request: Request):
    if not payment_config()["sslcommerz"]:
        raise HTTPException(404)
    f = await request.form()
    tran, status, val_id = str(f.get("tran_id", "")), str(f.get("status", "")), str(f.get("val_id", ""))
    if status == "VALID" and val_id:
        sslc_validate(tran, val_id)
    elif status in ("FAILED", "CANCELLED", "EXPIRED", "UNATTEMPTED"):
        with db() as c:
            c.execute("UPDATE payments SET status=? WHERE tran_id=? AND status='pending'",
                      ("cancelled" if status == "CANCELLED" else "failed", tran))
    return {"ok": True}


@app.post("/payments/sslcommerz/return")
async def sslc_return(request: Request):
    """The customer's browser comes back here from the gateway (success, fail or cancel)."""
    if not payment_config()["sslcommerz"]:
        raise HTTPException(404)
    f = await request.form()
    tran, status, val_id = str(f.get("tran_id", "")), str(f.get("status", "")), str(f.get("val_id", ""))
    if status == "VALID" and val_id:
        try:
            p, result = sslc_validate(tran, val_id)
        except Exception:
            result = "pending"
        if result == "paid":
            return RedirectResponse("/billing?msg=" + urllib.parse.quote("Payment received. Your balance is updated."),
                                    status_code=303)
        return RedirectResponse("/billing?err=" + urllib.parse.quote(
            "We could not confirm the payment yet. If money left your account it will be added automatically, "
            "or contact us with the transaction ID " + tran[:30] + "."), status_code=303)
    with db() as c:
        c.execute("UPDATE payments SET status=? WHERE tran_id=? AND status='pending'",
                  ("cancelled" if status == "CANCELLED" else "failed", tran))
    return RedirectResponse("/billing?err=" + urllib.parse.quote("The payment was not completed."), status_code=303)


@app.post("/admin/payments/{pid}/{action}")
async def admin_payment(request: Request, pid: int, action: str):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    with db(write=True) as c:
        if action == "approve":
            mark_paid(c, pid, note="approved by admin")
        elif action == "reject":
            c.execute("UPDATE payments SET status='rejected', note=? WHERE id=? AND status='pending'",
                      (str(form.get("note", "rejected by admin"))[:200], pid))
        else:
            raise HTTPException(404)
    return RedirectResponse("/admin#payments", status_code=303)


@app.post("/admin/users/{uid}/credit")
async def admin_credit(request: Request, uid: int):
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    try:
        ns = float(form.get("ns", ""))
    except ValueError:
        raise HTTPException(400, "ns must be a number")
    with db(write=True) as c:
        if not c.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
            raise HTTPException(404)
        c.execute("INSERT INTO payments(user_id,tran_id,method,amount_bdt,ns,packs,status,note,created_at,paid_at) "
                  "VALUES(?,?,'admin_grant',0,?,0,'paid',?,?,?)",
                  (uid, new_tran_id(), ns, str(form.get("note", "granted by admin"))[:200], iso(), iso()))
        c.execute("UPDATE users SET credit_ns=CASE WHEN COALESCE(credit_ns,0)+?<0 THEN 0 "
                  "ELSE COALESCE(credit_ns,0)+? END WHERE id=?", (ns, ns, uid))
    return RedirectResponse("/admin#users", status_code=303)


# ----------------------------------------------------------------------------
# Sample results and policy pages
# ----------------------------------------------------------------------------
def media_bytes(kind, fname):
    p = os.path.join(HERE, "static", kind, fname)
    if os.path.isfile(p):
        with open(p, "rb") as f:
            return f.read()
    return fget(f"media/{kind}/{fname}")


def sample_figures():
    try:
        figs = json.loads(media_bytes("samples", "figures.json") or b"[]")
        summary = json.loads(media_bytes("samples", "summary.json") or b"{}")
    except Exception:
        return [], {}
    return figs, summary


@app.get("/favicon.ico")
def favicon():
    data = media_bytes("", "favicon.ico")
    if data is None:
        raise HTTPException(404)
    return send_bytes(data, "favicon.ico", download=False, cache="public, max-age=86400, s-maxage=604800")


@app.get("/static/{fname}")
def static_file(fname: str):
    if not SAFE_NAME.match(fname):
        raise HTTPException(404)
    data = media_bytes("", fname) if os.path.isfile(os.path.join(HERE, "static", fname)) else fget(f"media/static/{fname}")
    if data is None:
        raise HTTPException(404)
    return send_bytes(data, fname, download=False, cache="public, max-age=3600, s-maxage=86400")


@app.get("/media/{kind}/{fname}")
def media(kind: str, fname: str):
    if kind not in ("samples", "team") or not SAFE_NAME.match(fname):
        raise HTTPException(404)
    data = media_bytes(kind, fname)
    if data is None:
        raise HTTPException(404)
    return send_bytes(data, fname, download=not fname.endswith((".png", ".jpg", ".pdf")),
                      cache="public, max-age=86400, s-maxage=604800")


SETUP_FORM = """<!doctype html><meta charset=utf-8><title>MD Lab setup</title>
<form method=post enctype=multipart/form-data><p>Setup bundle (.zip)</p>
<input type=file name=bundle accept=.zip> <button>Upload</button></form>"""


@app.get("/setup/assets", response_class=HTMLResponse)
def setup_assets_form():
    if not ASSET_HASHES:
        raise HTTPException(404)
    return HTMLResponse(SETUP_FORM)


@app.post("/setup/assets")
async def setup_assets(bundle: UploadFile = File(...)):
    """Accepts only zip files whose sha256 is listed in MDLAB_ASSET_SHA256 (set by the site owner)."""
    if not ASSET_HASHES:
        raise HTTPException(404)
    data = await bundle.read()
    if hashlib.sha256(data).hexdigest() not in ASSET_HASHES:
        raise HTTPException(403, "This file is not an approved setup bundle")
    saved = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if len(parts) == 2 and parts[0] in ("samples", "team", "static") and SAFE_NAME.match(parts[1]):
                fput(f"media/{parts[0]}/{parts[1]}", z.read(info))
                saved.append(info.filename)
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><p id=done>Saved {len(saved)} files.</p>")


@app.get("/samples", response_class=HTMLResponse)
def samples(request: Request):
    figs, summary = sample_figures()
    groups = []
    for f in figs:
        if f["group"] not in groups:
            groups.append(f["group"])
    names = sample_names()
    return render(request, "samples.html", figures=figure_downloads(figs, names), groups=groups, summary=summary,
                  structures=[x for x in STRUCTURES if x[0] in names], image_formats=IMAGE_FORMATS,
                  data_formats=DATA_FORMATS)


def sample_names():
    d = os.path.join(HERE, "static", "samples")
    local = set(os.listdir(d)) if os.path.isdir(d) else set()
    return local | set(flist("media/samples"))


@app.get("/samples/export/{fname}")
def sample_export(fname: str):
    stem, fmt = _split_export(fname)
    figs, _ = sample_figures()
    titles = {f["file"].rsplit(".", 1)[0]: f.get("title", "") for f in figs}
    data, name = export_one(lambda n: media_bytes("samples", n), stem, fmt, titles.get(stem, ""))
    return send_bytes(data, name)


@app.get("/samples/export-all/{fmt}")
def sample_export_all(fmt: str):
    fmt = fmt.lower().removesuffix(".zip")
    if fmt not in EXPORT_FMTS:
        raise HTTPException(404)
    figs, _ = sample_figures()
    return send_bytes(export_zip(lambda n: media_bytes("samples", n), figs, fmt, f"mdlab_sample_{fmt}"),
                      f"mdlab_sample_{fmt}.zip")


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    return render(request, "about.html")


@app.get("/terms", response_class=HTMLResponse)
def terms(request: Request):
    return render(request, "policy.html", page="terms")


@app.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    return render(request, "policy.html", page="privacy")


@app.get("/refund-policy", response_class=HTMLResponse)
def refund_policy(request: Request):
    return render(request, "policy.html", page="refund")


# ----------------------------------------------------------------------------
# Part 3: workspace (dashboard, projects, results, compare, account)
# ----------------------------------------------------------------------------
PROJECT_STATUSES = [("active", "Active"), ("completed", "Completed"), ("archived", "Archived")]
RUNNING_STATES = ("queued", "running")


def user_projects(c, uid):
    return c.execute(
        "SELECT p.*, (SELECT COUNT(*) FROM jobs j WHERE j.project_id=p.id AND j.user_id=p.user_id) njobs, "
        "(SELECT COUNT(*) FROM jobs j WHERE j.project_id=p.id AND j.user_id=p.user_id AND j.status='done') ndone, "
        "(SELECT COUNT(*) FROM jobs j WHERE j.project_id=p.id AND j.user_id=p.user_id AND j.status IN ('queued','running')) nactive "
        "FROM projects p WHERE p.user_id=? ORDER BY p.updated_at DESC", (uid,)).fetchall()


def get_project(request, pid):
    u = require_user(request)
    with db() as c:
        p = c.execute("SELECT * FROM projects WHERE id=? AND user_id=?", (pid, u["id"])).fetchone()
    if not p:
        raise HTTPException(404)
    return u, p


def user_series(c, uid, days=30):
    start = (now().date() - dt.timedelta(days=days - 1))
    rows = {}
    for r in c.execute("SELECT substr(created_at,1,10) d, status FROM jobs WHERE user_id=? AND substr(created_at,1,10)>=?",
                       (uid, start.isoformat())):
        rows.setdefault(r["d"], {"n": 0, "done": 0})
        rows[r["d"]]["n"] += 1
        rows[r["d"]]["done"] += 1 if r["status"] == "done" else 0
    out = []
    for i in range(days):
        d = (start + dt.timedelta(days=i)).isoformat()
        out.append({"day": d, **rows.get(d, {"n": 0, "done": 0})})
    return out


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    u = require_user(request)
    with db() as c:
        counts = {r["status"]: r["n"] for r in c.execute(
            "SELECT status, COUNT(*) n FROM jobs WHERE user_id=? GROUP BY status", (u["id"],))}
        recent = c.execute("SELECT j.*, p.name pname FROM jobs j LEFT JOIN projects p ON p.id=j.project_id "
                           "WHERE j.user_id=? ORDER BY j.created_at DESC LIMIT 6", (u["id"],)).fetchall()
        projects = user_projects(c, u["id"])[:4]
        activity = user_series(c, u["id"])
        ns_done = c.execute("SELECT COALESCE(SUM(prod_ns),0) s FROM jobs WHERE user_id=? AND status='done'",
                            (u["id"],)).fetchone()["s"]
    k = {"total": sum(counts.values()), "running": counts.get("running", 0), "queued": counts.get("queued", 0),
         "done": counts.get("done", 0), "failed": counts.get("failed", 0) + counts.get("rejected", 0),
         "ns_done": float(ns_done or 0)}
    return render(request, "dashboard.html", k=k, recent=recent, projects=projects, activity=activity,
                  quota=quota_info(u["id"]), active_month=sum(d["n"] for d in activity))


@app.get("/projects", response_class=HTMLResponse)
def projects_page(request: Request, q: str = "", status: str = "", edit: str = ""):
    u = require_user(request)
    with db() as c:
        allp = user_projects(c, u["id"])
    ql = q.strip().lower()
    shown = [p for p in allp if (not status or p["status"] == status)
             and (not ql or ql in (p["name"] or "").lower() or ql in (p["target"] or "").lower()
                  or ql in (p["description"] or "").lower())]
    return render(request, "projects.html", projects=shown, total=len(allp), q=q, status=status,
                  statuses=PROJECT_STATUSES)


def _project_fields(name, description, target, status):
    name = re.sub(r"\s+", " ", name or "").strip()[:100]
    if not name:
        raise ValueError("Give the project a name.")
    st = status if status in dict(PROJECT_STATUSES) else "active"
    return name, (description or "").strip()[:2000], re.sub(r"\s+", " ", target or "").strip()[:120], st


@app.post("/projects")
def project_create(request: Request, csrf: str = Form(""), name: str = Form(""), description: str = Form(""),
                   target: str = Form(""), status: str = Form("active")):
    u = require_user(request)
    check_csrf(request, csrf)
    try:
        name, description, target, status = _project_fields(name, description, target, status)
    except ValueError as e:
        with db() as c:
            allp = user_projects(c, u["id"])
        return render(request, "projects.html", projects=allp, total=len(allp), q="", status="",
                      statuses=PROJECT_STATUSES, error=str(e), open_new=True)
    with db() as c:
        if c.execute("SELECT COUNT(*) n FROM projects WHERE user_id=?", (u["id"],)).fetchone()["n"] >= 200:
            raise HTTPException(400, "You have reached the limit of 200 projects.")
        pid = c.execute("INSERT INTO projects(user_id,name,description,target,status,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?) RETURNING id",
                        (u["id"], name, description, target, status, iso(), iso())).fetchone()[0]
    return RedirectResponse(f"/projects/{pid}", status_code=303)


@app.get("/projects/{pid}", response_class=HTMLResponse)
def project_page(request: Request, pid: int):
    u, p = get_project(request, pid)
    with db() as c:
        jobs = c.execute("SELECT * FROM jobs WHERE user_id=? AND project_id=? ORDER BY created_at DESC",
                         (u["id"], pid)).fetchall()
        loose = c.execute("SELECT id, name, status, created_at FROM jobs WHERE user_id=? AND project_id IS NULL "
                          "ORDER BY created_at DESC LIMIT 100", (u["id"],)).fetchall()
    return render(request, "project.html", p=p, jobs=jobs, loose=loose, statuses=PROJECT_STATUSES)


@app.post("/projects/{pid}/edit")
def project_edit(request: Request, pid: int, csrf: str = Form(""), name: str = Form(""), description: str = Form(""),
                 target: str = Form(""), status: str = Form("active")):
    u, p = get_project(request, pid)
    check_csrf(request, csrf)
    try:
        name, description, target, status = _project_fields(name, description, target, status)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with db() as c:
        c.execute("UPDATE projects SET name=?, description=?, target=?, status=?, updated_at=? WHERE id=? AND user_id=?",
                  (name, description, target, status, iso(), pid, u["id"]))
    return RedirectResponse(f"/projects/{pid}", status_code=303)


@app.post("/projects/{pid}/delete")
def project_delete(request: Request, pid: int, csrf: str = Form("")):
    u, p = get_project(request, pid)
    check_csrf(request, csrf)
    with db(write=True) as c:
        c.execute("UPDATE jobs SET project_id=NULL WHERE project_id=? AND user_id=?", (pid, u["id"]))
        c.execute("DELETE FROM projects WHERE id=? AND user_id=?", (pid, u["id"]))
    return RedirectResponse("/projects", status_code=303)


@app.post("/projects/{pid}/jobs")
def project_jobs(request: Request, pid: int, csrf: str = Form(""), job_id: str = Form(""), action: str = Form("add")):
    u, p = get_project(request, pid)
    check_csrf(request, csrf)
    with db() as c:
        if action == "remove":
            c.execute("UPDATE jobs SET project_id=NULL WHERE id=? AND user_id=? AND project_id=?", (job_id, u["id"], pid))
        else:
            c.execute("UPDATE jobs SET project_id=? WHERE id=? AND user_id=?", (pid, job_id, u["id"]))
        c.execute("UPDATE projects SET updated_at=? WHERE id=?", (iso(), pid))
    return RedirectResponse(f"/projects/{pid}", status_code=303)


def job_summary(jid):
    try:
        return json.loads(fget(f"jobs/{jid}/results/summary.json") or b"{}")
    except Exception:
        return {}


@app.get("/results", response_class=HTMLResponse)
def results_page(request: Request):
    u = require_user(request)
    with db() as c:
        jobs = c.execute("SELECT j.*, p.name pname FROM jobs j LEFT JOIN projects p ON p.id=j.project_id "
                         "WHERE j.user_id=? AND j.status='done' ORDER BY j.finished_at DESC LIMIT 200",
                         (u["id"],)).fetchall()
    return render(request, "results.html", jobs=jobs)


# Series that MD Lab already writes for every run (first column is x). Nothing new is calculated here.
COMPARE_METRICS = [
    ("rmsd", "Backbone RMSD", "Time (ns)", "RMSD (Å)", False),
    ("rmsf", "Cα RMSF", "Residue", "RMSF (Å)", False),
    ("rg", "Radius of gyration", "Time (ns)", "Rg (Å)", False),
    ("sasa", "SASA", "Time (ns)", "SASA (Å²)", False),
    ("hbonds", "Hydrogen bonds", "Time (ns)", "H-bonds", False),
    ("energy", "Potential energy", "Time (ns)", "Potential energy (kJ/mol)", False),
    ("temperature", "Temperature", "Time (ns)", "Temperature (K)", False),
    ("density", "Density", "Time (ns)", "Density (g/mL)", False),
    ("ligand_rmsd", "Ligand RMSD", "Time (ns)", "Ligand RMSD (Å)", True),
    ("ligand_distance", "Ligand distance", "Time (ns)", "Distance (Å)", True),
    ("ligand_hbonds", "Ligand H-bonds", "Time (ns)", "H-bonds", True),
    ("ligand_contacts", "Ligand contacts", "Time (ns)", "Contacts", True),
]
COMPARE_SUMMARY = [("length_ns", "Length (ns)"), ("rmsd_mean_A", "Mean RMSD (Å)"), ("rg_mean_A", "Mean Rg (Å)"),
                   ("sasa_mean_A2", "Mean SASA (Å²)"), ("hbonds_mean", "Mean H-bonds"), ("rmsf_max_A", "Max RMSF (Å)"),
                   ("helix_pct", "Helix (%)"), ("ligand_rmsd_mean_A", "Mean ligand RMSD (Å)"),
                   ("mmgbsa_dG_mean_kJmol", "MM/GBSA ΔG (kJ/mol)"), ("atoms_total", "Atoms")]
SAMPLE_REF = "sample"


def _csv_series(raw: bytes, max_points=600):
    if not raw:
        return None
    lines = [ln for ln in raw.decode("utf-8", "replace").splitlines() if ln.strip() and not ln.startswith("#")]
    if len(lines) < 2:
        return None
    head = lines[0].split(",")
    xs, ys = [], []
    for ln in lines[1:]:
        parts = ln.split(",")
        if len(parts) < 2:
            continue
        try:
            xs.append(float(parts[0]))
            ys.append(float(parts[1]))
        except ValueError:
            continue
    if not xs:
        return None
    step = max(1, len(xs) // max_points)
    return {"x": xs[::step], "y": ys[::step], "column": head[1] if len(head) > 1 else ""}


def compare_jobs(c, uid, ids):
    ids = [i for i in dict.fromkeys(ids) if i and re.fullmatch(r"[0-9a-f]{12}", i)][:6]
    if not ids:
        return []
    rows = c.execute("SELECT * FROM jobs WHERE user_id=? AND status='done' AND id IN (%s)" % ",".join("?" * len(ids)),
                     (uid, *ids)).fetchall()
    order = {i: n for n, i in enumerate(ids)}
    return sorted(rows, key=lambda r: order[r["id"]])


@app.get("/compare", response_class=HTMLResponse)
def compare_page(request: Request, jobs: str = "", ref: str = ""):
    u = require_user(request)
    with db() as c:
        done = c.execute("SELECT j.id, j.name, j.system_type, j.engine, j.prod_ns, j.finished_at, j.params, "
                         "COALESCE(j.results_deleted,0) results_deleted, p.name pname FROM jobs j "
                         "LEFT JOIN projects p ON p.id=j.project_id WHERE j.user_id=? AND j.status='done' "
                         "ORDER BY j.finished_at DESC LIMIT 200", (u["id"],)).fetchall()
        chosen = compare_jobs(c, u["id"], jobs.split(","))
    chosen = [j for j in chosen if not j["results_deleted"]]
    cols = []
    for j in chosen:
        s = job_summary(j["id"])
        prm = json.loads(j["params"] or "{}")
        cols.append({"id": j["id"], "name": j["name"], "summary": s, "engine": j["engine"] or "openmm",
                     "ff": prm.get("forcefield", ""), "water": prm.get("water", ""), "ligand": j["system_type"] == "protein_ligand",
                     "length": j["prod_ns"]})
    if ref == "1" and chosen:
        _, s = sample_figures()
        prm = s.get("params", {})
        cols.append({"id": SAMPLE_REF, "name": "Sample run (villin headpiece)", "summary": s, "engine": "openmm",
                     "ff": prm.get("forcefield", ""), "water": prm.get("water", ""), "ligand": False,
                     "length": s.get("length_ns")})
    notes = []
    if len(cols) >= 2:
        if len({c_["engine"] for c_ in cols}) > 1:
            notes.append("These runs used different engines.")
        if len({(c_["ff"], c_["water"]) for c_ in cols}) > 1:
            notes.append("These runs used different force fields or water models.")
        if len({str(c_["length"]) for c_ in cols}) > 1:
            notes.append("These runs have different lengths, so time-averaged values cover different windows.")
    all_lig = bool(cols) and all(c_["ligand"] for c_ in cols)
    metrics = [m for m in COMPARE_METRICS if all_lig or not m[4]]
    summary_rows = [(k, label) for k, label in COMPARE_SUMMARY
                    if any(isinstance(c_["summary"].get(k), (int, float)) for c_ in cols)]
    return render(request, "compare.html", done=done, cols=cols, chosen_ids=[j["id"] for j in chosen],
                  ref=ref == "1", metrics=metrics, notes=notes, summary_rows=summary_rows)


@app.get("/api/compare")
def compare_api(request: Request, jobs: str = "", metric: str = "rmsd", ref: str = ""):
    u = current_user(request)
    if not u:
        raise HTTPException(401, "Please log in.")
    m = next((x for x in COMPARE_METRICS if x[0] == metric), None)
    if not m:
        raise HTTPException(400, "Unknown plot.")
    with db() as c:
        chosen = compare_jobs(c, u["id"], jobs.split(","))
    out, missing = [], []
    for j in chosen:
        s = _csv_series(fget(f"jobs/{j['id']}/results/{metric}.csv"))
        if s:
            out.append({"name": j["name"], "id": j["id"], **s})
        else:
            missing.append(j["name"])
    if ref == "1":
        s = _csv_series(media_bytes("samples", f"{metric}.csv"))
        if s:
            out.append({"name": "Sample run", "id": SAMPLE_REF, **s})
    return {"metric": metric, "title": m[1], "x_label": m[2], "y_label": m[3], "series": out, "missing": missing}


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request, saved: str = ""):
    u = require_user(request)
    return render(request, "account.html", saved=saved)


@app.post("/account")
def account_save(request: Request, csrf: str = Form(""), name: str = Form(""), institution: str = Form("")):
    u = require_user(request)
    check_csrf(request, csrf)
    with db() as c:
        c.execute("UPDATE users SET name=?, institution=? WHERE id=?",
                  (name.strip()[:80], institution.strip()[:120], u["id"]))
    return RedirectResponse("/account?saved=profile", status_code=303)


@app.post("/account/password")
def account_password(request: Request, csrf: str = Form(""), current: str = Form(""), new: str = Form(""),
                     confirm: str = Form("")):
    u = require_user(request)
    check_csrf(request, csrf)
    if not check_pw(current, u["pw_hash"]):
        return render(request, "account.html", pw_error="Your current password is not right.")
    if len(new) < 8 or new != confirm:
        return render(request, "account.html", pw_error="Use 8 or more characters, and type the new password twice.")
    with db() as c:
        c.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_pw(new), u["id"]))
    return RedirectResponse("/account?saved=password", status_code=303)


# ----------------------------------------------------------------------------
# Part 3: public pages (publications, institutions, support, status, security)
# ----------------------------------------------------------------------------
def _inquiry_rate_ok(c, ip_hash):
    since = (now() - dt.timedelta(hours=1)).isoformat()
    return c.execute("SELECT COUNT(*) n FROM inquiries WHERE ip_hash=? AND created_at>=?",
                     (ip_hash, since)).fetchone()["n"] < 5


def _client_hash(request: Request):
    ip = request.client.host if request.client else ""
    if TRUST_PROXY:
        ip = request.headers.get("x-forwarded-for", ip).split(",")[0].strip()
    return hashlib.sha256(f"{ip}|{SECRET}".encode()).hexdigest()[:16]


def save_inquiry(request, kind, fields):
    """Store a contact or support message for the admin page. Returns an error message or None."""
    email = (fields.get("email") or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return "Please give a valid email address so we can reply."
    if len((fields.get("message") or "").strip()) < 10:
        return "Please write a little more in the message box."
    u = current_user(request)
    ip_hash = _client_hash(request)
    with db() as c:
        if not _inquiry_rate_ok(c, ip_hash):
            return "Too many messages from this connection. Please try again in an hour, or email us."
        c.execute("INSERT INTO inquiries(kind,user_id,name,email,organization,group_name,topic,job_ref,message,status,"
                  "ip_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,'new',?,?)",
                  (kind, u["id"] if u else None, (fields.get("name") or "").strip()[:120], email[:160],
                   (fields.get("organization") or "").strip()[:160], (fields.get("group_name") or "").strip()[:160],
                   (fields.get("topic") or "").strip()[:60], (fields.get("job_ref") or "").strip()[:120],
                   (fields.get("message") or "").strip()[:5000], ip_hash, iso()))
    return None


@app.get("/publications", response_class=HTMLResponse)
def publications_page(request: Request):
    _, summary = sample_figures()
    return render(request, "publications.html", summary=summary)


@app.get("/institutions", response_class=HTMLResponse)
def institutions_page(request: Request, sent: str = ""):
    return render(request, "institutions.html", sent=sent == "1", form={})


@app.post("/institutions")
def institutions_send(request: Request, csrf: str = Form(""), institution: str = Form(""), contact: str = Form(""),
                      email: str = Form(""), group: str = Form(""), message: str = Form(""), website: str = Form("")):
    check_csrf(request, csrf)
    form = {"institution": institution, "contact": contact, "email": email, "group": group, "message": message}
    if website:   # hidden field that only bots fill in
        return RedirectResponse("/institutions?sent=1#contact", status_code=303)
    err = None if institution.strip() and contact.strip() else "Please give the institution name and a contact person."
    err = err or save_inquiry(request, "institution", {"name": contact, "email": email, "organization": institution,
                                                       "group_name": group, "message": message})
    if err:
        return render(request, "institutions.html", sent=False, form=form, error=err)
    return RedirectResponse("/institutions?sent=1#contact", status_code=303)


SUPPORT_TOPICS = [("simulation", "A simulation or its results"), ("account", "My account or login"),
                  ("billing", "Billing and payments"), ("other", "Something else")]


@app.get("/support", response_class=HTMLResponse)
def support_page(request: Request, sent: str = ""):
    return render(request, "support.html", sent=sent == "1", form={}, topics=SUPPORT_TOPICS)


@app.post("/support")
def support_send(request: Request, csrf: str = Form(""), name: str = Form(""), email: str = Form(""),
                 topic: str = Form("other"), job_ref: str = Form(""), message: str = Form(""), website: str = Form("")):
    check_csrf(request, csrf)
    form = {"name": name, "email": email, "topic": topic, "job_ref": job_ref, "message": message}
    if website:
        return RedirectResponse("/support?sent=1#request", status_code=303)
    if topic not in dict(SUPPORT_TOPICS):
        topic = "other"
    err = save_inquiry(request, "support", {"name": name, "email": email, "topic": topic, "job_ref": job_ref,
                                             "message": message})
    if err:
        return render(request, "support.html", sent=False, form=form, topics=SUPPORT_TOPICS, error=err)
    return RedirectResponse("/support?sent=1#request", status_code=303)


def system_status():
    """Checks made when the page is opened. No uptime history is kept."""
    out = {"checked_at": iso()}

    def check(fn):
        t0 = time.time()
        try:
            v = fn()
            return {"ok": True, "ms": round((time.time() - t0) * 1000), **(v or {})}
        except Exception:
            return {"ok": False, "ms": round((time.time() - t0) * 1000)}

    out["auth"] = check(lambda: db_ping("SELECT COUNT(*) FROM users"))
    out["files"] = check(lambda: db_ping("SELECT COUNT(*) FROM files") if PG else {"n": 0})
    cutoff = (now() - dt.timedelta(minutes=3)).isoformat()
    try:
        with db() as c:
            q = c.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0]
            r = c.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
            q_omm = c.execute("SELECT COUNT(*) FROM jobs WHERE status='queued' AND COALESCE(engine,'openmm')='openmm'").fetchone()[0]
            q_gmx = c.execute("SELECT COUNT(*) FROM jobs WHERE status='queued' AND engine='gromacs'").fetchone()[0]
            ws = c.execute("SELECT capabilities, last_seen FROM workers").fetchall()
            last_done = c.execute("SELECT MAX(finished_at) FROM jobs WHERE status='done'").fetchone()[0]
        engines = {"openmm": {"online": 0, "last": None}, "gromacs": {"online": 0, "last": None}}
        for w in ws:
            caps = json.loads(w["capabilities"] or "{}")
            for e in (caps.get("engines") or ["openmm"]):
                if e in engines:
                    if (w["last_seen"] or "") >= cutoff:
                        engines[e]["online"] += 1
                    if (w["last_seen"] or "") > (engines[e]["last"] or ""):
                        engines[e]["last"] = w["last_seen"]
        out["queue"] = {"ok": True, "queued": q, "running": r}
        out["engines"] = engines
        out["queued_by_engine"] = {"openmm": q_omm, "gromacs": q_gmx}
        out["last_done"] = last_done
    except Exception:
        out["queue"] = {"ok": False}
        out["engines"] = None
    return out


def db_ping(sql):
    with db() as c:
        c.execute(sql).fetchone()
    return {}


@app.get("/status", response_class=HTMLResponse)
def status_page(request: Request):
    return render(request, "status.html", st=system_status())


@app.get("/security", response_class=HTMLResponse)
def security_page(request: Request):
    return render(request, "security.html")


@app.post("/admin/inquiries/{iid}")
def admin_inquiry(request: Request, iid: int, csrf: str = Form(""), action: str = Form("done")):
    require_admin(request)
    check_csrf(request, csrf)
    with db() as c:
        if action == "delete":
            c.execute("DELETE FROM inquiries WHERE id=?", (iid,))
        else:
            c.execute("UPDATE inquiries SET status=? WHERE id=?", ("done" if action == "done" else "new", iid))
    return RedirectResponse("/admin#messages", status_code=303)


# ----------------------------------------------------------------------------
# Worker API (GPU machines pull jobs; bearer token)
# ----------------------------------------------------------------------------
def require_worker(request: Request):
    auth = request.headers.get("authorization", "")
    if not WORKER_TOKEN or not hmac.compare_digest(auth, f"Bearer {WORKER_TOKEN}"):
        raise HTTPException(401, "bad worker token")


def touch_worker(c, wid):
    c.execute("UPDATE workers SET last_seen=? WHERE id=?", (iso(), wid))


@app.post("/api/worker/register")
async def worker_register(request: Request):
    require_worker(request)
    body = await request.json()
    wid = uuid.uuid4().hex[:10]
    with db() as c:
        c.execute("INSERT INTO workers(id,name,capabilities,first_seen,last_seen) VALUES(?,?,?,?,?)",
                  (wid, str(body.get("name", ""))[:60], json.dumps(body.get("capabilities", {})), iso(), iso()))
    return {"worker_id": wid}


@app.post("/api/worker/claim")
async def worker_claim(request: Request):
    require_worker(request)
    body = await request.json()
    wid = body.get("worker_id")
    cleanup_old_results()
    with db(write=True) as c:
        w = c.execute("SELECT * FROM workers WHERE id=?", (wid,)).fetchone()
        if not w:
            raise HTTPException(404, "unknown worker")
        touch_worker(c, wid)
        stale = (now() - dt.timedelta(minutes=30)).isoformat()
        c.execute("UPDATE jobs SET status='queued', stage='queued', worker_id=NULL, percent=0 "
                  "WHERE status='running' AND last_update<?", (stale,))
        caps = json.loads(w["capabilities"] or "{}")
        engines = [e for e in (body.get("engines") or caps.get("engines") or ["openmm"]) if e in ("openmm", "gromacs")]
        sql = "SELECT * FROM jobs WHERE status='queued' AND COALESCE(engine,'openmm') IN (%s)" % ",".join("?" * len(engines))
        if not caps.get("ligand"):
            sql += " AND system_type='protein'"
        # paid runs first, then oldest
        j = c.execute(sql + " ORDER BY CASE billing WHEN 'paid' THEN 0 ELSE 1 END, created_at LIMIT 1",
                      engines).fetchone()
        if not j:
            return Response(status_code=204)
        c.execute("UPDATE jobs SET status='running', stage='starting', worker_id=?, started_at=?, last_update=? "
                  "WHERE id=?", (wid, iso(), iso(), j["id"]))
        c.execute("UPDATE workers SET current_job=? WHERE id=?", (j["id"], wid))
    inputs = flist(f"jobs/{j['id']}/input")
    return {"id": j["id"], "engine": j["engine"] or "openmm", "params": json.loads(j["params"]), "inputs": inputs}


@app.get("/api/worker/jobs/{jid}/input/{fname}")
def worker_input(request: Request, jid: str, fname: str):
    require_worker(request)
    if not SAFE_NAME.match(fname) or not re.fullmatch(r"[0-9a-f]{12}", jid):
        raise HTTPException(404)
    data = fget(f"jobs/{jid}/input/{fname}")
    if data is None:
        raise HTTPException(404)
    return send_bytes(data, fname)


@app.post("/api/worker/jobs/{jid}/progress")
async def worker_progress(request: Request, jid: str):
    require_worker(request)
    b = await request.json()
    with db() as c:
        touch_worker(c, b.get("worker_id"))
        atoms = None
        note = b.get("note") or ""
        if note.startswith("atoms="):
            atoms = int(note.split("=")[1])
        c.execute("UPDATE jobs SET stage=?, percent=?, ns_per_day=COALESCE(?,ns_per_day), log_tail=?, "
                  "atoms=COALESCE(?,atoms), last_update=? WHERE id=? AND status='running'",
                  (b.get("stage"), b.get("percent"), b.get("ns_per_day") if b.get("stage") == "production" else None,
                   (b.get("log") or "")[-4000:], atoms, iso(), jid))
        j = c.execute("SELECT cancel_requested FROM jobs WHERE id=?", (jid,)).fetchone()
    return {"cancel": bool(j and j["cancel_requested"])}


@app.post("/api/worker/jobs/{jid}/part")
async def worker_part(request: Request, jid: str, worker_id: str = Form(...), index: int = Form(...),
                      part: UploadFile = File(...)):
    """Results arrive in pieces of a few MB (hosts limit the size of one request)."""
    require_worker(request)
    if not re.fullmatch(r"[0-9a-f]{12}", jid) or not 0 <= index < 1000:
        raise HTTPException(400)
    fput(f"uploads/{jid}/{index:04d}", await part.read())
    return {"ok": True}


@app.post("/api/worker/jobs/{jid}/finish")
async def worker_finish(request: Request, jid: str, worker_id: str = Form(...), status: str = Form(...),
                        error: str = Form(""), parts: int = Form(0), results: UploadFile | None = File(None)):
    require_worker(request)
    if not re.fullmatch(r"[0-9a-f]{12}", jid) or status not in ("done", "failed", "cancelled"):
        raise HTTPException(400)
    if parts > 0:
        chunks = [fget(f"uploads/{jid}/{i:04d}") for i in range(parts)]
        if any(ch is None for ch in chunks):
            raise HTTPException(400, "missing result parts")
        data = b"".join(chunks)
    elif results is not None:
        data = await results.read()
    else:
        data = b""
    fdelete(f"jobs/{jid}/results")
    log_tail = ""
    if data:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                nm = os.path.basename(info.filename)
                if nm and SAFE_NAME.match(nm) and not info.is_dir():
                    content = z.read(info)
                    fput(f"jobs/{jid}/results/{nm}", content)
                    if nm == "log.txt":
                        log_tail = "".join(content.decode("utf-8", "replace").splitlines(True)[-30:])
    fdelete(f"uploads/{jid}")
    with db(write=True) as c:
        j = c.execute("SELECT started_at FROM jobs WHERE id=?", (jid,)).fetchone()
        busy = 0.0
        if j and j["started_at"]:
            busy = (now() - dt.datetime.fromisoformat(j["started_at"])).total_seconds()
        c.execute("UPDATE jobs SET status=?, stage=?, percent=CASE WHEN ?='done' THEN 100 ELSE percent END, "
                  "error=?, finished_at=?, log_tail=?, last_update=? WHERE id=?",
                  (status, status, status, error[:1000] or None, iso(), log_tail[-4000:], iso(), jid))
        c.execute("UPDATE workers SET current_job=NULL, jobs_done=jobs_done+1, busy_seconds=busy_seconds+?, "
                  "last_seen=? WHERE id=?", (busy, iso(), worker_id))
        if status == "failed":
            refund(c, jid, 1.0)
        elif status == "cancelled":
            pj = c.execute("SELECT percent FROM jobs WHERE id=?", (jid,)).fetchone()
            done_frac = min(max(((pj["percent"] or 0) - 13) / 83.0, 0.0), 1.0)
            refund(c, jid, 1.0 - done_frac)
    return {"ok": True}


@app.get("/healthz")
def healthz():
    with db() as c:
        c.execute("SELECT 1").fetchone()
    return {"ok": True, "db": "postgres" if PG else "sqlite"}
