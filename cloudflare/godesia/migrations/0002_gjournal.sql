-- Diario de cambios de la genealogía (godesia.db) hechos desde la web: se aplica encima
-- de la instantánea vigente a partir de _meta.snapshot_journal (ver runtime/replica.py).
CREATE TABLE IF NOT EXISTS _gjournal (id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT NOT NULL,
  op TEXT NOT NULL, pk TEXT NOT NULL, row TEXT, at TEXT DEFAULT (datetime('now')));
INSERT OR IGNORE INTO _versions(t, v) VALUES ('genealogy', 1);
INSERT OR IGNORE INTO _meta(k, v) VALUES ('snapshot_journal', '0');
