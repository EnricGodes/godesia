"""Réplica en memoria de los datos de Godesia dentro del Worker de Cloudflare.

El backend (backend/*.py) es síncrono y abre ficheros SQLite. Para no reescribirlo,
el Worker recrea esos ficheros en su disco en memoria (GODESIA_ROOT):

  data/godesia.db                  genealogía: instantánea de solo lectura desde R2
                                   (clave vigente en D1 _meta.snapshot_key)
  data/photos/_auth/auth.db        ┐
  data/photos/_contrib/contrib.db  ├ tablas escritas en caliente: copia de D1
  data/photos/_contrib/decisions.db┘

Escrituras: cada tabla replicada tiene triggers que apuntan el cambio (fila completa
o borrado por clave primaria) en `_changes`. Al terminar la petición, `flush()` lo
manda a D1 en UN lote transaccional que empieza comprobando, tabla a tabla, que la
versión de partida sigue vigente (_versions; si otro isolate escribió antes, el
INSERT en _cas_fail viola su CHECK y D1 deshace todo el lote) y termina subiendo la
versión de las tablas tocadas.

Lecturas: al empezar cada petición, `before()` lee _versions (≈20 filas) y recarga
solo las tablas que otro isolate haya cambiado. La instantánea se recarga si cambia
snapshot_key (tras una importación).

Genealogía: la instantánea es de solo lectura, pero algunas rutas de admin escriben en
godesia.db (fotos, etiquetas, descartes de Palazuelos…). Esos cambios se apuntan, por
rowid y con la fila completa, en el diario D1 `_gjournal` (versión 'genealogy'); cada
copia lo aplica encima de la instantánea desde `_meta.snapshot_journal` (la marca de
hasta dónde lo incluye ya la instantánea; la sube quien publica una instantánea nueva).
"""

import asyncio
import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(os.environ["GODESIA_ROOT"])
DATA = ROOT / "data"
PHOTOS = DATA / "photos"
GENEALOGY = DATA / "godesia.db"
DB_FILES = {
    "auth": PHOTOS / "_auth" / "auth.db",
    "contrib": PHOTOS / "_contrib" / "contrib.db",
    "decisions": PHOTOS / "_contrib" / "decisions.db",
}
# Ficheros que el backend escribe en el volumen y que aquí se reflejan en R2 (bucket
# godesia-photos, clave = ruta dentro de data/photos, como en la Fase 1). Cada grupo
# tiene su versión en _versions y solo se descarga en las rutas que lo usan.
FILE_GROUPS = {
    "files:queries": {"prefix": "_contrib/unresolved_queries.jsonl",
                      "routes": ("/api/query", "/api/admin/queries")},
    "files:suggestions": {"prefix": "_contrib/suggestions/",
                          "routes": ("/api/suggestions", "/api/admin/suggestions")},
}
AUTH_TABLES = {"users", "sessions", "password_resets"}
CONTRIB_TABLES = {"suggestions", "llm_usage", "llm_user_budget"}

# Variables y secretos del Worker que el backend lee con os.environ.
ENV_NAMES = ("GEMINI_API_KEY", "RESEND_API_KEY", "RESEND_FROM", "PUBLIC_BASE_URL", "AUTH_DISABLED",
             "GEMINI_MODEL", "GODESIA_ENV", "GODESIA_TRACE")


class ConflictError(Exception):
    """Otro isolate escribió antes en una de las tablas tocadas: hay que reintentar."""


def _db_of(table: str) -> str:
    if table in AUTH_TABLES:
        return "auth"
    if table in CONTRIB_TABLES:
        return "contrib"
    return "decisions"


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _js(v):
    """Valor Python → parámetro de D1 (None debe llegar como null, no undefined)."""
    if v is None:
        import js
        return js.JSON.parse("null")
    return v


async def _d1(env, sql, params=()):
    stmt = env.DB.prepare(sql)
    if params:
        stmt = stmt.bind(*[_js(p) for p in params])
    res = await stmt.all()
    return _py(res.results)


def _py(v):
    """El SDK de Workers ya convierte casi todo a Python; si llega un proxy JS, se convierte."""
    return v.to_py() if hasattr(v, "to_py") else v


class Replica:
    def __init__(self):
        self.loaded = False
        self.snapshot_key = None
        self.versions: dict[str, int] = {}
        self.tables: dict[str, dict] = {}  # t → {db, cols, pk}
        self.lock = asyncio.Lock()
        self.on_genealogy_loaded = None    # callback(sync) tras cargar/recargar la instantánea
        self.gj_applied = 0                # última entrada de _gjournal aplicada
        self.files: dict[str, dict] = {}   # grupo → {rel: (tamaño, mtime_ns)} tal como está en R2

    # ── carga ────────────────────────────────────────────────────────────────
    async def _load_snapshot(self, env, key):
        obj = await env.DATA.get(key)
        if obj is None:
            raise RuntimeError(f"No existe la instantánea {key} en R2")
        data = bytes(_py(await obj.arrayBuffer()))
        tmp = GENEALOGY.with_suffix(".db.tmp")
        tmp.write_bytes(data)
        tmp.replace(GENEALOGY)
        self.snapshot_key = key
        self._install_genealogy_capture()
        mark = await _d1(env, "SELECT v FROM _meta WHERE k = 'snapshot_journal'")
        self.gj_applied = int(mark[0]["v"]) if mark else 0
        await self._apply_journal(env)
        if self.on_genealogy_loaded:
            self.on_genealogy_loaded()

    def _install_genealogy_capture(self):
        conn = self._connect("genealogy")
        try:
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                        "AND name LIKE '\\_cap\\_%' ESCAPE '\\'").fetchall():
                conn.execute(f"DROP TRIGGER {_q(name)}")
            conn.executescript("DROP TABLE IF EXISTS _sync; DROP TABLE IF EXISTS _changes;"
                               "CREATE TABLE _sync (s INTEGER); INSERT INTO _sync VALUES (0);"
                               "CREATE TABLE _changes (id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT,"
                               " op TEXT, pk TEXT, row TEXT);")
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "AND name NOT LIKE '\\_%' ESCAPE '\\'")]
            for t in tables:
                cols = [c[1] for c in conn.execute(f"PRAGMA table_info({_q(t)})")]
                obj = lambda ref: "json_object('rowid', %s.rowid, %s)" % (
                    ref, ", ".join(f"'{c}', {ref}.{_q(c)}" for c in cols))
                lit = "'" + t.replace("'", "''") + "'"
                when = "WHEN (SELECT s FROM _sync) = 0"
                conn.executescript(f"""
                    CREATE TRIGGER {_q('_cap_' + t + '_i')} AFTER INSERT ON {_q(t)} {when} BEGIN
                      INSERT INTO _changes(t, op, pk, row) VALUES ({lit}, 'U', json_array(NEW.rowid), {obj('NEW')});
                    END;
                    CREATE TRIGGER {_q('_cap_' + t + '_u')} AFTER UPDATE ON {_q(t)} {when} BEGIN
                      INSERT INTO _changes(t, op, pk, row) SELECT {lit}, 'D', json_array(OLD.rowid), NULL
                        WHERE OLD.rowid IS NOT NEW.rowid;
                      INSERT INTO _changes(t, op, pk, row) VALUES ({lit}, 'U', json_array(NEW.rowid), {obj('NEW')});
                    END;
                    CREATE TRIGGER {_q('_cap_' + t + '_d')} AFTER DELETE ON {_q(t)} {when} BEGIN
                      INSERT INTO _changes(t, op, pk, row) VALUES ({lit}, 'D', json_array(OLD.rowid), NULL);
                    END;
                """)
            conn.commit()
        finally:
            conn.close()

    async def _apply_journal(self, env):
        """Aplica las entradas de _gjournal posteriores a las ya aplicadas (en orden)."""
        rows = await _d1(env, "SELECT id, t, op, pk, row FROM _gjournal WHERE id > ? ORDER BY id",
                         (self.gj_applied,))
        if not rows:
            return
        conn = self._connect("genealogy")
        try:
            conn.execute("UPDATE _sync SET s = 1")
            for r in rows:
                t = _q(r["t"])
                if r["op"] == "U":
                    row = json.loads(r["row"])
                    cols = list(row)
                    conn.execute(f"INSERT OR REPLACE INTO {t} ({','.join(map(_q, cols))}) "
                                 f"VALUES ({','.join('?' * len(cols))})", [row[c] for c in cols])
                else:
                    conn.execute(f"DELETE FROM {t} WHERE rowid = ?", (json.loads(r["pk"])[0],))
            conn.execute("UPDATE _sync SET s = 0")
            conn.commit()
        finally:
            conn.close()
        self.gj_applied = rows[-1]["id"]

    def set_genealogy_capture(self, on: bool):
        """Durante startup() la app reescribe columnas derivadas (clasificaciones…):
        eso no son cambios de nadie y no debe ir al diario."""
        conn = self._connect("genealogy")
        try:
            conn.execute("UPDATE _sync SET s = ?", (0 if on else 1,))
            conn.commit()
        finally:
            conn.close()

    def _connect(self, db):
        conn = sqlite3.connect(GENEALOGY if db == "genealogy" else DB_FILES[db])
        conn.row_factory = sqlite3.Row
        return conn

    async def _load_table(self, env, t):
        info = self.tables[t]
        rows = await _d1(env, f"SELECT * FROM {_q(t)}")
        cols = info["cols"]
        conn = self._connect(info["db"])
        try:
            conn.execute("UPDATE _sync SET s = 1")
            conn.execute(f"DELETE FROM {_q(t)}")
            if rows:
                ph = ",".join("?" * len(cols))
                conn.executemany(f"INSERT INTO {_q(t)} ({','.join(map(_q, cols))}) VALUES ({ph})",
                                 [[r.get(c) for c in cols] for r in rows])
            conn.execute("UPDATE _sync SET s = 0")
            conn.commit()
        finally:
            conn.close()

    def _install_capture(self, conn, t, cols, pk):
        new_pk = "json_array(" + ",".join(f"NEW.{_q(c)}" for c in pk) + ")"
        old_pk = "json_array(" + ",".join(f"OLD.{_q(c)}" for c in pk) + ")"
        new_row = "json_array(" + ",".join(f"NEW.{_q(c)}" for c in cols) + ")"
        lit = "'" + t.replace("'", "''") + "'"
        when = "WHEN (SELECT s FROM _sync) = 0"
        conn.executescript(f"""
            CREATE TRIGGER {_q('_cap_' + t + '_i')} AFTER INSERT ON {_q(t)} {when} BEGIN
              INSERT INTO _changes(t, op, pk, row) VALUES ({lit}, 'U', {new_pk}, {new_row});
            END;
            CREATE TRIGGER {_q('_cap_' + t + '_u')} AFTER UPDATE ON {_q(t)} {when} BEGIN
              INSERT INTO _changes(t, op, pk, row) SELECT {lit}, 'D', {old_pk}, NULL
                WHERE {old_pk} IS NOT {new_pk};
              INSERT INTO _changes(t, op, pk, row) VALUES ({lit}, 'U', {new_pk}, {new_row});
            END;
            CREATE TRIGGER {_q('_cap_' + t + '_d')} AFTER DELETE ON {_q(t)} {when} BEGIN
              INSERT INTO _changes(t, op, pk, row) VALUES ({lit}, 'D', {old_pk}, NULL);
            END;
        """)

    async def _load_all(self, env):
        meta = {r["k"]: r["v"] for r in await _d1(env, "SELECT k, v FROM _meta")}
        versions = {r["t"]: r["v"] for r in await _d1(env, "SELECT t, v FROM _versions")}
        schema = await _d1(env, "SELECT type, name, tbl_name, sql FROM sqlite_master "
                                "WHERE sql IS NOT NULL AND name NOT LIKE '\\_%' ESCAPE '\\' "
                                "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'd1_%' "
                                "AND tbl_name IN (SELECT t FROM _versions) ORDER BY type DESC")
        for p in DB_FILES.values():
            p.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("", "-wal", "-shm", "-journal"):
                q = p.with_name(p.name + suffix)
                if q.exists():
                    q.unlink()
        conns = {db: self._connect(db) for db in DB_FILES}
        for c in conns.values():
            c.executescript("CREATE TABLE _sync (s INTEGER); INSERT INTO _sync VALUES (0);"
                            "CREATE TABLE _changes (id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT, op TEXT,"
                            " pk TEXT, row TEXT);")
        for r in schema:          # tablas primero (ORDER BY type DESC), luego índices
            conns[_db_of(r["tbl_name"])].execute(r["sql"])
        for r in schema:
            if r["type"] != "table":
                continue
            t = r["name"]
            db = _db_of(t)
            info = conns[db].execute(f"PRAGMA table_info({_q(t)})").fetchall()
            cols = [c[1] for c in info]
            pk = [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5]] or ["rowid"]
            self.tables[t] = {"db": db, "cols": cols, "pk": pk}
            self._install_capture(conns[db], t, cols, pk)
        for c in conns.values():
            c.commit()
            c.close()
        for t in self.tables:
            await self._load_table(env, t)
        self.versions = {t: versions.get(t, 1) for t in self.tables}
        self.versions["genealogy"] = versions.get("genealogy", 1)
        await self._load_snapshot(env, meta["snapshot_key"])
        self.loaded = True

    # ── ficheros reflejados en R2 ────────────────────────────────────────────
    def _scan(self, group):
        prefix = FILE_GROUPS[group]["prefix"]
        base = PHOTOS / prefix
        found = {}
        paths = [base] if base.is_file() else (base.rglob("*") if base.is_dir() else [])
        for f in paths:
            if f.is_file():
                st = f.stat()
                found[str(f.relative_to(PHOTOS))] = (st.st_size, st.st_mtime_ns)
        return found

    async def _load_files(self, env, group, version):
        prefix = FILE_GROUPS[group]["prefix"]
        keys, cursor = [], None
        while True:
            opts = {"prefix": prefix}
            if cursor:
                opts["cursor"] = cursor
            import cf_http
            res = await env.PHOTOS.list(cf_http._obj(opts))
            keys += [o.key for o in res.objects]
            if not res.truncated:
                break
            cursor = res.cursor
        base = PHOTOS / prefix
        if base.is_dir():
            import shutil
            shutil.rmtree(base)
        elif base.exists():
            base.unlink()
        for key in keys:
            obj = await env.PHOTOS.get(key)
            if obj is None:
                continue
            dst = PHOTOS / key
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(bytes(_py(await obj.arrayBuffer())))
        self.files[group] = self._scan(group)
        self.versions[group] = version

    async def _flush_files(self, env):
        for group, known in list(self.files.items()):
            now = self._scan(group)
            if now == known:
                continue
            remote = await _d1(env, "SELECT v FROM _versions WHERE t = ?", (group,))
            if remote and remote[0]["v"] != self.versions.get(group):
                await self._load_files(env, group, remote[0]["v"])
                raise ConflictError(group)
            for rel, sig in now.items():
                if known.get(rel) != sig:
                    await env.PHOTOS.put(rel, (PHOTOS / rel).read_bytes())
            for rel in set(known) - set(now):
                await env.PHOTOS.delete(rel)
            await env.DB.batch([
                env.DB.prepare("INSERT INTO _cas_fail(x) SELECT 1 FROM _versions WHERE t = ? AND v <> ?")
                .bind(group, self.versions.get(group, 1)),
                env.DB.prepare("INSERT INTO _versions(t, v) VALUES (?, 2) "
                               "ON CONFLICT(t) DO UPDATE SET v = v + 1").bind(group),
            ])
            self.files[group] = now
            self.versions[group] = self.versions.get(group, 1) + 1

    async def files_for(self, env, path):
        """Descarga (o refresca) los grupos de ficheros que usa esta ruta."""
        groups = [g for g, cfg in FILE_GROUPS.items() if path.startswith(cfg["routes"])]
        if not groups:
            return
        async with self.lock:
            rows = await _d1(env, "SELECT t, v FROM _versions WHERE t IN (%s)" % ",".join("?" * len(groups)),
                             groups)
            remote = {r["t"]: r["v"] for r in rows}
            for g in groups:
                v = remote.get(g, 1)
                if g not in self.files or self.versions.get(g) != v:
                    await self._load_files(env, g, v)

    # ── por petición ─────────────────────────────────────────────────────────
    async def before(self, env):
        async with self.lock:
            if not self.loaded:
                for name in ENV_NAMES:
                    v = getattr(env, name, None)
                    if isinstance(v, str):
                        os.environ[name] = v
                await self._load_all(env)
                return
            remote = {r["t"]: r["v"] for r in await _d1(env, "SELECT t, v FROM _versions")}
            changed = [t for t in self.tables if remote.get(t, 1) != self.versions.get(t)]
            if changed and os.environ.get("GODESIA_TRACE") == "1":
                print("[replica] recarga", {t: (self.versions.get(t), remote.get(t)) for t in changed})
            if changed:
                await self._flush_locked(env)       # lo pendiente, antes de pisarlo
                for t in changed:
                    await self._load_table(env, t)
                    self.versions[t] = remote.get(t, 1)
            key = (await _d1(env, "SELECT v FROM _meta WHERE k = 'snapshot_key'"))[0]["v"]
            if key != self.snapshot_key:
                await self._flush_locked(env)
                await self._load_snapshot(env, key)
                self.versions["genealogy"] = remote.get("genealogy", 1)
            elif remote.get("genealogy", 1) != self.versions.get("genealogy"):
                await self._flush_locked(env)
                await self._apply_journal(env)
                self.versions["genealogy"] = remote.get("genealogy", 1)

    async def flush(self, env):
        async with self.lock:
            await self._flush_locked(env)
            await self._flush_files(env)

    async def _flush_locked(self, env):
        pending = []
        for db in list(DB_FILES) + ["genealogy"]:
            conn = self._connect(db)
            try:
                rows = conn.execute("SELECT id, t, op, pk, row FROM _changes ORDER BY id").fetchall()
            finally:
                conn.close()
            if rows:
                pending.append((db, rows))
        if not pending:
            return
        if os.environ.get("GODESIA_TRACE") == "1":
            print("[replica] flush", {db: len(rows) for db, rows in pending}, self.versions_of(pending))
        touched = sorted({("genealogy" if db == "genealogy" else r["t"]) for db, rows in pending for r in rows})
        stmts = [env.DB.prepare("INSERT INTO _cas_fail(x) SELECT 1 FROM _versions WHERE t = ? AND v <> ?")
                 .bind(t, self.versions[t]) for t in touched]
        for db, rows in pending:
            for r in rows:
                if db == "genealogy":
                    stmts.append(env.DB.prepare("INSERT INTO _gjournal(t, op, pk, row) VALUES (?, ?, ?, ?)")
                                 .bind(r["t"], r["op"], r["pk"], _js(r["row"])))
                    continue
                info = self.tables[r["t"]]
                pkv = json.loads(r["pk"])
                if r["op"] == "U":
                    vals = json.loads(r["row"])
                    sql = (f"INSERT OR REPLACE INTO {_q(r['t'])} ({','.join(map(_q, info['cols']))}) "
                           f"VALUES ({','.join('?' * len(vals))})")
                    stmts.append(env.DB.prepare(sql).bind(*[_js(v) for v in vals]))
                else:
                    where = " AND ".join(f"{_q(c)} = ?" for c in info["pk"])
                    stmts.append(env.DB.prepare(f"DELETE FROM {_q(r['t'])} WHERE {where}")
                                 .bind(*[_js(v) for v in pkv]))
        stmts += [env.DB.prepare("UPDATE _versions SET v = v + 1 WHERE t = ?").bind(t) for t in touched]
        try:
            await env.DB.batch(stmts)
        except Exception as e:
            # Se descarta lo local y se recargan las tablas tocadas desde D1.
            self._clear_changes(pending)
            remote = {r["t"]: r["v"] for r in await _d1(env, "SELECT t, v FROM _versions")}
            for t in touched:
                if t == "genealogy":
                    await self._load_snapshot(env, self.snapshot_key)   # rehace la genealogía entera
                else:
                    await self._load_table(env, t)
                self.versions[t] = remote.get(t, 1)
            if "CHECK constraint failed" in str(e):
                raise ConflictError(", ".join(touched)) from e
            raise
        self._clear_changes(pending)
        for t in touched:
            self.versions[t] += 1

    def versions_of(self, pending):
        return {("genealogy" if db == "genealogy" else r["t"]): self.versions.get(
            "genealogy" if db == "genealogy" else r["t"]) for db, rows in pending for r in rows}

    def _clear_changes(self, pending):
        for db, rows in pending:
            conn = self._connect(db)
            try:
                conn.execute("DELETE FROM _changes WHERE id <= ?", (rows[-1]["id"],))
                conn.commit()
            finally:
                conn.close()


replica = Replica()
