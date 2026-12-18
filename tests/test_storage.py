"""Checks the job file flow used on Vercel/Postgres: inputs, results uploaded in pieces, figures, zip, samples.

Start a server (SQLite or Postgres) with MDLAB_WORKER_TOKEN=wt, then:
    python tests/test_storage.py http://127.0.0.1:8770 path/to/protein.pdb
"""
from __future__ import annotations

import http.cookiejar
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.error
import urllib.request
import uuid
import zipfile

BASE = sys.argv[1].rstrip("/")
PDB = sys.argv[2]
TOKEN = os.environ.get("MDLAB_WORKER_TOKEN", "wt")
SAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "static", "samples")
n_ok = 0


def check(c, m):
    global n_ok
    if not c:
        raise AssertionError(m)
    n_ok += 1
    print("  ok:", m)


def multipart(fields, files):
    b = uuid.uuid4().hex
    buf = io.BytesIO()
    for k, v in fields.items():
        buf.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (fn, content) in files.items():
        buf.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\n\r\n'.encode())
        buf.write(content + b"\r\n")
    buf.write(f"--{b}--\r\n".encode())
    return buf.getvalue(), f"multipart/form-data; boundary={b}"


def wapi(path, body=None, files=None, raw=False):
    h = {"Authorization": f"Bearer {TOKEN}"}
    data = None
    if files is not None:
        data, h["Content-Type"] = multipart(body or {}, files)
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(BASE + path, data=data, headers=h,
                                                       method="POST" if data is not None else "GET")) as r:
        if r.status == 204:
            return None
        p = r.read()
        return p if raw else json.loads(p or b"null")


jar = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def get(path):
    with op.open(BASE + path) as r:
        return r.status, r.read(), r.headers


def csrf(path):
    return re.search(rb'name="csrf" value="([^"]+)"', get(path)[1]).group(1).decode()


email = f"st{uuid.uuid4().hex[:6]}@test.local"
data = urllib.parse.urlencode({"csrf": csrf("/signup"), "email": email, "name": "S", "password": "studentpass1"}).encode()
op.open(BASE + "/signup", data=data)
body, ct = multipart({"csrf": csrf("/submit"), "name": "store", "system_type": "protein", "prod_ns": "0.05",
                      "timestep_fs": "4", "equil_ns": "0.02", "save_ps": "1"},
                     {"protein_file": ("p.pdb", open(PDB, "rb").read())})
r = op.open(urllib.request.Request(BASE + "/submit", data=body, headers={"Content-Type": ct}))
jid = r.geturl().rsplit("/", 1)[-1]
check(re.fullmatch(r"[0-9a-f]{12}", jid), "job submitted " + jid)

wid = wapi("/api/worker/register", {"name": "t", "capabilities": {"engines": ["openmm"]}})["worker_id"]
job = None
for _ in range(50):  # other queued jobs from earlier tests may come first
    j = wapi("/api/worker/claim", {"worker_id": wid})
    if j is None:
        break
    if j["id"] == jid:
        job = j
        break
    wapi(f"/api/worker/jobs/{j['id']}/finish", {"worker_id": wid, "status": "failed", "error": "skip"}, files={})
check(job and job["inputs"] == ["protein.pdb"] or job and "protein.pdb" in job["inputs"], "worker sees the input")
inp = wapi(f"/api/worker/jobs/{jid}/input/protein.pdb", raw=True)
check(inp == open(PDB, "rb").read(), "input file comes back unchanged")

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for fn in sorted(os.listdir(SAMPLES)):
        z.write(os.path.join(SAMPLES, fn), fn)
    z.writestr("log.txt", "line1\nline2\nfinished\n")
blob = buf.getvalue()
piece = 3 * 1024 * 1024
pieces = [blob[i:i + piece] for i in range(0, len(blob), piece)]
check(len(pieces) >= 2, f"results split into {len(pieces)} pieces ({len(blob) // 1024} KB)")
for i, ch in enumerate(pieces):
    wapi(f"/api/worker/jobs/{jid}/part", {"worker_id": wid, "index": i}, files={"part": (f"p{i}", ch)})
wapi(f"/api/worker/jobs/{jid}/finish", {"worker_id": wid, "status": "done", "error": "", "parts": len(pieces)}, files={})

st, page, _ = get(f"/jobs/{jid}")
check(b"Backbone RMSD" in page or b"RMSD" in page, "job page lists figures")
st, png, h = get(f"/jobs/{jid}/files/rmsd.png")
check(png == open(os.path.join(SAMPLES, "rmsd.png"), "rb").read(), "figure downloads unchanged")
st, pdf, h = get(f"/jobs/{jid}/files/report.pdf")
check(len(pdf) == os.path.getsize(os.path.join(SAMPLES, "report.pdf")), "4 MB PDF report streams whole")
st, zb, h = get(f"/jobs/{jid}/download")
with zipfile.ZipFile(io.BytesIO(zb)) as z:
    names = z.namelist()
check(any(n.endswith("/report.pdf") for n in names) and len(names) >= 40, f"zip has {len(names)} files")
status = json.loads(get(f"/api/jobs/{jid}/status")[1])
check(status["status"] == "done" and "finished" in (status["log_tail"] or ""), "status done with log tail")
st, page, _ = get("/samples")
check(b"/media/samples/" in page, "samples page uses /media")

# Publication formats
st, page, _ = get(f"/jobs/{jid}")
check(b"/export/rmsd.tiff" in page and b"/export/rmsd.xvg" in page and b"export-all/eps.zip" in page,
      "job page offers TIFF, XVG and zip-of-all links")
check(b"Structures and trajectory" in page and b"average_structure.pdb" in page, "job page lists structure files")
check(b"/export/dssp.xvg" not in page, "no XVG link for the DSSP letter table")
magic = {"png": b"\x89PNG", "jpg": b"\xff\xd8", "tiff": (b"II*\x00", b"MM\x00*"), "pdf": b"%PDF", "eps": b"%!PS",
         "xlsx": b"PK"}
for fmt, m in magic.items():
    st, b, h = get(f"/jobs/{jid}/export/rmsd.{fmt}")
    check(b.startswith(m) and "attachment" in h.get("Content-Disposition", ""), f"rmsd.{fmt} downloads ({len(b) // 1024} KB)")
st, b, _ = get(f"/jobs/{jid}/export/rmsd.svg")
check(b"<svg" in b[:2000], "rmsd.svg is SVG")
from PIL import Image
im = Image.open(io.BytesIO(get(f"/jobs/{jid}/export/rmsd.tiff")[1]))
check(round(im.info["dpi"][0]) == 300 and im.mode == "RGB", "TIFF is 300 dpi RGB")
st, b, _ = get(f"/jobs/{jid}/export/rmsd.xvg")
check(b"@    title" in b and b"\n0.01 0.658727" in b, "XVG has Grace header and data")
st, b, _ = get(f"/jobs/{jid}/export/clusters.xvg")
check(b"\n1 53 26.5 0.42" in b, "labelled rows become 1, 2, ... in XVG")
st, b, _ = get(f"/jobs/{jid}/export/contact_map.xvg")
check(b"@TYPE xyz" in b, "matrix table becomes x y value triples")
st, b, _ = get(f"/jobs/{jid}/export/rmsd.tsv")
check(b.startswith(b"time_ns\tbackbone_rmsd_A\n"), "TSV")
try:
    get(f"/jobs/{jid}/export/dssp.xvg")
    check(False, "dssp.xvg should be refused")
except urllib.error.HTTPError as e:
    check(e.code == 415, "dssp.xvg explains it has text cells")
from openpyxl import load_workbook
wb = load_workbook(io.BytesIO(get(f"/jobs/{jid}/export/dssp.xlsx")[1]))
check(wb.active["B2"].value == "C" and wb.active["A2"].value == 0.005, "Excel keeps numbers as numbers and text as text")
st, zb, _ = get(f"/jobs/{jid}/export-all/tiff.zip")
with zipfile.ZipFile(io.BytesIO(zb)) as z:
    tn = z.namelist()
check(len(tn) >= 20 and all(n.endswith(".tiff") for n in tn), f"all figures as TIFF: {len(tn)} files")
st, zb, _ = get(f"/jobs/{jid}/export-all/xlsx.zip")
with zipfile.ZipFile(io.BytesIO(zb)) as z:
    check(len(z.namelist()) >= 20, "all data as Excel")
st, b, _ = get(f"/jobs/{jid}/files/frames_multimodel.pdb")
check(b == open(os.path.join(SAMPLES, "frames_multimodel.pdb"), "rb").read(), "PDB comes back unchanged (stored compressed)")
st, b, _ = get(f"/jobs/{jid}/files/dssp.eps")
check(b == open(os.path.join(SAMPLES, "dssp.eps"), "rb").read(), "3 MB EPS comes back unchanged")
for path in ("/samples/export/rmsd.tiff", "/samples/export/rmsd.eps", "/samples/export/rmsd.xlsx",
             "/samples/export-all/pdf.zip", "/media/samples/average_structure.pdb"):
    st, b, _ = get(path)
    check(st == 200 and len(b) > 500, "sample " + path)
st, page, _ = get("/samples")
check(b"/samples/export/rmsd.jpg" in page and b"Structures and trajectory" in page, "sample page has download menus")
print(f"\nall {n_ok} storage checks passed")
