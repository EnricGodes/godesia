-- Tablas de control de la réplica en memoria del Worker godesia (ver runtime/replica.py).
-- _meta: claves sueltas (snapshot_key = instantánea vigente de godesia.db en R2).
CREATE TABLE IF NOT EXISTS _meta (k TEXT PRIMARY KEY, v TEXT);
-- _versions: una versión por tabla replicada; cada escritura la sube en 1.
CREATE TABLE IF NOT EXISTS _versions (t TEXT PRIMARY KEY, v INTEGER NOT NULL DEFAULT 1);
-- _cas_fail: nunca tiene filas. Insertar en ella hace fallar (y deshacer) un lote de
-- escrituras cuya versión de partida ya no es la vigente (otro isolate escribió antes).
CREATE TABLE IF NOT EXISTS _cas_fail (x INTEGER CHECK (x = 0));
INSERT OR IGNORE INTO _versions(t, v)
  SELECT name, 1 FROM sqlite_master
  WHERE type = 'table' AND name NOT LIKE '\_%' ESCAPE '\' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'd1_%';
