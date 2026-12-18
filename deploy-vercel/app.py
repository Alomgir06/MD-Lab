"""MD Lab on Vercel: starts the site from the approved code bundle.

The site code (server/app.py, templates, static) is packed into one zip by tools/make_code_bundle.py.
That zip is uploaded once at /setup/code and kept in the database. It runs only when its sha256
equals MDLAB_CODE_SHA256 in the Vercel project settings, so nothing else can be run this way.
To update the site: make a new bundle, put its sha256 in MDLAB_CODE_SHA256, redeploy, upload it.
"""
import hashlib
import importlib
import io
import os
import sys
import zipfile

import psycopg
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse

WANT = os.environ.get("MDLAB_CODE_SHA256", "").strip().lower()
ROOT = "/tmp/mdlab_code"
TABLE = ("CREATE TABLE IF NOT EXISTS code_bundles(sha256 TEXT PRIMARY KEY, data BYTEA NOT NULL, "
         "created_at TIMESTAMPTZ DEFAULT now())")
setup = FastAPI(docs_url=None, redoc_url=None)
_site = None


def _connect():
    return psycopg.connect(os.environ["DATABASE_URL"], prepare_threshold=None, connect_timeout=15)


def _load_site():
    global _site
    if _site is not None or not WANT:
        return _site
    with _connect() as c:
        c.execute(TABLE)
        row = c.execute("SELECT data FROM code_bundles WHERE sha256=%s", (WANT,)).fetchone()
    if not row:
        return None
    data = bytes(row[0])
    if hashlib.sha256(data).hexdigest() != WANT:
        return None
    target = os.path.join(ROOT, WANT[:20])
    if not os.path.isfile(os.path.join(target, "mdlab_site.py")):
        tmp = target + ".part%d" % os.getpid()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                if name.startswith("/") or ".." in name.split("/"):
                    return None
            z.extractall(tmp)
        os.replace(tmp, target)
    sys.path.insert(0, target)
    _site = importlib.import_module("mdlab_site").app
    return _site


FORM = """<!doctype html><meta charset=utf-8><title>MD Lab setup</title>
<form method=post enctype=multipart/form-data><p>Site code bundle (.zip)</p>
<input type=file name=bundle accept=.zip> <button>Upload</button></form>"""


@setup.get("/setup/code", response_class=HTMLResponse)
def code_form():
    if not WANT:
        raise HTTPException(404)
    return FORM


@setup.post("/setup/code", response_class=HTMLResponse)
async def code_upload(bundle: UploadFile = File(...)):
    if not WANT:
        raise HTTPException(404)
    data = await bundle.read()
    if hashlib.sha256(data).hexdigest() != WANT:
        raise HTTPException(403, "This is not the approved code bundle")
    with _connect() as c:
        c.execute(TABLE)
        c.execute("INSERT INTO code_bundles(sha256, data) VALUES(%s, %s) ON CONFLICT (sha256) DO NOTHING",
                  (WANT, data))
    return "<!doctype html><meta charset=utf-8><p id=done>Code bundle saved.</p>"


@setup.get("/{path:path}", response_class=HTMLResponse)
def not_ready(path: str):
    return HTMLResponse("<!doctype html><meta charset=utf-8><title>MD Lab</title>"
                        "<p>MD Lab is starting. Please try again in a minute.</p>", status_code=503)


class Site:
    """ASGI entry: the real site once its bundle is loaded, the setup page before that."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] in ("http", "websocket") else ""
        site = None
        if not path.startswith("/setup/code"):
            try:
                site = _load_site()
            except Exception as e:  # database not reachable yet: show the waiting page
                print("bundle load failed:", type(e).__name__, e, flush=True)
        await (site or setup)(scope, receive, send)


app = Site()
