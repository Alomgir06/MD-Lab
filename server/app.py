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
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from contextlib import contextmanager
from html import escape as html_escape

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response,
                               StreamingResponse)
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer

import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # input_checks.py and failure_reasons.py sit next to this file
import failure_reasons as FR  # noqa: E402
import input_checks as IC  # noqa: E402
import seo_pages as SEO  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("MDLAB_DATA_DIR", os.path.join(HERE, "..", "data"))
SECRET = os.environ.get("MDLAB_SECRET") or secrets.token_hex(32)
# One or more worker tokens, comma separated, so a token can be replaced without stopping the workers.
WORKER_TOKENS = [t.strip() for t in os.environ.get("MDLAB_WORKER_TOKEN", "").split(",") if t.strip()]
WORKER_TOKEN = WORKER_TOKENS[0] if WORKER_TOKENS else ""
ADMIN_EMAIL = os.environ.get("MDLAB_ADMIN_EMAIL", "").strip().lower()
ADMIN_PASSWORD = os.environ.get("MDLAB_ADMIN_PASSWORD", "")
TRUST_PROXY = os.environ.get("MDLAB_TRUST_PROXY") == "1"
SECURE_COOKIE = os.environ.get("MDLAB_SECURE_COOKIE", "0") == "1"
PUBLIC_URL = os.environ.get("MDLAB_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
# Outgoing email: password reset, address confirmation and the "your run has finished" notice.
# Email routing on the domain only receives mail, so sending needs a provider: either SMTP
# (Brevo, Zoho, Mailjet, a Gmail app password) or Resend's HTTPS API. Unset = no mail is sent,
# and every page that would send one says so instead of failing silently.
SMTP_HOST = os.environ.get("MDLAB_SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("MDLAB_SMTP_PORT") or 587)
SMTP_USER = os.environ.get("MDLAB_SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("MDLAB_SMTP_PASSWORD", "")
SMTP_SSL = os.environ.get("MDLAB_SMTP_SSL") == "1"        # 1 = TLS from the start (port 465), else STARTTLS
RESEND_API_KEY = os.environ.get("MDLAB_RESEND_API_KEY", "")
MAIL_FROM = os.environ.get("MDLAB_MAIL_FROM", "MD Lab <contact@mdlabbd.com>")
MAIL_REPLY_TO = os.environ.get("MDLAB_MAIL_REPLY_TO", "")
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
    # Which engines the site offers. "auto" = only engines a worker has ever registered with,
    # so GROMACS is hidden until a GROMACS machine connects. Or list them: "openmm,gromacs".
    "engines_offered": "auto",
    # "auto" = ask for email confirmation before the first run when email sending is configured.
    "require_verified_email": "auto",
    "notify_on_finish": "1",         # send "your run has finished" mail (users can turn it off)
    "max_jobs_per_hour": "6",        # per user, on top of the active-job limit
    "storage_cap_mb": "400",         # stop accepting new runs above this (Supabase free tier is 500 MB)
    "job_result_cap_mb": "120",      # refuse a single run's results above this
    "trajectory_retention_days": "10",  # drop the heavy trajectory this long after a run, keep figures and tables
    "visit_retention_days": "180",   # delete older rows from the visit log
    "show_org_plans": "0",           # show the Research group and University plans on /pricing
    "worker_alerts": "1",            # email the owner when the simulation machines stop answering
    "worker_alert_minutes": "30",    # ... after this long with no machine checking in
    "queue_alert_minutes": "60",     # ... or when runs have waited this long with none running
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
    "protonation": [("ph", "Add hydrogens at the pH below"),
                    ("keep", "Keep the hydrogens already in my file")],
}
WATER_OK = {"amber14": {"tip3p", "opc", "tip3pfb", "spce"}, "amber19": {"tip3p", "opc", "tip3pfb", "spce"},
            "charmm36": {"tip3p", "spce"}}
GMX_WATER_OK = {"amber99sb-ildn": {"tip3p", "spce", "tip4p"}, "charmm27": {"tip3p", "tip4p"},
                "amber03": {"tip3p", "spce"}, "oplsaa": {"tip4p", "spce", "tip3p"}}
GMX_LIGAND_FF = ("amber99sb-ildn", "amber03")  # GAFF2 ligands pair with AMBER protein force fields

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
templates.env.globals["asset_v"] = "8.4"  # bump when static/style.css or static/motion.js change
templates.env.globals["seo_links"] = SEO.TOOL_LINKS  # search landing pages, linked from every footer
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
CREATE TABLE IF NOT EXISTS alerts(
  key TEXT PRIMARY KEY, state TEXT NOT NULL, since TEXT, detail TEXT, last_mail TEXT, checked_at TEXT);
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
CREATE TABLE IF NOT EXISTS tokens(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, token_hash TEXT NOT NULL,
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT);
CREATE INDEX IF NOT EXISTS tokens_hash ON tokens(token_hash);
CREATE TABLE IF NOT EXISTS rate_log(
  id INTEGER PRIMARY KEY, bucket TEXT NOT NULL, who TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS rate_log_key ON rate_log(bucket, who, created_at);
CREATE TABLE IF NOT EXISTS mail_log(
  id INTEGER PRIMARY KEY, to_email TEXT, subject TEXT, status TEXT, error TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inquiries(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, user_id INTEGER, name TEXT, email TEXT, organization TEXT,
  group_name TEXT, topic TEXT, job_ref TEXT, message TEXT, status TEXT DEFAULT 'new', ip_hash TEXT,
  created_at TEXT NOT NULL);
"""
MIGRATIONS = [("users", "credit_ns", "REAL DEFAULT 0"), ("jobs", "engine", "TEXT DEFAULT 'openmm'"),
              ("jobs", "billing", "TEXT DEFAULT 'free'"), ("jobs", "charged_ns", "REAL DEFAULT 0"),
              ("jobs", "refunded_ns", "REAL DEFAULT 0"), ("payments", "discount_bdt", "REAL DEFAULT 0"),
              ("jobs", "results_deleted", "INTEGER DEFAULT 0"), ("jobs", "project_id", "INTEGER"),
              ("users", "email_verified", "INTEGER DEFAULT 0"), ("users", "notify_email", "INTEGER DEFAULT 1"),
              ("jobs", "share_token", "TEXT"), ("jobs", "trimmed", "INTEGER DEFAULT 0"),
              ("jobs", "result_mb", "REAL DEFAULT 0"), ("jobs", "deleted_by_owner", "INTEGER DEFAULT 0"),
              ("payments", "sent_bdt", "REAL"), ("payments", "decided_at", "TEXT"),
              ("jobs", "input_notes", "TEXT")]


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
                if (table, col) == ("users", "email_verified"):
                    # Accounts that existed before confirmation was added count as confirmed,
                    # so switching email on never locks anyone out.
                    c.execute("UPDATE users SET email_verified=1")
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


def fdelete_one(key: str):
    """Delete one stored file."""
    if PG:
        with db() as c:
            c.execute("DELETE FROM files WHERE key=?", (key,))
        return
    try:
        os.remove(_fpath(key))
    except OSError:
        pass


def fsize(prefix: str) -> int:
    """Stored bytes under prefix/ (what the database or disk actually holds)."""
    prefix = prefix.rstrip("/") + "/"
    if PG:
        with db() as c:
            return int(c.execute("SELECT COALESCE(SUM(size),0) FROM files WHERE starts_with(key, ?)",
                                 (prefix,)).fetchone()[0])
    total = 0
    for root, _, names in os.walk(_fpath(prefix.rstrip("/"))):
        total += sum(os.path.getsize(os.path.join(root, n)) for n in names)
    return total


def storage_mb():
    if not PG:
        return None
    with db() as c:
        return round(c.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0] / 1048576, 1)


def job_result_sizes(ids=()) -> dict:
    """Stored bytes per job id. On Postgres one grouped query covers every run; on a local disk
    the few ids passed in are measured one by one."""
    if PG:
        with db() as c:
            rows = c.execute("SELECT split_part(key,'/',2) jid, COALESCE(SUM(size),0) b FROM files "
                             "WHERE starts_with(key,'jobs/') GROUP BY 1").fetchall()
        return {r[0]: int(r[1]) for r in rows if r[0]}
    return {jid: fsize(f"jobs/{jid}") for jid in ids}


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
# Heavy files dropped first, once a run is older than trajectory_retention_days. Figures, tables,
# the report and the small structures stay, so a results page still works after trimming.
TRIM_FILES = ("trajectory_solute.xtc", "final_system.pdb")
# EPS copies are built on demand from the 300 dpi PNG now, so stored ones can go.
TRIM_EXTS = (".eps",)


def _setting_num(st, key, default=0.0):
    try:
        return float(st.get(key, default) or 0)
    except (TypeError, ValueError):
        return default


def trim_job_files(jid: str) -> int:
    """Drop one finished run's heavy files and mark it trimmed."""
    gone = 0
    for name in flist(f"jobs/{jid}/results"):
        if name in TRIM_FILES or name.lower().endswith(TRIM_EXTS):
            fdelete_one(f"jobs/{jid}/results/{name}")
            gone += 1
    with db() as c:
        c.execute("UPDATE jobs SET trimmed=1, result_mb=? WHERE id=?",
                  (round(fsize(f"jobs/{jid}") / 1048576, 2), jid))
    return gone


def cleanup_old_results(force=False):
    """Housekeeping, at most once an hour: delete the results of long-finished runs, drop the heavy
    trajectory of older ones, and trim the visit, rate-limit, token and mail logs."""
    global _LAST_CLEANUP
    if not force and time.time() - _LAST_CLEANUP < 3600:
        return 0
    _LAST_CLEANUP = time.time()
    st = settings()
    removed = 0
    days = _setting_num(st, "result_retention_days")
    if days > 0:
        cutoff = iso(now() - dt.timedelta(days=days))
        with db() as c:
            old = [r[0] for r in c.execute("SELECT id FROM jobs WHERE status IN ('done','failed','cancelled') "
                                           "AND finished_at<? AND COALESCE(results_deleted,0)=0", (cutoff,))]
        for jid in old:
            fdelete(f"jobs/{jid}")
            with db() as c:
                c.execute("UPDATE jobs SET results_deleted=1, trimmed=1, result_mb=0, share_token=NULL WHERE id=?",
                          (jid,))
        removed += len(old)
    tdays = _setting_num(st, "trajectory_retention_days")
    if tdays > 0:
        cutoff = iso(now() - dt.timedelta(days=tdays))
        with db() as c:
            mid = [r[0] for r in c.execute("SELECT id FROM jobs WHERE status IN ('done','failed','cancelled') "
                                           "AND finished_at<? AND COALESCE(results_deleted,0)=0 "
                                           "AND COALESCE(trimmed,0)=0", (cutoff,))]
        for jid in mid:
            trim_job_files(jid)
    vdays = _setting_num(st, "visit_retention_days")
    with db() as c:
        if vdays > 0:
            c.execute("DELETE FROM visits WHERE day<?",
                      ((now().date() - dt.timedelta(days=vdays)).isoformat(),))
        c.execute("DELETE FROM rate_log WHERE created_at<?", (iso(now() - dt.timedelta(days=2)),))
        c.execute("DELETE FROM tokens WHERE expires_at<?", (iso(now() - dt.timedelta(days=7)),))
        c.execute("DELETE FROM mail_log WHERE created_at<?", (iso(now() - dt.timedelta(days=30)),))
    return removed


def storage_state():
    """How full the result storage is: used MB, the cap and whether new runs are still accepted."""
    used = storage_mb()
    cap = _setting_num(settings(), "storage_cap_mb")
    if used is None or cap <= 0:
        return {"used_mb": used, "cap_mb": cap or None, "percent": None, "full": False, "warn": False}
    pct = round(used / cap * 100)
    return {"used_mb": used, "cap_mb": cap, "percent": pct, "full": pct >= 100, "warn": pct >= 80}


def upload_cap_mb(st=None) -> float:
    """The upload cap we can really accept: the setting, held down by the host's body limit."""
    mb = float((st or settings()).get("max_upload_mb") or 0)
    return min(mb, MAX_BODY_MB) if MAX_BODY_MB else mb


def settings():
    with db() as c:
        return {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings")}


# ----------------------------------------------------------------------------
# Which engines can actually run (a GROMACS option with no GROMACS machine only wastes a run)
# ----------------------------------------------------------------------------
ALL_ENGINES = ("openmm", "gromacs")
_ENGINES_CACHE = (0.0, None)


def engine_availability(force=False):
    """{engine: {"offered": bool, "online": bool}}. "offered" means a worker with that engine has
    registered at some point (or the admin listed it in engines_offered); "online" means one has
    been seen in the last few minutes. Workers that start on demand are offered but often offline."""
    global _ENGINES_CACHE
    age, cached = _ENGINES_CACHE
    if cached and not force and time.time() - age < 60:
        return cached
    mode = (settings().get("engines_offered") or "auto").strip().lower()
    out = {e: {"offered": False, "online": False, "last_seen": None, "ligand": False} for e in ALL_ENGINES}
    fresh = iso(now() - dt.timedelta(minutes=5))
    try:
        with db() as c:
            rows = c.execute("SELECT capabilities, last_seen FROM workers").fetchall()
    except Exception:
        rows = []
    for w in rows:
        try:
            caps = json.loads(w["capabilities"] or "{}")
        except ValueError:
            caps = {}
        for e in (caps.get("engines") or ["openmm"]):
            if e in out:
                out[e]["offered"] = True
                if e in worker_ligand_engines(caps):
                    out[e]["ligand"] = True
                if (w["last_seen"] or "") >= fresh:
                    out[e]["online"] = True
                if (w["last_seen"] or "") > (out[e]["last_seen"] or ""):
                    out[e]["last_seen"] = w["last_seen"]
    if mode != "auto":
        listed = {x.strip() for x in mode.split(",")}
        for e in out:
            out[e]["offered"] = e in listed
            if e in listed and e == "openmm":
                out[e]["ligand"] = True
    _ENGINES_CACHE = (time.time(), out)
    return out


def worker_ligand_engines(caps: dict) -> list:
    """Engines this worker can run protein-ligand jobs with. Newer workers list them in "ligand_engines";
    older ones only said "ligand": true, which meant OpenMM (their GROMACS path was protein-only)."""
    if isinstance(caps.get("ligand_engines"), list):
        return [e for e in caps["ligand_engines"] if e in ALL_ENGINES]
    return ["openmm"] if caps.get("ligand") else []


def engines_offered():
    return [e for e, v in engine_availability().items() if v["offered"]]


def engine_choices():
    """The engine radio buttons, with the ones that have no machine marked instead of hidden."""
    av = engine_availability()
    return [(k, label, av.get(k, {}).get("offered", False)) for k, label in FORM_CHOICES["engine"]]


# ----------------------------------------------------------------------------
# Rate limits (stops password guessing and one person burning the free GPU time)
# ----------------------------------------------------------------------------
def rate_count(bucket: str, who: str, minutes: int) -> int:
    with db() as c:
        return int(c.execute("SELECT COUNT(*) FROM rate_log WHERE bucket=? AND who=? AND created_at>=?",
                             (bucket, who, iso(now() - dt.timedelta(minutes=minutes)))).fetchone()[0])


def rate_hit(bucket: str, who: str):
    with db() as c:
        c.execute("INSERT INTO rate_log(bucket,who,created_at) VALUES(?,?,?)", (bucket, who, iso()))


def rate_ok(bucket: str, who: str, limit: int, minutes: int, record=True) -> bool:
    """True while fewer than `limit` events are in the window; records this one when asked."""
    if not who:
        return True
    try:
        if rate_count(bucket, who, minutes) >= limit:
            return False
        if record:
            rate_hit(bucket, who)
    except Exception:
        return True        # never lock people out because the log failed
    return True


# ----------------------------------------------------------------------------
# Email: password reset, address confirmation and the "run finished" notice
# ----------------------------------------------------------------------------
def mail_enabled() -> bool:
    return bool(RESEND_API_KEY or (SMTP_HOST and SMTP_USER))


def _mail_address(value: str) -> str:
    return value.split("<")[-1].strip().strip(">") if "<" in value else value.strip()


def send_mail(to: str, subject: str, text: str, html: str | None = None) -> tuple[bool, str]:
    """Send one message. Returns (sent, error). Never raises: a failed mail must not break a page."""
    if not mail_enabled():
        return False, "email sending is not configured"
    err = ""
    try:
        if RESEND_API_KEY:
            payload = {"from": MAIL_FROM, "to": [to], "subject": subject, "text": text}
            if html:
                payload["html"] = html
            if MAIL_REPLY_TO:
                payload["reply_to"] = MAIL_REPLY_TO
            req = urllib.request.Request(
                "https://api.resend.com/emails", data=json.dumps(payload).encode(),
                headers={"Authorization": f"Bearer {RESEND_API_KEY}", "Content-Type": "application/json",
                         "Accept": "application/json",
                         # Resend's API sits behind Cloudflare, which answers the default
                         # "Python-urllib/3.x" agent with 403 "error code: 1010". Naming the site
                         # identifies the caller properly and the request goes through.
                         "User-Agent": "MDLab/1.0 (+https://www.mdlabbd.com)"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read(4096)
        else:
            import smtplib
            from email.message import EmailMessage
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = MAIL_FROM, to, subject
            if MAIL_REPLY_TO:
                msg["Reply-To"] = MAIL_REPLY_TO
            msg.set_content(text)
            if html:
                msg.add_alternative(html, subtype="html")
            if SMTP_SSL:
                smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20)
            else:
                smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)
                smtp.starttls()
            with smtp:
                smtp.login(SMTP_USER, SMTP_PASSWORD)
                smtp.send_message(msg)
    except urllib.error.HTTPError as e:
        # The provider says why in the body (unverified domain, a key without sending rights, a
        # From address it does not own). Without it the admin page only shows "403" and nobody
        # can tell which of those it was.
        detail = ""
        try:
            detail = e.read(400).decode("utf-8", "replace").strip().replace("\n", " ")
        except Exception:
            pass
        err = f"HTTP {e.code} from the email provider: {detail or e.reason}"[:300]
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:300]
    try:
        with db() as c:
            c.execute("INSERT INTO mail_log(to_email,subject,status,error,created_at) VALUES(?,?,?,?,?)",
                      (to[:160], subject[:160], "sent" if not err else "failed", err, iso()))
    except Exception:
        pass
    return (not err), err


def mail_page(title: str, lines: list[str], button: tuple[str, str] | None = None) -> str:
    """One plain, readable HTML layout for every message the site sends."""
    body = "".join(f'<p style="margin:0 0 14px;line-height:1.6">{t}</p>' for t in lines)
    btn = ""
    if button:
        btn = (f'<p style="margin:22px 0"><a href="{button[1]}" style="background:#0d9488;color:#fff;'
               f'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;display:inline-block">'
               f'{button[0]}</a></p>')
    return (f'<div style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#0f172a;'
            f'max-width:560px;margin:0 auto;padding:24px">'
            f'<p style="font-size:18px;font-weight:700;color:#10243A;margin:0 0 18px">MD Lab</p>'
            f'<h1 style="font-size:20px;margin:0 0 16px">{title}</h1>{body}{btn}'
            f'<p style="color:#64748b;font-size:13px;margin-top:26px;border-top:1px solid #e2e8f0;padding-top:14px">'
            f'MD Lab · free molecular dynamics for students · <a href="{PUBLIC_URL}" '
            f'style="color:#0d9488">{PUBLIC_URL.split("//")[-1]}</a></p></div>')


# ----------------------------------------------------------------------------
# One-time links (password reset, address confirmation, shared results)
# ----------------------------------------------------------------------------
def _token_hash(tok: str) -> str:
    return hashlib.sha256(f"{tok}|{SECRET}".encode()).hexdigest()


def make_token(uid: int, kind: str, hours: float) -> str:
    tok = secrets.token_urlsafe(32)
    with db(write=True) as c:
        c.execute("DELETE FROM tokens WHERE user_id=? AND kind=? AND used_at IS NULL", (uid, kind))
        c.execute("INSERT INTO tokens(user_id,kind,token_hash,created_at,expires_at) VALUES(?,?,?,?,?)",
                  (uid, kind, _token_hash(tok), iso(), iso(now() + dt.timedelta(hours=hours))))
    return tok


def use_token(tok: str, kind: str):
    """User id for a valid, unused token, which is then marked used. None for anything else."""
    if not tok or len(tok) > 200:
        return None
    with db(write=True) as c:
        r = c.execute("SELECT id, user_id, expires_at, used_at FROM tokens WHERE token_hash=? AND kind=?",
                      (_token_hash(tok), kind)).fetchone()
        if not r or r["used_at"] or (r["expires_at"] or "") < iso():
            return None
        c.execute("UPDATE tokens SET used_at=? WHERE id=?", (iso(), r["id"]))
        return r["user_id"]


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
    st = settings()
    resp = templates.TemplateResponse(request, name, {"user": user, "csrf": s["csrf"], "settings": st,
                                                      "verify_banner": needs_verification(user, st),
                                                      "upload_mb": upload_cap_mb(st), **ctx})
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
    if time.time() - _LAST_HEALTH >= 300 and not p.startswith(("/static", "/favicon")):
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(check_worker_alert)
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
def _seo_values() -> dict:
    """The settings the search landing pages quote, formatted like the rest of the site."""
    try:
        st = settings()
    except Exception:
        st = dict(DEFAULT_SETTINGS)

    def g(key, default):
        try:
            return f"{float(st.get(key, default)):g}"
        except (TypeError, ValueError):
            return str(default)
    try:
        atoms = f"{int(float(st.get('max_atoms', 250000))):,}"
    except (TypeError, ValueError):
        atoms = "250,000"
    return {"free_ns": g("free_monthly_ns", 25), "max_ns": g("free_job_max_ns", 25), "max_atoms": atoms}


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


def faq_jsonld(faq, url: str, crumbs=None, lang: str = "en") -> str:
    """FAQPage (and a breadcrumb trail) as schema.org data. The text is exactly what the page shows."""
    graph = [{"@type": "FAQPage", "@id": url + "#faq", "url": url, "inLanguage": lang,
              "mainEntity": [{"@type": "Question", "name": _plain(q),
                              "acceptedAnswer": {"@type": "Answer", "text": _plain(a)}} for q, a in faq]}]
    if crumbs:
        graph.append({"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": n, "item": u} for i, (n, u) in enumerate(crumbs)]})
    return json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False).replace("</", "<\\/")


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    faq = SEO.filled_faq(SEO.HOME_FAQ, _seo_values())
    return render(request, "home.html", home_faq=faq, tool_links=SEO.TOOL_LINKS,
                  home_faq_jsonld=faq_jsonld(faq, f"{PUBLIC_URL}/"))


def landing_page(request: Request):
    """One of the search landing pages in seo_pages.py (GROMACS online, MM-GBSA online, ...)."""
    slug = request.url.path.rstrip("/") or "/"
    if slug not in SEO.PAGES:
        raise HTTPException(404)
    page = SEO.filled_page(slug, _seo_values())
    url = f"{PUBLIC_URL}{slug}"
    return render(request, "landing.html", page=page, tool_links=SEO.TOOL_LINKS, page_lang=page["lang"],
                  page_jsonld=faq_jsonld(page["faq"], url, [("MD Lab", f"{PUBLIC_URL}/"), (page["crumb"], url)],
                                         page["lang"]))


for _slug in SEO.PAGES:
    app.add_api_route(_slug, landing_page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    return render(request, "help.html", engines=engine_availability())


@app.get("/help/bn", response_class=HTMLResponse)
def help_page_bn(request: Request):
    """The same guide in Bengali, shorter, for students who read Bengali more easily."""
    return render(request, "help_bn.html", page_lang="bn", engines=engine_availability())


@app.get("/guide")
@app.get("/docs")
def guide_alias():
    return RedirectResponse("/help", status_code=301)


@app.get("/contact")
def contact_alias():
    return RedirectResponse("/help#contact", status_code=301)


# Pages search engines should index. Everything under /jobs, /s, /admin and the
# account pages is private, so robots.txt keeps crawlers out of them.
PUBLIC_PAGES = ["/", "/help", "/help/bn", "/methods", "/samples", "/pricing", "/about", "/publications",
                "/institutions", "/support", "/status", "/changelog", "/security",
                "/terms", "/privacy", "/refund-policy"] + list(SEO.PAGES)  # + the search landing pages
templates.env.globals["public_pages"] = PUBLIC_PAGES

# The names people search for. Kept in one place so the page titles, the structured data
# and llms.txt all say the same thing.
SITE_NAME = "MD Lab"
SITE_ALT_NAMES = ["MD Lab BD", "MDLabBD", "mdlabbd", "Molecular Dynamics Laboratory",
                  "MD Lab: Molecular Dynamics Laboratory"]
FOUNDER_LINKS = ["https://alomgir-h.netlify.app/", "https://github.com/Alomgir06",
                 "https://scholar.google.com/citations?user=6CEwi4cAAAAJ",
                 "https://www.researchgate.net/profile/Alomgir-Hossain-5",
                 "https://www.linkedin.com/in/alomgir-hossain-34839617a/"]
SITE_SUMMARY = ("MD Lab (MD Lab BD, Molecular Dynamics Laboratory) is a free molecular dynamics simulation "
                "web server for students and researchers. Upload a protein or a protein-ligand "
                "complex, run it on a GPU with OpenMM or GROMACS, and get the trajectory, 20+ analyses, "
                "MM-GBSA binding energy and a PDF report, with nothing to install.")
templates.env.globals["site_summary"] = SITE_SUMMARY

# How to cite MD Lab. The software record is archived on Zenodo with a DOI, so papers can cite
# a fixed, findable version. Keep this in step with CITATION.cff at the repository root.
CITATION = {
    "doi": "10.5281/zenodo.25522440",
    "doi_url": "https://doi.org/10.5281/zenodo.25522440",
    "zenodo_url": "https://zenodo.org/records/25522440",
    "version": "v1.0.0",
    "year": "2026",
    "date_released": "2026-12-22",
    "title": "MD Lab BD: a free web server for GPU molecular dynamics of proteins and "
             "protein-ligand complexes",
    "author": "Hossain, Alomgir",
    "orcid": "https://orcid.org/0000-0002-7966-7240",
}
CITATION["apa"] = (f"Hossain, A. ({CITATION['year']}). {CITATION['title']} (Version {CITATION['version']}) "
                   f"[Computer software]. Zenodo. {CITATION['doi_url']}")
CITATION["bibtex"] = (
    "@software{hossain_2026_mdlab,\n"
    "  author    = {Hossain, Alomgir},\n"
    "  title     = {{MD Lab BD}: a free web server for {GPU} molecular dynamics of proteins and\n"
    "               protein-ligand complexes},\n"
    f"  year      = {{{CITATION['year']}}},\n"
    f"  version   = {{{CITATION['version']}}},\n"
    "  publisher = {Zenodo},\n"
    f"  doi       = {{{CITATION['doi']}}},\n"
    f"  url       = {{{CITATION['doi_url']}}}\n"
    "}")
templates.env.globals["citation"] = CITATION
templates.env.globals["policy_updated"] = "22 December 2026"  # change when the Terms, Privacy or Refund text changes


# ----------------------------------------------------------------------------
# Methods: the exact protocol behind every run, written out for papers.
#
# Every value below mirrors the worker code: worker/pipeline.py (OpenMM), worker/pipeline_gromacs.py
# (GROMACS) and worker/modal_worker.py (the software in the GPU images). tests/test_methods.py reads
# those files and fails if a number here no longer matches them, so the page cannot drift away from
# what really runs. "default" rows are values MD Lab's code leaves to the engine; they were read from
# OpenMM 8.6.1 itself, or are the documented GROMACS and gmx_MMPBSA defaults.
# ----------------------------------------------------------------------------
REFS = {
    "mdlab": CITATION["apa"],
    "openmm": "Eastman, P., et al. (2024). OpenMM 8: Molecular dynamics simulation with machine learning potentials. "
              "J. Phys. Chem. B, 128(1), 109–116. https://doi.org/10.1021/acs.jpcb.3c06662",
    "gromacs": "Abraham, M. J., et al. (2015). GROMACS: High performance molecular simulations through multi-level "
               "parallelism from laptops to supercomputers. SoftwareX, 1–2, 19–25. "
               "https://doi.org/10.1016/j.softx.2015.06.001",
    "ff14sb": "Maier, J. A., et al. (2015). ff14SB: Improving the accuracy of protein side chain and backbone parameters "
              "from ff99SB. J. Chem. Theory Comput., 11(8), 3696–3713. https://doi.org/10.1021/acs.jctc.5b00255",
    "ff19sb": "Tian, C., et al. (2020). ff19SB: Amino-acid-specific protein backbone parameters trained against quantum "
              "mechanics energy surfaces in solution. J. Chem. Theory Comput., 16(1), 528–552. "
              "https://doi.org/10.1021/acs.jctc.9b00591",
    "charmm36": "Huang, J., & MacKerell, A. D., Jr. (2013). CHARMM36 all-atom additive protein force field: Validation "
                "based on comparison to NMR data. J. Comput. Chem., 34(25), 2135–2145. https://doi.org/10.1002/jcc.23354",
    "ildn": "Lindorff-Larsen, K., et al. (2010). Improved side-chain torsion potentials for the Amber ff99SB protein "
            "force field. Proteins, 78(8), 1950–1958. https://doi.org/10.1002/prot.22711",
    "amber03": "Duan, Y., et al. (2003). A point-charge force field for molecular mechanics simulations of proteins based "
               "on condensed-phase quantum mechanical calculations. J. Comput. Chem., 24(16), 1999–2012. "
               "https://doi.org/10.1002/jcc.10349",
    "charmm22": "MacKerell, A. D., Jr., et al. (1998). All-atom empirical potential for molecular modeling and dynamics "
                "studies of proteins. J. Phys. Chem. B, 102(18), 3586–3616. https://doi.org/10.1021/jp973084f",
    "cmap": "MacKerell, A. D., Jr., Feig, M., & Brooks, C. L., III. (2004). Extending the treatment of backbone energetics "
            "in protein force fields. J. Comput. Chem., 25(11), 1400–1415. https://doi.org/10.1002/jcc.20065",
    "oplsaa": "Kaminski, G. A., et al. (2001). Evaluation and reparametrization of the OPLS-AA force field for proteins "
              "via comparison with accurate quantum chemical calculations on peptides. J. Phys. Chem. B, 105(28), "
              "6474–6487. https://doi.org/10.1021/jp003919d",
    "tip3p": "Jorgensen, W. L., et al. (1983). Comparison of simple potential functions for simulating liquid water. "
             "J. Chem. Phys., 79(2), 926–935. https://doi.org/10.1063/1.445869",
    "spce": "Berendsen, H. J. C., Grigera, J. R., & Straatsma, T. P. (1987). The missing term in effective pair "
            "potentials. J. Phys. Chem., 91(24), 6269–6271. https://doi.org/10.1021/j100308a038",
    "opc": "Izadi, S., Anandakrishnan, R., & Onufriev, A. V. (2014). Building water models: A different approach. "
           "J. Phys. Chem. Lett., 5(21), 3863–3871. https://doi.org/10.1021/jz501780a",
    "tip3pfb": "Wang, L.-P., Martinez, T. J., & Pande, V. S. (2014). Building force fields: An automatic, systematic, and "
               "reproducible approach. J. Phys. Chem. Lett., 5(11), 1885–1891. https://doi.org/10.1021/jz500737m",
    "sage": "Boothroyd, S., et al. (2023). Development and benchmarking of Open Force Field 2.0.0: The Sage small "
            "molecule force field. J. Chem. Theory Comput., 19(11), 3251–3275. https://doi.org/10.1021/acs.jctc.3c00039",
    "gaff": "Wang, J., Wolf, R. M., Caldwell, J. W., Kollman, P. A., & Case, D. A. (2004). Development and testing of a "
            "general Amber force field. J. Comput. Chem., 25(9), 1157–1174. https://doi.org/10.1002/jcc.20035",
    "am1bcc": "Jakalian, A., Jack, D. B., & Bayly, C. I. (2002). Fast, efficient generation of high-quality atomic "
              "charges. AM1-BCC model: II. Parameterization and validation. J. Comput. Chem., 23(16), 1623–1641. "
              "https://doi.org/10.1002/jcc.10128",
    "acpype": "Sousa da Silva, A. W., & Vranken, W. F. (2012). ACPYPE - AnteChamber PYthon Parser interfacE. "
              "BMC Res. Notes, 5, 367. https://doi.org/10.1186/1756-0500-5-367",
    "ambertools": "Case, D. A., et al. (2023). AmberTools. J. Chem. Inf. Model., 63(20), 6183–6191. "
                  "https://doi.org/10.1021/acs.jcim.3c01153",
    "pme": "Essmann, U., et al. (1995). A smooth particle mesh Ewald method. J. Chem. Phys., 103(19), 8577–8593. "
           "https://doi.org/10.1063/1.470117",
    "langevin": "Zhang, Z., Liu, X., Yan, K., Tuckerman, M. E., & Liu, J. (2019). Unified efficient thermostat scheme for "
                "the canonical ensemble with holonomic or isokinetic constraints via molecular dynamics. J. Phys. Chem. A, "
                "123(28), 6056–6079. https://doi.org/10.1021/acs.jpca.9b02771",
    "mcbaro": "Åqvist, J., Wennerström, P., Nervall, M., Bjelic, S., & Brandsdal, B. O. (2004). Molecular dynamics "
              "simulations of water and biomolecules with a Monte Carlo constant pressure algorithm. Chem. Phys. Lett., "
              "384(4–6), 288–294. https://doi.org/10.1016/j.cplett.2003.12.039",
    "vrescale": "Bussi, G., Donadio, D., & Parrinello, M. (2007). Canonical sampling through velocity rescaling. "
                "J. Chem. Phys., 126(1), 014101. https://doi.org/10.1063/1.2408420",
    "crescale": "Bernetti, M., & Bussi, G. (2020). Pressure control using stochastic cell rescaling. J. Chem. Phys., "
                "153(11), 114107. https://doi.org/10.1063/5.0020514",
    "lincs": "Hess, B., Bekker, H., Berendsen, H. J. C., & Fraaije, J. G. E. M. (1997). LINCS: A linear constraint solver "
             "for molecular simulations. J. Comput. Chem., 18(12), 1463–1472. "
             "https://doi.org/10.1002/(SICI)1096-987X(199709)18:12<1463::AID-JCC4>3.0.CO;2-H",
    "hmr": "Hopkins, C. W., Le Grand, S., Walker, R. C., & Roitberg, A. E. (2015). Long-time-step molecular dynamics "
           "through hydrogen mass repartitioning. J. Chem. Theory Comput., 11(4), 1864–1874. "
           "https://doi.org/10.1021/ct5010406",
    "gbn2": "Nguyen, H., Roe, D. R., & Simmerling, C. (2013). Improved generalized Born solvent model parameters for "
            "protein simulations. J. Chem. Theory Comput., 9(4), 2020–2034. https://doi.org/10.1021/ct3010485",
    "obc": "Onufriev, A., Bashford, D., & Case, D. A. (2004). Exploring protein native states and large-scale "
           "conformational changes with a modified generalized Born model. Proteins, 55(2), 383–394. "
           "https://doi.org/10.1002/prot.20033",
    "gmxmmpbsa": "Valdés-Tresanco, M. S., Valdés-Tresanco, M. E., Valiente, P. A., & Moreno, E. (2021). gmx_MMPBSA: "
                 "A new tool to perform end-state free energy calculations with GROMACS. J. Chem. Theory Comput., "
                 "17(10), 6281–6291. https://doi.org/10.1021/acs.jctc.1c00645",
    "mmpbsapy": "Miller, B. R., III, et al. (2012). MMPBSA.py: An efficient program for end-state free energy "
                "calculations. J. Chem. Theory Comput., 8(9), 3314–3321. https://doi.org/10.1021/ct300418h",
    "mdtraj": "McGibbon, R. T., et al. (2015). MDTraj: A modern open library for the analysis of molecular dynamics "
              "trajectories. Biophys. J., 109(8), 1528–1532. https://doi.org/10.1016/j.bpj.2015.08.015",
    "dssp": "Kabsch, W., & Sander, C. (1983). Dictionary of protein secondary structure: Pattern recognition of "
            "hydrogen-bonded and geometrical features. Biopolymers, 22(12), 2577–2637. "
            "https://doi.org/10.1002/bip.360221211",
    "shrake": "Shrake, A., & Rupley, J. A. (1973). Environment and exposure to solvent of protein atoms. Lysozyme and "
              "insulin. J. Mol. Biol., 79(2), 351–371. https://doi.org/10.1016/0022-2836(73)90011-9",
    "wernet": "Wernet, Ph., et al. (2004). The structure of the first coordination shell in liquid water. Science, "
              "304(5673), 995–999. https://doi.org/10.1126/science.1096205",
    "numpy": "Harris, C. R., et al. (2020). Array programming with NumPy. Nature, 585(7825), 357–362. "
             "https://doi.org/10.1038/s41586-020-2649-2",
    "scipy": "Virtanen, P., et al. (2020). SciPy 1.0: Fundamental algorithms for scientific computing in Python. "
             "Nat. Methods, 17(3), 261–272. https://doi.org/10.1038/s41592-019-0686-2",
    "matplotlib": "Hunter, J. D. (2007). Matplotlib: A 2D graphics environment. Comput. Sci. Eng., 9(3), 90–95. "
                  "https://doi.org/10.1109/MCSE.2007.55",
}
# Software without a journal article: name it with its version and web page.
REF_NOTES = {
    "pdbfixer": "PDBFixer (part of the OpenMM project): https://github.com/openmm/pdbfixer",
    "openmmforcefields": "openmmforcefields (OpenMM template generators for GAFF and OpenFF): "
                         "https://github.com/openmm/openmmforcefields",
    "rdkit": "RDKit: Open-source cheminformatics. https://www.rdkit.org",
}

OMM_FF = {"amber14": ("AMBER ff14SB", ["ff14sb"]), "amber19": ("AMBER ff19SB", ["ff19sb"]),
          "charmm36": ("CHARMM36", ["charmm36"])}
GMX_FF = {"amber99sb-ildn": ("AMBER99SB-ILDN", ["ildn"]), "charmm27": ("CHARMM27 (CHARMM22 with CMAP)", ["charmm22", "cmap"]),
          "amber03": ("AMBER03", ["amber03"]), "oplsaa": ("OPLS-AA/L", ["oplsaa"])}
WATER_NAMES = {"tip3p": ("TIP3P", ["tip3p"]), "tip3pfb": ("TIP3P-FB", ["tip3pfb"]), "opc": ("OPC", ["opc"]),
               "spce": ("SPC/E", ["spce"]), "tip4p": ("TIP4P", ["tip3p"])}  # TIP4P is in the same 1983 paper
OMM_LIGAND_FF = {"openff-2.1.0": ("OpenFF 2.1.0 (Sage)", ["sage", "am1bcc"]), "gaff-2.11": ("GAFF 2.11", ["gaff", "am1bcc"])}

# What a run can't change, per engine. Kept here once, used by the page, the per-run text and the tests.
OMM_FIXED = {"cutoff_nm": 1.0, "ewald_tol": 0.0005, "friction_ps": 1.0, "baro_every": 25, "restraint_k": 10.0,
             "taper": (100, 50, 10, 0), "hmr_amu": 3.0, "min_tol": 10, "max_gaps": 10, "mmgbsa_frames": 100,
             "constraint_tol": 1e-5}
GMX_FIXED = {"rc_nm": 1.0, "nstlist": 20, "tau_t": 0.1, "tau_p": 2.0, "compress": 4.5e-5, "emtol": 1000.0,
             "emstep": 0.01, "posre_k": 1000, "hmr_factor": 3, "igb": 5, "mmpbsa_frames": 100, "decomp_A": 6}

# Software in the GPU images (worker/modal_worker.py). "pinned" = fixed by the image recipe.
SOFTWARE = [
    # (tool, OpenMM image, GROMACS image, what it does)
    ("OpenMM", "8.6.1", "8.6.1 (preparation only)", "MD engine (OpenMM runs); PDBFixer and topology handling"),
    ("GROMACS", "", "2025.2, CUDA build (pinned)", "MD engine (GROMACS runs)"),
    ("gmx_MMPBSA", "", "1.7.1 (pinned)", "MM-GBSA and per-residue decomposition (GROMACS runs)"),
    ("AmberTools", "not pinned", "≥ 24.8, < 27 (pinned range)", "AM1-BCC charges (antechamber/sqm), GAFF2"),
    ("ACPYPE", "", "not pinned", "GAFF2 ligand topology for GROMACS"),
    ("openmmforcefields", "not pinned", "", "GAFF and OpenFF ligand templates for OpenMM"),
    ("OpenFF Toolkit", "not pinned", "", "Reads the ligand, assigns OpenFF parameters"),
    ("PDBFixer", "not pinned", "not pinned", "Cleans the protein: gaps, missing atoms, hydrogens"),
    ("RDKit", "not pinned", "not pinned", "Converts ligand files, bond orders and charges"),
    ("MDTraj", "not pinned", "not pinned", "Trajectory analysis (RMSD, RMSF, Rg, SASA, H-bonds, DSSP)"),
    ("NumPy, SciPy, Matplotlib", "not pinned", "not pinned", "PCA, clustering, free energy landscapes, figures"),
    ("Python", "3.11 (pinned)", "3.12 (pinned)", "Runs the pipeline"),
    ("CUDA", "12 (pinned)", "12.6 (pinned)", "GPU runtime; NVIDIA T4 on Modal by default"),
]
# Package names as conda/pip know them, for the versions a worker records in summary.json.
VERSION_KEYS = [("OpenMM", "openmm"), ("GROMACS", "gromacs"), ("gmx_MMPBSA", "gmx_mmpbsa"), ("AmberTools", "ambertools"),
                ("ACPYPE", "acpype"), ("openmmforcefields", "openmmforcefields"), ("OpenFF Toolkit", "openff-toolkit"),
                ("PDBFixer", "pdbfixer"), ("RDKit", "rdkit"), ("MDTraj", "mdtraj"), ("NumPy", "numpy"),
                ("SciPy", "scipy"), ("Matplotlib", "matplotlib"), ("Python", "python"), ("CUDA", "cuda-version"),
                ("GPU", "gpu")]


def _f(v, nd=None):
    """Numbers for prose: 300.0 -> 300, 0.15 -> 0.15, 0.1/2 -> 0.05."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if nd is not None:
        x = round(x, nd)
    return f"{x:g}"


def _nm(v):
    """Lengths in nm with at least one decimal, as papers write them: 1 -> 1.0, 1.25 -> 1.25."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{x:.1f}" if abs(x * 10 - round(x * 10)) < 1e-9 else f"{x:g}"


def mmgbsa_frames_used(engine: str, n_frames: int) -> int:
    """How many frames the binding-energy step reads, exactly as each pipeline picks them."""
    if n_frames <= 0:
        return 0
    if engine == "gromacs":  # gmx_MMPBSA startframe 1, endframe n, interval n // 100
        step = max(1, n_frames // GMX_FIXED["mmpbsa_frames"])
        return len(range(1, n_frames + 1, step))
    step = max(1, n_frames // OMM_FIXED["mmgbsa_frames"])  # traj[::n // 100]
    return len(range(0, n_frames, step))


def methods_settings(engine: str):
    """The protocol as a table for the Methods page: [(stage, [(setting, value, source)])].
    source: 'fixed' (set in MD Lab's code), 'choice' (on the submit form, default shown) or
    'default' (left to the engine's own default by MD Lab's code)."""
    o, g = OMM_FIXED, GMX_FIXED
    if engine == "openmm":
        return [
            ("Structure preparation", [
                ("Protein clean-up", "PDBFixer: heterogens and crystal waters removed, non-standard residues replaced, "
                                     "missing heavy atoms added", "fixed"),
                ("Missing residues", f"Internal gaps of up to {o['max_gaps']} residues rebuilt; missing termini are not built", "fixed"),
                ("Protonation", "Hydrogens added by PDBFixer at the chosen pH (default 7.0), or the file's own hydrogens kept", "choice"),
                ("Ligand input", "Converted to SDF with all hydrogens by RDKit; a SMILES, if given, sets bond orders and charge", "fixed"),
            ]),
            ("Force field and solvent", [
                ("Protein force field", "AMBER ff14SB (default), AMBER ff19SB or CHARMM36", "choice"),
                ("Water model", "TIP3P (default), TIP3P-FB, OPC or SPC/E with AMBER; CHARMM TIP3P or SPC/E with CHARMM36", "choice"),
                ("Ligand force field", "OpenFF 2.1.0 Sage (default) or GAFF 2.11, AM1-BCC charges, via openmmforcefields", "choice"),
                ("Box", "Cubic, 1.0 nm padding by default (0.6–2.0 nm)", "choice"),
                ("Ions", "Na⁺/Cl⁻: neutralized, then 0.15 M NaCl by default (0–1 M)", "choice"),
            ]),
            ("Nonbonded interactions and constraints", [
                ("Electrostatics", f"Particle-mesh Ewald, {_nm(o['cutoff_nm'])} nm real-space cutoff", "fixed"),
                ("Ewald error tolerance", "5 × 10⁻⁴", "default"),
                ("Van der Waals", f"{_nm(o['cutoff_nm'])} nm cutoff, no switching function", "fixed"),
                ("Dispersion correction", "On with the AMBER force fields, off with CHARMM36 (set by the force field files)", "default"),
                ("Constraints", "Bonds to hydrogen constrained, rigid water; constraint tolerance 10⁻⁵", "fixed"),
                ("Time step", f"2 fs (default), or 4 fs with hydrogen mass repartitioning (H mass {_f(o['hmr_amu'])} amu)", "choice"),
            ]),
            ("Minimization", [
                ("Algorithm", "L-BFGS (OpenMM minimizeEnergy)", "fixed"),
                ("Steps and tolerance", f"Up to 5000 steps (default, 100–50,000); converged at {o['min_tol']} kJ mol⁻¹ nm⁻¹", "choice"),
            ]),
            ("Equilibration", [
                ("Length", "0.2 ns by default (0.01–5 ns): first half NVT, second half NPT", "choice"),
                ("Restraints", f"Harmonic, {_f(o['restraint_k'])} kcal mol⁻¹ Å⁻² on protein and ligand heavy atoms", "fixed"),
                ("NVT", "Velocities drawn at the target temperature with the run's seed; barostat off; restraints on", "fixed"),
                ("NPT", "Barostat on; restraints lowered in four equal parts: " +
                        ", ".join(f"{x}%" for x in o["taper"]), "fixed"),
            ]),
            ("Production", [
                ("Ensemble", "NPT, unrestrained; 300 K and 1 bar by default", "choice"),
                ("Thermostat", f"Langevin middle integrator, friction {_f(o['friction_ps'])} ps⁻¹", "fixed"),
                ("Barostat", f"Monte Carlo, isotropic, a volume move every {o['baro_every']} steps", "fixed"),
                ("Length and output", "Your length (10 ns default form value, site limit applies); solute frames every 10 ps "
                                      "by default to XTC; energies, temperature, volume and density logged", "choice"),
                ("Random seed", "Your seed, or a random one recorded with the run; used for velocities and the integrator", "choice"),
                ("Precision", "Mixed precision on the CUDA platform", "fixed"),
            ]),
            ("Binding energy (complexes)", [
                ("Method", "Single-trajectory MM-GBSA, ΔG = E(complex) − E(receptor) − E(ligand), no entropy term", "fixed"),
                ("Solvent model", "OpenMM GBn2 (implicit/gbn2.xml), no cutoff, with ACE nonpolar term", "fixed"),
                ("Dielectrics and salt", "Solute 1, solvent 78.5, no salt screening", "default"),
                ("Frames", f"About {o['mmgbsa_frames']} evenly spaced frames (every ⌊N/{o['mmgbsa_frames']}⌋th)", "fixed"),
                ("Force fields", "AMBER force fields only; skipped with CHARMM36", "fixed"),
                ("Per-residue energies", "Coulomb + Lennard-Jones between each residue and the ligand (gas phase), "
                                         "averaged over the frames", "fixed"),
            ]),
        ]
    return [
        ("Structure preparation", [
            ("Protein clean-up", f"PDBFixer: heterogens and waters removed, gaps of up to {o['max_gaps']} residues "
                                 "and missing heavy atoms rebuilt", "fixed"),
            ("Topology", "gmx pdb2gmx with -ignh: hydrogens rebuilt by GROMACS, so the file's own hydrogens and the pH "
                         "setting are not used; histidine states chosen by pdb2gmx", "fixed"),
            ("Ligand", "GAFF2 with AM1-BCC charges from ACPYPE (AmberTools); net charge read from the ligand file", "fixed"),
        ]),
        ("Force field and solvent", [
            ("Protein force field", "AMBER99SB-ILDN (default), CHARMM27, AMBER03 or OPLS-AA/L (complexes: AMBER only)", "choice"),
            ("Water model", "TIP3P (default), SPC/E or TIP4P (depending on the force field)", "choice"),
            ("Box", "Rhombic dodecahedron (editconf -bt dodecahedron), 1.0 nm padding by default", "choice"),
            ("Ions", "genion -neutral -conc: Na⁺/Cl⁻, 0.15 M by default", "choice"),
        ]),
        ("Nonbonded interactions and constraints", [
            ("Cut-off scheme", f"Verlet, neighbour list every {g['nstlist']} steps", "fixed"),
            ("Electrostatics", f"PME, rcoulomb = {_nm(g['rc_nm'])} nm", "fixed"),
            ("Van der Waals", f"rvdw = {_nm(g['rc_nm'])} nm, DispCorr = EnerPres", "fixed"),
            ("Constraints", "h-bonds, LINCS", "fixed"),
            ("Time step", f"2 fs (default), or 4 fs with mass-repartition-factor = {g['hmr_factor']}", "choice"),
        ]),
        ("Minimization", [
            ("Algorithm", f"Steepest descent, emtol = {_f(g['emtol'])} kJ mol⁻¹ nm⁻¹, emstep = {_f(g['emstep'])} nm", "fixed"),
            ("Steps", "Up to 5000 (default, 100–50,000)", "choice"),
        ]),
        ("Equilibration", [
            ("Length", "0.2 ns by default: first half NVT, second half NPT", "choice"),
            ("Restraints", f"Position restraints (define = -DPOSRES) on heavy atoms, {g['posre_k']} kJ mol⁻¹ nm⁻² "
                           "(protein: pdb2gmx default; ligand: set by MD Lab)", "default"),
            ("NVT", f"V-rescale thermostat, τT = {_f(g['tau_t'])} ps, one coupling group; velocities generated at "
                    "the target temperature with gen-seed = the run's seed", "fixed"),
            ("NPT", f"C-rescale barostat, isotropic, τP = {_f(g['tau_p'])} ps, compressibility "
                    "4.5 × 10⁻⁵ bar⁻¹, refcoord-scaling = com", "fixed"),
        ]),
        ("Production", [
            ("Ensemble", "NPT, unrestrained; V-rescale and C-rescale as above; 300 K and 1 bar by default", "choice"),
            ("Output", "Protein and ligand frames every 10 ps by default (compressed-x-grps = Solute)", "choice"),
            ("Random seed", "gen-seed for the first velocities; the thermostat's own ld-seed is left at -1 (random)", "default"),
            ("Hardware", "mdrun on the GPU (non-bonded, PME, bonded and update), falling back to GROMACS' own choice", "fixed"),
        ]),
        ("Binding energy (complexes)", [
            ("Program", "gmx_MMPBSA, single-trajectory, no entropy term", "fixed"),
            ("Solvent model", f"Generalized Born, igb = {g['igb']} (OBC II), saltcon = the run's ion concentration", "fixed"),
            ("Dielectrics, nonpolar term", "gmx_MMPBSA defaults (internal 1, external 78.5; default surface tension)", "default"),
            ("Frames", f"About {g['mmpbsa_frames']} evenly spaced frames (interval ⌊N/{g['mmpbsa_frames']}⌋)", "fixed"),
            ("Per-residue decomposition", f"idecomp = 2, residues within {g['decomp_A']} Å of the ligand", "fixed"),
        ]),
    ]


ANALYSIS_ROWS = [
    ("Fitting", "Every frame fitted on the protein backbone of the first production frame (MDTraj)"),
    ("RMSD, RMSF, Rg", "Backbone RMSD to the first production frame, Cα RMSF, radius of gyration of the protein"),
    ("SASA", "Shrake–Rupley algorithm, per residue, summed (up to 250 frames)"),
    ("Hydrogen bonds", "Wernet–Nilsson criterion (MDTraj)"),
    ("Secondary structure", "DSSP, simplified three-state assignment (MDTraj)"),
    ("Convergence", "Block-averaged standard error, first and second half means, RMSD drift per ns"),
    ("PCA and DCCM", "Cα coordinates after fitting; free energy landscape ΔG = −kT ln P at 300 K"),
    ("Clustering", "Average-linkage hierarchical clustering on pairwise backbone RMSD (up to 300 frames), "
                   "cutoff 0.6 × median RMSD, at least 1 Å"),
    ("Contacts", "Cα–Cα pairs closer than 8 Å"),
    ("Ligand", "Heavy-atom RMSD after fitting the protein, minimum distance, residues within 4 Å, hydrogen bonds, "
               "hydrophobic (C–C < 4 Å), ionic (< 4 Å) and π-stacking (ring centroids < 5.5 Å) contacts"),
]


def _ph(x):
    return f"[{x}]"


def methods_for_run(engine: str, system_type: str, params: dict | None = None, summary: dict | None = None,
                    log_text: str = "", job_id: str = ""):
    """The methods paragraph, the settings and the references for one run.

    With no params (the Methods page), the values a user chooses appear as [placeholders] and
    the rest are MD Lab's defaults. With a finished run, every number is the run's own: params
    from the job, seed and versions from its summary.json, ligand charge from its log."""
    template = params is None
    p = params or {}
    s = summary or {}
    sp = s.get("params") if isinstance(s.get("params"), dict) else {}
    ligand = system_type == "protein_ligand"
    gmx = engine == "gromacs"

    def val(key, default=None):
        v = p.get(key, sp.get(key, default))
        return default if v in (None, "") else v

    def choice(key, label, fmt=_f):
        if template:
            return _ph(label)
        v = val(key)
        return fmt(v) if v is not None else _ph(label)

    versions = s.get("versions") if isinstance(s.get("versions"), dict) else {}
    vrec = {}
    for name, key in VERSION_KEYS:
        if versions.get(key):
            vrec[name] = str(versions[key])
    if s.get("openmm") and "OpenMM" not in vrec:
        vrec["OpenMM"] = str(s["openmm"])
    if s.get("gromacs") and "GROMACS" not in vrec:
        vrec["GROMACS"] = re.sub(r"-conda_forge$", "", str(s["gromacs"]))
    if gmx and "gmx_MMPBSA" not in vrec and ligand:
        vrec.setdefault("gmx_MMPBSA", "1.7.1")  # pinned in the GROMACS image

    def ver(name, fallback=""):
        if name in vrec:
            return f" {vrec[name]}"
        if template:
            return {"OpenMM": " 8.6.1", "GROMACS": " 2025.2", "gmx_MMPBSA": " 1.7.1"}.get(name, fallback)
        return fallback

    refs = ["mdlab", "gromacs" if gmx else "openmm"]
    notes = []
    T, P = choice("temperature_K", "temperature"), choice("pressure_bar", "pressure")
    pad, ion = choice("padding_nm", "padding", _nm), choice("ionic_strength_M", "salt concentration")
    dt_v = None if template else float(val("timestep_fs", 2.0))
    dt = _ph("time step") if template else _f(dt_v)
    hmr = (not template) and dt_v > 2.5
    eq = None if template else float(val("equil_ns", 0.2))
    half = _ph("half the equilibration time") if template else _f(eq / 2, 4)
    prod = choice("prod_ns", "production length")
    save = choice("save_ps", "save interval")
    min_steps = choice("min_steps", "max steps", lambda v: f"{int(float(v)):,}")
    seed_v = s.get("seed") or (None if template else val("seed"))
    seed = _ph("seed") if template or not seed_v else str(seed_v)
    atoms = s.get("atoms_total")
    m = re.search(r"net charge ([+-]?\d+)", log_text or "") or re.search(r"formal charge ([+-]?\d+)", log_text or "")
    charge = None if template or not m else int(m.group(1))
    q_txt = _ph("ligand net charge") if charge is None else ("0" if charge == 0 else f"{charge:+d}".replace("-", "−"))
    n_frames = int(s.get("frames") or 0)

    ff_key = val("forcefield", "amber99sb-ildn" if gmx else "amber14")
    w_key = val("water", "tip3p")
    if gmx:
        ffname, ffrefs = GMX_FF.get(ff_key, (str(ff_key), []))
    else:
        ffname, ffrefs = OMM_FF.get(ff_key, (str(ff_key), []))
    wname, wrefs = WATER_NAMES.get(w_key, (str(w_key).upper(), []))
    if not gmx and ff_key == "charmm36" and w_key == "tip3p":
        wname = "CHARMM-modified TIP3P"
    if template:
        ffname, wname, ffrefs, wrefs = _ph("protein force field"), _ph("water model"), [], []
    refs += ffrefs + wrefs

    gpu = vrec.get("GPU")
    hw = f"an NVIDIA {gpu} GPU" if gpu else "an NVIDIA GPU"
    paras = []
    if not gmx:
        o = OMM_FIXED
        prot = val("protonation", "ph")
        if template:
            prot_txt = f"hydrogens were added at pH {_ph('pH')}"
        elif prot == "keep" and "Keeping the" in (log_text or ""):
            prot_txt = "the hydrogens already present in the input file were kept"
        elif prot == "keep":
            prot_txt = f"the input file had no hydrogens, so they were added at pH {float(val('ph', 7.0)):.1f}"
        else:
            prot_txt = f"hydrogens were added at pH {float(val('ph', 7.0)):.1f}"
        ligff_key = val("ligand_ff", "openff-2.1.0")
        ligname, ligrefs = OMM_LIGAND_FF.get(ligff_key, (str(ligff_key), []))
        if template:
            ligname, ligrefs = _ph("OpenFF 2.1.0 (Sage) or GAFF 2.11"), ["sage", "gaff", "am1bcc"]
        disp = "" if (not template and ff_key == "charmm36") else " and a long-range dispersion correction"
        if template:
            disp = " (with a long-range dispersion correction for the AMBER force fields)"
        t = (f"Molecular dynamics simulations were set up and run on MD Lab (https://www.mdlabbd.com; Hossain, 2026) "
             f"with OpenMM{ver('OpenMM')} (Eastman et al., 2024) on {hw} (CUDA platform, mixed precision). "
             f"The protein structure was prepared with PDBFixer: heterogens and crystallographic waters were removed, "
             f"non-standard residues were replaced, missing heavy atoms and internal gaps of up to {o['max_gaps']} "
             f"residues were rebuilt, and {prot_txt}. The protein was described with the {ffname} force field")
        if ligand:
            t += (f" and the ligand with {ligname} using AM1-BCC partial charges (openmmforcefields); the ligand's "
                  f"net charge was {q_txt}")
            refs += ligrefs
        t += (f". The {'complex' if ligand else 'protein'} was solvated in a cubic box of {wname} water with {pad} nm "
              f"padding, neutralized with Na⁺/Cl⁻ and brought to {ion} M NaCl"
              f"{f', giving {atoms:,} atoms' if atoms else ''}. Long-range electrostatics were computed with "
              f"particle-mesh Ewald (Essmann et al., 1995; error tolerance 5 × 10⁻⁴) with a {_nm(o['cutoff_nm'])} nm "
              f"real-space and Lennard-Jones cutoff{disp}. Bonds involving hydrogen were constrained and water was kept "
              f"rigid, allowing a {dt} fs time step")
        refs.append("pme")
        if template:
            t += f" (at 4 fs, hydrogen masses are repartitioned to {_f(o['hmr_amu'])} amu; Hopkins et al., 2015)"
            refs.append("hmr")
        elif hmr:
            t += f" with hydrogen masses repartitioned to {_f(o['hmr_amu'])} amu (Hopkins et al., 2015)"
            refs.append("hmr")
        t += (f". After energy minimization (L-BFGS, at most {min_steps} steps, tolerance {o['min_tol']} kJ mol⁻¹ nm⁻¹), "
              f"the system was equilibrated for {half} ns in the NVT ensemble and {half} ns in the NPT ensemble with "
              f"harmonic restraints of {_f(o['restraint_k'])} kcal mol⁻¹ Å⁻² on solute heavy atoms, which were released "
              f"in four equal stages (100%, 50%, 10% and 0%) during NPT. Production was run for {prod} ns in the NPT "
              f"ensemble at {T} K and {P} bar with a Langevin middle integrator (friction {_f(o['friction_ps'])} ps⁻¹; "
              f"Zhang et al., 2019) and a Monte Carlo barostat (a volume move every {o['baro_every']} steps; "
              f"Åqvist et al., 2004), using random seed {seed}; coordinates were saved every {save} ps.")
        refs += ["langevin", "mcbaro"]
        paras.append(t)
        if ligand:
            mm_ok = template or ff_key in ("amber14", "amber19")
            if mm_ok:
                nf = _ph("number of") if template or not n_frames else str(mmgbsa_frames_used("openmm", n_frames))
                paras.append(f"Binding free energies were estimated by single-trajectory MM-GBSA on {nf} evenly spaced "
                             f"production frames with OpenMM's GBn2 implicit-solvent model (Nguyen et al., 2013; solute "
                             f"and solvent dielectric constants 1 and 78.5, no salt, ACE nonpolar term), as "
                             f"ΔG(bind) = E(complex) − E(receptor) − E(ligand), without an entropy term. Per-residue "
                             f"interaction energies (Coulomb and Lennard-Jones between each residue and the ligand) "
                             f"were averaged over the same frames." +
                             (" (MM-GBSA is available with the AMBER force fields only.)" if template else ""))
                refs.append("gbn2")
            else:
                notes.append("MM-GBSA is not computed with CHARMM36, so the paragraph leaves it out.")
    else:
        g = GMX_FIXED
        t = (f"Molecular dynamics simulations were set up and run on MD Lab (https://www.mdlabbd.com; Hossain, 2026) "
             f"with GROMACS{ver('GROMACS')} (Abraham et al., 2015) on {hw}. Missing heavy atoms and internal gaps of up "
             f"to {OMM_FIXED['max_gaps']} residues were rebuilt with PDBFixer, and the topology was generated with "
             f"pdb2gmx using the {ffname} force field and the {wname} water model; hydrogens were rebuilt by pdb2gmx "
             f"with its default protonation states")
        if ligand:
            t += (f". The ligand was parameterized with GAFF2 and AM1-BCC charges using ACPYPE (Sousa da Silva & "
                  f"Vranken, 2012) and AmberTools (Case et al., 2023), with a net charge of {q_txt}")
            refs += ["gaff", "am1bcc", "acpype", "ambertools"]
        t += (f". The {'complex' if ligand else 'protein'} was placed in a rhombic dodecahedron box with {pad} nm "
              f"padding, solvated, neutralized and brought to {ion} M NaCl"
              f"{f', giving {atoms:,} atoms' if atoms else ''}. The Verlet cut-off scheme was used with "
              f"particle-mesh Ewald electrostatics (Essmann et al., 1995) and {_nm(g['rc_nm'])} nm Coulomb and van der "
              f"Waals cutoffs, with long-range dispersion corrections for energy and pressure. Bonds involving hydrogen "
              f"were constrained with LINCS (Hess et al., 1997), allowing a {dt} fs time step")
        refs += ["pme", "lincs"]
        if template:
            t += f" (at 4 fs, mass-repartition-factor = {g['hmr_factor']}; Hopkins et al., 2015)"
            refs.append("hmr")
        elif hmr:
            t += f" with hydrogen mass repartitioning (mass-repartition-factor = {g['hmr_factor']}; Hopkins et al., 2015)"
            refs.append("hmr")
        t += (f". The system was energy-minimized by steepest descent (at most {min_steps} steps, until the maximum "
              f"force fell below {_f(g['emtol'])} kJ mol⁻¹ nm⁻¹), then equilibrated for {half} ns in the NVT ensemble "
              f"with the V-rescale thermostat (τT = {_f(g['tau_t'])} ps; Bussi et al., 2007) and {half} ns in the NPT "
              f"ensemble with the C-rescale barostat (isotropic, τP = {_f(g['tau_p'])} ps, compressibility "
              f"4.5 × 10⁻⁵ bar⁻¹; Bernetti & Bussi, 2020), both with position restraints of {g['posre_k']} "
              f"kJ mol⁻¹ nm⁻² on heavy atoms; initial velocities were generated with seed {seed}. Production was run "
              f"for {prod} ns in the NPT ensemble at {T} K and {P} bar without restraints, and coordinates were saved "
              f"every {save} ps.")
        refs += ["vrescale", "crescale"]
        paras.append(t)
        if ligand:
            nf = _ph("number of") if template or not n_frames else str(mmgbsa_frames_used("gromacs", n_frames))
            paras.append(f"Binding free energies were estimated with gmx_MMPBSA{ver('gmx_MMPBSA')} (Valdés-Tresanco "
                         f"et al., 2021; Miller et al., 2012) by single-trajectory MM-GBSA on {nf} evenly spaced "
                         f"production frames, with the generalized Born model igb = {g['igb']} (Onufriev et al., 2004) "
                         f"and {ion} M salt, without an entropy term. Per-residue contributions were obtained by "
                         f"decomposition (idecomp = 2) for residues within {g['decomp_A']} Å of the ligand.")
            refs += ["gmxmmpbsa", "mmpbsapy", "obc"]
    paras.append(f"Trajectories were analysed with MDTraj{ver('MDTraj')} (McGibbon et al., 2015), NumPy, SciPy and "
                 f"Matplotlib after fitting each frame on the protein backbone of the first production frame: backbone "
                 f"RMSD, Cα RMSF, radius of gyration, solvent-accessible surface area (Shrake & Rupley, 1973), "
                 f"hydrogen bonds (Wernet–Nilsson criterion; Wernet et al., 2004), secondary structure (DSSP; Kabsch & "
                 f"Sander, 1983), principal component analysis of Cα coordinates and average-linkage clustering on "
                 f"pairwise backbone RMSD" + (", together with ligand RMSD, protein–ligand contacts within 4 Å and "
                                              "protein–ligand hydrogen bonds" if ligand else "") + ".")
    refs += ["mdtraj", "shrake", "wernet", "dssp", "numpy", "scipy", "matplotlib"]
    seen, ref_list = set(), []
    for r in refs:
        if r in REFS and r not in seen:
            seen.add(r)
            ref_list.append(REFS[r])
    ref_list = [ref_list[0]] + sorted(ref_list[1:])
    tools = ["pdbfixer", "rdkit"] + (["openmmforcefields"] if ligand and not gmx else [])
    software_notes = [REF_NOTES[k] for k in tools]

    rows = []
    if not template:
        rows = [("Engine", f"{'GROMACS' if gmx else 'OpenMM'}{ver('GROMACS' if gmx else 'OpenMM')}"),
                ("System", "Protein-ligand complex" if ligand else "Protein in water"),
                ("Protein force field", ffname), ("Water", wname)]
        if ligand:
            rows.append(("Ligand", ("GAFF2 + AM1-BCC (ACPYPE)" if gmx else ligname) + f", net charge {q_txt}"))
        if gmx:
            rows.append(("Hydrogens", "Rebuilt by pdb2gmx (-ignh)"))
        else:
            rows.append(("Hydrogens", prot_txt[0].upper() + prot_txt[1:]))
        rows += [("Box", f"{'Rhombic dodecahedron' if gmx else 'Cubic'}, {pad} nm padding, {ion} M NaCl"),
                 ("Atoms", f"{atoms:,}" if atoms else "not recorded"),
                 ("Time step", f"{dt} fs" + (" (hydrogen mass repartitioning)" if hmr else "")),
                 ("Minimization", f"up to {min_steps} steps"),
                 ("Equilibration", f"{half} ns NVT + {half} ns NPT, restrained"),
                 ("Production", f"{prod} ns NPT at {T} K, {P} bar; a frame every {save} ps"
                                + (f" ({n_frames} frames)" if n_frames else "")),
                 ("Random seed", seed)]
        if ligand and (gmx or ff_key in ("amber14", "amber19")) and n_frames:
            rows.append(("MM-GBSA frames", str(mmgbsa_frames_used(engine, n_frames))))
        if s.get("ns_per_day"):
            rows.append(("Speed", f"{s['ns_per_day']} ns/day on {s.get('platform') or 'GPU'}"))
        wanted = (["GROMACS", "PDBFixer"] + (["gmx_MMPBSA", "AmberTools", "ACPYPE"] if ligand else []) if gmx else
                  ["OpenMM", "PDBFixer"] + (["openmmforcefields", "OpenFF Toolkit", "AmberTools", "RDKit"] if ligand else []))
        wanted += ["MDTraj", "NumPy", "SciPy", "Matplotlib"]
        missing = [name for name in wanted if name not in vrec]
        if missing:
            notes.append("This run did not record the versions of " + ", ".join(missing) +
                         ". Runs from the updated worker record them; for this one, see the software table on the "
                         "Methods page.")
    text = "\n\n".join(paras)
    return {"paragraphs": paras, "text": text, "refs": ref_list, "software_notes": software_notes, "rows": rows,
            "versions": vrec, "notes": notes, "engine": "GROMACS" if gmx else "OpenMM", "ligand": ligand,
            "job_id": job_id}


def methods_txt(job, m) -> str:
    """methods.txt for one run: the paragraph, the settings, the versions and the references."""
    line = "=" * 72
    out = [f"MD Lab: methods for run {job['id']} ({job['name']})",
           f"Engine: {m['engine']} · finished {str(job['finished_at'] or '')[:16].replace('T', ' ')} UTC", line, "",
           "METHODS (ready to paste; check it against your own study)", ""]
    out += [p + "\n" for p in m["paragraphs"]]
    out += [line, "SETTINGS OF THIS RUN", ""]
    w = max((len(k) for k, _ in m["rows"]), default=10)
    out += [f"{k.ljust(w)}  {v}" for k, v in m["rows"]]
    if m["versions"]:
        out += ["", line, "SOFTWARE VERSIONS RECORDED BY THE RUN", ""]
        out += [f"{k.ljust(w)}  {v}" for k, v in m["versions"].items()]
    for n in m["notes"]:
        out += ["", "Note: " + n]
    out += ["", line, "REFERENCES", ""]
    out += [f"{i}. {r}" for i, r in enumerate(m["refs"], 1)]
    out += ["", "Software to name with its version: " + "; ".join(m["software_notes"]), "",
            f"Full protocol: {PUBLIC_URL}/methods", ""]
    return "\n".join(out)


def job_methods(j, summary: dict, files) -> dict | None:
    """Methods for a finished run, or None while it is still queued or running."""
    if j["status"] != "done" or not summary:
        return None
    log_text = ""
    if "log.txt" in files:
        try:
            log_text = (fget(f"jobs/{j['id']}/results/log.txt") or b"").decode("utf-8", "replace")
        except Exception:
            log_text = ""
    try:
        params = json.loads(j["params"]) if j["params"] else {}
    except (TypeError, ValueError):
        params = {}
    return methods_for_run(j["engine"] or "openmm", j["system_type"], params, summary, log_text, j["id"])


def _ph_mark(text):
    """Escape, then show [placeholders] of the template paragraph as highlighted blanks."""
    from markupsafe import Markup, escape
    return Markup(re.sub(r"\[([^\]]{1,60})\]", r'<mark class="ph">[\1]</mark>', str(escape(text))))


def _doi_link(text):
    """Escape a reference and make its DOI address a link."""
    from markupsafe import Markup, escape
    return Markup(re.sub(r"(https://doi\.org/\S+?)(\.?)$", r'<a href="\1" target="_blank" rel="noopener">\1</a>\2',
                         str(escape(text))))


templates.env.filters["ph_mark"] = _ph_mark
templates.env.filters["doi_link"] = _doi_link


METHOD_VARIANTS = [("openmm", "protein", "OpenMM · protein"), ("openmm", "protein_ligand", "OpenMM · protein-ligand"),
                   ("gromacs", "protein", "GROMACS · protein"), ("gromacs", "protein_ligand", "GROMACS · protein-ligand")]


@app.get("/methods", response_class=HTMLResponse)
def methods_page(request: Request):
    variants = [dict(engine=e, system=sy, label=lb, key=f"{e}-{sy}", m=methods_for_run(e, sy))
                for e, sy, lb in METHOD_VARIANTS]
    return render(request, "methods.html", engines_tables={e: methods_settings(e) for e in ("openmm", "gromacs")},
                  analysis_rows=ANALYSIS_ROWS, software=SOFTWARE, variants=variants,
                  all_refs=sorted(v for k, v in REFS.items() if k != "mdlab"), ref_notes=list(REF_NOTES.values()))


def site_jsonld() -> str:
    """schema.org data for the home page: who MD Lab is, under every name people use for it."""
    founder = {"@type": "Person", "@id": f"{PUBLIC_URL}/#founder", "name": "Alomgir Hossain",
               "url": FOUNDER_LINKS[0], "sameAs": FOUNDER_LINKS + [CITATION["orcid"]],
               "image": f"{PUBLIC_URL}/static/founder-alomgir.webp",
               "jobTitle": "Founder, MD Lab",
               "alumniOf": {"@type": "CollegeOrUniversity", "name": "University of Rajshahi"},
               "affiliation": {"@type": "Organization", "name": "University of Rajshahi"}}
    graph = [
        {"@type": "Organization", "@id": f"{PUBLIC_URL}/#organization", "name": SITE_NAME,
         "alternateName": SITE_ALT_NAMES, "url": f"{PUBLIC_URL}/",
         "logo": f"{PUBLIC_URL}/static/icon-192.png", "image": f"{PUBLIC_URL}/static/og-image.jpg",
         "email": CONTACT["email"], "description": SITE_SUMMARY,
         "founder": {"@id": f"{PUBLIC_URL}/#founder"},
         "areaServed": "Worldwide",
         "contactPoint": {"@type": "ContactPoint", "contactType": "customer support",
                          "email": CONTACT["email"], "availableLanguage": ["English", "Bengali"]}},
        founder,
        {"@type": "WebSite", "@id": f"{PUBLIC_URL}/#website", "name": SITE_NAME,
         "alternateName": SITE_ALT_NAMES, "url": f"{PUBLIC_URL}/", "inLanguage": ["en", "bn"],
         "publisher": {"@id": f"{PUBLIC_URL}/#organization"}},
        {"@type": "WebApplication", "@id": f"{PUBLIC_URL}/#app", "name": SITE_NAME,
         "alternateName": SITE_ALT_NAMES, "url": f"{PUBLIC_URL}/",
         "applicationCategory": "ScientificApplication",
         "applicationSubCategory": "Molecular dynamics simulation", "operatingSystem": "Any (web browser)",
         "browserRequirements": "A modern web browser", "description": SITE_SUMMARY,
         "featureList": ["Molecular dynamics of proteins in water", "Protein-ligand complex simulation",
                         "OpenMM and GROMACS engines on GPU", "AMBER ff14SB, ff19SB and CHARMM36 force fields",
                         "Ligand parameters with OpenFF 2.1 (Sage) or GAFF2",
                         "20+ automatic analyses: RMSD, RMSF, radius of gyration, SASA, hydrogen bonds, PCA, "
                         "free energy landscape, DCCM, DSSP, contact map, clustering",
                         "MM-GBSA binding free energy and per-residue energy", "Compare runs side by side",
                         "PDF report and publication-quality figures",
                         "Guides in English and Bengali, with a video tutorial"],
         "isAccessibleForFree": True, "creator": {"@id": f"{PUBLIC_URL}/#founder"},
         "softwareVersion": CITATION["version"],
         "identifier": {"@type": "PropertyValue", "propertyID": "DOI", "value": CITATION["doi"],
                        "url": CITATION["doi_url"]},
         "sameAs": [CITATION["doi_url"], CITATION["zenodo_url"]],
         "citation": CITATION["apa"],
         "publisher": {"@id": f"{PUBLIC_URL}/#organization"},
         "offers": {"@type": "Offer", "price": "0", "priceCurrency": "BDT",
                    "description": "Free simulation time every month for every account"}},
    ]
    return json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False)


templates.env.globals["site_jsonld"] = site_jsonld()

# Crawlers that answer questions in AI tools. Named so it is plain that they are welcome on
# the public pages; they get exactly the same rules as everyone else.
AI_CRAWLERS = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot", "Claude-User",
               "PerplexityBot", "Perplexity-User", "Google-Extended", "Applebot", "Applebot-Extended",
               "Bingbot", "Googlebot", "DuckDuckBot", "CCBot", "meta-externalagent"]

# IndexNow lets Bing (which ChatGPT and Copilot search through), Yandex, Naver and Seznam hear
# about new pages straight away. The key is public by design: it only proves we own the site.
INDEXNOW_KEY = "772f898c9a9cfc0248e0d06bb4e68071"


@app.get("/robots.txt")
def robots():
    rules = ("Allow: /\n"
             "Disallow: /jobs\n"
             "Disallow: /s/\n"
             "Disallow: /admin\n"
             "Disallow: /account\n"
             "Disallow: /projects\n"
             "Disallow: /api/\n"
             "Disallow: /setup\n"
             "Disallow: /login\n"
             "Disallow: /signup\n"
             "Disallow: /forgot\n"
             "Disallow: /reset\n"
             "Disallow: /verify\n")
    body = ("# MD Lab (MD Lab BD, Molecular Dynamics Laboratory). Search engines and AI assistants\n"
            "# are welcome on every public page. A plain-text summary for AI tools: /llms.txt\n"
            "User-agent: *\n" + rules + "\n" +
            "".join(f"User-agent: {a}\n" for a in AI_CRAWLERS) + rules +
            f"\nSitemap: {PUBLIC_URL}/sitemap.xml\n")
    return Response(body, media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap():
    today = now().date().isoformat()
    urls = "".join(
        f"<url><loc>{PUBLIC_URL}{path}</loc><lastmod>{today}</lastmod>"
        f"<changefreq>weekly</changefreq><priority>{'1.0' if path == '/' else '0.7'}</priority></url>"
        for path in PUBLIC_PAGES)
    body = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + urls + "</urlset>")
    return Response(body, media_type="application/xml")


@app.get(f"/{INDEXNOW_KEY}.txt")
def indexnow_key():
    return Response(INDEXNOW_KEY, media_type="text/plain")


def llms_text(full: bool = False) -> str:
    """A plain-text description of MD Lab for AI assistants (the llms.txt convention).
    Numbers come from the live settings, so the text never promises more than the site gives."""
    try:
        st = settings()
    except Exception:
        st = dict(DEFAULT_SETTINGS)
    try:
        eng = engine_availability()
    except Exception:
        eng = {}

    def g(key, default=""):
        v = st.get(key, default)
        try:
            return f"{float(v):g}"
        except (TypeError, ValueError):
            return str(v)

    gmx = bool(eng.get("gromacs", {}).get("offered"))
    engines = "OpenMM or GROMACS" if gmx else "OpenMM (GROMACS is built in and is offered whenever a GROMACS GPU machine is connected)"
    u = PUBLIC_URL
    lines = [
        "# MD Lab (MD Lab BD): Molecular Dynamics Laboratory",
        "",
        f"> {SITE_SUMMARY}",
        "",
        f"Website: {u}/",
        "Also known as: MD Lab, MD Lab BD, MDLabBD, mdlabbd, Molecular Dynamics Laboratory.",
        "Founder and developer: Alomgir Hossain (University of Rajshahi, Bangladesh), co-founder and trainer "
        "of the Computational Biosciences and Chemistry Research Organization (CBC RO). "
        f"Personal website: {FOUNDER_LINKS[0]}",
        f"Contact: {CONTACT['email']}",
        "Languages: English, with a full guide in Bengali.",
        "",
        "## What MD Lab does",
        "",
        "- Runs molecular dynamics (MD) simulations in the browser: no installation, no cluster, no GPU of your own.",
        f"- Engines: {engines}, on a cloud GPU.",
        "- Systems: a protein in water, or a docked protein-ligand complex.",
        "- Input: a PDB ID or a file (PDB, mmCIF/CIF, PQR, GRO, PDBQT); ligands as SDF, MOL, MOL2, PDBQT or PDB, with an optional SMILES.",
        "- Force fields: AMBER ff14SB, ff19SB or CHARMM36 for the protein; OpenFF 2.1 (Sage) or GAFF2 with AM1-BCC charges for ligands (ACPYPE for GROMACS).",
        "- Protocol: PDBFixer preparation, solvation with NaCl, minimization, NVT and NPT equilibration with restraints, then free production (2 fs, or 4 fs with hydrogen mass repartitioning).",
        "- Automatic analysis (20+): RMSD, RMSF, radius of gyration, SASA, hydrogen bonds, convergence check, 2D RMSD, clustering, PCA, free energy landscape, DCCM, DSSP secondary structure, contact map, energy, temperature, density and box volume.",
        "- For complexes: ligand RMSD, ligand distance, binding residues, ligand hydrogen bonds and SASA, interaction fingerprint, MM-GBSA binding free energy and per-residue energy.",
        "- Results: an interactive 3D viewer, figures at 300 dpi (PNG, JPG, TIFF, PDF, SVG, EPS), data tables (CSV, TSV, Excel, XVG), structures, the trajectory (XTC), a PDF report and the input files to repeat the run.",
        "- Compare page: plot the same analysis for several runs, with replicate mean and standard deviation, smoothing and publication-ready downloads.",
        "- Share a finished run with a private link.",
        "- Every finished run has a methods paragraph with its own settings and a methods.txt download.",
        "",
        "## Price",
        "",
        f"- Free: every account gets {g('free_monthly_ns', '25')} ns of simulation every month, with free runs of up to {g('free_job_max_ns', '25')} ns.",
        (f"- More time: {g('pack_price_bdt', '1000')} BDT per {g('pack_ns', '100')} ns pack, paid by "
         + ("card or mobile banking" if payment_config()["sslcommerz"] else "bKash, Nagad or Rocket (Send Money)")
         + " in Bangladesh." if PAID_OPEN else
         f"- More time: paid packs of {g('pack_ns', '100')} ns are coming soon."),
        "- Built for students and researchers, especially in Bangladesh and other places where GPU time is hard to get.",
        "",
        "## Main pages",
        "",
        f"- [Home]({u}/): what MD Lab is and how to start",
        f"- [Guide and documentation]({u}/help): how to submit a run, how MD, OpenMM and GROMACS work, and what every analysis means",
        f"- [Bengali guide]({u}/help/bn): the guide in Bengali",
        f"- [Methods]({u}/methods): every simulation setting of both engines, software versions, a methods paragraph to copy and the references to cite",
        f"- [Sample results]({u}/samples): every figure and table from a real run",
        f"- [Pricing]({u}/pricing): free tier and access packs",
        f"- [About]({u}/about): why MD Lab exists and who built it",
        f"- [Research publications]({u}/publications): work done with MD Lab",
        f"- [Support]({u}/support): help and contact",
        "",
        "## Running MD online, by topic",
        "",
    ] + [f"- [{name}]({u}{href}): {desc}" for href, name, desc in SEO.TOOL_LINKS] + [
        "",
        "## How to cite",
        "",
        CITATION["apa"],
        f"DOI: {CITATION['doi']} (Zenodo record: {CITATION['zenodo_url']})",
        "Please also cite the engine (OpenMM or GROMACS) and the analysis tools (MDTraj, DSSP).",
    ]
    if full:
        lines += [
            "",
            "## How to run a simulation",
            "",
            "1. Create a free account with your name and email, and confirm the email.",
            "2. Upload the protein (or give a PDB ID). For a complex, upload the receptor and the docked ligand pose from the same docking run.",
            "3. Choose the engine, the system type and the force fields.",
            "4. Set the production time, temperature (default 300 K), pressure (1 bar), salt (0.15 M NaCl) and box padding (1.0 nm).",
            "5. Submit. The job page shows the stage, progress, speed in ns/day and the live log.",
            "6. Download the figures, data, trajectory and PDF report when it finishes.",
            "",
            "## Frequently asked",
            "",
            "- Is MD Lab free? Yes, every account gets free simulation time each month. Longer runs use paid packs.",
            "- Do I need to install anything? No. Everything runs on MD Lab's GPU machines; you only need a browser.",
            "- Which engine should I use? Both give the same protocol, figures and report. GROMACS also returns its own .tpr, .top, .mdp and .log files.",
            "- Is my data private? Jobs are visible only to their owner unless the owner makes a share link.",
            "- Is there a Bengali guide? Yes, at /help/bn, and a video tutorial on the home page and in the guides.",
        ]
    return "\n".join(lines) + "\n"


@app.get("/llms.txt")
def llms_txt():
    return Response(llms_text(), media_type="text/plain; charset=utf-8")


@app.get("/llms-full.txt")
def llms_full_txt():
    return Response(llms_text(full=True), media_type="text/plain; charset=utf-8")


@app.get("/signup", response_class=HTMLResponse)
def signup_form(request: Request):
    return render(request, "auth.html", mode="signup")


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def verification_required(st=None) -> bool:
    """Whether a confirmed address is needed before the first run. "auto" = yes once mail works."""
    v = ((st or settings()).get("require_verified_email") or "auto").strip().lower()
    return mail_enabled() if v == "auto" else v in ("1", "true", "yes")


def needs_verification(user, st=None) -> bool:
    return bool(user) and not user["email_verified"] and verification_required(st)


def send_verify_mail(uid: int, email: str, name: str = "") -> bool:
    """Send the address-confirmation link. Safe to call when email is off: it just does nothing."""
    if not mail_enabled():
        return False
    link = f"{PUBLIC_URL}/verify?token={make_token(uid, 'verify', 72)}"
    hello = f"Hello {name.split()[0]}," if name.strip() else "Hello,"
    text = (f"{hello}\n\nConfirm your email address for MD Lab by opening this link:\n{link}\n\n"
            "The link works for 3 days. If you did not create an MD Lab account, ignore this message.\n")
    html = mail_page("Confirm your email address",
                     [hello, "One click and your MD Lab account is ready to run simulations.",
                      "The link works for 3 days. If you did not create the account, ignore this message."],
                     ("Confirm my email", link))
    ok, _ = send_mail(email, "Confirm your MD Lab email address", text, html)
    return ok


@app.post("/signup")
def signup(request: Request, csrf: str = Form(""), email: str = Form(...), name: str = Form(...),
           institution: str = Form(""), password: str = Form(...)):
    check_csrf(request, csrf)
    if settings().get("registration_open") != "1":
        return render(request, "auth.html", mode="signup", error="Registration is closed right now.")
    email = email.strip().lower()
    if not EMAIL_RE.fullmatch(email) or len(password) < 8:
        return render(request, "auth.html", mode="signup", error="Use a valid email and a password of 8+ characters.")
    if not rate_ok("signup", _client_hash(request), 5, 60):
        return render(request, "auth.html", mode="signup",
                      error="Several accounts have been created from this connection in the last hour. "
                            "Please try again later, or write to " + CONTACT["email"] + ".")
    verified = 0 if mail_enabled() else 1
    try:
        with db() as c:
            uid = c.execute("INSERT INTO users(email,name,institution,pw_hash,created_at,last_login,email_verified) "
                            "VALUES(?,?,?,?,?,?,?) RETURNING id",
                            (email, name.strip()[:80], institution.strip()[:120], hash_pw(password), iso(),
                             iso(), verified)).fetchone()[0]
    except IntegrityErrors:
        return render(request, "auth.html", mode="signup", error="An account with this email already exists.")
    if not verified:
        send_verify_mail(uid, email, name)
    resp = RedirectResponse("/dashboard", status_code=303)
    set_session(resp, {"uid": uid, "csrf": secrets.token_urlsafe(16)})
    return resp


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/dashboard"):
    return render(request, "auth.html", mode="login", next=next)


LOGIN_BLOCKED = ("Too many login attempts. Please wait 15 minutes and try again, "
                 "or reset your password with the link below.")


@app.post("/login")
def login(request: Request, csrf: str = Form(""), email: str = Form(""), password: str = Form(""),
          next: str = Form("/dashboard")):
    check_csrf(request, csrf)
    email = email.strip().lower()
    ip = _client_hash(request)
    # Only failures are counted, so normal use is never slowed down.
    if rate_count("login_ip", ip, 15) >= 12 or rate_count("login_email", email, 15) >= 6:
        return render(request, "auth.html", mode="login", next=next, error=LOGIN_BLOCKED)
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not u or not check_pw(password, u["pw_hash"]):
            rate_hit("login_ip", ip)
            rate_hit("login_email", email)
            return render(request, "auth.html", mode="login", next=next, error="Wrong email or password.")
        if u["is_banned"]:
            return render(request, "auth.html", mode="login", next=next, error="This account is disabled.")
        c.execute("UPDATE users SET last_login=? WHERE id=?", (iso(), u["id"]))
    dest = next if next.startswith("/") and not next.startswith("//") else "/dashboard"
    resp = RedirectResponse(dest, status_code=303)
    set_session(resp, {"uid": u["id"], "csrf": secrets.token_urlsafe(16)})
    return resp


# ----------------------------------------------------------------------------
# Forgotten password and email confirmation (both need a mail provider; without one
# the pages say so and point at the contact address instead of failing silently)
# ----------------------------------------------------------------------------
RESET_SENT = ("If an account uses that address, a link to set a new password is on its way. "
              "The link works for one hour. Check the spam folder too.")


@app.get("/forgot", response_class=HTMLResponse)
def forgot_form(request: Request):
    return render(request, "auth.html", mode="forgot", mail_on=mail_enabled())


@app.post("/forgot")
def forgot(request: Request, csrf: str = Form(""), email: str = Form("")):
    check_csrf(request, csrf)
    email = email.strip().lower()
    if not mail_enabled():
        return render(request, "auth.html", mode="forgot", mail_on=False,
                      error="Password reset by email is not switched on yet. Please write to "
                            + CONTACT["email"] + " from the address on your account.")
    if not EMAIL_RE.fullmatch(email):
        return render(request, "auth.html", mode="forgot", mail_on=True, error="Please give a valid email address.")
    # Same answer either way, so the page cannot be used to find out who has an account.
    if rate_ok("forgot_ip", _client_hash(request), 5, 60) and rate_ok("forgot_email", email, 3, 60):
        with db() as c:
            u = c.execute("SELECT id, name FROM users WHERE email=? AND COALESCE(is_banned,0)=0", (email,)).fetchone()
        if u:
            link = f"{PUBLIC_URL}/reset?token={make_token(u['id'], 'reset', 1)}"
            text = ("Someone asked to set a new password for your MD Lab account.\n\n"
                    f"Open this link within one hour to choose a new one:\n{link}\n\n"
                    "If it was not you, nothing has changed and you can ignore this message.\n")
            send_mail(email, "Set a new MD Lab password", text,
                      mail_page("Set a new password",
                                ["Someone asked to set a new password for your MD Lab account.",
                                 "The link works for one hour.",
                                 "If it was not you, nothing has changed and you can ignore this message."],
                                ("Choose a new password", link)))
    return render(request, "auth.html", mode="forgot", mail_on=True, sent=RESET_SENT)


@app.get("/reset", response_class=HTMLResponse)
def reset_form(request: Request, token: str = ""):
    return render(request, "auth.html", mode="reset", token=token)


@app.post("/reset")
def reset(request: Request, csrf: str = Form(""), token: str = Form(""), password: str = Form(""),
          confirm: str = Form("")):
    check_csrf(request, csrf)
    if len(password) < 8:
        return render(request, "auth.html", mode="reset", token=token,
                      error="The new password needs at least 8 characters.")
    if password != confirm:
        return render(request, "auth.html", mode="reset", token=token, error="The two passwords are different.")
    uid = use_token(token, "reset")
    if not uid:
        return render(request, "auth.html", mode="reset", token="",
                      error="This link has expired or has already been used. Please ask for a new one.")
    with db(write=True) as c:
        c.execute("UPDATE users SET pw_hash=?, email_verified=1 WHERE id=?", (hash_pw(password), uid))
    resp = RedirectResponse("/dashboard", status_code=303)
    set_session(resp, {"uid": uid, "csrf": secrets.token_urlsafe(16)})
    return resp


@app.get("/verify", response_class=HTMLResponse)
def verify_email(request: Request, token: str = ""):
    uid = use_token(token, "verify")
    if not uid:
        return render(request, "message.html", title="Link expired",
                      message="This confirmation link has expired or has already been used. "
                              "Log in and ask for a new one from your dashboard.")
    with db(write=True) as c:
        c.execute("UPDATE users SET email_verified=1 WHERE id=?", (uid,))
    resp = render(request, "message.html", title="Email confirmed",
                  message="Thank you. Your address is confirmed, so you can submit simulations now.")
    if not session(request).get("uid"):
        set_session(resp, {"uid": uid, "csrf": secrets.token_urlsafe(16)})
    return resp


@app.post("/verify/resend")
def verify_resend(request: Request, csrf: str = Form("")):
    u = require_user(request)
    check_csrf(request, csrf)
    if not rate_ok("verify_resend", str(u["id"]), 3, 60):
        return render(request, "message.html", title="Please wait",
                      message="Three confirmation emails have gone out in the last hour. "
                              "Please look in the spam folder before asking for another.")
    sent = send_verify_mail(u["id"], u["email"], u["name"] or "")
    return render(request, "message.html", title="Confirmation email sent" if sent else "Email is not switched on",
                  message=(f"A new link is on its way to {u['email']}. It works for 3 days."
                           if sent else "Email sending is not configured yet, so nothing was sent. "
                                        "Please write to " + CONTACT["email"] + "."))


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
                  engines=engine_availability(), form={"name": "my-simulation", "project_id": project})


def _num(v, lo, hi, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if not (lo <= x <= hi):
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return x


RCSB_MAX_BYTES = 30 * 1024 * 1024


def fetch_rcsb(pdb_id: str) -> bytes:
    """One entry from RCSB, with a size cap so a huge entry cannot fill the server's memory."""
    url = f"https://files.rcsb.org/download/{pdb_id.upper()}.pdb"
    req = urllib.request.Request(url, headers={"User-Agent": "MD-Lab/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(RCSB_MAX_BYTES + 1)
    if len(data) > RCSB_MAX_BYTES:
        raise ValueError("That PDB entry is larger than this server accepts.")
    if len(data) < 200:
        raise ValueError("RCSB returned an empty file for this ID.")
    return data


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
                 save_ps: str = Form("10"), seed: str = Form("0"), ph: str = Form("7.0"),
                 protonation: str = Form("ph"), project_id: str = Form("")):
    u = require_user(request)
    check_csrf(request, csrf)
    st = settings()
    q = quota_info(u["id"])
    with db() as c:
        projects = c.execute("SELECT id, name FROM projects WHERE user_id=? AND status!='archived' ORDER BY updated_at DESC",
                             (u["id"],)).fetchall()
    pid = int(project_id) if project_id.isdigit() and any(r["id"] == int(project_id) for r in projects) else None
    max_mb = upload_cap_mb(st)
    max_bytes = int(max_mb * 1024 * 1024)

    def fail(msg):
        return render(request, "submit.html", choices=FORM_CHOICES, quota=q, error=msg, form=locals_form,
                      projects=projects, engines=engine_availability())

    locals_form = {"name": name, "pdb_id": pdb_id, "prod_ns": prod_ns, "system_type": system_type,
                   "ligand_smiles": ligand_smiles[:400], "project_id": str(pid or "")}
    try:
        if system_type not in ("protein", "protein_ligand"):
            raise ValueError("Unknown system type")
        if engine not in ("openmm", "gromacs"):
            raise ValueError("Unknown engine")
        if not engine_availability().get(engine, {}).get("offered"):
            raise ValueError(f"{dict(FORM_CHOICES['engine'])[engine]} is not available yet: no "
                             f"{dict(FORM_CHOICES['engine'])[engine]} machine is connected, so this run would wait "
                             f"in the queue for nothing. Please choose "
                             f"{'OpenMM' if engine == 'gromacs' else 'GROMACS'} instead.")
        if engine == "gromacs":
            if gmx_forcefield not in GMX_WATER_OK or gmx_water not in GMX_WATER_OK[gmx_forcefield]:
                raise ValueError("This water model is not available with the chosen GROMACS force field")
            if system_type == "protein_ligand":
                if gmx_forcefield not in GMX_LIGAND_FF:
                    raise ValueError("GROMACS protein-ligand runs use GAFF2 for the ligand, which pairs with an AMBER "
                                     "protein force field. Choose AMBER99SB-ILDN or AMBER03, or use OpenMM.")
                if not engine_availability().get("gromacs", {}).get("ligand"):
                    raise ValueError("The connected GROMACS machine can't set up ligands yet, so this run would wait "
                                     "in the queue for nothing. Choose a protein-only run or OpenMM.")
                ligand_ff = "gaff-2.11"  # GROMACS ligands are parametrised with GAFF2 + AM1-BCC (ACPYPE)
            forcefield, water = gmx_forcefield, gmx_water
        elif forcefield not in WATER_OK or water not in WATER_OK[forcefield]:
            raise ValueError("This water model is not available with the chosen force field")
        if ligand_ff not in dict(FORM_CHOICES["ligand_ff"]):
            raise ValueError("Unknown ligand force field")
        if protonation not in dict(FORM_CHOICES["protonation"]):
            raise ValueError("Unknown protonation choice")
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
            "protonation": protonation,
            "max_atoms": int(st["max_atoms"]),
        }
    except ValueError as e:
        return fail(str(e))
    if needs_verification(u, st):
        return fail("Please confirm your email address first. The confirmation link was sent to "
                    f"{u['email']}; you can ask for a new one from your dashboard.")
    per_hour = int(_setting_num(st, "max_jobs_per_hour", 6)) or 6
    if not rate_ok("submit", str(u["id"]), per_hour, 60):
        return fail(f"You have submitted {per_hour} simulations in the last hour, which is the limit for one "
                    "account. Please try again later.")
    store = storage_state()
    if store["full"]:
        return fail("Result storage is full right now, so new runs are paused for a short while. "
                    f"Please try again later, or write to {CONTACT['email']}.")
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

    findings, _ = run_input_checks(inputs_for_check(inputs), system_type, engine, params["padding_nm"],
                                   params["max_atoms"], ligand_smiles)
    if any(f["level"] == "block" for f in findings):
        return fail(IC.block_message(findings))
    notes = [{k: f[k] for k in ("level", "title", "detail", "fix")} for f in findings if f["level"] == "warn"]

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
                  "engine,billing,charged_ns,project_id,input_notes) VALUES(?,?,?,?,?,'queued','queued',?,?,?,?,?,?,?,?)",
                  (jid, u["id"], clean_name, system_type, json.dumps(params), iso(), params["prod_ns"], iso(),
                   engine, billing, charge, pid, json.dumps(notes) if notes else None))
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


def inputs_for_check(inputs: dict) -> dict:
    """{'protein.pdb': bytes, 'ligand.sdf': bytes} -> {'protein': (bytes, '.pdb'), 'ligand': (bytes, '.sdf')}"""
    out = {}
    for fn, data in inputs.items():
        stem, ext = os.path.splitext(fn)
        if stem in ("protein", "ligand"):
            out[stem] = (data, ext)
    return out


def run_input_checks(files: dict, system_type: str, engine: str, padding_nm, max_atoms, smiles: str = ""):
    """The checks in input_checks.py on one submission -> (findings, {'protein': info, 'ligand': info}).
    A bug in a check must never stop a run, so any exception means "no findings"."""
    findings, infos = [], {}
    try:
        heavy = None
        if "protein" in files:
            data, ext = files["protein"]
            f, info, heavy = IC.check_protein(data, ext, engine=engine, padding_nm=float(padding_nm or 1.0),
                                              max_atoms=int(max_atoms or 250000), system_type=system_type)
            findings += [dict(x, part="protein") for x in f]
            infos["protein"] = info
        if system_type == "protein_ligand" and "ligand" in files:
            data, ext = files["ligand"]
            f, info = IC.check_ligand(data, ext, smiles=smiles or "", engine=engine, protein_heavy=heavy)
            findings += [dict(x, part="ligand") for x in f]
            infos["ligand"] = info
    except Exception:
        return [], {}
    order = {"block": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: order.get(f["level"], 3))
    return findings, infos


_RCSB_CACHE: dict = {}


@app.post("/api/check-input")
async def api_check_input(request: Request, csrf: str = Form(""), system_type: str = Form("protein"),
                          engine: str = Form("openmm"), pdb_id: str = Form(""), ligand_smiles: str = Form(""),
                          padding_nm: str = Form("1.0"), protein_file: UploadFile | None = File(None),
                          ligand_file: UploadFile | None = File(None)):
    """The Submit page sends the chosen files here as soon as they are picked, and shows what comes back."""
    u = require_user(request)
    check_csrf(request, csrf)
    if not rate_ok("check_input", str(u["id"]), 120, 60):
        return JSONResponse({"error": "Too many checks in a short time. Please wait a minute."}, status_code=429)
    st = settings()
    max_bytes = int(upload_cap_mb(st) * 1024 * 1024)
    files, pre = {}, []

    def block(part, title, detail="", fix=""):
        pre.append({"level": "block", "code": "file", "title": title, "detail": detail, "fix": fix, "part": part})
    if protein_file is not None and protein_file.filename:
        data = await protein_file.read(max_bytes + 1)
        ext = os.path.splitext(protein_file.filename.lower())[1]
        if len(data) > max_bytes:
            block("protein", "The protein file is too large", f"The limit is {upload_cap_mb(st):g} MB.")
        elif ext not in PROTEIN_EXTS:
            block("protein", "This protein file type is not accepted", "Use PDB, ENT, mmCIF/CIF, PQR, GRO or PDBQT.")
        else:
            problem = check_structure(data, ext)
            if problem:
                block("protein", problem)
            else:
                files["protein"] = (data, {".ent": ".pdb", ".mmcif": ".cif"}.get(ext, ext))
    elif re.fullmatch(r"[0-9][A-Za-z0-9]{3}", pdb_id.strip()):
        pid = pdb_id.strip().upper()
        data = _RCSB_CACHE.get(pid)
        if data is None:
            try:
                data = fetch_rcsb(pid)
                if len(_RCSB_CACHE) > 20:
                    _RCSB_CACHE.clear()
                _RCSB_CACHE[pid] = data
            except Exception:
                data = None
        if data is None:
            block("protein", f"PDB entry {pid} could not be downloaded",
                  "It may not exist, or it is only available as mmCIF (very large entries).",
                  "Check the ID, or download the file from rcsb.org and upload it.")
        else:
            files["protein"] = (data, ".pdb")
    if system_type == "protein_ligand" and ligand_file is not None and ligand_file.filename:
        data = await ligand_file.read(max_bytes + 1)
        ext = os.path.splitext(ligand_file.filename.lower())[1]
        if len(data) > max_bytes:
            block("ligand", "The ligand file is too large")
        elif ext not in LIGAND_EXTS:
            block("ligand", "This ligand file type is not accepted", "Use SDF, MOL, MOL2, PDBQT or PDB.")
        else:
            problem = check_structure(data, ext)
            if problem:
                block("ligand", problem)
            elif ext == ".pdbqt" and not ligand_smiles.strip():
                block("ligand", "A PDBQT ligand needs its SMILES",
                      "PDBQT keeps only polar hydrogens and no double bonds, so the molecule cannot be rebuilt "
                      "from it alone.", "Paste the ligand's SMILES (from PubChem or your docking input).")
                files["ligand"] = (data, ext)
            else:
                files["ligand"] = (data, ext)
    if engine not in ("openmm", "gromacs"):
        engine = "openmm"
    findings, infos = run_input_checks(files, system_type if system_type in ("protein", "protein_ligand") else "protein",
                                       engine, _num_or(padding_nm, 1.0), _setting_num(st, "max_atoms", 250000),
                                       ligand_smiles[:400])
    findings = pre + findings
    return {"findings": findings, "worst": IC.worst(findings), "info": infos,
            "checked": sorted(files)}


def _num_or(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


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


def job_view(j, base: str):
    """Everything job.html needs, for the owner's page and for a shared link alike."""
    jid = j["id"]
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
    failure = FR.explain(j["error"], j["log_tail"], j["engine"] or "openmm") if j["status"] == "failed" else None
    try:
        input_notes = json.loads(j["input_notes"] or "[]")
    except (KeyError, IndexError, TypeError, ValueError):
        input_notes = []
    return dict(job=j, params=json.loads(j["params"]), files=files, methods=job_methods(j, summary, files),
                failure=failure, input_notes=input_notes,
                figures=figure_downloads(figures, files), groups=groups, summary=summary, queue_pos=pos,
                structures=structures, image_formats=IMAGE_FORMATS, data_formats=DATA_FORMATS,
                base=base, engines=engine_availability())


@app.get("/jobs/{jid}", response_class=HTMLResponse)
def job_page(request: Request, jid: str, err: str = "", msg: str = ""):
    u, j = get_job(request, jid)
    return render(request, "job.html", shared=False, err=err[:300], msg=msg[:300],
                  **job_view(j, f"/jobs/{jid}"))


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


@app.post("/jobs/{jid}/delete-files")
def job_delete_files(request: Request, jid: str, csrf: str = Form("")):
    """Delete a finished run's input files and results now, before the automatic clean-up.

    The short run record stays (name, length, dates) so history and monthly limits stay right,
    and any share link stops working."""
    u, j = get_job(request, jid)
    check_csrf(request, csrf)
    if j["status"] not in ("done", "failed", "cancelled"):
        return RedirectResponse(f"/jobs/{jid}?err=" + urllib.parse.quote(
            "A run can be deleted once it has finished or been cancelled."), status_code=303)
    fdelete(f"jobs/{jid}")
    with db(write=True) as c:
        c.execute("UPDATE jobs SET results_deleted=1, trimmed=1, result_mb=0, share_token=NULL, deleted_by_owner=? "
                  "WHERE id=?", (1 if j["user_id"] == u["id"] else 0, jid))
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


def results_zip(jid: str) -> bytes:
    names = flist(f"jobs/{jid}/results")
    if not names:
        raise HTTPException(404)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nm in names:
            z.writestr(f"mdlab_{jid}/{nm}", fget(f"jobs/{jid}/results/{nm}") or b"")
    return buf.getvalue()


def methods_txt_response(j):
    files = flist(f"jobs/{j['id']}/results")
    summary = {}
    if "summary.json" in files:
        try:
            summary = json.loads(fget(f"jobs/{j['id']}/results/summary.json") or b"{}")
        except Exception:
            summary = {}
    m = job_methods(j, summary, files)
    if not m:
        raise HTTPException(404)
    return send_bytes(methods_txt(j, m).encode("utf-8"), f"mdlab_{j['id']}_methods.txt")


@app.get("/jobs/{jid}/methods.txt")
def job_methods_txt(request: Request, jid: str):
    _, j = get_job(request, jid)
    return methods_txt_response(j)


@app.get("/jobs/{jid}/download")
def job_zip(request: Request, jid: str):
    get_job(request, jid)
    return send_bytes(results_zip(jid), f"mdlab_{jid}.zip")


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
    "mmgbsa": ("mmgbsa", "MM-GBSA"), "convergence": ("convergence", "convergence"),
    "interactions": ("interactions", "the interaction fingerprint"),
    "residue_energy": ("residue-energy", "per-residue energies"),
}


def figure_downloads(figures, names):
    """Adds image and data download choices to each figure, based on the files that exist."""
    names = set(names)
    out = []
    for f in figures:
        stem = f["file"].rsplit(".", 1)[0]
        imgs = [(k, lab) for k, lab in IMAGE_FORMATS
                if (k in ("png", "jpg", "tiff", "eps") and f["file"] in names) or f"{stem}.{k}" in names]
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


EPS_MAX_SIDE = 1600   # an EPS holds the image uncompressed, so cap it to keep the download sane


def png_to(raw: bytes, fmt: str) -> bytes:
    """Make a JPG, TIFF or EPS from the stored 300 dpi PNG, so those copies need no storage."""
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
    elif fmt == "eps":
        if max(im.size) > EPS_MAX_SIDE:
            scale = EPS_MAX_SIDE / max(im.size)
            im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
        im.save(buf, "EPS")
    else:
        im.save(buf, "TIFF", compression="tiff_lzw", dpi=dpi)
    return buf.getvalue()


def export_one(get, stem: str, fmt: str, title: str = ""):
    """get(name) -> bytes or None. Returns (bytes, filename) or raises HTTPException."""
    if fmt not in EXPORT_FMTS or not SAFE_NAME.match(stem):
        raise HTTPException(404)
    if fmt in ("png", "pdf", "svg", "csv"):
        data = get(f"{stem}.{fmt}")
    elif fmt in ("jpg", "tiff", "eps"):
        data = get(f"{stem}.{fmt}") if fmt == "eps" else None   # older runs still have a stored EPS
        if data is None:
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


def job_export_bytes(jid: str, fname: str):
    stem, fmt = _split_export(fname)
    titles = {f["file"].rsplit(".", 1)[0]: f.get("title", "") for f in _job_figures(jid, set(flist(f"jobs/{jid}/results")))}
    return export_one(lambda n: fget(f"jobs/{jid}/results/{n}"), stem, fmt, titles.get(stem, ""))


def job_export_all_bytes(jid: str, fmt: str):
    fmt = fmt.lower().removesuffix(".zip")
    if fmt not in EXPORT_FMTS:
        raise HTTPException(404)
    files = set(flist(f"jobs/{jid}/results"))
    data = export_zip(lambda n: fget(f"jobs/{jid}/results/{n}"), _job_figures(jid, files), fmt, f"mdlab_{jid}_{fmt}")
    return data, f"mdlab_{jid}_{fmt}.zip"


@app.get("/jobs/{jid}/export/{fname}")
def job_export(request: Request, jid: str, fname: str):
    get_job(request, jid)
    data, name = job_export_bytes(jid, fname)
    return send_bytes(data, name)


@app.get("/jobs/{jid}/export-all/{fmt}")
def job_export_all(request: Request, jid: str, fmt: str):
    get_job(request, jid)
    data, name = job_export_all_bytes(jid, fmt)
    return send_bytes(data, name)


# ----------------------------------------------------------------------------
# Read-only share links: /s/{token} shows one finished run to anyone with the link
# ----------------------------------------------------------------------------
@app.post("/jobs/{jid}/share")
def job_share(request: Request, jid: str, csrf: str = Form("")):
    u, j = get_job(request, jid)
    check_csrf(request, csrf)
    with db(write=True) as c:
        if j["share_token"]:
            c.execute("UPDATE jobs SET share_token=NULL WHERE id=?", (jid,))
        elif j["results_deleted"]:
            return RedirectResponse(f"/jobs/{jid}?err=" + urllib.parse.quote(
                "The files of this run were deleted, so it cannot be shared."), status_code=303)
        else:
            c.execute("UPDATE jobs SET share_token=? WHERE id=?", (secrets.token_urlsafe(12), jid))
    return RedirectResponse(f"/jobs/{jid}#share", status_code=303)


@app.post("/jobs/{jid}/rerun")
def job_rerun(request: Request, jid: str, csrf: str = Form("")):
    """Run the same system again with a new random seed.

    Replicates are how you tell a real effect from one trajectory's luck, so everything is copied
    except the seed: the same input files, force field, water, box, length and save interval."""
    u, j = get_job(request, jid)
    check_csrf(request, csrf)

    def back(msg):
        return RedirectResponse(f"/jobs/{jid}?err=" + urllib.parse.quote(msg), status_code=303)

    params = json.loads(j["params"] or "{}")
    if not params:
        return back("This run has no stored settings, so it cannot be repeated.")
    inputs = flist(f"jobs/{jid}/input")
    if not inputs:
        return back("The input files for this run are no longer stored, so it cannot be repeated.")
    st = settings()
    q = quota_info(u["id"])
    if q["active"] >= q["max_active"]:
        return back(f"You already have {q['active']} job(s) waiting or running. Please wait for one to finish.")
    per_hour = int(_setting_num(st, "max_jobs_per_hour", 6)) or 6
    if not rate_ok("submit", str(u["id"]), per_hour, 60):
        return back(f"You have submitted {per_hour} simulations in the last hour, which is the limit for one "
                    "account. Please try again later.")
    if storage_state()["full"]:
        return back("Result storage is full right now, so new runs are paused for a short while.")
    prod_ns = float(params.get("prod_ns") or j["prod_ns"] or 0)
    if q["used_ns"] + prod_ns > q["monthly_ns"]:
        return back(f"This run would pass the monthly safety limit of {q['monthly_ns']:g} ns per account "
                    f"(used {q['used_ns']:g} ns this month).")
    try:
        billing, charge = billing_for(q, prod_ns)
    except ValueError as e:
        return back(str(e))

    params["seed"] = secrets.randbelow(2**31 - 2) + 1
    new_id = uuid.uuid4().hex[:12]
    for fname in inputs:
        data = fget(f"jobs/{jid}/input/{fname}")
        if data is None:
            fdelete(f"jobs/{new_id}")
            return back("One of the input files could not be read, so the run was not repeated.")
        fput(f"jobs/{new_id}/input/{fname}", data)
    stem = re.sub(r"\s*\(seed \d+\)$", "", j["name"] or "simulation")[:48]
    with db(write=True) as c:
        if billing == "paid":
            cur = c.execute("UPDATE users SET credit_ns=credit_ns-? WHERE id=? AND credit_ns>=?",
                            (charge, u["id"], charge - 1e-9))
            if cur.rowcount != 1:
                fdelete(f"jobs/{new_id}")
                return back("Your paid balance changed. Please check the Billing page and try again.")
        c.execute("INSERT INTO jobs(id,user_id,name,system_type,params,status,stage,created_at,prod_ns,last_update,"
                  "engine,billing,charged_ns,project_id) VALUES(?,?,?,?,?,'queued','queued',?,?,?,?,?,?,?)",
                  (new_id, u["id"], f"{stem} (seed {params['seed'] % 100000})", j["system_type"],
                   json.dumps(params), iso(), prod_ns, iso(), j["engine"] or "openmm", billing, charge,
                   j["project_id"]))
        if j["project_id"]:
            c.execute("UPDATE projects SET updated_at=? WHERE id=?", (iso(), j["project_id"]))
    return RedirectResponse(f"/jobs/{new_id}", status_code=303)


def shared_job(token: str):
    if not token or len(token) > 80 or not re.fullmatch(r"[\w\-]+", token):
        raise HTTPException(404)
    with db() as c:
        j = c.execute("SELECT * FROM jobs WHERE share_token=?", (token,)).fetchone()
    if not j or j["results_deleted"]:  # a share link ends when the run's files are deleted
        raise HTTPException(404)
    return j


@app.get("/s/{token}", response_class=HTMLResponse)
def shared_page(request: Request, token: str):
    j = shared_job(token)
    return render(request, "job.html", shared=True, **job_view(j, f"/s/{token}"))


@app.get("/s/{token}/files/{fname}")
def shared_file(token: str, fname: str):
    j = shared_job(token)
    if not SAFE_NAME.match(fname):
        raise HTTPException(404)
    data = fget(f"jobs/{j['id']}/results/{fname}")
    if data is None:
        raise HTTPException(404)
    return send_bytes(data, fname, download=not fname.endswith((".png", ".pdf")))


@app.get("/s/{token}/methods.txt")
def shared_methods_txt(token: str):
    return methods_txt_response(shared_job(token))


@app.get("/s/{token}/download")
def shared_zip(token: str):
    j = shared_job(token)
    return send_bytes(results_zip(j["id"]), f"mdlab_{j['id']}.zip")


@app.get("/s/{token}/export/{fname}")
def shared_export(token: str, fname: str):
    j = shared_job(token)
    return send_bytes(*job_export_bytes(j["id"], fname))


@app.get("/s/{token}/export-all/{fmt}")
def shared_export_all(token: str, fmt: str):
    j = shared_job(token)
    data, name = job_export_all_bytes(j["id"], fmt)
    return send_bytes(data, name)


@app.get("/s/{token}/inputs.zip")
def shared_inputs(token: str):
    j = shared_job(token)
    return send_bytes(inputs_zip(j), f"mdlab_{j['id']}_inputs.zip")


# ----------------------------------------------------------------------------
# Input files and a ready-to-run script, so a run can be repeated anywhere
# ----------------------------------------------------------------------------
RUN_SCRIPT = '''"""Reproduce MD Lab job {jid} with OpenMM on your own machine.

MD Lab ran exactly these steps: prepare -> minimise -> NVT (restrained)
-> NPT (restraints tapered) -> production.

Needs: openmm, pdbfixer, and for a ligand also openmmforcefields + openff-toolkit.
    conda install -c conda-forge openmm pdbfixer openmmforcefields openff-toolkit
Run:
    python run_openmm.py
"""
import os
import sys
from openmm import app, unit as u
import openmm as mm
from pdbfixer import PDBFixer

PROTEIN = "{protein}"
LIGAND = {ligand!r}          # None for a protein-only run
FORCEFIELD = "{ff_xml}"
WATER_XML = "{water_xml}"
WATER_BOX = "{water_box}"
PADDING_NM = {padding_nm}
IONIC_STRENGTH_M = {ionic}
PH = {ph}
TEMPERATURE_K = {temp}
PRESSURE_BAR = {pressure}
TIMESTEP_FS = {dt}
MIN_STEPS = {min_steps}
EQUIL_NS = {equil_ns}
PROD_NS = {prod_ns}
SAVE_PS = {save_ps}
RESTRAINT_K = {restraint_k}   # kcal/mol/A^2 on solute heavy atoms
LIGAND_FF = "{ligand_ff}"
SEED = {seed}                 # 0 = random

# ---- 1. prepare: fix the protein, add hydrogens at this pH
fixer = PDBFixer(filename=PROTEIN)
fixer.findMissingResidues()
fixer.findNonstandardResidues()
fixer.replaceNonstandardResidues()
fixer.removeHeterogens(keepWater=False)
fixer.findMissingAtoms()
fixer.addMissingAtoms()
fixer.addMissingHydrogens(PH)
top, pos = fixer.topology, fixer.positions

ligand_mol = None
if LIGAND:
    from openff.toolkit import Molecule
    ligand_mol = Molecule.from_file(LIGAND)
    ligand_mol.generate_conformers(n_conformers=1)

ff = app.ForceField(FORCEFIELD, WATER_XML)
if ligand_mol is not None:
    if LIGAND_FF.startswith("gaff"):
        from openmmforcefields.generators import GAFFTemplateGenerator as Gen
    else:
        from openmmforcefields.generators import SMIRNOFFTemplateGenerator as Gen
    ff.registerTemplateGenerator(Gen(molecules=[ligand_mol], forcefield=LIGAND_FF).generator)

modeller = app.Modeller(top, pos)
if ligand_mol is not None:
    lig_top = ligand_mol.to_topology().to_openmm()
    lig_pos = ligand_mol.conformers[0].to_openmm()
    modeller.add(lig_top, lig_pos)
modeller.addSolvent(ff, model=WATER_BOX, padding=PADDING_NM * u.nanometer,
                    ionicStrength=IONIC_STRENGTH_M * u.molar, neutralize=True)
app.PDBFile.writeFile(modeller.topology, modeller.positions, open("solvated.pdb", "w"))
print("Solvated system:", modeller.topology.getNumAtoms(), "atoms")

# ---- 2. system, with restraints on solute heavy atoms for the equilibration
hmass = 4.0 if TIMESTEP_FS > 2.5 else 1.0
system = ff.createSystem(modeller.topology, nonbondedMethod=app.PME,
                         nonbondedCutoff=1.0 * u.nanometer, constraints=app.HBonds,
                         rigidWater=True, hydrogenMass=hmass * u.amu)

solvent = {{"HOH", "WAT", "TIP3", "SOL", "NA", "CL", "K", "MG", "ZN", "NA+", "CL-"}}
atoms = list(modeller.topology.atoms())
solute = [a.index for a in atoms if a.residue.name not in solvent]
heavy = [a.index for a in atoms
         if a.residue.name not in solvent and a.element is not None and a.element.symbol != "H"]

restraint = mm.CustomExternalForce("k_rest*periodicdistance(x, y, z, x0, y0, z0)^2")
restraint.addGlobalParameter("k_rest", RESTRAINT_K * 418.4)   # kcal/mol/A^2 -> kJ/mol/nm^2
for name in ("x0", "y0", "z0"):
    restraint.addPerParticleParameter(name)
for i in heavy:
    restraint.addParticle(i, modeller.positions[i].value_in_unit(u.nanometer))
system.addForce(restraint)

barostat = mm.MonteCarloBarostat(PRESSURE_BAR * u.bar, TEMPERATURE_K * u.kelvin, 25)
system.addForce(barostat)

integrator = mm.LangevinMiddleIntegrator(TEMPERATURE_K * u.kelvin, 1.0 / u.picosecond,
                                         TIMESTEP_FS * u.femtoseconds)
seed = SEED or int.from_bytes(os.urandom(3), "little")
integrator.setRandomNumberSeed(seed)
print("Random seed", seed)
sim = app.Simulation(modeller.topology, system, integrator)
sim.context.setPositions(modeller.positions)

# ---- 3. minimise
print("Minimising")
sim.minimizeEnergy(maxIterations=MIN_STEPS)

steps_per_ns = int(round(1e6 / TIMESTEP_FS))
save_every = max(1, int(round(SAVE_PS * 1000 / TIMESTEP_FS)))
equil_steps = int(EQUIL_NS * steps_per_ns)

# ---- 4. NVT with restraints, then NPT with the restraints tapered to zero
sim.context.setVelocitiesToTemperature(TEMPERATURE_K * u.kelvin, seed)
barostat.setFrequency(0)                     # 0 turns the barostat off, so this half is NVT
sim.context.reinitialize(preserveState=True)
print("NVT equilibration")
sim.step(equil_steps // 2)

print("NPT equilibration, restraints tapering to zero")
barostat.setFrequency(25)
sim.context.reinitialize(preserveState=True)
npt_steps = equil_steps - equil_steps // 2
for frac in (1.0, 0.5, 0.1, 0.0):
    sim.context.setParameter("k_rest", RESTRAINT_K * 418.4 * frac)
    sim.step(max(1, npt_steps // 4))
sim.context.setParameter("k_rest", 0.0)

# ---- 5. production. Water and ions are left out of the trajectory, as MD Lab does.
app.PDBFile.writeFile(modeller.topology, modeller.positions, open("topology_full.pdb", "w"))
sim.currentStep = 0
try:
    sim.reporters.append(app.XTCReporter("trajectory_solute.xtc", save_every, atomSubset=solute))
except (AttributeError, TypeError):
    sim.reporters.append(app.DCDReporter("trajectory.dcd", save_every))
sim.reporters.append(app.StateDataReporter("production_log.csv", save_every, step=True, time=True,
                                           potentialEnergy=True, kineticEnergy=True, totalEnergy=True,
                                           temperature=True, volume=True, density=True, speed=True))
sim.reporters.append(app.StateDataReporter(sys.stdout, save_every * 10, step=True, temperature=True, speed=True))
print(f"Production {{PROD_NS}} ns")
sim.step(int(PROD_NS * steps_per_ns))

state = sim.context.getState(getPositions=True, enforcePeriodicBox=True)
app.PDBFile.writeFile(sim.topology, state.getPositions(), open("final_system.pdb", "w"))
print("Done: trajectory, production_log.csv, final_system.pdb")
'''

MDP_NOTE = """These are GROMACS .mdp files that match the protocol MD Lab ran with OpenMM
(same temperature, pressure, time step, cut-off and run lengths). The force
field and the solvated box are not included: build those with pdb2gmx and
editconf/solvate/genion, using the force field named in parameters.txt.
"""


def run_script(j) -> str:
    p = json.loads(j["params"])
    files = flist(f"jobs/{j['id']}/input")
    protein = next((f for f in files if f.startswith("protein")), "protein.pdb")
    ligand = next((f for f in files if f.startswith("ligand") and not f.endswith(".smi")), None)
    ff = p.get("forcefield", "amber14")
    water = p.get("water", "tip3p")
    ff_xml = {"amber14": "amber14-all.xml", "amber19": "amber19-all.xml", "charmm36": "charmm36.xml"}.get(ff, "amber14-all.xml")
    if ff == "charmm36":
        water_xml = {"tip3p": "charmm36/water.xml", "spce": "charmm36/spce.xml"}.get(water, "charmm36/water.xml")
    else:
        water_xml = f"{ff}/{water}.xml"
    water_box = {"tip3p": "tip3p", "tip3pfb": "tip3p", "spce": "spce", "opc": "tip4pew"}.get(water, "tip3p")
    return RUN_SCRIPT.format(
        jid=j["id"], protein=protein, ligand=ligand, ff_xml=ff_xml, water_xml=water_xml, water_box=water_box,
        padding_nm=p.get("padding_nm", 1.0), ionic=p.get("ionic_strength_M", 0.15), ph=p.get("ph", 7.0),
        temp=p.get("temperature_K", 300.0), pressure=p.get("pressure_bar", 1.0), dt=p.get("timestep_fs", 2.0),
        min_steps=p.get("min_steps", 5000), equil_ns=p.get("equil_ns", 0.2), prod_ns=p.get("prod_ns", 10.0),
        save_ps=p.get("save_ps", 10.0), restraint_k=p.get("restraint_k", 10.0),
        ligand_ff=p.get("ligand_ff", "openff-2.1.0"), seed=p.get("seed", 0))


def mdp_files(j) -> dict:
    """GROMACS .mdp files with the same protocol, for anyone who works in GROMACS."""
    p = json.loads(j["params"])
    dt_ps = p.get("timestep_fs", 2.0) / 1000.0
    T = p.get("temperature_K", 300.0)
    P = p.get("pressure_bar", 1.0)
    nst_out = max(1, int(p.get("save_ps", 10.0) / dt_ps))
    equil_steps = max(1, int(p.get("equil_ns", 0.2) / 2 * 1000 / dt_ps))
    prod_steps = max(1, int(p.get("prod_ns", 10.0) * 1000 / dt_ps))
    common = (f"integrator               = md\n"
              f"dt                      = {dt_ps}\n"
              f"cutoff-scheme           = Verlet\n"
              f"coulombtype             = PME\n"
              f"rcoulomb                = 1.0\n"
              f"rvdw                    = 1.0\n"
              f"DispCorr                = EnerPres\n"
              f"constraints             = h-bonds\n"
              f"constraint-algorithm    = LINCS\n"
              f"tcoupl                  = V-rescale\n"
              f"tc-grps                 = System\n"
              f"tau-t                   = 1.0\n"
              f"ref-t                   = {T}\n")
    out = {}
    out["em.mdp"] = ("integrator              = steep\n"
                     f"nsteps                  = {p.get('min_steps', 5000)}\n"
                     "emtol                   = 1000.0\n"
                     "emstep                  = 0.01\n"
                     "cutoff-scheme           = Verlet\n"
                     "coulombtype             = PME\n"
                     "rcoulomb                = 1.0\n"
                     "rvdw                    = 1.0\n")
    out["nvt.mdp"] = (common + f"nsteps                  = {equil_steps}\n"
                      "pcoupl                  = no\n"
                      "gen-vel                 = yes\n"
                      f"gen-temp                = {T}\n"
                      "define                  = -DPOSRES\n"
                      f"nstxout-compressed      = {nst_out}\n")
    out["npt.mdp"] = (common + f"nsteps                  = {equil_steps}\n"
                      "pcoupl                  = C-rescale\n"
                      "pcoupltype              = isotropic\n"
                      "tau-p                   = 2.0\n"
                      f"ref-p                   = {P}\n"
                      "compressibility         = 4.5e-5\n"
                      "gen-vel                 = no\n"
                      "define                  = -DPOSRES\n"
                      f"nstxout-compressed      = {nst_out}\n")
    out["md.mdp"] = (common + f"nsteps                  = {prod_steps}\n"
                     "pcoupl                  = Parrinello-Rahman\n"
                     "pcoupltype              = isotropic\n"
                     "tau-p                   = 2.0\n"
                     f"ref-p                   = {P}\n"
                     "compressibility         = 4.5e-5\n"
                     "gen-vel                 = no\n"
                     f"nstxout-compressed      = {nst_out}\n"
                     f"nstenergy               = {nst_out}\n"
                     f"nstlog                  = {nst_out}\n")
    return out


def params_text(j) -> str:
    p = json.loads(j["params"])
    lines = [f"MD Lab job {j['id']}", f"Name: {j['name']}", f"Engine: {j['engine']}",
             f"System: {j['system_type']}", f"Submitted: {j['created_at']}", "", "Parameters:"]
    for k in sorted(p):
        lines.append(f"  {k} = {p[k]}")
    lines += ["", f"Reproduce with: python run_openmm.py (see run_openmm.py for the package list)",
              f"MD Lab: {PUBLIC_URL}"]
    return "\n".join(lines) + "\n"


def inputs_zip(j) -> bytes:
    jid = j["id"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nm in flist(f"jobs/{jid}/input"):
            z.writestr(f"mdlab_{jid}_inputs/{nm}", fget(f"jobs/{jid}/input/{nm}") or b"")
        z.writestr(f"mdlab_{jid}_inputs/parameters.txt", params_text(j))
        z.writestr(f"mdlab_{jid}_inputs/run_openmm.py", run_script(j))
        for nm, text in mdp_files(j).items():
            z.writestr(f"mdlab_{jid}_inputs/gromacs/{nm}", text)
        z.writestr(f"mdlab_{jid}_inputs/gromacs/README.txt", MDP_NOTE)
    return buf.getvalue()


@app.get("/jobs/{jid}/inputs.zip")
def job_inputs(request: Request, jid: str):
    u, j = get_job(request, jid)
    return send_bytes(inputs_zip(j), f"mdlab_{jid}_inputs.zip")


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
def admin(request: Request, msg: str = "", err: str = ""):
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
    with db() as c:
        mail_log = c.execute("SELECT * FROM mail_log ORDER BY created_at DESC LIMIT 15").fetchall()
        fin = c.execute("SELECT j.id, j.name, j.status, j.finished_at, j.prod_ns, j.engine, "
                        "COALESCE(j.trimmed,0) trimmed, COALESCE(j.results_deleted,0) results_deleted, u.email "
                        "FROM jobs j JOIN users u ON u.id=j.user_id "
                        "WHERE j.status IN ('done','failed','cancelled') "
                        "ORDER BY j.finished_at DESC NULLS LAST LIMIT 60").fetchall()
    sizes = job_result_sizes([r["id"] for r in fin])
    finished = sorted((dict(r) | {"mb": round(sizes.get(r["id"], 0) / 1048576, 2)} for r in fin),
                      key=lambda r: (-r["mb"], r["finished_at"] or ""))
    mail = {"on": mail_enabled(), "via": "Resend" if RESEND_API_KEY else (SMTP_HOST or "nothing"),
            "from": MAIL_FROM, "log": mail_log}
    return render(request, "admin.html", s=admin_stats(), jobs=jobs, users=users, workers=wk, payments=payments,
                  pay_cfg=payment_config(), inquiries=inquiries, store=storage_state(), mail=mail,
                  finished=finished, alert=alert_state(), msg=msg[:300], err=err[:300])


@app.get("/api/admin/stats")
def admin_stats_api(request: Request):
    require_admin(request)
    return admin_stats()


@app.post("/admin/storage")
async def admin_storage(request: Request):
    """Free storage by hand: trim the heavy trajectory of chosen finished runs, or drop their stored
    files altogether. The job row, its settings and its summary numbers always stay, so the run is
    still listed and still counts towards usage."""
    require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    action = str(form.get("action", ""))

    def back(key, text):
        return RedirectResponse(f"/admin?{key}=" + urllib.parse.quote(text) + "#storage", status_code=303)

    if action not in ("trim", "delete"):
        raise HTTPException(400, "Unknown action")
    ids = [j for j in form.getlist("job_id") if re.fullmatch(r"[0-9a-f]{12}", j)][:200]
    if not ids:
        return back("err", "No run was ticked, so nothing was deleted.")
    with db() as c:
        rows = c.execute("SELECT id FROM jobs WHERE status IN ('done','failed','cancelled') AND id IN (%s)"
                         % ",".join("?" * len(ids)), tuple(ids)).fetchall()
    ids = [r["id"] for r in rows]
    if not ids:
        return back("err", "Those runs are not finished, so their results were left alone.")
    before = storage_mb() or 0
    for jid in ids:
        if action == "trim":
            trim_job_files(jid)
        else:
            fdelete(f"jobs/{jid}")
            with db() as c:
                c.execute("UPDATE jobs SET results_deleted=1, trimmed=1, result_mb=0 WHERE id=?", (jid,))
    freed = round(max(before - (storage_mb() or 0), 0), 1)
    what = "trimmed" if action == "trim" else "cleared"
    return back("msg", f"{len(ids)} run(s) {what}, {freed:g} MB free again. The runs and their numbers are "
                       "still listed.")


@app.post("/admin/mail/test")
async def admin_mail_test(request: Request):
    """Send one message to the admin's own address, so a new provider can be checked in one click.
    It only ever writes to the signed-in admin, so the page cannot be used to send mail to anyone else."""
    u = require_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))

    def back(key, text):
        return RedirectResponse(f"/admin?{key}=" + urllib.parse.quote(text) + "#storage", status_code=303)

    if not mail_enabled():
        return back("err", "No email provider is set up yet, so nothing was sent. Add MDLAB_RESEND_API_KEY "
                           "(or the SMTP settings) and deploy again.")
    if not rate_ok("mail_test", str(u["id"]), 5, 60):
        return back("err", "Five test messages in an hour is the limit. Please try again later.")
    ok, err = send_mail(u["email"], "MD Lab test message",
                        "This is a test message from your MD Lab admin page.\n\n"
                        f"Sending works, so password reset, address confirmation and the run notices "
                        f"will reach people. It was sent from {_mail_address(MAIL_FROM)}.\n",
                        mail_page("Sending works",
                                  ["This is a test message from your MD Lab admin page.",
                                   "Password reset, address confirmation and the run notices will reach people.",
                                   f"It was sent from {_mail_address(MAIL_FROM)}."],
                                  ("Open MD Lab", PUBLIC_URL)))
    if ok:
        return back("msg", f"Test message sent to {u['email']}. If it is not in the inbox in a minute, "
                           "look in the spam folder.")
    return back("err", f"The provider refused the message: {err}")


NUMERIC_SETTINGS = ["free_job_max_ns", "free_monthly_ns", "pack_ns", "pack_price_bdt", "first_purchase_discount_pct",
                    "max_prod_ns", "group_price_bdt", "group_ns", "group_members", "uni_price_bdt", "uni_ns", "uni_members",
                    "usd_bdt_rate",
                    "max_active_jobs_per_user", "monthly_ns_per_user", "max_upload_mb", "max_atoms", "result_retention_days",
                    "max_jobs_per_hour", "storage_cap_mb", "job_result_cap_mb", "trajectory_retention_days",
                    "visit_retention_days", "worker_alert_minutes", "queue_alert_minutes"]
# Settings that are a word or a switch rather than a number.
CHOICE_SETTINGS = {"require_verified_email": ("auto", "1", "0"), "engines_offered": None}
SWITCH_SETTINGS = ["notify_on_finish", "show_org_plans", "worker_alerts"]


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
    for k, allowed in CHOICE_SETTINGS.items():
        if k not in form:
            continue
        v = str(form.get(k, "")).strip().lower()[:80]
        if allowed and v not in allowed:
            raise HTTPException(400, f"{k} must be one of {', '.join(allowed)}")
        vals[k] = v
    for k in SWITCH_SETTINGS:
        if f"{k}__present" in form:
            vals[k] = "1" if form.get(k) == "1" else "0"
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


@app.post("/admin/users/{uid}/delete")
def admin_delete_user(request: Request, uid: int, csrf: str = Form(""), confirm_email: str = Form("")):
    """Delete an account on the user's request (privacy policy, section 8): every run's files, the run
    records, projects, tokens and support messages, then the account itself. The admin types the
    account's email to confirm. Accounts with paid payments are kept, because those records are needed."""
    me = require_admin(request)
    check_csrf(request, csrf)
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        paid = c.execute("SELECT COUNT(*) n FROM payments WHERE user_id=? AND status='paid'", (uid,)).fetchone()["n"] if u else 0
        active = c.execute("SELECT COUNT(*) n FROM jobs WHERE user_id=? AND status IN ('queued','running')",
                           (uid,)).fetchone()["n"] if u else 0
    if not u or u["is_admin"] or uid == me["id"]:
        return RedirectResponse("/admin#users", status_code=303)
    if confirm_email.strip().lower() != (u["email"] or "").lower():
        return RedirectResponse("/admin?err=" + urllib.parse.quote("The email did not match, so nothing was deleted.")
                                + "#users", status_code=303)
    if paid or active:
        why = "it has paid payment records" if paid else "it has a run waiting or running; cancel it first"
        return RedirectResponse("/admin?err=" + urllib.parse.quote(f"Account not deleted: {why}.") + "#users",
                                status_code=303)
    with db() as c:
        jids = [r["id"] for r in c.execute("SELECT id FROM jobs WHERE user_id=?", (uid,))]
    for jid in jids:
        fdelete(f"jobs/{jid}")
    with db(write=True) as c:
        c.execute("DELETE FROM jobs WHERE user_id=?", (uid,))
        c.execute("DELETE FROM projects WHERE user_id=?", (uid,))
        c.execute("DELETE FROM tokens WHERE user_id=?", (uid,))
        c.execute("DELETE FROM payments WHERE user_id=?", (uid,))
        c.execute("DELETE FROM inquiries WHERE user_id=? OR lower(email)=?", (uid, (u["email"] or "").lower()))
        c.execute("UPDATE visits SET user_id=NULL WHERE user_id=?", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
    return RedirectResponse("/admin?msg=" + urllib.parse.quote(f"Account {u['email']} and its {len(jids)} run(s) were deleted.")
                            + "#users", status_code=303)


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
            "mobile": [{"key": k, "name": n, "number": v, "ussd": d} for k, n, v, d in
                       (("bkash", "bKash", BKASH_NUMBER, "*247#"), ("nagad", "Nagad", NAGAD_NUMBER, "*167#"),
                        ("rocket", "Rocket", ROCKET_NUMBER, "*322#")) if v]} | _method_words()


def _method_words():
    """"bKash, Nagad or Rocket" and "bKash, Nagad and Rocket" for the methods that have a number."""
    n = [name for name, v in (("bKash", BKASH_NUMBER), ("Nagad", NAGAD_NUMBER), ("Rocket", ROCKET_NUMBER)) if v]
    join = lambda w: (", ".join(n[:-1]) + f" {w} " + n[-1]) if len(n) > 1 else "".join(n)
    return {"names": join("or"), "names_and": join("and")}


METHOD_NAMES = {"sslcommerz": "Card / mobile banking", "bkash_manual": "bKash", "nagad_manual": "Nagad",
                "rocket_manual": "Rocket", "demo": "Test payment", "admin_grant": "Added by MD Lab"}
templates.env.globals["method_names"] = METHOD_NAMES
MAX_PENDING_MANUAL = 3   # manual payments one account can have waiting for a check at once


def payment_admin_emails():
    """Where to tell the site owner about a new mobile banking payment: the contact address
    (forwarded to the owner's inbox) and the admin login, if that is a different address."""
    out = [CONTACT["email"]]
    if ADMIN_EMAIL and ADMIN_EMAIL not in out:
        out.append(ADMIN_EMAIL)
    return out


def notify_payment_submitted(pay):
    """Mail the owner that a manual payment waits for a check. Never raises."""
    if not mail_enabled():
        return
    try:
        name = METHOD_NAMES.get(pay["method"], pay["method"])
        sent = pay.get("sent_bdt")
        diff = sent is not None and abs(float(sent) - float(pay["amount_bdt"])) >= 0.5
        lines = [f"<b>{html_escape(pay['email'])}</b> says they sent <b>{(sent if sent is not None else pay['amount_bdt']):g} BDT</b> "
                 f"by {name} for {pay['ns']:g} ns.",
                 f"Paid from: {pay['sender']}<br>Transaction ID: <b>{pay['trx_id']}</b><br>"
                 f"Amount due for this order: {pay['amount_bdt']:g} BDT",
                 ("<b>The amount sent is not the amount due.</b> Please check before you approve."
                  if diff else "Please find this transaction in your " + name + " app, then approve or reject it."),
                 "The time is added to their account only when you press Approve."]
        text = (f"{pay['email']} says they sent {(sent if sent is not None else pay['amount_bdt']):g} BDT by {name} "
                f"for {pay['ns']:g} ns.\nPaid from: {pay['sender']}\nTransaction ID: {pay['trx_id']}\n"
                f"Amount due: {pay['amount_bdt']:g} BDT\n"
                + ("The amount sent is not the amount due. Please check before you approve.\n" if diff else "")
                + f"\nApprove or reject it on {PUBLIC_URL}/admin#payments\n")
        html = mail_page("A mobile banking payment is waiting for your check", lines,
                         ("Open Payments in admin", f"{PUBLIC_URL}/admin#payments"))
        for to in payment_admin_emails():
            send_mail(to, f"New {name} payment to check: {pay['trx_id']}", text, html)
    except Exception:
        pass


def notify_payment_decided(pid, approved, reason=""):
    """Mail the buyer that their manual payment was approved or rejected. Never raises."""
    if not mail_enabled():
        return
    try:
        with db() as c:
            p = c.execute("SELECT p.*, u.email, u.name uname, COALESCE(u.credit_ns,0) credit FROM payments p "
                          "JOIN users u ON u.id=p.user_id WHERE p.id=?", (pid,)).fetchone()
        if not p or not p["email"]:
            return
        name = METHOD_NAMES.get(p["method"], p["method"])
        hello = f"Hello {(p['uname'] or '').split()[0]}," if (p["uname"] or "").strip() else "Hello,"
        link = f"{PUBLIC_URL}/billing"
        if approved:
            subject = f"Your MD Lab payment is confirmed: {p['ns']:g} ns added"
            lines = [hello, f"We found your {name} payment (transaction ID <b>{p['trx_id']}</b>) and added "
                     f"<b>{p['ns']:g} ns</b> of simulation time to your account.",
                     f"Your paid balance is now {float(p['credit']):g} ns. It never expires."]
            text = (f"{hello}\n\nWe found your {name} payment (transaction ID {p['trx_id']}) and added "
                    f"{p['ns']:g} ns to your account. Your paid balance is now {float(p['credit']):g} ns.\n\n{link}\n")
            title, btn = "Your payment is confirmed", ("Start a simulation", f"{PUBLIC_URL}/submit")
        else:
            subject = "Your MD Lab payment could not be confirmed"
            why = (reason or "").strip()
            lines = [hello, f"We could not confirm your {name} payment with transaction ID <b>{p['trx_id']}</b>, "
                     "so no time was added.",
                     *([f"Reason: {html_escape(why)}"] if why else []),
                     f"If you did send the money, please reply to this email or write to {CONTACT['email']} "
                     "with the transaction ID and a screenshot of the SMS, and we will sort it out."]
            text = (f"{hello}\n\nWe could not confirm your {name} payment with transaction ID {p['trx_id']}, "
                    "so no time was added.\n" + (f"Reason: {why}\n" if why else "")
                    + f"\nIf you did send the money, reply to this email or write to {CONTACT['email']} with the "
                    "transaction ID and a screenshot of the SMS.\n")
            title, btn = "Your payment could not be confirmed", ("Open Billing", link)
        send_mail(p["email"], subject, text, mail_page(title, lines, btn))
    except Exception:
        pass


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
                  pay_cfg=payment_config(), msg=msg[:400], err=err[:300])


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
    """A buyer says they sent money by bKash, Nagad or Rocket "Send Money". The payment is saved as
    pending, the owner is told, and the time is added only when the owner approves it in admin."""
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
    if sender.startswith("880") and len(sender) == 13:
        sender = sender[2:]
    trx = re.sub(r"[^A-Za-z0-9]", "", str(form.get("trx_id", ""))).upper()
    if len(sender) == 12 and method == "rocket":
        sender = sender[:11]   # Rocket account numbers carry a check digit
    back = "/billing?err="
    if not re.fullmatch(r"01\d{9}", sender) or not 6 <= len(trx) <= 20:
        return RedirectResponse(back + urllib.parse.quote(
            "Enter the 11-digit number you paid from and the transaction ID (TrxID) from your SMS."), status_code=303)
    try:
        sent = round(float(str(form.get("amount", "")).replace(",", "").strip()), 2)
    except ValueError:
        sent = -1.0
    if not 1 <= sent <= 1_000_000:
        return RedirectResponse(back + urllib.parse.quote("Enter the amount you sent, in taka."), status_code=303)
    st = settings()
    try:
        with db(write=True) as c:
            # A transaction ID can be used once, whatever method it was entered under.
            if c.execute("SELECT 1 FROM payments WHERE UPPER(trx_id)=? LIMIT 1", (trx,)).fetchone():
                return RedirectResponse(back + urllib.parse.quote(
                    "This transaction ID was already submitted. If you think this is a mistake, contact us."),
                    status_code=303)
            waiting = c.execute("SELECT COUNT(*) n FROM payments WHERE user_id=? AND status='pending' "
                                "AND method LIKE '%_manual'", (u["id"],)).fetchone()["n"]
            if waiting >= MAX_PENDING_MANUAL:
                return RedirectResponse(back + urllib.parse.quote(
                    f"You already have {waiting} payments waiting for a check. Please wait until they are "
                    "confirmed, or contact us."), status_code=303)
            amount, disc = price_for(c, u["id"], packs, st)
            ns = packs * float(st["pack_ns"])
            c.execute("INSERT INTO payments(user_id,tran_id,method,amount_bdt,ns,packs,status,sender,trx_id,created_at,"
                      "discount_bdt,sent_bdt) VALUES(?,?,?,?,?,?,'pending',?,?,?,?,?)",
                      (u["id"], new_tran_id(), method + "_manual", amount, ns, packs, sender, trx, iso(), disc, sent))
    except IntegrityErrors:
        return RedirectResponse(back + urllib.parse.quote("This transaction ID was already submitted."),
                                status_code=303)
    notify_payment_submitted({"email": u["email"], "method": method + "_manual", "amount_bdt": amount,
                              "sent_bdt": sent, "ns": ns, "sender": sender, "trx_id": trx})
    msg = (f"Thanks! Your {METHOD_NAMES[method + '_manual']} payment ({trx}) is saved and waiting for a check. "
           f"We add the {ns:g} ns when we find it, usually within a few hours, and email you.")
    if abs(sent - amount) >= 0.5:
        msg += f" Note: this order is {amount:g} BDT and you entered {sent:g} BDT, so we will check it by hand."
    return RedirectResponse("/billing?msg=" + urllib.parse.quote(msg[:400]), status_code=303)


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
    reason = str(form.get("note", "")).strip()[:200]
    with db(write=True) as c:
        if action == "approve":
            changed = mark_paid(c, pid, note="approved by admin", decided_at=iso())
        elif action == "reject":
            changed = c.execute("UPDATE payments SET status='rejected', note=?, decided_at=? WHERE id=? AND "
                                "status='pending'", (reason or "rejected by admin", iso(), pid)).rowcount == 1
        else:
            raise HTTPException(404)
    if changed:
        notify_payment_decided(pid, action == "approve", reason)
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


# The video tutorial is stored as HLS: a playlist plus ~6 s segments, each well under the host's size limits.
TUTORIAL_TYPES = {".m3u8": "application/vnd.apple.mpegurl", ".ts": "video/mp2t", ".vtt": "text/vtt; charset=utf-8",
                  ".jpg": "image/jpeg"}


@app.get("/media/{kind}/{fname}")
def media(kind: str, fname: str):
    if kind not in ("samples", "team", "tutorial") or not SAFE_NAME.match(fname):
        raise HTTPException(404)
    if kind == "tutorial":
        ext = os.path.splitext(fname)[1].lower()
        if ext not in TUTORIAL_TYPES:
            raise HTTPException(404)
        data = media_bytes(kind, fname)
        if data is None:
            raise HTTPException(404)
        resp = send_bytes(data, fname, download=False, cache="public, max-age=86400, s-maxage=604800")
        resp.media_type = TUTORIAL_TYPES[ext]
        resp.headers["content-type"] = TUTORIAL_TYPES[ext]
        return resp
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
            if len(parts) == 2 and parts[0] in ("samples", "team", "static", "tutorial") and SAFE_NAME.match(parts[1]):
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
    return render(request, "policy.html", page="terms", pay_cfg=payment_config())


@app.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    return render(request, "policy.html", page="privacy", pay_cfg=payment_config())


@app.get("/refund-policy", response_class=HTMLResponse)
def refund_policy(request: Request):
    return render(request, "policy.html", page="refund", pay_cfg=payment_config())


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
                   ("mmgbsa_dG_mean_kJmol", "MM/GBSA ΔG (kJ/mol)"), ("rmsd_sem_A", "Error on mean RMSD (Å)"),
                   ("rmsd_drift_A_per_ns", "RMSD drift (Å/ns)"), ("atoms_total", "Atoms")]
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
    cmp_runs = [{"id": c_["id"], "name": c_["name"]} for c_ in cols]
    return render(request, "compare.html", done=done, cols=cols, chosen_ids=[j["id"] for j in chosen],
                  ref=ref == "1", metrics=metrics, notes=notes, summary_rows=summary_rows, cmp_runs=cmp_runs)


@app.get("/api/compare")
def compare_api(request: Request, jobs: str = "", metric: str = "rmsd", ref: str = "", points: int = 600):
    u = current_user(request)
    points = max(100, min(int(points or 600), 5000))
    if not u:
        raise HTTPException(401, "Please log in.")
    m = next((x for x in COMPARE_METRICS if x[0] == metric), None)
    if not m:
        raise HTTPException(400, "Unknown plot.")
    with db() as c:
        chosen = compare_jobs(c, u["id"], jobs.split(","))
    out, missing = [], []
    for j in chosen:
        s = _csv_series(fget(f"jobs/{j['id']}/results/{metric}.csv"), points)
        if s:
            out.append({"name": j["name"], "id": j["id"], **s})
        else:
            missing.append(j["name"])
    if ref == "1":
        s = _csv_series(media_bytes("samples", f"{metric}.csv"), points)
        if s:
            out.append({"name": "Sample run", "id": SAMPLE_REF, **s})
    return {"metric": metric, "title": m[1], "x_label": m[2], "y_label": m[3], "series": out, "missing": missing}


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request, saved: str = ""):
    u = require_user(request)
    return render(request, "account.html", saved=saved, mail_on=mail_enabled())


@app.post("/account")
def account_save(request: Request, csrf: str = Form(""), name: str = Form(""), institution: str = Form(""),
                 notify_email: str = Form("")):
    u = require_user(request)
    check_csrf(request, csrf)
    with db() as c:
        c.execute("UPDATE users SET name=?, institution=?, notify_email=? WHERE id=?",
                  (name.strip()[:80], institution.strip()[:120], 1 if notify_email else 0, u["id"]))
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
                  ("billing", "Billing and payments"), ("privacy", "Privacy or deleting my account"),
                  ("other", "Something else")]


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


# What's new. The entries live in server/changelog.json (newest first) so a new line can be added
# without touching code; the bundle tool packs the file next to the app.
CHANGELOG_KINDS = {"new": "New", "improved": "Improved", "fixed": "Fixed"}


def load_changelog():
    try:
        with open(os.path.join(HERE, "changelog.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    for e in data.get("entries", []):
        try:
            d = dt.datetime.strptime(e["date"], "%Y-%m-%d")
        except (KeyError, ValueError):
            continue
        items = [{"kind": i.get("kind") if i.get("kind") in CHANGELOG_KINDS else "improved",
                  "text": str(i.get("text", "")),
                  "link": i["link"] if str(i.get("link", "")).startswith("/") else None}
                 for i in e.get("items", []) if i.get("text")]
        out.append({"date": e["date"], "label": f"{d.day} {d.strftime('%B %Y')}", "day": str(d.day),
                    "month": d.strftime("%b"), "year": str(d.year), "title": str(e.get("title", "")), "items": items})
    out.sort(key=lambda e: e["date"], reverse=True)
    return out


CHANGELOG = load_changelog()


@app.get("/changelog", response_class=HTMLResponse)
def changelog_page(request: Request):
    return render(request, "changelog.html", entries=CHANGELOG, kinds=CHANGELOG_KINDS)


@app.get("/whats-new")
def changelog_alias():
    return RedirectResponse("/changelog", status_code=301)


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
    # Every configured token is checked, so a new token can be rolled out before the old one is removed.
    ok = False
    for tok in WORKER_TOKENS:
        if hmac.compare_digest(auth, f"Bearer {tok}"):
            ok = True
    if not ok:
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
        lig = [e for e in worker_ligand_engines(caps) if e in engines]
        args = list(engines)
        if lig:
            sql += " AND (system_type='protein' OR COALESCE(engine,'openmm') IN (%s))" % ",".join("?" * len(lig))
            args += lig
        else:
            sql += " AND system_type='protein'"
        # paid runs first, then oldest
        j = c.execute(sql + " ORDER BY CASE billing WHEN 'paid' THEN 0 ELSE 1 END, created_at LIMIT 1",
                      args).fetchone()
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
    # Keep one run from filling the whole database: above the cap the heavy trajectory goes,
    # and the figures, tables and report stay.
    size_mb = round(fsize(f"jobs/{jid}") / 1048576, 2)
    cap_mb = _setting_num(settings(), "job_result_cap_mb")
    trimmed = 0
    if cap_mb > 0 and size_mb > cap_mb:
        trim_job_files(jid)
        trimmed = 1
        size_mb = round(fsize(f"jobs/{jid}") / 1048576, 2)
    with db(write=True) as c:
        c.execute("UPDATE jobs SET result_mb=?, trimmed=? WHERE id=?", (size_mb, trimmed, jid))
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
    notify_job_finished(jid, status, error)
    return {"ok": True}


def notify_job_finished(jid: str, status: str, error: str = ""):
    """Tell the owner their run has ended. A 25 ns run can take hours, so nobody should have to watch
    the page. Failures here are logged and ignored: the result itself is already saved."""
    if status == "cancelled" or settings().get("notify_on_finish") != "1" or not mail_enabled():
        return
    try:
        with db() as c:
            r = c.execute("SELECT j.name, j.prod_ns, j.engine, j.log_tail, u.email, u.name uname, u.notify_email "
                          "FROM jobs j JOIN users u ON u.id=j.user_id WHERE j.id=?", (jid,)).fetchone()
        if not r or not r["notify_email"] or not r["email"]:
            return
        link = f"{PUBLIC_URL}/jobs/{jid}"
        hello = f"Hello {(r['uname'] or '').split()[0]}," if (r["uname"] or "").strip() else "Hello,"
        if status == "done":
            subject = f"Your MD Lab run \"{r['name']}\" has finished"
            lines = [hello,
                     f"<b>{r['name']}</b> has finished: {r['prod_ns']:g} ns with "
                     f"{'GROMACS' if r['engine'] == 'gromacs' else 'OpenMM'}.",
                     "The figures, tables and the PDF report are on the results page.",
                     "Please download what you need soon, because result files are cleared after a while."]
            text = (f"{hello}\n\n{r['name']} has finished ({r['prod_ns']:g} ns).\n"
                    f"Results, figures and the PDF report: {link}\n\n"
                    "Please download what you need soon, because result files are cleared after a while.\n")
        else:
            why = FR.explain(error, r["log_tail"], r["engine"] or "openmm")
            raw = FR.short_error(error, 300) or "not recorded"
            subject = f"Your MD Lab run \"{r['name']}\" stopped: {why['title'][:60]}"
            fixes = "".join(f"<li>{html_escape(x)}</li>" for x in why["fix"])
            lines = [hello, f"<b>{html_escape(r['name'])}</b> stopped before it finished.",
                     f"<b>{html_escape(why['title'])}.</b> {html_escape(why['what'])}",
                     f"<b>What to do</b><ol style=\"margin:6px 0 0;padding-left:20px\">{fixes}</ol>",
                     f'<span style="color:#64748b;font-size:13px">Technical message: {html_escape(raw)}</span>',
                     "Any paid time has been returned to your balance. The full log is on the run's page."]
            text = (f"{hello}\n\n{r['name']} stopped before it finished.\n\n"
                    f"{why['title']}. {why['what']}\n\nWhat to do:\n"
                    + "".join(f"  {i}. {x}\n" for i, x in enumerate(why["fix"], 1))
                    + f"\nTechnical message: {raw}\n\n"
                    f"The full log is on {link}. Any paid time has been returned to your balance.\n")
        send_mail(r["email"], subject, text,
                  mail_page("Your simulation has finished" if status == "done" else "Your simulation stopped",
                            lines, ("Open the results" if status == "done" else "Open the run", link)))
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Worker-down alert: one email to the owner when the simulation machines stop answering, and one
# when they are back. The site has no clock of its own on Vercel, so the check runs at most every
# five minutes on the back of ordinary requests (visitors, the run pages that poll their status,
# the Modal worker's own check-ins) and from /api/health/workers, which an outside timer may call.
# ----------------------------------------------------------------------------
_LAST_HEALTH = 0.0
DHAKA = dt.timezone(dt.timedelta(hours=6))


def _ago(t: str):
    try:
        return (now() - dt.datetime.fromisoformat(t)).total_seconds() / 60.0
    except (TypeError, ValueError):
        return None


def _minutes_text(m: float) -> str:
    m = int(round(m))
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}"
    h, r = divmod(m, 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {r} min" if r else "")


def _dhaka(t: str) -> str:
    try:
        return dt.datetime.fromisoformat(t).astimezone(DHAKA).strftime("%d %b %Y, %I:%M %p") + " Dhaka time"
    except (TypeError, ValueError):
        return "unknown"


def worker_health(c, st=None):
    """What is wrong with the simulation machines now, as plain sentences. An empty list means all is well."""
    st = st or settings()
    silent = _setting_num(st, "worker_alert_minutes", 30) or 30
    wait = _setting_num(st, "queue_alert_minutes", 60) or 60
    problems = []
    last = c.execute("SELECT MAX(last_seen) m FROM workers").fetchone()["m"]
    age = _ago(last)
    if last is None:
        problems.append("No simulation machine has ever connected to the site.")
    elif age is not None and age > silent:
        problems.append(f"No simulation machine has checked in for {_minutes_text(age)} "
                        f"(last seen {_dhaka(last)}).")
    q = c.execute("SELECT COUNT(*) n, MIN(created_at) oldest FROM jobs WHERE status='queued'").fetchone()
    fresh = iso(now() - dt.timedelta(minutes=30))
    moving = c.execute("SELECT COUNT(*) n FROM jobs WHERE status='running' AND last_update>=?", (fresh,)).fetchone()["n"]
    stuck = c.execute("SELECT COUNT(*) n FROM jobs WHERE status='running' AND last_update<?", (fresh,)).fetchone()["n"]
    qwait = _ago(q["oldest"]) if q["n"] else None
    if q["n"] and qwait is not None and qwait > wait and not moving:
        problems.append(f"{q['n']} run{'s are' if q['n'] != 1 else ' is'} waiting in the queue, the oldest for "
                        f"{_minutes_text(qwait)}, and none is running.")
    if stuck:
        problems.append(f"{stuck} running job{'s have' if stuck != 1 else ' has'} sent no progress for over 30 minutes.")
    return {"problems": problems, "last_seen": last, "queued": q["n"], "oldest_wait_min": qwait}


def alert_state():
    with db() as c:
        r = c.execute("SELECT * FROM alerts WHERE key='worker'").fetchone()
    return dict(r) if r else {"key": "worker", "state": "ok", "since": None, "detail": "", "last_mail": None}


def worker_alert_mail(kind: str, problems=None, since=None, health=None, test=False):
    """(subject, text, html) for the "down" and "back" emails."""
    tag = "[Test] " if test else ""
    admin = f"{PUBLIC_URL}/admin#workers"
    if kind == "down":
        problems = problems or []
        subject = f"{tag}MD Lab: the simulation machine is not responding"
        steps = ["Open the Modal dashboard (modal.com/apps): is the app mdlab-worker deployed, and does "
                 "check_queue run every 10 minutes without errors? Check that the workspace has credit and "
                 "no spending limit was reached.",
                 "If you also run a worker on another computer (the university PC), check that it is switched "
                 "on and that worker.py is still running.",
                 "The Workers table in the site's admin page shows when each machine was last seen."]
        lines = ["MD Lab found a problem with the simulation machines:",
                 "<ul style=\"margin:0;padding-left:20px\">" + "".join(f"<li>{html_escape(p)}</li>" for p in problems) + "</ul>",
                 "<b>What to check</b><ol style=\"margin:6px 0 0;padding-left:20px\">"
                 + "".join(f"<li>{html_escape(s)}</li>" for s in steps) + "</ol>",
                 "Runs stay in the queue and start by themselves once a machine is back. You get one email for "
                 "this problem and one more when the machines are working again."]
        text = ("MD Lab found a problem with the simulation machines:\n\n"
                + "".join(f"  - {p}\n" for p in problems) + "\nWhat to check:\n"
                + "".join(f"  {i}. {s}\n" for i, s in enumerate(steps, 1))
                + f"\nAdmin page: {admin}\n\nRuns stay in the queue and start by themselves once a machine is back. "
                "You get one email for this problem and one more when the machines are working again.\n")
        html = mail_page("A simulation machine stopped answering", lines, ("Open the admin page", admin))
    else:
        dur = _ago(since) if since else None
        waiting = (health or {}).get("queued", 0)
        subject = f"{tag}MD Lab: the simulation machine is working again"
        msg = (f"A simulation machine checked in again at {_dhaka(iso())}."
               + (f" The problem lasted about {_minutes_text(dur)}." if dur else ""))
        q = (f"{waiting} run{'s are' if waiting != 1 else ' is'} in the queue and will start in turn."
             if waiting else "No runs are waiting.")
        lines = [html_escape(msg), q]
        text = f"{msg}\n{q}\n\nAdmin page: {admin}\n"
        html = mail_page("The simulation machine is back", lines, ("Open the admin page", admin))
    return subject, text, html


def check_worker_alert(force: bool = False, min_gap_s: int = 300):
    """Look at the machines and send the "down" or "back" email when the state changes. Never raises."""
    global _LAST_HEALTH
    if not force and time.time() - _LAST_HEALTH < min_gap_s:
        return None
    _LAST_HEALTH = time.time()
    try:
        st = settings()
        if st.get("worker_alerts", "1") != "1":
            return None
        send = None
        with db(write=True) as c:
            c.execute("INSERT OR IGNORE INTO alerts(key,state) VALUES('worker','ok')")
            row = c.execute("SELECT * FROM alerts WHERE key='worker'").fetchone()
            h = worker_health(c, st)
            detail = " ".join(h["problems"])[:1000]
            if h["problems"] and row["state"] != "down":
                # A machine that keeps coming and going would mail every few minutes: at most one
                # "down" mail in two hours; the state still changes, so the admin page is right.
                since_mail = _ago(row["last_mail"]) if row["last_mail"] else None
                quiet = not mail_enabled() or (since_mail is not None and since_mail < 120)
                c.execute("UPDATE alerts SET state='down', since=?, detail=?, checked_at=?"
                          + ("" if quiet else ", last_mail=?") + " WHERE key='worker'",
                          (iso(), detail, iso()) + (() if quiet else (iso(),)))
                send = None if quiet else ("down", h["problems"], None)
            elif not h["problems"] and row["state"] == "down":
                c.execute("UPDATE alerts SET state='ok', detail='', checked_at=? WHERE key='worker'", (iso(),))
                send = ("back", [], row["since"])
            else:
                c.execute("UPDATE alerts SET detail=?, checked_at=? WHERE key='worker'", (detail, iso()))
        if send and mail_enabled():
            subject, text, html = worker_alert_mail(send[0], send[1], send[2], h)
            for to in payment_admin_emails():
                send_mail(to, subject, text, html)
        return send[0] if send else None
    except Exception:
        return None


@app.get("/api/health/workers")
def api_worker_health():
    """For an outside timer (for example a Cloudflare cron) so the check also runs when nobody visits.
    Says only whether the machines look fine; the details are on the admin page."""
    check_worker_alert(min_gap_s=60)
    return {"ok": alert_state().get("state") != "down"}


@app.post("/admin/alerts/test")
def admin_alert_test(request: Request, csrf: str = Form("")):
    require_admin(request)
    check_csrf(request, csrf)
    with db() as c:
        h = worker_health(c)
    problems = h["problems"] or ["No simulation machine has checked in for 42 minutes (example text: the "
                                 "machines are fine right now)."]
    subject, text, html = worker_alert_mail("down", problems, test=True)
    if not mail_enabled():
        return RedirectResponse("/admin?err=" + urllib.parse.quote("Email sending is not configured.") + "#workers",
                                status_code=303)
    sent = [to for to in payment_admin_emails() if send_mail(to, subject, text, html)[0]]
    msg = f"Test alert sent to {', '.join(sent)}." if sent else "The test alert could not be sent; see the mail log."
    return RedirectResponse("/admin?" + ("msg=" if sent else "err=") + urllib.parse.quote(msg) + "#workers",
                            status_code=303)


@app.get("/healthz")
def healthz():
    with db() as c:
        c.execute("SELECT 1").fetchone()
    return {"ok": True, "db": "postgres" if PG else "sqlite"}
