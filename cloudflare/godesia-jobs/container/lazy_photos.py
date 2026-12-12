"""Fotos bajo demanda en el contenedor.

Las fotos (3+ GiB) no caben en el disco de 4 GB de la instancia `basic`. La réplica crea
cada foto como fichero VACÍO con fecha fija (STAMP, 1-1-2000): existe, y el código que
solo mira si está (importación, «faltan fotos», listados) funciona igual. Cuando algo la
ABRE para leerla, se baja de R2 en ese momento y se le deja la misma fecha; la réplica no
mira el tamaño de los ficheros con esa fecha, así que no la ve cambiada ni la vuelve a
subir. (El disco del contenedor de Cloudflare no guarda ficheros dispersos.)

Para no volver a llenar el disco, las bajadas que pasan de BUDGET se vuelven a vaciar
(las más antiguas). Se instala en el proceso principal (main.py) y en los
subprocesos Python (sitecustomize.py), sin estado compartido: una foto pendiente es
simplemente un fichero vacío con fecha STAMP.
"""
import builtins
import collections
import io
import os
import threading
import urllib.parse

PHOTOS = os.path.realpath(os.path.join(os.environ.get("GODESIA_ROOT", "/app"), "data", "photos"))
BUDGET = 1200 * 2**20
STAMP = 946684800 * 10**9
MIN_AGE_S = 120

_open = io.open
_lock = threading.Lock()
_done = collections.OrderedDict()       # ruta → (tamaño, momento de la bajada)
_installed = False


def is_placeholder(st) -> bool:
    return st.st_size == 0 and st.st_mtime_ns == STAMP


def make_placeholder(path):
    with _open(path, "wb"):
        pass
    os.utime(path, ns=(STAMP, STAMP))


def _target(file):
    try:
        p = os.path.realpath(os.fsdecode(file))
    except (TypeError, ValueError):
        return None
    if os.path.dirname(p) != PHOTOS or os.path.basename(p).startswith(("_", ".")):
        return None
    return p


def materialize(path):
    try:
        st = os.stat(path)
    except OSError:
        return
    if not is_placeholder(st):
        return
    import http_env
    with _lock:
        st = os.stat(path)
        if not is_placeholder(st):
            return
        name = os.path.basename(path)
        status, data = http_env.request("GET", "/__api/r2/PHOTOS/" + urllib.parse.quote(name, safe=""),
                                        ok404=True)
        if status == 404:
            return
        tmp = os.path.join(PHOTOS, "." + name + ".part")
        with _open(tmp, "wb") as f:
            f.write(data)
        os.utime(tmp, ns=(STAMP, STAMP))
        os.replace(tmp, path)
        import time
        _done[path] = (len(data), time.time())
        _evict(time.time())


def _evict(now):
    total = sum(s for s, _ in _done.values())
    for p in list(_done):
        if total <= BUDGET:
            break
        size, at = _done[p]
        if now - at < MIN_AGE_S:
            break
        del _done[p]
        total -= size
        try:
            st = os.stat(p)
            if st.st_mtime_ns == STAMP and st.st_size == size:
                make_placeholder(p)
        except OSError:
            pass


def _hooked_open(file, mode="r", *args, **kwargs):
    if not isinstance(file, int) and "w" not in mode and "x" not in mode:
        p = _target(file)
        if p:
            materialize(p)
    return _open(file, mode, *args, **kwargs)


def install():
    global _installed
    if _installed:
        return
    _installed = True
    builtins.open = _hooked_open
    io.open = _hooked_open
