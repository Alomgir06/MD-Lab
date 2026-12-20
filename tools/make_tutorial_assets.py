"""Turn the video tutorial MP4 (+ its .srt captions) into HLS asset zips for /setup/assets.

The host limits one upload to about 4.5 MB, so the video is cut into ~6 s HLS segments and packed into
several zips of under 4 MB. Each zip holds entries named tutorial/NAME, stored as media/tutorial/NAME and
served by /media/tutorial/NAME. Needs ffmpeg.

Usage: python3 tools/make_tutorial_assets.py VIDEO.mp4 CAPTIONS.srt OUTDIR
Prints each zip with its sha256; add the hashes (comma-separated) to MDLAB_ASSET_SHA256, redeploy,
then upload every zip at /setup/assets."""
import hashlib, os, subprocess, sys, tempfile, zipfile

video, srt, out = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
d = tempfile.mkdtemp()
subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", video, "-c:v", "libx264", "-preset", "slow",
                "-crf", "23", "-maxrate", "1600k", "-bufsize", "3200k", "-profile:v", "high", "-level", "4.0",
                "-pix_fmt", "yuv420p", "-g", "180", "-keyint_min", "180", "-sc_threshold", "0", "-c:a", "aac",
                "-b:a", "128k", "-ac", "2", "-f", "hls", "-hls_time", "6", "-hls_playlist_type", "vod",
                "-hls_segment_filename", os.path.join(d, "tutorial-%03d.ts"), os.path.join(d, "tutorial.m3u8")], check=True)
subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", "5", "-i", video, "-frames:v", "1",
                "-q:v", "4", os.path.join(d, "tutorial-poster.jpg")], check=True)
vtt = ["WEBVTT", ""]
for blk in open(srt, encoding="utf-8").read().replace("\r", "").strip().split("\n\n"):
    lines = blk.split("\n")
    if len(lines) >= 3:
        vtt += [lines[1].replace(",", ".")] + lines[2:] + [""]
open(os.path.join(d, "tutorial-en.vtt"), "w", encoding="utf-8").write("\n".join(vtt))

groups, cur = [], ["tutorial.m3u8", "tutorial-poster.jpg", "tutorial-en.vtt"]
size = sum(os.path.getsize(os.path.join(d, f)) for f in cur)
for f in sorted(x for x in os.listdir(d) if x.endswith(".ts")):
    s = os.path.getsize(os.path.join(d, f))
    if size + s > 3_900_000:
        groups.append(cur); cur, size = [], 0
    cur.append(f); size += s
groups.append(cur)
for i, g in enumerate(groups, 1):
    path = os.path.join(out, f"tutorial-assets-{i}.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for f in g:
            info = zipfile.ZipInfo("tutorial/" + f, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, open(os.path.join(d, f), "rb").read())
    print(path, os.path.getsize(path), hashlib.sha256(open(path, "rb").read()).hexdigest())
