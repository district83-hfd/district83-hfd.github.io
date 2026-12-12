#!/usr/bin/env python3
"""District 83: push changed public site files to the Cloudflare Worker copy of the dashboard.

PUT <D83_CF_UPLOAD_URL>/<key> with "Authorization: Bearer <D83_CF_UPLOAD_SECRET>" (stdlib only). The Worker writes the
file into its private R2 bucket. Only files whose SHA-256 changed since the last upload are sent (state file); on a
fresh state the Worker's manifest (POST /_manifest) seeds it, so a new Actions run does not re-upload everything.
Only public site files: .git/.github/backup/source_data, dotfiles and *.py/*.sh/*.db/*.env/*.enc are never sent.
Skips cleanly when D83_CF_UPLOAD_SECRET is unset. Never prints the secret.
Usage: python3 cf_sync.py SITE_DIR [--state FILE] [--dry-run] [--all] [--budget SECONDS]
"""
import hashlib, json, os, sys, time, urllib.parse, urllib.request

DEFAULT_URL = "https://d83-hfd.district83-hfd.workers.dev/_upload"
SKIP_DIRS = {"backup", "source_data", "node_modules", "__pycache__", "_upload", "_manifest"}
SKIP_EXT = (".py", ".sh", ".db", ".env", ".enc", ".pyc", ".log", ".lock", ".sqlite")
TIMEOUT, RETRIES = 15, 2
UA = "d83-collector/1.0"

def site_files(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            if f.startswith(".") or f.endswith(SKIP_EXT): continue
            p = os.path.join(d, f)
            yield os.path.relpath(p, root).replace(os.sep, "/"), p

def _req(url, secret, method, data=None, headers=None):
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Authorization", "Bearer " + secret); r.add_header("User-Agent", UA)
    for k, v in (headers or {}).items(): r.add_header(k, v)
    with urllib.request.urlopen(r, timeout=TIMEOUT) as resp:
        return resp.status, resp.read()

def manifest(base, secret):
    root = base.rsplit("/_upload", 1)[0]
    st, body = _req(root + "/_manifest", secret, "POST", data=b"")
    return json.loads(body) if st == 200 else {}

def sync_dir(root, state_path=None, dry=False, force=False, budget=None, log=print):
    """Returns (uploaded, failed). Never raises for network errors."""
    secret = os.environ.get("D83_CF_UPLOAD_SECRET", "").strip()
    base = (os.environ.get("D83_CF_UPLOAD_URL", "").strip() or DEFAULT_URL).rstrip("/")
    if not secret and not dry:
        return 0, 0
    state_path = state_path or os.path.join(os.path.dirname(os.path.abspath(root)), ".cf_sync_state.json")
    try: state = json.load(open(state_path))
    except Exception: state = {}
    if not state and not dry and not force:
        try: state = {k: v for k, v in manifest(base, secret).items() if v}; log(f"cf_sync: seeded {len(state)} hashes from the Worker")
        except Exception as e: log(f"cf_sync: manifest unavailable ({getattr(e, 'code', '') or type(e).__name__})")
    t0 = time.time()
    items = sorted(site_files(root), key=lambda kv: kv[0] == "index.html")   # index.html last
    sent = fails = 0
    for key, p in items:
        if budget and time.time() - t0 > budget and key != "index.html": break
        try: body = open(p, "rb").read()
        except OSError: continue
        h = hashlib.sha256(body).hexdigest()
        if not force and state.get(key) == h: continue
        if dry: log(f"cf_sync: would upload {key} ({len(body)} bytes)"); sent += 1; continue
        for i in range(RETRIES + 1):
            try:
                _req(base + "/" + urllib.parse.quote(key, safe="/-_.~"), secret, "PUT", data=body,
                     headers={"Content-Type": "application/octet-stream", "X-Content-SHA256": h})
                state[key] = h; sent += 1; break
            except Exception as e:
                if i == RETRIES: fails += 1; log(f"cf_sync: !!! {key} failed ({getattr(e, 'code', '') or type(e).__name__})")
                else: time.sleep(1 + i)
    if not dry:
        try:
            tmp = state_path + ".tmp"; json.dump(state, open(tmp, "w")); os.replace(tmp, state_path)
        except OSError: pass
    if sent or fails: log(f"cf_sync: {sent} uploaded, {fails} failed, {len(items)} checked, {time.time() - t0:.1f}s")
    return sent, fails

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0].startswith("-"): sys.exit(__doc__)
    opt = lambda n: a[a.index(n) + 1] if n in a else None
    s, f = sync_dir(a[0], opt("--state"), dry="--dry-run" in a, force="--all" in a,
                    budget=float(opt("--budget")) if opt("--budget") else None)
    sys.exit(1 if f else 0)
