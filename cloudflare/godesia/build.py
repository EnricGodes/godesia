#!/usr/bin/env python3
"""Prepara build/ para desplegar el Worker Python de Godesia.

  build/src/            módulos Python: backend/*.py, routing/, answers/ + runtime/*.py
  build/src/_bundle/    HTML y locales (los lee el i18n en el servidor) y JSON de data/
  build/public/         estáticos que Cloudflare sirve sin pasar por Python
                        (todo frontend/ salvo los .html, que necesitan sesión + i18n)

Uso (desde cloudflare/godesia/):  python3 build.py  &&  uv run pywrangler deploy
"""

import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
BACKEND = REPO / "backend"
FRONTEND = REPO / "frontend"
BUILD = HERE / "build"
SRC = BUILD / "src"
PUBLIC = BUILD / "public"

# Módulos que solo usan scripts, Railway o los trabajos pesados (contenedor).
SKIP_MODULES = {"db_volume_migrate", "migrate_json_to_sqlite", "update_nicknames", "dedup_backfill_hashes",
                "geocode_events", "geocode_residences", "sync_photos"}
# test_bank.json (29 MB, banco de tests del admin) y fonts/ (PDF de cementerios) se quedan fuera:
# los usan herramientas que irán al contenedor de trabajos.
DATA_FILES = ["minibios.json", "anecdotas.json", "palazuelos_map.json"]


def main():
    if BUILD.exists():
        shutil.rmtree(BUILD)
    SRC.mkdir(parents=True)
    for p in BACKEND.glob("*.py"):
        if p.stem not in SKIP_MODULES and "_old" not in p.name:
            shutil.copy(p, SRC / p.name)
    for p in BACKEND.glob("*.pkl"):     # modelo del clasificador (el panel muestra si existe)
        shutil.copy(p, SRC / p.name)
    for d in ("routing", "answers"):
        if (BACKEND / d).exists():
            shutil.copytree(BACKEND / d, SRC / d, ignore=shutil.ignore_patterns("__pycache__"))
    for p in (HERE / "runtime").glob("*.py"):
        shutil.copy(p, SRC / p.name)

    bundle_front = SRC / "_bundle" / "frontend"
    for p in FRONTEND.rglob("*"):
        rel = p.relative_to(FRONTEND)
        if p.is_file() and (p.suffix == ".html" or rel.parts[0] == "locales"):
            (bundle_front / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, bundle_front / rel)
    (SRC / "_bundle" / "data").mkdir(parents=True)
    for name in DATA_FILES:
        if (REPO / "data" / name).exists():
            shutil.copy(REPO / "data" / name, SRC / "_bundle" / "data" / name)

    shutil.copytree(FRONTEND, PUBLIC, ignore=shutil.ignore_patterns("*.html", ".DS_Store"))
    n_py = len(list(SRC.rglob("*.py")))
    size = sum(f.stat().st_size for f in SRC.rglob("*") if f.is_file()) / 1e6
    pub = sum(f.stat().st_size for f in PUBLIC.rglob("*") if f.is_file()) / 1e6
    print(f"build/src: {n_py} módulos .py, {size:.1f} MB · build/public: {pub:.1f} MB")


if __name__ == "__main__":
    main()
