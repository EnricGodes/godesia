"""Bindings de Cloudflare (D1 `DB`, R2 `PHOTOS`/`DATA`) para el contenedor, por HTTP.

Imitan la parte de la API de los bindings que usa runtime/replica.py, para que la
misma réplica funcione en el Worker (bindings de verdad) y aquí (API interna /__api/*
del Worker godesia-jobs, cabecera x-jobs-token). Las llamadas de red van en hilos
(asyncio.to_thread) para poder bajar ficheros en paralelo.
"""

import asyncio
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("JOBS_API_URL", "").rstrip("/")
TOKEN = os.environ.get("JOBS_TOKEN", "")


def request(method, path, body=None, ctype=None, ok404=False, timeout=300):
    headers = {"x-jobs-token": TOKEN, "User-Agent": "godesia-jobs-container/1.0"}
    if ctype:
        headers["Content-Type"] = ctype
    last = None
    for attempt in range(4):
        req = urllib.request.Request(API + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 and ok404:
                return 404, b""
            text = e.read().decode("utf-8", "replace")
            # Un fallo de control de versiones (CHECK) no se reintenta: lo trata la réplica.
            if e.code >= 500 and "CHECK constraint" not in text and attempt < 3:
                last = text
                time.sleep(1 + attempt)
                continue
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {text[:500]}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"{method} {path}: {last}")


def _json(method, path, obj):
    _, raw = request(method, path, json.dumps(obj).encode(), "application/json")
    return json.loads(raw)


class _Results:
    def __init__(self, results):
        self.results = results


class _Stmt:
    def __init__(self, sql, params=()):
        self.sql, self.params = sql, list(params)

    def bind(self, *params):
        return _Stmt(self.sql, params)

    async def all(self):
        res = await asyncio.to_thread(_json, "POST", "/__api/d1/all", {"sql": self.sql, "params": self.params})
        return _Results(res["results"])


class _DB:
    def prepare(self, sql):
        return _Stmt(sql)

    async def batch(self, stmts):
        body = {"statements": [{"sql": s.sql, "params": s.params} for s in stmts]}
        return await asyncio.to_thread(_json, "POST", "/__api/d1/batch", body)


class _Obj:
    def __init__(self, key, data):
        self.key, self._data = key, data

    async def arrayBuffer(self):  # noqa: N802 (misma API que R2)
        return self._data


class _Listed:
    def __init__(self, d):
        self.objects = [type("O", (), {"key": o["key"], "size": o["size"]})() for o in d["objects"]]
        self.truncated = d["truncated"]
        self.cursor = d.get("cursor")


class _Bucket:
    def __init__(self, name):
        self.name = name

    def _path(self, key):
        return f"/__api/r2/{self.name}/" + urllib.parse.quote(key, safe="")

    def get_sync(self, key):
        status, raw = request("GET", self._path(key), ok404=True)
        return None if status == 404 else raw

    def put_sync(self, key, data):
        request("PUT", self._path(key), data, "application/octet-stream")

    async def get(self, key):
        raw = await asyncio.to_thread(self.get_sync, key)
        return None if raw is None else _Obj(key, raw)

    async def head(self, key):
        status, _ = await asyncio.to_thread(request, "HEAD", self._path(key), None, None, True)
        return None if status == 404 else True

    async def put(self, key, data):
        await asyncio.to_thread(self.put_sync, key, data)

    async def delete(self, key):
        await asyncio.to_thread(request, "DELETE", self._path(key))

    async def list(self, opts):
        qs = urllib.parse.urlencode({k: v for k, v in opts.items() if v})
        _, raw = await asyncio.to_thread(request, "GET", f"/__api/r2list/{self.name}?{qs}")
        return _Listed(json.loads(raw))


class Env:
    def __init__(self):
        self.DB = _DB()
        self.PHOTOS = _Bucket("PHOTOS")
        self.DATA = _Bucket("DATA")
