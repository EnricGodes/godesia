"""Servidor del contenedor godesia-jobs: el backend de Godesia tal cual, sobre la réplica.

Disposición como en Railway: /app/{backend,scripts,frontend,data}; los datos se rehacen
en /app/data desde D1 y R2 con runtime/replica.py (la misma que usa el Worker), por la
API interna del Worker godesia-jobs (http_env.py). Además de lo que hace el Worker:

  - _gedcom/ (godes.ged, palazuelos.ged) se baja siempre; las fotos originales solo en
    las rutas que las usan; lo que escriban los trabajos se sube a R2 al acabar la
    petición o cada 5 s, y las fotos nuevas reciben sus miniaturas en R2.
  - Mientras hay un trabajo (hilo del backend o subproceso, p. ej. sync_catalog.py) los
    cambios de genealogía se retienen; si al final son muchos, se publica una
    instantánea nueva de godesia.db en vez de llenar el diario.
  - /__busy dice al Worker si hay trabajo en marcha (para no dormir el contenedor).
"""

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from collections import deque

# Diario del contenedor: copia de stdout/stderr en memoria, subida a R2 (DATA _jobs/container.log)
# cada 5 s con la memoria usada, para poder ver qué pasó si el contenedor muere.
_LOG = deque(maxlen=400)
os.environ.setdefault("GODESIA_TRACE", "1")
_BOOT = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


class _Tee:
    def __init__(self, stream):
        self.stream = stream

    def write(self, data):
        if data.strip():
            _LOG.append(time.strftime("%H:%M:%S ") + data.rstrip())
        return self.stream.write(data)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


sys.stdout = _Tee(sys.stdout)
sys.stderr = _Tee(sys.stderr)


def _mem() -> str:
    def rd(p):
        try:
            return open(p).read().strip()
        except OSError:
            return "?"
    mi = {l.split(":")[0]: l.split()[1] for l in rd("/proc/meminfo").splitlines() if ":" in l}
    st = {l.split(":")[0]: l.split()[1] for l in rd("/proc/self/status").splitlines() if ":" in l}
    du = shutil.disk_usage("/")
    return (f"RSS {int(st.get('VmRSS', 0)) // 1024} MB (pico {int(st.get('VmHWM', 0)) // 1024}), "
            f"libre {int(mi.get('MemAvailable', 0)) // 1024}/{int(mi.get('MemTotal', 0)) // 1024} MB, "
            f"disco libre {du.free // 2**20} MB, hilos {threading.active_count()}, procs {len(_procs)}")

os.environ.setdefault("GODESIA_ROOT", "/app")
ROOT = Path(os.environ["GODESIA_ROOT"])
sys.path[:0] = [str(ROOT / "container"), str(ROOT / "backend")]
# Fotos bajo demanda, aquí y en los subprocesos Python (sitecustomize.py vía PYTHONPATH).
os.environ["PYTHONPATH"] = os.pathsep.join(
    [str(ROOT / "container")] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])
import lazy_photos  # noqa: E402
lazy_photos.install()
(ROOT / "data" / "photos" / "_contrib").mkdir(parents=True, exist_ok=True)
# Las aportaciones recuperadas en 2026 ya están en D1: que contributions.init() no las resiembre.
(ROOT / "data" / "photos" / "_contrib" / ".seeded_20260921").touch()

# ── Trabajos en marcha (hilos del backend y subprocesos) ─────────────────────
_threads: list = []
_procs: list = []
_busy_since = None
_inflight = 0          # peticiones HTTP en curso (una puede durar minutos: arranque + fotos)
_TRACKED_MODULES = {"admin_routes", "palazuelos_routes", "app", "photo_sync", "thumbs", "__main__", "main"}
_orig_start = threading.Thread.start
_orig_popen_init = subprocess.Popen.__init__


def _start(self):
    target = getattr(self, "_target", None)
    if getattr(target, "__module__", None) in _TRACKED_MODULES:
        _threads.append(self)
    return _orig_start(self)


def _popen_init(self, *a, **k):
    _orig_popen_init(self, *a, **k)
    _procs.append(self)


threading.Thread.start = _start
subprocess.Popen.__init__ = _popen_init


def busy():
    global _busy_since
    _threads[:] = [t for t in _threads if t.is_alive()]
    _procs[:] = [p for p in _procs if p.poll() is None]
    now_busy = bool(_threads or _procs or _inflight)
    if now_busy and _busy_since is None:
        _busy_since = time.time()
    elif not now_busy:
        _busy_since = None
    return now_busy


# ── Datos ─────────────────────────────────────────────────────────────────────
import http_env  # noqa: E402
import replica as R  # noqa: E402
from replica import ConflictError, replica  # noqa: E402

env = http_env.Env()
PHOTO_ROUTES = ("/api/admin/import", "/api/admin/photos", "/api/admin/list-photos", "/api/admin/upload-photos",
                "/api/admin/dedup", "/api/admin/palazuelos/photo-compare", "/api/admin/palazuelos/download-photo",
                "/api/admin/palazuelos/pending-photos", "/api/admin/palazuelos/backfill-tags",
                "/api/admin/niches", "/api/admin/niche-photos", "/api/admin/cemeteries", "/api/admin/classifier")
R.FILE_GROUPS.update({
    "files:gedcom": {"base": "photos", "prefix": "_gedcom/", "routes": "*"},
    "files:photos": {"base": "photos", "prefix": "", "flat": True, "lazy": True, "routes": PHOTO_ROUTES},
    # Solo la comparación de fotos usa las miniaturas: bajarlas en cada ruta de Palazuelos
    # añadía ~15 s al despertar el contenedor (p. ej. Crecer el árbol).
    "files:palaz_thumbs": {"base": "photos", "prefix": "_contrib/palaz_thumbs/",
                           "routes": ("/api/admin/palazuelos/photo-compare",)},
    # Banco de preguntas (pestaña Tests): data/ no persiste en el contenedor.
    "files:test_bank": {"base": "data", "prefix": "test_bank.json", "routes": ("/api/tests",),
                        "seed_local": True},
})
replica.hold_genealogy = busy

import app as godesia  # noqa: E402
import thumbs  # noqa: E402

godesia.app.router.on_startup.clear()   # startup() se llama a mano, con los datos ya cargados
_started_with = None


def _add_photo_dims(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS photo_dims (filename TEXT PRIMARY KEY, w INTEGER, h INTEGER)")
    have = {r[0] for r in conn.execute("SELECT filename FROM photo_dims")}
    names = [r[0] for r in conn.execute(
        "SELECT DISTINCT filename FROM photos WHERE filename IS NOT NULL AND lower(filename) NOT LIKE '%.pdf'")]
    rows = []
    for n in names:
        if n not in have:
            size = thumbs.original_size(R.PHOTOS / n)
            if size:
                rows.append((n, size[0], size[1]))
    conn.executemany("INSERT OR REPLACE INTO photo_dims VALUES (?, ?, ?)", rows)
    conn.commit()


async def publish_snapshot(e):
    """Sube una instantánea nueva de godesia.db (lo que hay en el contenedor) y la marca
    vigente, con control de versión: si alguien escribió en el diario mientras tanto, se
    aplica primero su parte y se reintenta. Se llama con replica.lock tomado."""
    global _started_with
    for _ in range(3):
        tmp = Path("/tmp/publish")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        src = sqlite3.connect(R.GENEALOGY)
        dst = sqlite3.connect(tmp / "g.db")
        src.backup(dst)
        src.close()
        for (name,) in dst.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                   "AND name LIKE '\\_cap\\_%' ESCAPE '\\'").fetchall():
            dst.execute(f'DROP TRIGGER "{name}"')
        dst.executescript("DROP TABLE IF EXISTS _sync; DROP TABLE IF EXISTS _changes;")
        _add_photo_dims(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        dst.execute("VACUUM")
        dst.close()
        key = "snapshots/godesia-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-cf.db"
        await e.DATA.put(key, (tmp / "g.db").read_bytes())
        try:
            await e.DB.batch([
                e.DB.prepare("INSERT INTO _cas_fail(x) SELECT 1 FROM _versions WHERE t = 'genealogy' AND v <> ?")
                .bind(replica.versions.get("genealogy", 1)),
                e.DB.prepare("UPDATE _meta SET v = ? WHERE k = 'snapshot_key'").bind(key),
                e.DB.prepare("UPDATE _meta SET v = ? WHERE k = 'snapshot_journal'").bind(str(replica.gj_applied)),
                e.DB.prepare("UPDATE _versions SET v = v + 1 WHERE t = 'genealogy'"),
            ])
        except Exception as ex:  # noqa: BLE001
            if "CHECK constraint" not in str(ex):
                raise
            await replica._apply_journal(e)
            rows = await R._d1(e, "SELECT v FROM _versions WHERE t = 'genealogy'")
            replica.versions["genealogy"] = rows[0]["v"]
            continue
        c = sqlite3.connect(R.GENEALOGY)
        c.execute("DELETE FROM _changes")
        c.commit()
        c.close()
        replica.snapshot_key = key
        replica.versions["genealogy"] = replica.versions.get("genealogy", 1) + 1
        _started_with = key
        print(f"[jobs] instantánea publicada: {key}", flush=True)
        return
    raise ConflictError("genealogy")


replica.publisher = publish_snapshot


def _make_thumbs(keys):
    """Miniaturas en R2 de las fotos nuevas o cambiadas (como thumbs.py en Railway)."""
    for key in keys:
        low = key.lower()
        if "/" in key or not low.endswith((".jpg", ".jpeg", ".png")):
            continue
        src = R.PHOTOS / key
        for w in thumbs.WIDTHS:
            name = key if low.endswith((".jpg", ".jpeg")) else key + ".jpg"
            dst = Path("/tmp/thumbs") / str(w) / name
            try:
                thumbs._make_thumb(src, dst, w)
                env.PHOTOS.put_sync(f"_thumbs/{w}/{name}", dst.read_bytes())
            except Exception as ex:  # noqa: BLE001
                print(f"[jobs] miniatura {w} de {key} falló: {ex}", flush=True)


def _on_files_uploaded(group, keys):
    if group == "files:photos" and keys:
        threading.Thread(target=_make_thumbs, args=(list(keys),), daemon=True).start()


replica.on_files_uploaded = _on_files_uploaded


async def ensure_ready(path):
    global _started_with
    await replica.before(env)
    await replica.files_for(env, path)
    if _started_with != replica.snapshot_key:
        replica.set_genealogy_capture(False)
        try:
            await godesia.startup()
        finally:
            replica.set_genealogy_capture(True)
        _started_with = replica.snapshot_key


async def _send_json(send, status, obj):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": json.dumps(obj, ensure_ascii=False).encode()})


async def _push_log(last=[None]):
    job = []
    try:
        import admin_routes
        job = ["--- importación:", str(admin_routes._job.get("status")), *admin_routes._job.get("log", [])[-60:]]
    except Exception:  # noqa: BLE001
        pass
    body = "\n".join([f"arranque {_BOOT}  ahora {time.strftime('%H:%M:%S')}  {_mem()}", *_LOG, *job]) + "\n"
    if body != last[0]:
        last[0] = body
        await env.DATA.put(f"_jobs/container-{_BOOT}.log", body.encode())


async def _flush_loop():
    while True:
        await asyncio.sleep(5)
        try:
            await _push_log()
        except Exception:  # noqa: BLE001
            pass
        try:
            if replica.loaded:
                await replica.flush(env)
        except Exception as ex:  # noqa: BLE001
            print(f"[jobs] flush periódico: {type(ex).__name__}: {ex}", flush=True)


async def asgi(scope, receive, send):
    if scope["type"] == "lifespan":
        task = None
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                # Hilos de sobra: la bajada de fotos (16 a la vez) no debe dejar en cola las
                # consultas a D1 de las demás peticiones (con ¼ de vCPU el defecto son 5).
                from concurrent.futures import ThreadPoolExecutor
                asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=64))
                task = asyncio.create_task(_flush_loop())
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                if task:
                    task.cancel()
                try:
                    if replica.loaded:
                        await replica.flush(env)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return await godesia.app(scope, receive, send)
    path = scope["path"]
    if path == "/__busy":
        b = busy()
        return await _send_json(send, 200, {"busy": b, "since": _busy_since or time.time()})
    global _inflight
    _inflight += 1
    try:
        await _handle(scope, receive, send, path)
    finally:
        _inflight -= 1


async def _handle(scope, receive, send, path):
    t0 = time.time()
    try:
        await ensure_ready(path)
    except Exception as ex:  # noqa: BLE001
        traceback.print_exc()
        return await _send_json(send, 503, {"detail": f"Preparando datos: {type(ex).__name__}"})
    messages = []

    async def capture(m):
        messages.append(m)

    t1 = time.time()
    try:
        await godesia.app(scope, receive, capture)
    except Exception as ex:  # noqa: BLE001
        traceback.print_exc()
        messages = []
        await _send_json(send, 500, {"detail": f"Error interno: {type(ex).__name__}"})
        return
    t2 = time.time()
    try:
        await replica.flush(env)
    except ConflictError as ex:
        return await _send_json(send, 409, {"detail": "Otro usuario ha cambiado estos datos a la vez. "
                                                      "Vuelve a intentarlo.", "tables": str(ex)})
    t3 = time.time()
    if t3 - t0 > 1:
        print(f"[lento] {path}: preparar {t1 - t0:.1f}s, app {t2 - t1:.1f}s, guardar {t3 - t2:.1f}s",
              flush=True)
    for m in messages:
        await send(m)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(asgi, host="0.0.0.0", port=8080, lifespan="on", timeout_graceful_shutdown=25,
                log_level="warning")
