"""Pack server/app.py (as mdlab_site.py), the helper modules next to it, server/templates and the small static files (CSS, JS, logo)
and server/changelog.json
into one zip for the Vercel loader. Static files in the bundle are served before any copy in the database.
Usage: python3 tools/make_code_bundle.py OUT.zip   -> prints the sha256 to put in MDLAB_CODE_SHA256."""
import hashlib, os, sys, zipfile
root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server")
out = sys.argv[1]
items = [("mdlab_site.py", os.path.join(root, "app.py"))]
# Helper modules next to app.py (input_checks.py, failure_reasons.py) are imported by name.
items += sorted((f, os.path.join(root, f)) for f in os.listdir(root) if f.endswith(".py") and f != "app.py")
tdir = os.path.join(root, "templates")
items += sorted(("templates/" + f, os.path.join(tdir, f)) for f in os.listdir(tdir) if f.endswith(".html"))
if os.path.exists(os.path.join(root, "changelog.json")):  # the What's new entries, read next to the app
    items.append(("changelog.json", os.path.join(root, "changelog.json")))
sdir = os.path.join(root, "static")
items += sorted(("static/" + f, os.path.join(sdir, f)) for f in os.listdir(sdir) if f.endswith((".css", ".js", ".json", ".svg", ".webp", ".png", ".ico", ".jpg")))
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for name, path in items:
        info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        z.writestr(info, open(path, "rb").read())
print(hashlib.sha256(open(out, "rb").read()).hexdigest())
