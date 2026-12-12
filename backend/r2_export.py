"""Exportador TEMPORAL del volumen de Railway a R2 (migración a Cloudflare, Fase 1).

Copia de servidor a servidor las fotos del volumen (`data/photos/`) al bucket R2
`godesia-photos`, a través del Worker `godesia-ingest` (cloudflare/godesia-ingest/),
sin credenciales S3. Es incremental: pregunta al Worker qué ficheros le faltan (o
tienen otro tamaño) y solo envía esos, así que se puede repetir antes del corte.

Qué se copia (clave en R2 = ruta relativa dentro de data/photos/):
  - ficheros sueltos de data/photos/ (fotos GEDCOM y de nichos)
  - _thumbs/**                  miniaturas ya generadas
  - _gedcom/*.ged               godes.ged y palazuelos.ged
  - _contrib/palaz_thumbs/**    miniaturas de fotos de Palazuelos
  - _contrib/suggestions/**     adjuntos de las aportaciones (Fase 2)
  - _contrib/unresolved_queries.jsonl  preguntas que el router no supo responder
  - data/anecdotas.json, minibios.json, test_bank.json → _data/ (fuera del volumen, en el repo)
NUNCA: _auth/, _db/ ni bases de datos (las BD van a D1 con d1_export.py).

Los ficheros que cambian sin cambiar de tamaño (_contrib, _gedcom, _data) se comparan
por MD5. Al terminar se borran de R2 los adjuntos de aportaciones que ya no existen
aquí y se marcan en D1 (_versions) los grupos de ficheros, para que los Workers los
vuelvan a leer.

Se activa solo si Railway tiene R2_EXPORT_TOKEN y R2_INGEST_URL; las rutas exigen la
cabecera X-Export-Token (las /api/admin/* no piden sesión). Se borra tras el corte.
"""

import hashlib
import json
import mimetypes
import os
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException

router = APIRouter()

import paths

PHOTOS_DIR = paths.ROOT / "data" / "photos"
BATCH = 400
WORKERS = 4
UA = "godesia-r2-export/1.0"

_lock = threading.Lock()
_state: dict = {"running": False}


def _token_ok(token):
    expected = os.environ.get("R2_EXPORT_TOKEN")
    if not expected or not os.environ.get("R2_INGEST_URL"):
        raise HTTPException(status_code=404)
    if token != expected:
        raise HTTPException(status_code=401)


def _wanted(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    if rel == "_contrib/unresolved_queries.jsonl":
        return True
    if name.startswith(".") or name.endswith((".db", "-wal", "-shm", ".jsonl", ".seed")):
        return False
    if len(parts) == 1:
        return True
    if parts[0] == "_thumbs":
        return True
    if parts[0] == "_gedcom":
        return name.lower().endswith(".ged")
    if parts[0] == "_contrib" and len(parts) > 2 and parts[1] in ("palaz_thumbs", "suggestions"):
        return True
    return False


DATA_FILES = ("anecdotas.json", "minibios.json", "test_bank.json")
FILE_GROUPS = ("files:photos", "files:gedcom", "files:palaz_thumbs", "files:suggestions",
               "files:queries", "files:anecdotes", "files:minibios", "files:test_bank")


def _path(key: str) -> Path:
    if key.startswith("_data/"):
        return paths.ROOT / "data" / key[len("_data/"):]
    return PHOTOS_DIR / key


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect():
    items = []
    for p in PHOTOS_DIR.rglob("*"):
        if p.is_file() and not p.is_symlink():
            rel = p.relative_to(PHOTOS_DIR).as_posix()
            if _wanted(rel):
                items.append({"key": rel, "size": p.stat().st_size})
    for name in DATA_FILES:
        p = paths.ROOT / "data" / name
        if p.is_file():
            items.append({"key": "_data/" + name, "size": p.stat().st_size})
    for it in items:
        if it["key"].startswith(("_contrib/suggestions/", "_contrib/unresolved", "_gedcom/", "_data/")):
            it["md5"] = _md5(_path(it["key"]))
    return items


def _call(method, path, data=None, headers=None):
    base = os.environ["R2_INGEST_URL"].rstrip("/")
    h = {"x-ingest-token": os.environ["R2_EXPORT_TOKEN"], "User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read() or b"{}")


def _upload(key: str):
    path = _path(key)
    ctype = mimetypes.guess_type(key)[0] or "application/octet-stream"
    for attempt in range(3):
        try:
            with open(path, "rb") as f:
                data = f.read()
            _call("PUT", "/o/" + urllib.parse.quote(key, safe=""), data,
                  {"Content-Type": ctype, "Content-Length": str(len(data))})
            return len(data), None
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            time.sleep(2 * (attempt + 1))
    return 0, f"{key}: {err}"


def _run(dry_run: bool):
    st = _state
    try:
        items = _collect()
        st.update(total=len(items), total_bytes=sum(i["size"] for i in items), phase="comprobando")
        missing = []
        for i in range(0, len(items), BATCH):
            res = _call("POST", "/missing", json.dumps({"items": items[i:i + BATCH]}).encode(),
                        {"Content-Type": "application/json"})
            missing += res.get("missing", [])
            st["rejected"] += res.get("rejected", [])
            st["checked"] = min(i + BATCH, len(items))
        sizes = {i["key"]: i["size"] for i in items}
        st.update(missing=len(missing), missing_bytes=sum(sizes[k] for k in missing))
        if dry_run:
            st["phase"] = "terminado (simulación)"
            return
        st["phase"] = "subiendo"
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for n, err in pool.map(_upload, missing):
                if err:
                    st["errors"].append(err)
                else:
                    st["uploaded"] += 1
                    st["uploaded_bytes"] += n
        st["phase"] = "limpiando"
        keep = [i["key"] for i in items if i["key"].startswith("_contrib/suggestions/")]
        res = _call("POST", "/prune", json.dumps({"prefix": "_contrib/suggestions/", "keep": keep}).encode(),
                    {"Content-Type": "application/json"})
        st["pruned"] = len(res.get("deleted", []))
        keep = [i["key"] for i in items if "/" not in i["key"]]
        if len(keep) > 1000:            # defensa: con el volumen vacío no se borra nada
            res = _call("POST", "/prune", json.dumps({"prefix": "", "keep": keep}).encode(),
                        {"Content-Type": "application/json"})
            st["pruned_photos"] = res.get("deleted", [])
        _call("POST", "/d1/exec", json.dumps({"statements": [
            {"sql": "INSERT INTO _versions(t, v) VALUES (?, 2) ON CONFLICT(t) DO UPDATE SET v = v + 1",
             "params": [g]} for g in FILE_GROUPS]}).encode(), {"Content-Type": "application/json"})
        st["phase"] = "terminado"
    except Exception as e:  # noqa: BLE001
        st["phase"] = "error"
        st["errors"].append(f"{type(e).__name__}: {e}")
    finally:
        st["running"] = False
        st["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@router.post("/api/admin/r2-export")
def start_export(dry_run: bool = False, x_export_token: str = Header(None)):
    _token_ok(x_export_token)
    with _lock:
        if _state.get("running"):
            raise HTTPException(status_code=409, detail="Ya hay una exportación en marcha")
        _state.clear()
        _state.update(running=True, phase="listando", dry_run=dry_run, total=0, total_bytes=0, checked=0,
                      missing=0, missing_bytes=0, uploaded=0, uploaded_bytes=0, errors=[], rejected=[],
                      started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        threading.Thread(target=_run, args=(dry_run,), daemon=True).start()
    return {"ok": True, "dry_run": dry_run}


@router.get("/api/admin/r2-export/status")
def export_status(x_export_token: str = Header(None)):
    _token_ok(x_export_token)
    out = dict(_state)
    out["errors"] = out.get("errors", [])[-20:]
    out["errors_count"] = len(_state.get("errors", []))
    return out


# ── Modo mudanza (corte a Cloudflare): Railway en solo lectura ────────────────────
# Con el modo activo, toda petición que escribe (cualquier método que no sea GET/HEAD/
# OPTIONS) recibe 503 salvo la propia exportación. Se guarda en el volumen para que
# sobreviva a un reinicio. Se activa y desactiva con X-Export-Token.
_MAINT_FILE = PHOTOS_DIR / "_contrib" / ".maintenance"
_maint = {"on": _MAINT_FILE.exists()}
_MAINT_EXEMPT = ("/api/admin/r2-export", "/api/admin/d1-export", "/api/admin/maintenance")


@router.post("/api/admin/maintenance")
def set_maintenance(on: bool, x_export_token: str = Header(None)):
    _token_ok(x_export_token)
    if on:
        _MAINT_FILE.parent.mkdir(parents=True, exist_ok=True)
        _MAINT_FILE.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    else:
        _MAINT_FILE.unlink(missing_ok=True)
    _maint["on"] = on
    return {"maintenance": on}


async def maintenance_middleware(request, call_next):
    if (_maint["on"] and request.method not in ("GET", "HEAD", "OPTIONS")
            and not request.url.path.startswith(_MAINT_EXEMPT)):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=503, content={
            "detail": "Godesia se está mudando de servidor. Vuelve a intentarlo en unos minutos.",
            "error": "maintenance"})
    return await call_next(request)
