"""Bind every static asset to this commit; replace only the SPA builder on receipt."""
import hashlib
import json
import os
from pathlib import Path
import sys

root = Path(sys.argv[1])
if root.is_symlink() or not (root / 'index.html').is_file():
    raise SystemExit('missing SPA entry point')
files = {}
for p in root.rglob('*'):
    if p.is_symlink() or not (p.is_file() or p.is_dir()):
        raise SystemExit('unexpected file type')
    if p.is_file():
        files[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
if not any(k.endswith('.js') for k in files):
    raise SystemExit('missing JavaScript')
identity = hashlib.sha256(json.dumps([os.environ['GITHUB_SHA'], files], sort_keys=True).encode()).hexdigest()
print('digest=' + identity)
if root == Path('rivet-spa'):
    if identity != os.environ['EXPECTED']:
        raise SystemExit('SPA payload mismatch')
    dockerfile = Path('Dockerfile')
    text = dockerfile.read_text()
    first = text.index('# --- Stage 1:')
    second = text.index('# --- Stage 2:', first)
    dockerfile.write_text(text[:first] + 'FROM scratch AS frontend\nCOPY rivet-spa/ /app/build/\n\n' + text[second:])
