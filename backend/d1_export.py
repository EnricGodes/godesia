"""Exportador TEMPORAL de las BD escritas en caliente a D1 (migración a Cloudflare, Fase 2).

Copia de servidor a servidor auth.db, contrib.db y decisions.db (volumen de Railway)
a la BD D1 `godesia-data`, a través del Worker `godesia-ingest` (binding DB).

  POST /api/admin/d1-export?mode=dry_run   solo calcula filas y huellas locales
  POST /api/admin/d1-export?mode=import    borra y recrea las tablas en D1 y copia todo
  POST /api/admin/d1-export?mode=verify    compara filas y huella SHA-256 por tabla
  POST /api/admin/d1-export?mode=snapshot  sube una copia de godesia.db a R2 (godesia-data/snapshots/)
                                           y la marca como vigente en D1 (_meta.snapshot_key)
  GET  /api/admin/d1-export/status

Cada BD se lee de una copia consistente (API de backup de SQLite). El esquema que
se crea en D1 es el de producción (sqlite_master), con sus columnas añadidas por
ALTER. La huella es sha256 del JSON de las filas en orden de rowid, con los números
normalizados igual que en el Worker. Exige la cabecera X-Export-Token, como
r2_export.py. Se borra tras el corte.
"""

import hashlib
import json
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException

import r2_export

router = APIRouter()

PHOTOS_DIR = r2_export.PHOTOS_DIR
SOURCES = {
    "auth": PHOTOS_DIR / "_auth" / "auth.db",
    "contrib": PHOTOS_DIR / "_contrib" / "contrib.db",
    "decisions": PHOTOS_DIR / "_contrib" / "decisions.db",
}
BATCH = 100

_lock = threading.Lock()
_state: dict = {"running": False}


def _norm(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, (bytes, memoryview)):
        raise ValueError("columna BLOB no soportada")
    return v


def _digest(rows) -> str:
    payload = json.dumps([[_norm(v) for v in r] for r in rows], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _snapshot(path: Path, tmpdir: str) -> sqlite3.Connection:
    """Copia consistente de la BD (aunque esté en uso con WAL)."""
    dst_path = Path(tmpdir) / path.name
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    dst = sqlite3.connect(dst_path)
    with dst:
        src.backup(dst)
    src.close()
    return dst


def _tables(conn):
    return [(n, s) for n, s in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _indexes(conn):
    return [s for (s,) in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL ORDER BY name")]


def _exec(statements):
    for i in range(0, len(statements), BATCH):
        body = json.dumps({"statements": statements[i:i + BATCH]}).encode()
        for attempt in range(4):
            try:
                r2_export._call("POST", "/d1/exec", body, {"Content-Type": "application/json"})
                break
            except Exception:  # noqa: BLE001  (fallos puntuales de red/404 transitorios)
                if attempt == 3:
                    raise
                time.sleep(2 * (attempt + 1))


def _add_photo_dims(conn, st):
    """Tamaño original de cada foto (con giro EXIF) en la copia: el Worker no tiene
    los ficheros y lo necesita para escalar los recuadros de cara (thumbs.original_size)."""
    from thumbs import original_size
    conn.execute("CREATE TABLE IF NOT EXISTS photo_dims (filename TEXT PRIMARY KEY, w INTEGER, h INTEGER)")
    # Incremental: las medidas que ya trae la copia (instantánea anterior) se conservan;
    # en el contenedor de Cloudflare medir una foto es bajarla de R2.
    conn.execute("DELETE FROM photo_dims WHERE filename NOT IN (SELECT filename FROM photos "
                 "WHERE filename IS NOT NULL)")
    names = [r[0] for r in conn.execute(
        "SELECT DISTINCT filename FROM photos WHERE filename IS NOT NULL AND lower(filename) NOT LIKE '%.pdf' "
        "AND filename NOT IN (SELECT filename FROM photo_dims)")]
    rows = []
    for name in names:
        size = original_size(PHOTOS_DIR / name)
        if size:
            rows.append((name, size[0], size[1]))
    conn.executemany("INSERT OR REPLACE INTO photo_dims VALUES (?, ?, ?)", rows)
    conn.commit()
    st["photo_dims"] = conn.execute("SELECT COUNT(*) FROM photo_dims").fetchone()[0]
    st["photo_dims_new"] = len(rows)


def _snapshot_genealogy(st):
    """Copia consistente de godesia.db → R2, y la marca como vigente en D1."""
    src_path = PHOTOS_DIR.parent / "godesia.db"
    name = "godesia-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".db"
    with tempfile.TemporaryDirectory() as tmp:
        conn = _snapshot(src_path, tmp)
        _add_photo_dims(conn, st)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("VACUUM")
        conn.close()
        data = (Path(tmp) / src_path.name).read_bytes()
    res = r2_export._call("PUT", "/snapshot/" + name, data,
                          {"Content-Type": "application/octet-stream", "Content-Length": str(len(data))})
    # Railway manda: su godesia.db ya es la verdad, así que el diario de cambios hechos
    # desde Cloudflare (_gjournal) queda absorbido/descartado a partir de aquí.
    _exec([{"sql": "INSERT INTO _meta(k, v) VALUES ('snapshot_key', ?) "
                   "ON CONFLICT(k) DO UPDATE SET v = excluded.v", "params": [res["key"]]},
           {"sql": "INSERT INTO _meta(k, v) VALUES ('snapshot_journal', "
                   "(SELECT COALESCE(MAX(id), 0) FROM _gjournal)) "
                   "ON CONFLICT(k) DO UPDATE SET v = excluded.v", "params": []}])
    st.update(snapshot_key=res["key"], snapshot_bytes=res["size"])


def _run(mode: str):
    st = _state
    try:
        if mode == "snapshot":
            st["phase"] = "instantánea de godesia.db"
            _snapshot_genealogy(st)
            st["phase"] = "terminado"
            return
        with tempfile.TemporaryDirectory() as tmp:
            for dbname, path in SOURCES.items():
                if not path.exists():
                    st["errors"].append(f"{dbname}: no existe {path}")
                    continue
                conn = _snapshot(path, tmp)
                tables = _tables(conn)
                if mode == "import":
                    st["phase"] = f"importando {dbname}"
                    stmts = [{"sql": f'DROP TABLE IF EXISTS "{n}"', "params": []} for n, _ in tables]
                    stmts += [{"sql": s, "params": []} for _, s in tables]
                    stmts += [{"sql": s, "params": []} for s in _indexes(conn)]
                    _exec(stmts)
                for name, _ in tables:
                    cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{name}")')]
                    rows = conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
                    info = {"db": dbname, "rows": len(rows), "sha256": _digest(rows)}
                    if mode == "import" and rows:
                        ph = ",".join("?" * len(cols))
                        sql = f'INSERT INTO "{name}" ({",".join(chr(34) + c + chr(34) for c in cols)}) VALUES ({ph})'
                        _exec([{"sql": sql, "params": [_norm(v) for v in r]} for r in rows])
                        st["rows_copied"] += len(rows)
                    if mode == "verify":
                        st["phase"] = f"verificando {name}"
                        remote = r2_export._call("GET", f"/d1/digest?table={name}")
                        info["d1_rows"] = remote.get("rows")
                        info["d1_sha256"] = remote.get("sha256")
                        info["ok"] = remote.get("rows") == len(rows) and remote.get("sha256") == info["sha256"]
                    st["tables"][name] = info
                conn.close()
        if mode == "import":
            # Las réplicas en memoria del Worker godesia recargan las tablas cuya versión cambia.
            _exec([{"sql": "INSERT INTO _versions(t, v) VALUES (?, 1) ON CONFLICT(t) DO UPDATE SET v = v + 1",
                    "params": [t]} for t in st["tables"]])
        if mode == "verify":
            st["all_ok"] = all(t.get("ok") for t in st["tables"].values())
        st["phase"] = "terminado"
    except Exception as e:  # noqa: BLE001
        st["phase"] = "error"
        st["errors"].append(f"{type(e).__name__}: {e}")
    finally:
        st["running"] = False
        st["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


@router.post("/api/admin/d1-export")
def start_d1_export(mode: str = "dry_run", x_export_token: str = Header(None)):
    r2_export._token_ok(x_export_token)
    if mode not in ("dry_run", "import", "verify", "snapshot"):
        raise HTTPException(status_code=400, detail="mode = dry_run | import | verify | snapshot")
    with _lock:
        if _state.get("running"):
            raise HTTPException(status_code=409, detail="Ya hay una exportación en marcha")
        _state.clear()
        _state.update(running=True, mode=mode, phase="empezando", tables={}, rows_copied=0, errors=[],
                      started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        threading.Thread(target=_run, args=(mode,), daemon=True).start()
    return {"ok": True, "mode": mode}


@router.get("/api/admin/d1-export/status")
def d1_export_status(x_export_token: str = Header(None)):
    r2_export._token_ok(x_export_token)
    return dict(_state)
