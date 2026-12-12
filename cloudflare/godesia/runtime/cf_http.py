"""Adaptaciones del backend al Worker de Cloudflare: red con fetch, sin hilos, fotos en R2.

El backend usa urllib (no hay sockets en el Worker) y hilos (tampoco). install()
sustituye los pocos puntos que lo necesitan en las peticiones de usuario:
  - mailer.send_email        → fetch síncrono (run_sync) a Resend
  - notifications.run_in_background → se ejecuta en el momento (no hay hilos)
  - gemini_client.agenerate  → fetch asíncrono
  - /photos, /cemetery_photos, /thumbs → ficheros del bucket R2 godesia-photos
Las rutas de admin que lanzan procesos o descargas largas irán al contenedor (Fase 4).
"""

import json

import js
from pyodide.ffi import run_sync, to_js

import gemini_client
import mailer
import notifications

_env = None
PHOTO_CACHE_CONTROL = "private, max-age=2592000, immutable"
THUMB_WIDTHS = {"160", "480", "1200"}
_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
          "webp": "image/webp", "pdf": "application/pdf", "heic": "image/heic"}


def _obj(d):
    return to_js(d, dict_converter=js.Object.fromEntries)


async def afetch(url, method="GET", headers=None, body=None):
    opts = {"method": method, "headers": headers or {}}
    if body is not None:
        opts["body"] = body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else body
    resp = await js.fetch(url, _obj(opts))
    buf = await resp.arrayBuffer()
    raw = bytes(buf.to_py() if hasattr(buf, "to_py") else buf)
    return resp.status, raw


def _send_email(to, subject, html):
    built = mailer.build_request(to, subject, html)
    if built is None:
        print("[mailer] RESEND_API_KEY no configurada; email NO enviado")
        return False
    url, headers, payload = built
    try:
        status, raw = run_sync(afetch(url, "POST", headers, payload))
    except Exception as e:  # noqa: BLE001
        print(f"[mailer] Envío falló: {e}")
        return False
    if not 200 <= status < 300:
        print(f"[mailer] Resend devolvió {status}: {raw[:300].decode('utf-8', 'replace')}")
    return 200 <= status < 300


async def _agenerate(system, contents, model=gemini_client.DEFAULT_MODEL, max_output_tokens=800):
    url, headers, body = gemini_client.build_request(system, contents, model, max_output_tokens)
    try:
        status, raw = await afetch(url, "POST", headers, body)
    except Exception as e:  # noqa: BLE001
        raise gemini_client.GeminiError(f"red: {e}") from e
    return gemini_client.parse_response(status, raw, model)


def _run_now(fn):
    fn()


# ── Fotos desde R2 ────────────────────────────────────────────────────────────
async def _respond(send, status, headers=(), body=b""):
    await send({"type": "http.response.start", "status": status,
                "headers": [(k.encode(), v.encode()) for k, v in headers]})
    await send({"type": "http.response.body", "body": body})


def _safe_name(name):
    return name and "/" not in name and "\\" not in name and not name.startswith((".", "_"))


async def _serve_r2(scope, send, key):
    obj = await _env.PHOTOS.get(key)
    if obj is None:
        return await _respond(send, 404, [("content-type", "text/plain")], b"Not Found")
    buf = await obj.arrayBuffer()
    data = bytes(buf.to_py() if hasattr(buf, "to_py") else buf)
    ext = key.rsplit(".", 1)[-1].lower()
    await _respond(send, 200, [("content-type", _TYPES.get(ext, "application/octet-stream")),
                               ("cache-control", PHOTO_CACHE_CONTROL)], data)


class R2Files:
    """Sustituye a StaticFiles en /photos y /cemetery_photos (mismo bucket, clave = nombre)."""

    async def __call__(self, scope, receive, send):
        path = scope["path"]
        for prefix in ("/photos/", "/cemetery_photos/"):
            if path.startswith(prefix):
                path = path[len(prefix):]
                break
        name = path.lstrip("/")          # Starlette deja la ruta entera o le quita el prefijo
        if not _safe_name(name):
            return await _respond(send, 403 if name.startswith("_") else 404, [("content-type", "text/plain")])
        await _serve_r2(scope, send, name)


class R2Thumbs:
    """/thumbs/{w}/{fichero}: miniatura guardada en R2 (_thumbs/{w}/…); si aún no existe,
    redirige al original (las genera el contenedor de trabajos, Fase 4)."""

    async def __call__(self, scope, receive, send):
        parts = scope["path"].split("/")          # ['', 'thumbs', w, fichero]
        if len(parts) != 4 or parts[2] not in THUMB_WIDTHS or not _safe_name(parts[3]):
            return await _respond(send, 404, [("content-type", "text/plain")])
        w, name = parts[2], parts[3]
        low = name.lower()
        if not low.endswith((".jpg", ".jpeg", ".png")):
            return await _respond(send, 302, [("location", f"/photos/{name}")])
        key = f"_thumbs/{w}/" + (name if low.endswith((".jpg", ".jpeg")) else name + ".jpg")
        head = await _env.PHOTOS.head(key)
        if head is None:
            return await _respond(send, 302, [("location", f"/photos/{name}"), ("cache-control", "no-store")])
        await _serve_r2(scope, send, key)


_TRANS_5C = bytes((x ^ 0x5C) for x in range(256))
_TRANS_36 = bytes((x ^ 0x36) for x in range(256))


def _pbkdf2_hmac(hash_name, password, salt, iterations, dklen=None):
    """PBKDF2-HMAC en Python puro (el hashlib del Worker no trae pbkdf2_hmac).
    Mismo resultado que CPython: los hashes de auth.db siguen valiendo (validado en la Fase 0)."""
    import hashlib
    inner, outer = hashlib.new(hash_name), hashlib.new(hash_name)
    block = inner.block_size
    if len(password) > block:
        password = hashlib.new(hash_name, password).digest()
    password = password.ljust(block, b"\0")
    inner.update(password.translate(_TRANS_36))
    outer.update(password.translate(_TRANS_5C))

    def prf(msg):
        icpy, ocpy = inner.copy(), outer.copy()
        icpy.update(msg)
        ocpy.update(icpy.digest())
        return ocpy.digest()

    dklen = dklen or outer.digest_size
    dkey, loop = b"", 1
    while len(dkey) < dklen:
        prev = prf(salt + loop.to_bytes(4, "big"))
        acc = int.from_bytes(prev, "big")
        for _ in range(iterations - 1):
            prev = prf(prev)
            acc ^= int.from_bytes(prev, "big")
        loop += 1
        dkey += acc.to_bytes(inner.digest_size, "big")
    return dkey[:dklen]


def install(app):
    """Aplica las sustituciones. Se llama una vez al importar el Worker."""
    import hashlib
    from starlette.routing import Mount
    if not hasattr(hashlib, "pbkdf2_hmac"):
        hashlib.pbkdf2_hmac = _pbkdf2_hmac
    mailer.send_email = _send_email
    notifications.run_in_background = _run_now
    gemini_client.agenerate = _agenerate
    for r in app.router.routes:
        if isinstance(r, Mount) and r.path in ("/photos", "/cemetery_photos"):
            r.app = R2Files()
    app.router.routes.insert(0, Mount("/thumbs", app=R2Thumbs()))
    # Cloudflare ya comprime en el borde: comprimir aquí solo gastaría CPU del Worker.
    from starlette.middleware.gzip import GZipMiddleware
    app.user_middleware[:] = [m for m in app.user_middleware if m.cls is not GZipMiddleware]
    app.middleware_stack = None


def set_env(env):
    global _env
    _env = env


def selftest():
    """Comprueba que run_sync funciona aquí (email síncrono). Solo con GODESIA_SELFTEST=1."""
    status, raw = run_sync(afetch("https://www.cloudflare.com/cdn-cgi/trace"))
    return {"run_sync": True, "status": status, "bytes": len(raw)}


__all__ = ["install", "set_env", "selftest", "json"]
