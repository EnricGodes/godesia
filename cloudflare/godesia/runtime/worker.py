"""Punto de entrada del Worker Python de Godesia (Cloudflare).

Monta la app FastAPI de backend/app.py tal cual, sobre la réplica en memoria de
runtime/replica.py. En cada petición HTTP:
  1. replica.before(env): carga/sincroniza los datos (y arranca la app la 1.ª vez
     o tras una nueva instantánea de la genealogía);
  2. ejecuta la app guardando la respuesta;
  3. replica.flush(env): manda a D1 lo escrito; si otro isolate escribió antes
     (conflicto) responde 409 para que el cliente reintente;
  4. envía la respuesta.
Los ficheros estáticos (js, css, imágenes) los sirve Cloudflare directamente desde
public/ sin pasar por aquí; el HTML sí pasa (sesión + i18n).
"""

import os
import shutil
from pathlib import Path

# ── Disco en memoria: debe existir antes de importar la app (que monta frontend/) ──
os.environ.setdefault("GODESIA_ROOT", "/tmp/godesia")
HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ["GODESIA_ROOT"])


def _prepare_fs():
    """Copia HTML/locales y JSON de datos al disco en memoria. Hay que repetirlo al
    primer uso: Cloudflare restaura el Worker desde una instantánea de memoria tomada
    al desplegar, y esa instantánea no incluye el disco en memoria."""
    if (ROOT / "frontend").exists():
        return
    (ROOT / "data" / "photos").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copytree(HERE / "_bundle" / "frontend", ROOT / "frontend")
    # Las 2 aportaciones recuperadas del 21/09/2026 ya están en D1: sin esta marca,
    # contributions.init() volvería a crearlas aunque se hubieran borrado a propósito.
    (ROOT / "data" / "photos" / "_contrib").mkdir(parents=True, exist_ok=True)
    (ROOT / "data" / "photos" / "_contrib" / ".seeded_20260921").touch()
    for f in (HERE / "_bundle" / "data").glob("*"):
        shutil.copy(f, ROOT / "data" / f.name)


_prepare_fs()   # también ahora: StaticFiles comprueba el directorio al importar la app

import json  # noqa: E402

from replica import ConflictError, replica  # noqa: E402
import app as godesia  # noqa: E402
import cf_http  # noqa: E402

cf_http.install(godesia.app)

# El adaptador ASGI lanza los eventos de arranque antes de que haya datos: aquí
# startup() se llama a mano, una vez cargada la réplica (ver _ensure_ready).
godesia.app.router.on_startup.clear()

_started_with = None   # snapshot_key con el que se ejecutó startup()


async def _ensure_ready(env, path=""):
    global _started_with
    _prepare_fs()
    await replica.before(env)
    await replica.files_for(env, path)
    if _started_with != replica.snapshot_key:
        # startup() no tiene awaits dentro: corre de una vez, sin peticiones intercaladas,
        # así que apagar la captura del diario mientras dura no se come cambios de nadie.
        replica.set_genealogy_capture(False)
        try:
            await godesia.startup()
        finally:
            replica.set_genealogy_capture(True)
        _started_with = replica.snapshot_key


async def _send_json(send, status, obj):
    body = json.dumps(obj, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


async def asgi_app(scope, receive, send):
    if scope["type"] != "http":
        return await godesia.app(scope, receive, send)
    env = scope["env"]
    cf_http.set_env(env)
    if scope["path"] == "/__selftest" and getattr(env, "GODESIA_SELFTEST", None) == "1":
        try:
            return await _send_json(send, 200, cf_http.selftest())
        except Exception as e:  # noqa: BLE001
            return await _send_json(send, 500, {"run_sync": False, "error": f"{type(e).__name__}: {e}"})
    try:
        await _ensure_ready(env, scope["path"])
    except Exception as e:  # noqa: BLE001
        print(f"[godesia] error preparando datos: {type(e).__name__}: {e}")
        return await _send_json(send, 503, {"error": "Servicio no disponible, reintenta en unos segundos"})

    messages = []

    async def capture(message):
        messages.append(message)

    try:
        await godesia.app(scope, receive, capture)
    except Exception as e:  # noqa: BLE001  (nunca mandar una traza de Python al navegador)
        import traceback
        traceback.print_exc()
        print(f"[godesia] error en {scope['method']} {scope['path']}: {type(e).__name__}: {e}")
        messages = []
        try:
            await replica.flush(env)        # lo que llegara a escribirse antes del error
        except Exception:  # noqa: BLE001
            pass
        return await _send_json(send, 500, {"error": "Error interno"})
    try:
        await replica.flush(env)
    except ConflictError as e:
        return await _send_json(send, 409, {"error": "Otro usuario ha cambiado estos datos a la vez. "
                                                     "Vuelve a intentarlo.", "tables": str(e)})
    except Exception as e:  # noqa: BLE001
        print(f"[godesia] error guardando en D1: {type(e).__name__}: {e}")
        return await _send_json(send, 500, {"error": "No se han podido guardar los cambios"})
    for m in messages:
        await send(m)


from workers import asgi  # noqa: E402

Default = asgi.entrypoint(asgi_app)
