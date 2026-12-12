-- Encendidos del contenedor godesia-jobs (lo apunta onStop) para el presupuesto propio.
CREATE TABLE IF NOT EXISTS cost_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
  seconds REAL NOT NULL, gib REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_cost_ledger_started ON cost_ledger(started_at);
