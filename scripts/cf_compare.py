#!/usr/bin/env python3
"""Compara Railway y Cloudflare petición a petición (migración, Fase 5).

Pide lo mismo a dos servidores y compara código HTTP y JSON (normalizado: sin campos
que cambian solos, como horas o memoria). Rutas: todas las GET sin parámetros de la
app (las saca de app.py), más muestras con identificadores de persona.

    python3 scripts/cf_compare.py --a https://godes.org --b https://nuevo.godes.org \
        [--cookie-a godesia_session=…] [--cookie-b godesia_session=…] [--only /api/admin]

Sin cookie, las rutas que piden sesión dan 401 en los dos lados (también se compara).
Temporal: se borra tras el corte.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VOLATILE = re.compile(r"(^|_)(at|time|times|ts|now|uptime|memory|rss|elapsed|duration|age|seen|"
                      r"expires|took|ms|seconds|pid|cache|loaded)$|^(log|logs)$", re.I)
SKIP = re.compile(r"/(logs|status)$|/stream|/export|/download|/backup|/pdf$|/r2-export|/d1-export|"
                  r"/maintenance|/llm/usage|/memory")
PERSONS = ["@I1@", "@I4@", "@I11@", "@I16@", "@I118@", "@I34@", "@I200@", "@I500@"]
WITH_ID = ["/api/dossier/{p}", "/api/tree/{p}", "/api/admin/palazuelos/transfer/{p}",
           "/api/admin/palazuelos/expansion?person_id={p}&distance=1"]


def routes():
    os.environ.setdefault("AUTH_DISABLED", "1")
    sys.path.insert(0, str(ROOT / "backend"))
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        import app
    out = []
    for r in app.app.routes:
        if "GET" in (getattr(r, "methods", None) or ()) and "{" not in r.path and r.path.startswith("/api/"):
            if not SKIP.search(r.path):
                out.append(r.path)
    out += [t.format(p=p) for t in WITH_ID for p in PERSONS]
    out += ["/api/search?q=Godes", "/api/search?q=Palazuelos", "/api/birthdays", "/api/stats"]
    return sorted(set(out))


def fetch(base, path, cookie):
    req = urllib.request.Request(base.rstrip("/") + path, headers={
        "User-Agent": "godesia-cf-compare/1.0", **({"Cookie": cookie} if cookie else {})})
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}", time.time() - t
    try:
        body = json.loads(raw)
    except ValueError:
        body = raw[:200].decode("utf-8", "replace") if code >= 400 else f"<{len(raw)} bytes>"
    return code, body, time.time() - t


def norm(x):
    if isinstance(x, dict):
        return {k: norm(v) for k, v in sorted(x.items()) if not VOLATILE.search(k)}
    if isinstance(x, list):
        return [norm(v) for v in x]
    return x


def first_diff(a, b, path="$"):
    if type(a) is not type(b):
        return f"{path}: {type(a).__name__} ≠ {type(b).__name__}"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}: solo en {'B' if k not in a else 'A'}"
            d = first_diff(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} elementos ≠ {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = first_diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    return None if a == b else f"{path}: {str(a)[:80]!r} ≠ {str(b)[:80]!r}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--b", required=True)
    ap.add_argument("--cookie-a")
    ap.add_argument("--cookie-b")
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    paths = [p for p in routes() if p.startswith(args.only)]

    def one(p):
        return p, fetch(args.a, p, args.cookie_a), fetch(args.b, p, args.cookie_b)

    same = diff = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for p, (ca, ba, ta), (cb, bb, tb) in pool.map(one, paths):
            d = f"HTTP {ca} ≠ {cb}" if ca != cb else first_diff(norm(ba), norm(bb))
            if d:
                diff += 1
                print(f"✗ {p}  [{ta:.1f}s / {tb:.1f}s]  {d}")
            else:
                same += 1
                print(f"✓ {p}  {ca}  [{ta:.1f}s / {tb:.1f}s]")
    print(f"\n{same} iguales, {diff} distintas de {len(paths)}")
    sys.exit(1 if diff else 0)


if __name__ == "__main__":
    main()
