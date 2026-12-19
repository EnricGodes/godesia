"""SQLite database for Godesia — schema, connection, and query helpers."""

import json
import random
import re
import sqlite3
import unicodedata
from datetime import date, timedelta
from pathlib import Path

import paths as _paths

def _normalize_accent(text: str) -> str:
    """Normalize text by removing accents and lowercasing for accent-insensitive search."""
    if not text:
        return ""
    # Strip accents using NFD normalization
    normalized = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    return normalized.lower()


MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

MONTHS_SPANISH = {
    1: "ene.", 2: "feb.", 3: "mar.", 4: "abr.", 5: "may.", 6: "jun.",
    7: "jul.", 8: "ago.", 9: "sept.", 10: "oct.", 11: "nov.", 12: "dic.",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    given_name TEXT,
    surname TEXT,
    nickname TEXT,
    sex TEXT,
    birth_date TEXT,
    birth_day INTEGER,
    birth_month INTEGER,
    birth_year INTEGER,
    birth_place TEXT,
    birth_city TEXT,
    birth_note TEXT,
    death_date TEXT,
    death_year INTEGER,
    death_place TEXT,
    death_city TEXT,
    death_cause TEXT,
    death_note TEXT,
    death_age TEXT,
    is_alive INTEGER DEFAULT 0,
    father_id TEXT,
    mother_id TEXT,
    father_name TEXT,
    mother_name TEXT,
    photo_file TEXT,
    photo_count INTEGER DEFAULT 0,
    baptism_date TEXT,
    baptism_place TEXT,
    godparents TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS marriages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person1_id TEXT,
    person2_id TEXT,
    date TEXT,
    place TEXT,
    divorce_date TEXT,
    divorce_place TEXT,
    divorce_note TEXT
);

CREATE TABLE IF NOT EXISTS partnerships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person1_id TEXT,
    person2_id TEXT,
    date TEXT
);

CREATE TABLE IF NOT EXISTS children (
    parent_id TEXT,
    child_id TEXT,
    PRIMARY KEY (parent_id, child_id)
);

CREATE TABLE IF NOT EXISTS occupations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    title TEXT,
    date TEXT,
    place TEXT
);

CREATE TABLE IF NOT EXISTS residences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    address TEXT,
    address2 TEXT,
    city TEXT,
    country TEXT,
    date TEXT,
    lat  REAL,
    lng  REAL
);

CREATE TABLE IF NOT EXISTS burial (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    place_detail TEXT,
    date TEXT,
    place TEXT
);

CREATE TABLE IF NOT EXISTS military (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    description TEXT,
    date TEXT,
    place TEXT
);

CREATE TABLE IF NOT EXISTS anecdotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    description TEXT,
    date TEXT,
    place TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    tag TEXT,
    type TEXT,
    description TEXT,
    date TEXT,
    place TEXT,
    age TEXT,
    note TEXT,
    cause TEXT,
    address TEXT,
    email TEXT,
    www TEXT,
    lat  REAL,
    lng  REAL
);

CREATE TABLE IF NOT EXISTS event_notes (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    content  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_sources (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id   INTEGER NOT NULL,
    source_ref TEXT,
    page       TEXT,
    quay       INTEGER,
    data_date  TEXT,
    data_text  TEXT
);

CREATE TABLE IF NOT EXISTS event_photos (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    photo_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS geocache (
    query       TEXT PRIMARY KEY,
    lat         REAL,
    lng         REAL,
    raw_place   TEXT,
    geocoded_at TEXT DEFAULT (datetime('now'))
);

-- NOTA: Las tablas photos, photo_tags, albums son gestionadas por scripts/sync_catalog.py
-- El script crea el nuevo esquema (actual):
-- CREATE TABLE photos (
--     id INTEGER PRIMARY KEY AUTOINCREMENT,
--     filename TEXT NOT NULL UNIQUE,
--     url TEXT, filesize INTEGER, title TEXT, date TEXT, place TEXT,
--     photo_rin TEXT, album_id TEXT,
--     is_cutout INTEGER DEFAULT 0, is_parent_photo INTEGER DEFAULT 0,
--     is_personal_photo INTEGER DEFAULT 0, is_prim_cutout INTEGER DEFAULT 0,
--     parent_photo_id INTEGER, position TEXT, is_downloaded INTEGER DEFAULT 0,
--     inserted_at TEXT, updated_at TEXT
-- );
-- CREATE TABLE photo_tags (
--     photo_id, person_id, is_primary, is_prim_cutout, position, source, PRIMARY KEY (photo_id, person_id)
-- );
-- CREATE TABLE albums (gedcom_id PRIMARY KEY, title TEXT);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id TEXT,
    content TEXT
);

CREATE TABLE IF NOT EXISTS suggestions (
    id TEXT PRIMARY KEY,
    name TEXT,
    email TEXT,
    type TEXT,
    person_id TEXT,
    message TEXT,
    files_count INTEGER DEFAULT 0,
    submission_dir TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_people_birth_md ON people(birth_month, birth_day);
CREATE INDEX IF NOT EXISTS idx_people_name ON people(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_people_surname ON people(surname COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_people_father ON people(father_id);
CREATE INDEX IF NOT EXISTS idx_people_mother ON people(mother_id);
CREATE INDEX IF NOT EXISTS idx_children_parent ON children(parent_id);
CREATE INDEX IF NOT EXISTS idx_children_child ON children(child_id);
-- photo_tags indices created by scripts/sync_catalog.py:
-- CREATE INDEX IF NOT EXISTS idx_photo_tags_person ON photo_tags(person_id);
-- CREATE INDEX IF NOT EXISTS idx_photo_tags_photo ON photo_tags(photo_id);
CREATE INDEX IF NOT EXISTS idx_occupations_person ON occupations(person_id);
CREATE INDEX IF NOT EXISTS idx_residences_person ON residences(person_id);
CREATE INDEX IF NOT EXISTS idx_notes_person ON notes(person_id);
CREATE INDEX IF NOT EXISTS idx_burial_person ON burial(person_id);

CREATE TABLE IF NOT EXISTS compare_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    db_person_id TEXT NOT NULL,
    db_person_name TEXT,
    ged_person_id TEXT,
    ged_person_name TEXT,
    match_score INTEGER DEFAULT 0,
    diff_types TEXT,
    diff_details TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_compare_results_person ON compare_results(db_person_id);

CREATE TABLE IF NOT EXISTS palazuelos_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    palaz_photo_rin TEXT,
    original_filename TEXT UNIQUE,
    palaz_person_id TEXT,
    godes_person_id TEXT,
    godes_photo_id INTEGER,
    title TEXT,
    downloaded_at TEXT DEFAULT (datetime('now')),
    status TEXT DEFAULT 'downloaded'
);
"""


def parse_gedcom_date(date_str):
    """Parse GEDCOM date string. Returns (day, month, year) with None for unknown parts."""
    if not date_str:
        return None, None, None

    # Strip prefixes
    for prefix in ("ABT", "BEF", "AFT", "EST", "CAL"):
        if date_str.startswith(prefix):
            date_str = date_str[len(prefix):].strip()

    # Handle ranges: "BET 1860 AND 1865", "FROM 1865 TO 1868"
    if "AND" in date_str or "TO" in date_str:
        parts = re.split(r"\s+AND\s+|\s+TO\s+", date_str)
        date_str = parts[0].strip()
        for prefix in ("BET", "FROM"):
            if date_str.startswith(prefix):
                date_str = date_str[len(prefix):].strip()

    parts = date_str.split()
    if len(parts) == 3:  # "5 APR 1824"
        try:
            return int(parts[0]), MONTHS.get(parts[1]), int(parts[2])
        except ValueError:
            return None, None, None
    elif len(parts) == 2:  # "APR 1824"
        return None, MONTHS.get(parts[0]), int(parts[1]) if parts[1].isdigit() else None
    elif len(parts) == 1 and parts[0].isdigit():  # "1824"
        return None, None, int(parts[0])
    return None, None, None


def calculate_age_at_death(person_dict):
    """Calculate exact age at death when birth and death years are known.
    Uses birth_month and birth_day to determine if birthday had passed that year.
    Returns an integer, or None if insufficient data."""
    birth_year = person_dict.get("birth_year")
    death_year = person_dict.get("death_year")
    if not birth_year or not death_year or death_year <= birth_year:
        return None

    age = death_year - birth_year

    # Refine using month: parse death_date for month number
    # death_date is in Spanish format like "19 ago. 1944"
    SPANISH_MONTHS = {
        'ene': 1, 'feb': 2, 'mar': 3, 'abr': 4, 'may': 5, 'jun': 6,
        'jul': 7, 'ago': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dic': 12
    }
    birth_month = person_dict.get("birth_month")  # integer 1-12
    birth_day = person_dict.get("birth_day")       # integer 1-31
    death_date_str = person_dict.get("death_date", "") or ""

    death_month = None
    death_day = None
    parts = death_date_str.lower().replace('.', '').split()
    for part in parts:
        if part in SPANISH_MONTHS:
            death_month = SPANISH_MONTHS[part]
        elif part.isdigit() and int(part) <= 31:
            death_day = int(part)

    if birth_month and death_month:
        if death_month < birth_month:
            age -= 1
        elif death_month == birth_month and birth_day and death_day and death_day < birth_day:
            age -= 1

    return age


def convert_date_to_spanish(date_str):
    """Convert GEDCOM/date string to Spanish format: '19 ago. 1917'"""
    if not date_str:
        return ""

    original = date_str

    # Handle compound ranges first: "FROM ... TO ...", "BET ... AND ..."
    if "FROM" in date_str and "TO" in date_str:
        start = date_str.split("FROM")[1].split("TO")[0].strip()
        end = date_str.split("TO")[1].strip()
        return f"De {convert_date_to_spanish(start)} a {convert_date_to_spanish(end)}"
    elif "BET" in date_str and "AND" in date_str:
        start = date_str.split("BET")[1].split("AND")[0].strip()
        end = date_str.split("AND")[1].strip()
        return f"Entre {convert_date_to_spanish(start)} y {convert_date_to_spanish(end)}"

    # Handle prefixes — strip and translate, then recurse for the rest
    prefix_map = {
        "FROM": "Desde",
        "TO": "Hasta",
        "ABT": "Aprox.",
        "EST": "Estimado",
        "CAL": "Calculado",
        "BEF": "Antes de",
        "AFT": "Después de",
        "INT": "Interpretado",
    }
    for prefix, translation in prefix_map.items():
        if date_str.startswith(prefix + " "):
            rest = date_str[len(prefix):].strip()
            converted_rest = convert_date_to_spanish(rest)
            return f"{translation} {converted_rest}"

    # Convert simple date: "5 APR 1824", "APR 1824", "1824"
    parts = date_str.split()

    if len(parts) == 3:  # "5 APR 1824"
        try:
            day = int(parts[0])
            month = MONTHS.get(parts[1].upper())
            year = int(parts[2])
            if month:
                return f"{day} {MONTHS_SPANISH[month]} {year}"
        except (ValueError, KeyError):
            pass
    elif len(parts) == 2:  # "APR 1824"
        if parts[0].isdigit():
            return parts[0]
        else:
            month = MONTHS.get(parts[0].upper())
            try:
                year = int(parts[1])
                if month:
                    return f"{MONTHS_SPANISH[month]} {year}"
            except ValueError:
                pass
    elif len(parts) == 1 and parts[0].isdigit():  # "1824"
        return parts[0]

    # Si no puede parsear, retorna el original
    return original


# ── Decisiones del admin que deben sobrevivir a los deploys ──────────────────
# Railway sustituye data/godesia.db por la copia del repo en cada deploy, así
# que las decisiones tomadas en producción (emparejamientos manuales Palazuelos,
# marcas "traspasado", descartes del Comparador, clasificaciones del
# clasificador de fotos, settings, cementerios y nichos) viven en una BD APARTE en el
# volumen persistente, ADJUNTA (ATTACH) a la conexión principal como `dec`.
# Las consultas siguen usando el nombre sin cualificar: SQLite lo resuelve en
# `dec` porque la tabla ya no existe en main (se migra y se borra al arrancar).
DECISIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS dec.palazuelos_map (
    godes_id TEXT PRIMARY KEY,
    palaz_id TEXT,
    palaz_name TEXT,
    confidence INTEGER DEFAULT 0,
    match_type TEXT DEFAULT 'auto',
    updated_at TEXT DEFAULT (datetime('now')),
    transferred_at TEXT
);
CREATE TABLE IF NOT EXISTS dec.compare_dismissed (
    db_person_id TEXT PRIMARY KEY,
    diff_types   TEXT,
    dismissed_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS dec.photo_classifications (
    filename      TEXT PRIMARY KEY,
    is_document   INTEGER NOT NULL DEFAULT 0,
    doc_type      TEXT,
    doc_origin    TEXT NOT NULL,
    doc_confidence REAL,
    updated_at    TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS dec.settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
-- Cementerios y nichos: datos manuales del admin (ningún script de
-- importación GEDCOM los nombra).
CREATE TABLE IF NOT EXISTS dec.cemeteries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    city TEXT,
    lat REAL,
    lng REAL,
    description TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS dec.niches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cemetery_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    title TEXT,
    lat REAL,
    lng REAL,
    photo_file TEXT,
    record_file TEXT,
    notes TEXT,
    fs_url TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT,
    enabled INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS dec.niche_photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    niche_id INTEGER NOT NULL,
    filename TEXT NOT NULL,
    kind TEXT DEFAULT 'photo',
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dec.niche_people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    niche_id INTEGER NOT NULL,
    person_id TEXT NOT NULL,
    assigned_at TEXT DEFAULT (datetime('now')),
    UNIQUE(niche_id, person_id)
);

-- Full burial-register rows from archival sources (CementirisBCN.xlsx):
-- every person buried in the niche, whether or not they exist in `people`.
CREATE TABLE IF NOT EXISTS dec.niche_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    niche_id INTEGER NOT NULL,
    person_id TEXT,
    name TEXT NOT NULL,
    burial_date TEXT,
    death_day TEXT,
    civil_status TEXT,
    spouse TEXT,
    age TEXT,
    origin TEXT,
    profession TEXT,
    address TEXT,
    parish TEXT,
    court TEXT,
    titular TEXT,
    notes TEXT,
    fs_url TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

-- Huellas de fotos (Godes y Palazuelos) para el comparador de «Crecer el árbol».
-- Clave = nombre de fichero MyHeritage (único en el sitio). phashes = dHash
-- 64 bits de la imagen girada 0°,90°,180°,270° (separados por comas).
CREATE TABLE IF NOT EXISTS dec.photo_hash_cache (
    filename TEXT PRIMARY KEY,
    sha256 TEXT,
    phashes TEXT,
    width INTEGER,
    height INTEGER,
    error TEXT,
    computed_at TEXT DEFAULT (datetime('now'))
);

-- «Crecer el árbol»: lo que el admin ya ha hecho en MyHeritage y aún no ha
-- llegado por GEDCOM. Clave = xref de Palazuelos. kind 'add' = persona añadida a
-- Godes; 'gaps' = datos copiados/buscados (gap_keys, separados por comas). Se
-- comprueban solas al recargar: resueltas cuando la importación las refleja.
CREATE TABLE IF NOT EXISTS dec.expansion_marks (
    palaz_id  TEXT PRIMARY KEY,
    kind      TEXT NOT NULL,
    gap_keys  TEXT,
    note      TEXT,
    marked_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS dec.idx_niches_cemetery ON niches(cemetery_id);
CREATE INDEX IF NOT EXISTS dec.idx_niche_people_person ON niche_people(person_id);
CREATE INDEX IF NOT EXISTS dec.idx_niche_photos_niche ON niche_photos(niche_id);
CREATE INDEX IF NOT EXISTS dec.idx_niche_records_niche ON niche_records(niche_id);
"""
DECISION_TABLES = ("palazuelos_map", "compare_dismissed", "photo_classifications", "settings",
                   "cemeteries", "niches", "niche_photos", "niche_people", "niche_records")


def decisions_db_path(db_path) -> Path:
    return Path(db_path).parent / "photos" / "_contrib" / "decisions.db"


def attach_decisions(conn, db_path):
    """Adjunta decisions.db como `dec`, crea sus tablas y migra (una vez) las
    filas que aún estén en main, borrando después la tabla de main."""
    dec_path = decisions_db_path(db_path)
    try:
        dec_path.parent.mkdir(parents=True, exist_ok=True)
        conn.execute("ATTACH DATABASE ? AS dec", (str(dec_path),))
    except sqlite3.OperationalError:
        return  # ya adjunta (misma conexión) o volumen no disponible
    conn.executescript(DECISIONS_SCHEMA)
    for table in DECISION_TABLES:
        in_main = conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not in_main:
            continue
        cols = [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")]
        dec_cols = [r[1] for r in conn.execute(f"PRAGMA dec.table_info({table})")]
        common = ", ".join(c for c in cols if c in dec_cols)
        if conn.execute(f"SELECT COUNT(*) FROM dec.{table}").fetchone()[0] == 0:
            conn.execute(f"INSERT OR IGNORE INTO dec.{table} ({common}) SELECT {common} FROM main.{table}")
        conn.execute(f"DROP TABLE main.{table}")
    conn.commit()


# Vuelca las clasificaciones guardadas (photo_classifications, en decisions.db)
# sobre photos, que se recrea en cada sync y vuelve a la copia del repo en cada
# deploy. Prioridad (la última sobrescribe): tag → clip_auto → clip_pending → human.
# - 'tag': solo donde doc_origin sigue NULL
# - 'clip_auto': si el título dice documento pero CLIP dice que no, baja a
#   clip_pending (necesita revisión manual)
# - 'clip_pending': restaura score e is_document (sigue en la cola de revisión)
# - 'human': la decisión del usuario es definitiva
RESTORE_CLASSIFICATIONS_SQL = """
    UPDATE photos SET
        is_document   = (SELECT pc.is_document FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'tag'),
        doc_type      = (SELECT pc.doc_type    FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'tag'),
        doc_origin    = 'tag'
    WHERE doc_origin IS NULL
      AND filename IN (SELECT filename FROM photo_classifications WHERE doc_origin = 'tag');

    UPDATE photos SET
        doc_origin    = CASE
            WHEN is_document = 1
             AND (SELECT pc.is_document FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_auto') = 0
            THEN 'clip_pending'
            ELSE (SELECT pc.doc_origin FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_auto')
        END,
        doc_confidence= (SELECT pc.doc_confidence FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_auto'),
        is_document   = CASE WHEN is_document = 0
                        THEN (SELECT pc.is_document FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_auto')
                        ELSE is_document END
    WHERE filename IN (SELECT filename FROM photo_classifications WHERE doc_origin = 'clip_auto');

    UPDATE photos SET
        is_document   = COALESCE((SELECT pc.is_document FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_pending'), is_document),
        doc_type      = COALESCE((SELECT pc.doc_type    FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_pending'), doc_type),
        doc_origin    = (SELECT pc.doc_origin    FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_pending'),
        doc_confidence= (SELECT pc.doc_confidence FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'clip_pending')
    WHERE filename IN (SELECT filename FROM photo_classifications WHERE doc_origin = 'clip_pending');

    UPDATE photos SET
        is_document   = (SELECT pc.is_document   FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'human'),
        doc_type      = (SELECT pc.doc_type      FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'human'),
        doc_origin    = (SELECT pc.doc_origin    FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'human'),
        doc_confidence= (SELECT pc.doc_confidence FROM photo_classifications pc WHERE pc.filename = photos.filename AND pc.doc_origin = 'human')
    WHERE filename IN (SELECT filename FROM photo_classifications WHERE doc_origin = 'human');
"""


def restore_photo_classifications(conn):
    conn.executescript(RESTORE_CLASSIFICATIONS_SQL)
    conn.commit()


def get_connection(db_path):
    """Create a SQLite connection with row factory and custom functions."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    attach_decisions(conn, db_path)
    # Register custom function for accent-insensitive search
    conn.create_function("NORMALIZE", 1, _normalize_accent)
    # Migrate: add columns that may be missing from older schemas
    for stmt in [
        "ALTER TABLE people ADD COLUMN updated_at TEXT",
        "ALTER TABLE events ADD COLUMN lat REAL",
        "ALTER TABLE events ADD COLUMN lng REAL",
        "CREATE TABLE IF NOT EXISTS geocache (query TEXT PRIMARY KEY, lat REAL, lng REAL, raw_place TEXT, geocoded_at TEXT DEFAULT (datetime('now')))",
        "ALTER TABLE geocache ADD COLUMN display_name TEXT",
        "ALTER TABLE geocache ADD COLUMN validated INTEGER DEFAULT 0",
        "CREATE TABLE IF NOT EXISTS suggestions (id TEXT PRIMARY KEY, name TEXT, email TEXT, type TEXT, person_id TEXT, message TEXT, files_count INTEGER DEFAULT 0, submission_dir TEXT, created_at TEXT DEFAULT (datetime('now')))",
        "ALTER TABLE suggestions ADD COLUMN resolved_at TEXT",
        "CREATE TABLE IF NOT EXISTS compare_results (id INTEGER PRIMARY KEY AUTOINCREMENT, db_person_id TEXT NOT NULL, db_person_name TEXT, ged_person_id TEXT, ged_person_name TEXT, match_score INTEGER DEFAULT 0, diff_types TEXT, diff_details TEXT, created_at TEXT DEFAULT (datetime('now')))",
        "CREATE INDEX IF NOT EXISTS idx_compare_results_person ON compare_results(db_person_id)",
        "ALTER TABLE people ADD COLUMN birth_city TEXT",
        "ALTER TABLE people ADD COLUMN death_city TEXT",
        "ALTER TABLE photos ADD COLUMN doc_origin TEXT",
        "ALTER TABLE photos ADD COLUMN doc_confidence REAL",
        "ALTER TABLE photos ADD COLUMN sha256 TEXT",
        "ALTER TABLE photos ADD COLUMN phash TEXT",
        "ALTER TABLE photos ADD COLUMN width INTEGER",
        "ALTER TABLE photos ADD COLUMN height INTEGER",
        "CREATE INDEX IF NOT EXISTS idx_photos_sha256 ON photos(sha256)",
        "CREATE INDEX IF NOT EXISTS idx_photos_phash ON photos(phash)",
        """CREATE TABLE IF NOT EXISTS photo_dedup_blocklist (
               filename TEXT PRIMARY KEY,
               sha256 TEXT,
               kept_filename TEXT NOT NULL,
               person_id TEXT,
               reason TEXT,
               decided_at TEXT DEFAULT (datetime('now'))
           )""",
        """CREATE TABLE IF NOT EXISTS photo_dedup_keep_pairs (
               photo_id_a INTEGER NOT NULL,
               photo_id_b INTEGER NOT NULL,
               person_id TEXT,
               decided_at TEXT DEFAULT (datetime('now')),
               PRIMARY KEY (photo_id_a, photo_id_b)
           )""",
        "CREATE TABLE IF NOT EXISTS event_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL, content TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS event_sources (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL, source_ref TEXT, page TEXT, quay INTEGER, data_date TEXT, data_text TEXT)",
        "ALTER TABLE event_sources ADD COLUMN source_title TEXT",
        "CREATE TABLE IF NOT EXISTS event_photos (id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER NOT NULL, photo_id INTEGER NOT NULL)",
    ]:
        try:
            conn.execute(stmt)
            conn.commit()
        except Exception:
            pass
    # Backfill photo_classifications from existing photos.doc_origin data
    try:
        conn.execute("""
            INSERT OR IGNORE INTO photo_classifications (filename, is_document, doc_type, doc_origin, doc_confidence)
            SELECT filename, is_document, doc_type, doc_origin, doc_confidence
            FROM photos
            WHERE doc_origin IS NOT NULL
        """)
        conn.commit()
    except Exception:
        pass
    # Also mark tag-classified photos that don't have doc_origin yet
    try:
        conn.execute("UPDATE photos SET doc_origin='tag' WHERE is_document=1 AND doc_origin IS NULL")
        conn.commit()
    except Exception:
        pass
    return conn


def init_db(conn):
    """Initialize the database schema."""
    conn.executescript(SCHEMA)
    # Migrate: add updated_at column if not present (SQLite has no ADD COLUMN IF NOT EXISTS)
    try:
        conn.execute("ALTER TABLE people ADD COLUMN updated_at TEXT")
        conn.commit()
    except Exception:
        pass  # Column already exists
    conn.commit()
    _seed_palazuelos_map(conn)


def _seed_palazuelos_map(conn):
    """If palazuelos_map is empty, seed manual+rejected entries from the JSON backup."""
    import json
    from pathlib import Path
    try:
        count = conn.execute("SELECT COUNT(*) FROM palazuelos_map WHERE match_type IN ('manual','rejected')").fetchone()[0]
        if count > 0:
            return  # Already has human decisions — don't overwrite
        json_path = _paths.ROOT / "data" / "palazuelos_map.json"
        if not json_path.exists():
            return
        entries = json.loads(json_path.read_text(encoding="utf-8"))
        for e in entries:
            if e.get("match_type") not in ("manual", "rejected"):
                continue
            conn.execute("""
                INSERT OR IGNORE INTO palazuelos_map (godes_id, palaz_id, palaz_name, confidence, match_type, updated_at)
                VALUES (?, ?, ?, ?, ?, datetime('now'))
            """, (e["godes_id"], e.get("palaz_id"), e.get("palaz_name"),
                  e.get("confidence", 0), e["match_type"]))
        conn.commit()
    except Exception:
        pass  # Never break startup


# --- Query helpers ---

def get_person(conn, person_id):
    """Get a person by ID."""
    return conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()


def search_people(conn, query, limit=20):
    """Search people by name fragment."""
    import re
    # Normalize spaces in query (single spaces, allow multiple in DB)
    normalized_query = re.sub(r'\s+', '%', query.strip())
    return conn.execute(
        "SELECT id, name, given_name, surname, nickname, birth_year, death_year, photo_file, is_alive "
        "FROM people WHERE NORMALIZE(name) LIKE '%' || NORMALIZE(?) || '%' ORDER BY name LIMIT ?",
        (normalized_query, limit)
    ).fetchall()


def find_person_by_name(conn, name_fragment):
    """Find best matching person(s) by name. Returns list of dicts."""
    rows = search_people(conn, name_fragment, limit=5)
    return [dict(r) for r in rows]


def get_cemeteries_summary(conn, include_disabled=False):
    """List all cemeteries with niche and people counts. By default only counts
    enabled niches (the public view); admin passes include_disabled=True."""
    nf = "" if include_disabled else "AND n.enabled = 1"
    rows = conn.execute(f"""
        SELECT c.id, c.name, c.city, c.lat, c.lng, c.description,
               COUNT(DISTINCT n.id) AS niche_count,
               COUNT(DISTINCT np.person_id) AS people_count
        FROM cemeteries c
        LEFT JOIN niches n ON n.cemetery_id = c.id {nf}
        LEFT JOIN niche_people np ON np.niche_id = n.id
        GROUP BY c.id
        ORDER BY c.name
    """).fetchall()
    return [dict(r) for r in rows]


def get_cemetery_detail(conn, cemetery_id, include_disabled=False):
    """Return a cemetery with its niches and the people buried in each. The public
    view hides disabled niches; admin passes include_disabled=True to manage them."""
    cemetery = conn.execute(
        "SELECT * FROM cemeteries WHERE id = ?", (cemetery_id,)
    ).fetchone()
    if not cemetery:
        return None
    result = dict(cemetery)
    nf = "" if include_disabled else "AND enabled = 1"
    niches = conn.execute(
        f"SELECT * FROM niches WHERE cemetery_id = ? {nf} ORDER BY name", (cemetery_id,)
    ).fetchall()
    result["niches"] = []
    for n in niches:
        niche = dict(n)
        people = conn.execute("""
            SELECT p.id, p.name, p.birth_year, p.death_year, p.death_date, p.photo_file, p.is_alive, p.sex
            FROM niche_people np
            JOIN people p ON p.id = np.person_id
            WHERE np.niche_id = ?
            ORDER BY (p.death_year IS NULL), p.death_year, p.name
        """, (n["id"],)).fetchall()
        niche["people"] = [dict(p) for p in people]
        niche["photos"] = get_niche_photos(conn, n["id"])
        records = conn.execute(
            "SELECT id, person_id, name, burial_date, death_day, civil_status, spouse, "
            "age, origin, profession, address, parish, court, titular, notes, fs_url "
            "FROM niche_records WHERE niche_id = ? ORDER BY id",
            (n["id"],)
        ).fetchall()
        niche["records"] = [dict(r) for r in records]
        result["niches"].append(niche)
    return result


def get_niche_photos(conn, niche_id):
    """Photos of a niche (kind: 'photo' = nicho, 'record' = registro)."""
    rows = conn.execute(
        "SELECT id, filename, kind FROM niche_photos WHERE niche_id = ? ORDER BY kind, id",
        (niche_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def get_cemeteries_overview(conn):
    """Sidebar data for the public page: all niches and all people buried in them."""
    niches = conn.execute("""
        SELECT n.id, n.title, n.name, n.lat, n.lng, n.cemetery_id,
               c.name AS cemetery_name, c.city AS cemetery_city,
               COUNT(np.id) AS people_count
        FROM niches n
        JOIN cemeteries c ON c.id = n.cemetery_id
        LEFT JOIN niche_people np ON np.niche_id = n.id
        WHERE n.enabled = 1
        GROUP BY n.id
        ORDER BY c.name, COALESCE(n.title, n.name)
    """).fetchall()
    people = conn.execute("""
        SELECT p.id, p.name, p.birth_year, p.death_year, p.photo_file, p.sex,
               np.niche_id, n.cemetery_id
        FROM niche_people np
        JOIN people p ON p.id = np.person_id
        JOIN niches n ON n.id = np.niche_id
        WHERE n.enabled = 1
        ORDER BY p.name
    """).fetchall()
    return {"niches": [dict(r) for r in niches], "people": [dict(r) for r in people]}


def get_person_niche(conn, person_id):
    """Return the niche (with cemetery info) where a person is buried, or None."""
    row = conn.execute("""
        SELECT n.id, n.name, n.title, n.lat, n.lng, n.notes,
               c.id AS cemetery_id, c.name AS cemetery_name, c.city AS cemetery_city
        FROM niche_people np
        JOIN niches n ON n.id = np.niche_id
        JOIN cemeteries c ON c.id = n.cemetery_id
        WHERE np.person_id = ? AND n.enabled = 1
        LIMIT 1
    """, (person_id,)).fetchone()
    if not row:
        return None
    niche = dict(row)
    niche["photos"] = get_niche_photos(conn, niche["id"])
    return niche


def get_parents(conn, person_id):
    """Get father and mother of a person."""
    person = get_person(conn, person_id)
    if not person:
        return None, None
    father = get_person(conn, person["father_id"]) if person["father_id"] else None
    mother = get_person(conn, person["mother_id"]) if person["mother_id"] else None
    return father, mother


def get_children(conn, person_id):
    """Get children of a person."""
    return conn.execute(
        "SELECT p.* FROM people p "
        "JOIN children c ON p.id = c.child_id "
        "WHERE c.parent_id = ? ORDER BY p.birth_year",
        (person_id,)
    ).fetchall()


def get_spouses(conn, person_id):
    """Get spouses of a person with marriage info."""
    rows = conn.execute(
        "SELECT m.*, "
        "CASE WHEN m.person1_id = ? THEN m.person2_id ELSE m.person1_id END AS spouse_id "
        "FROM marriages m "
        "WHERE m.person1_id = ? OR m.person2_id = ?",
        (person_id, person_id, person_id)
    ).fetchall()
    result = []
    for r in rows:
        spouse = get_person(conn, r["spouse_id"])
        if spouse:
            result.append({
                "person": dict(spouse),
                "marriage_date": r["date"],
                "marriage_place": r["place"],
                "divorce_date": r["divorce_date"],
                "divorce_place": r["divorce_place"],
                "divorced": bool(r["divorce_date"] or r["divorce_place"] or r["divorce_note"]),
            })
    return result


def get_birthdays_this_week(conn):
    """Get people with birthdays in the next 7 days."""
    today = date.today()
    results = []
    for delta in range(7):
        d = today + timedelta(days=delta)
        rows = conn.execute(
            "SELECT id, name, given_name, surname, nickname, birth_day, birth_month, birth_year, "
            "death_year, sex, photo_file, is_alive, email FROM people "
            "WHERE birth_month = ? AND birth_day = ? ORDER BY name",
            (d.month, d.day)
        ).fetchall()
        for row in rows:
            age = d.year - row["birth_year"] if row["birth_year"] else None
            results.append({
                "id": row["id"],
                "name": row["name"],
                "given_name": row["given_name"],
                "surname": row["surname"],
                "nickname": row["nickname"],
                "birth_day": row["birth_day"],
                "birth_month": row["birth_month"],
                "birth_year": row["birth_year"],
                "death_year": row["death_year"],
                "sex": row["sex"],
                "age": age,
                "is_alive": bool(row["is_alive"]),
                "email": row["email"],
                "photo": row["photo_file"],
                "is_today": delta == 0,
                "date_label": d.strftime("%d/%m"),
            })
    return results


def get_tree_data(conn, person_id, generations_up=3, generations_down=2):
    """Build tree data centered on a person."""

    def build_ancestors(pid, gen_remaining):
        person = get_person(conn, pid)
        if not person:
            return None
        node = _person_to_node(person)
        if gen_remaining > 0:
            if person["father_id"]:
                node["father"] = build_ancestors(person["father_id"], gen_remaining - 1)
            if person["mother_id"]:
                node["mother"] = build_ancestors(person["mother_id"], gen_remaining - 1)
        return node

    def build_descendants(pid, gen_remaining):
        person = get_person(conn, pid)
        if not person:
            return None
        node = _person_to_node(person)
        if gen_remaining > 0:
            kids = get_children(conn, pid)
            if kids:
                node["children"] = [
                    build_descendants(c["id"], gen_remaining - 1) for c in kids
                ]
                node["children"] = [c for c in node["children"] if c]
        return node

    # Build the central node with ancestors and descendants
    root = build_ancestors(person_id, generations_up)
    if root:
        # Add descendants
        kids = get_children(conn, person_id)
        if kids:
            root["children"] = []
            for kid in kids:
                child_node = build_descendants(kid["id"], generations_down - 1)
                if child_node:
                    root["children"].append(child_node)

        # Add spouse info
        spouses = get_spouses(conn, person_id)
        if spouses:
            root["spouses"] = []
            for s in spouses:
                root["spouses"].append({
                    "id": s["person"]["id"],
                    "name": s["person"]["name"],
                    "given_name": s["person"].get("given_name"),
                    "surname": s["person"].get("surname"),
                    "nickname": s["person"].get("nickname"),
                    "birth_year": s["person"]["birth_year"],
                    "death_year": s["person"].get("death_year"),
                    "photo": s["person"]["photo_file"],
                    "marriage_date": s["marriage_date"],
                    "marriage_place": s["marriage_place"],
                })

    return root


def get_related_person_ids(conn, person_id, generations=2):
    """Get IDs of a person and their relatives (for LLM context reduction)."""
    ids = set()
    ids.add(person_id)

    def expand(pid, gen):
        if gen <= 0:
            return
        p = get_person(conn, pid)
        if not p:
            return
        # Parents
        if p["father_id"]:
            ids.add(p["father_id"])
            expand(p["father_id"], gen - 1)
        if p["mother_id"]:
            ids.add(p["mother_id"])
            expand(p["mother_id"], gen - 1)
        # Children
        for child in get_children(conn, pid):
            ids.add(child["id"])
            if gen > 1:
                expand(child["id"], gen - 1)
        # Spouses
        for spouse in get_spouses(conn, pid):
            ids.add(spouse["person"]["id"])

    expand(person_id, generations)
    return ids


def get_people_by_ids(conn, person_ids):
    """Get full person data for a list of IDs."""
    placeholders = ",".join("?" for _ in person_ids)
    rows = conn.execute(
        f"SELECT * FROM people WHERE id IN ({placeholders})",
        list(person_ids)
    ).fetchall()
    result = []
    for r in rows:
        person = dict(r)
        # Add related data
        person["occupations"] = [dict(o) for o in conn.execute(
            "SELECT title, date, place FROM occupations WHERE person_id = ?", (r["id"],)
        ).fetchall()]
        person["residences"] = [dict(res) for res in conn.execute(
            "SELECT address, city, date FROM residences WHERE person_id = ?", (r["id"],)
        ).fetchall()]
        person["notes"] = [row["content"] for row in conn.execute(
            "SELECT content FROM notes WHERE person_id = ?", (r["id"],)
        ).fetchall()]
        person["children_list"] = [dict(c) for c in get_children(conn, r["id"])]
        spouses = get_spouses(conn, r["id"])
        person["spouses_list"] = spouses
        result.append(person)
    return result


def get_siblings(conn, person_id):
    """Get siblings of a person (same parents, excluding self)."""
    person = get_person(conn, person_id)
    if not person:
        return []
    siblings = set()
    # Find siblings via father
    if person["father_id"]:
        rows = conn.execute(
            "SELECT child_id FROM children WHERE parent_id = ? AND child_id != ?",
            (person["father_id"], person_id)
        ).fetchall()
        siblings.update(r["child_id"] for r in rows)
    # Find siblings via mother
    if person["mother_id"]:
        rows = conn.execute(
            "SELECT child_id FROM children WHERE parent_id = ? AND child_id != ?",
            (person["mother_id"], person_id)
        ).fetchall()
        siblings.update(r["child_id"] for r in rows)
    return [get_person(conn, sid) for sid in siblings if get_person(conn, sid)]


def get_grandparents(conn, person_id):
    """Get grandparents (parents of parents)."""
    person = get_person(conn, person_id)
    if not person:
        return []
    result = []
    for parent_id in [person["father_id"], person["mother_id"]]:
        if parent_id:
            parent = get_person(conn, parent_id)
            if parent:
                if parent["father_id"]:
                    gp = get_person(conn, parent["father_id"])
                    if gp:
                        result.append({"person": gp, "via": parent["name"]})
                if parent["mother_id"]:
                    gp = get_person(conn, parent["mother_id"])
                    if gp:
                        result.append({"person": gp, "via": parent["name"]})
    return result


def get_grandchildren(conn, person_id):
    """Get grandchildren (children of children)."""
    result = []
    kids = get_children(conn, person_id)
    for kid in kids:
        grandkids = get_children(conn, kid["id"])
        for gk in grandkids:
            result.append({"person": gk, "via": kid["name"]})
    return result


def get_occupations(conn, person_id):
    """Get occupations for a person."""
    return conn.execute(
        "SELECT title, date, place FROM occupations WHERE person_id = ?",
        (person_id,)
    ).fetchall()


def get_residences(conn, person_id):
    """Get residences for a person."""
    return conn.execute(
        "SELECT address, address2, city, country, date, lat, lng FROM residences WHERE person_id = ?",
        (person_id,)
    ).fetchall()


def get_notes(conn, person_id):
    """Get notes for a person."""
    return conn.execute(
        "SELECT content FROM notes WHERE person_id = ?",
        (person_id,)
    ).fetchall()


def get_military(conn, person_id):
    """Get military records for a person."""
    return conn.execute(
        "SELECT description, date, place FROM military WHERE person_id = ?",
        (person_id,)
    ).fetchall()


def get_burial(conn, person_id):
    """Get burial records for a person."""
    return conn.execute(
        "SELECT place, place_detail, date FROM burial WHERE person_id = ?",
        (person_id,)
    ).fetchall()


def get_events(conn, person_id, event_type=None):
    """Get events for a person, optionally filtered by type."""
    if event_type:
        return conn.execute(
            "SELECT tag, type, description, date, place, note FROM events "
            "WHERE person_id = ? AND type LIKE ? COLLATE NOCASE ORDER BY date",
            (person_id, '%' + event_type + '%')
        ).fetchall()
    return conn.execute(
        "SELECT tag, type, description, date, place, note FROM events "
        "WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()


def get_all_photos(conn, person_id):
    """Get all photos for a person (from new schema with photo_tags)."""
    return conn.execute("""
        SELECT p.filename as local_file, p.title, p.date, pt.is_primary
        FROM photos p
        JOIN photo_tags pt ON pt.photo_id = p.id
        WHERE pt.person_id = ?
        ORDER BY pt.is_primary DESC, p.id ASC
    """, (person_id,)).fetchall()


def get_alive_people(conn):
    """Get all people marked as alive."""
    return conn.execute(
        "SELECT id, name, birth_year, birth_place, photo_file FROM people "
        "WHERE is_alive = 1 ORDER BY birth_year DESC"
    ).fetchall()


def get_born_in(conn, place, limit=30):
    """Get people born in a place."""
    return conn.execute(
        "SELECT id, name, birth_year, death_year, photo_file, is_alive FROM people "
        "WHERE birth_place LIKE ? COLLATE NOCASE ORDER BY birth_year LIMIT ?",
        (f"%{place}%", limit)
    ).fetchall()


def count_descendants(conn, person_id, memo=None):
    """Recursively count all descendants of a person."""
    if memo is None:
        memo = set()

    if person_id in memo:
        return 0
    memo.add(person_id)

    count = 1
    children = conn.execute(
        "SELECT child_id FROM children WHERE parent_id = ?",
        (person_id,)
    ).fetchall()

    for child in children:
        count += count_descendants(conn, child[0], memo)

    return count


def get_branch_descendants(conn, person_ids):
    """Count all descendants of a list of founding ancestors."""
    all_descendants = set()

    for person_id in person_ids:
        # Get all descendants from this ancestor
        to_visit = [person_id]
        while to_visit:
            current = to_visit.pop(0)
            all_descendants.add(current)
            children = conn.execute(
                "SELECT child_id FROM children WHERE parent_id = ?",
                (current,)
            ).fetchall()
            for child in children:
                if child[0] not in all_descendants:
                    to_visit.append(child[0])

    return len(all_descendants)


def get_random_anecdota():
    """Return a random entry from data/anecdotas.json."""
    path = _paths.ROOT / "data" / "anecdotas.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return random.choice(data) if data else None
    except Exception:
        return None


def get_dashboard_data(conn):
    """Return all data needed for the dashboard page in a single call."""
    # Stats
    total_people = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    total_families = conn.execute("SELECT COUNT(*) FROM marriages").fetchone()[0]
    alive_count = conn.execute("SELECT COUNT(*) FROM people WHERE is_alive = 1").fetchone()[0]

    # Photo stats
    photos_count = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]

    # Last updated (from photos table)
    last_updated_str = conn.execute("SELECT MAX(updated_at) FROM photos").fetchone()[0]
    if last_updated_str:
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(last_updated_str.replace('Z', '+00:00'))
            last_updated = f"{MONTHS_SPANISH[dt.month]} {dt.year}"
        except:
            last_updated = "--"
    else:
        last_updated = "--"

    # Years span
    min_year = conn.execute("SELECT MIN(birth_year) FROM people WHERE birth_year IS NOT NULL").fetchone()[0]
    max_year = conn.execute("SELECT MAX(birth_year) FROM people WHERE birth_year IS NOT NULL").fetchone()[0]
    if min_year and max_year:
        years_span = f"{min_year}–{max_year}"
    else:
        years_span = "--"

    # Family branches — alphabetical order, each with a count of individuals.
    # "sql" key: custom count query (used for trunks/special cases).
    # "ancestors" key: uses get_branch_descendants (full recursive count).
    branches_config = [
        # Godes Caballeria: founding trunk (Pasqual+Rosa + their 9 children = 11)
        {"surname": "Godes Caballeria", "sql":
            "SELECT 2 + COUNT(DISTINCT id) FROM people "
            "WHERE father_id IN ('@I1@','@I2@') OR mother_id IN ('@I1@','@I2@')"},
        {"surname": "Godes Diago",      "ancestors": ["@I10@", "@I17@"]},  # Emili & Antònia Diago
        # Godes Ferrer: Dolors+Francesc + 2 children = 4 (rama cerrada, sin descendencia viva)
        {"surname": "Godes Ferrer", "sql":
            "SELECT 2 + COUNT(DISTINCT id) FROM people "
            "WHERE father_id IN ('@I126@','@I127@') OR mother_id IN ('@I126@','@I127@')"},
        {"surname": "Godes Güell",      "ancestors": ["@I14@", "@I20@"]},  # Bep & Paquita Güell
        {"surname": "Godes Hospital",   "ancestors": ["@I15@", "@I21@"]},  # Ramón & Nacha Hospital
        # Godes Hurtado: direct nuclear family (Artur+Emilia + their 7 children = 9)
        {"surname": "Godes Hurtado", "sql":
            "SELECT 2 + COUNT(DISTINCT id) FROM people "
            "WHERE father_id IN ('@I4@','@I8@') OR mother_id IN ('@I4@','@I8@')"},
        {"surname": "Godes Molina",     "ancestors": ["@I11@", "@I18@"]},  # Ernest & Dolores Molina
        {"surname": "Godes Schmid",     "ancestors": ["@I16@", "@I22@"]},  # Artur & Carmen Schmid
        # Godes Segura: founding trunk (Francesc+Rosa + their 12 children = 14)
        {"surname": "Godes Segura", "sql":
            "SELECT 2 + COUNT(DISTINCT id) FROM people "
            "WHERE father_id IN ('@I149@','@I148@') OR mother_id IN ('@I149@','@I148@')"},
        {"surname": "Godes Terrats",    "ancestors": ["@I7@",  "@I9@"]},   # Pau & Anna Terrats
        {"surname": "Pujol Godes",      "ancestors": ["@I12@", "@I19@"]},  # Rosa & Joan Pujol
    ]

    branches = []
    for config in branches_config:
        if "sql" in config:
            count = conn.execute(config["sql"]).fetchone()[0]
        elif config["ancestors"] is None:
            count = conn.execute(
                "SELECT COUNT(*) FROM people WHERE surname = ? COLLATE NOCASE",
                (config["surname"],)
            ).fetchone()[0]
        else:
            count = get_branch_descendants(conn, config["ancestors"])

        if count > 0:
            branches.append({"surname": config["surname"], "count": count})

    # Birthdays this week
    birthdays = get_birthdays_this_week(conn)

    # Family photos (random selection for gallery, excluding documents with [...] in title)
    photo_people = conn.execute("""
        SELECT DISTINCT p.id, p.name, p.birth_year, p.death_year, p.birth_place,
               ph.id as photo_id, ph.filename as local_file, ph.title, ph.date, ph.place
        FROM people p
        JOIN photo_tags pt ON pt.person_id = p.id
        JOIN photos ph ON ph.id = pt.photo_id
        WHERE ph.filename IS NOT NULL
        AND ph.filename NOT LIKE '%.pdf'
        AND ph.is_personal_photo = 0
        AND ph.is_cutout = 0
        AND ph.is_document = 0
        ORDER BY RANDOM() LIMIT 8
    """).fetchall()

    # Recently "added" — people with most recent birth years (latest additions to tree)
    featured = conn.execute(
        "SELECT p.id, p.name, p.given_name, p.surname, p.sex, p.birth_year, p.birth_date, "
        "p.death_year, p.photo_file, p.is_alive, p.birth_place, p.nickname, "
        "p.father_name, p.mother_name "
        "FROM people p WHERE p.birth_year IS NOT NULL "
        "ORDER BY p.birth_year DESC LIMIT 4"
    ).fetchall()

    # Recently updated people — sorted by parsed GEDCOM _UPD date
    def _upd_key(s):
        if not s:
            return (0, 0, 0)
        parts = s.strip().split()
        try:
            if len(parts) == 3:
                return (int(parts[2]), MONTHS.get(parts[1].upper(), 0), int(parts[0]))
            if len(parts) == 2:
                return (int(parts[1]), MONTHS.get(parts[0].upper(), 0), 0)
            if len(parts) == 1:
                return (int(parts[0]), 0, 0)
        except Exception:
            pass
        return (0, 0, 0)

    upd_rows = conn.execute(
        "SELECT id, name, given_name, surname, nickname, sex, birth_year, death_year, "
        "photo_file, is_alive, updated_at "
        "FROM people WHERE updated_at IS NOT NULL AND updated_at != ''"
    ).fetchall()
    upd_sorted = sorted(upd_rows, key=lambda r: _upd_key(r["updated_at"]), reverse=True)[:4]
    recently_updated = [
        {
            **dict(r),
            "updated_at_display": convert_date_to_spanish(r["updated_at"]),
        }
        for r in upd_sorted
    ]

    # Documents from archive
    documents = get_documents(conn, limit=1)

    # In memoriam — 4 most recent deaths, with up to 3 extra photos each
    in_memoriam_rows = conn.execute("""
        SELECT id, name, given_name, surname, nickname, sex,
               birth_year, death_year, death_date, death_place, photo_file
        FROM people
        WHERE death_year IS NOT NULL
        ORDER BY death_year DESC, id DESC
        LIMIT 4
    """).fetchall()
    in_memoriam = []
    for p in in_memoriam_rows:
        d = dict(p)
        extra = conn.execute("""
            SELECT ph.filename FROM photos ph
            JOIN photo_tags pt ON pt.photo_id = ph.id
            WHERE pt.person_id = ? AND ph.is_cutout = 0
            AND ph.filename NOT LIKE '%.pdf'
            AND ph.is_document = 0
            LIMIT 3
        """, (p["id"],)).fetchall()
        d["photos"] = [r["filename"] for r in extra]
        in_memoriam.append(d)

    # Random anecdote
    anecdota = get_random_anecdota()

    return {
        "stats": {
            "total_people": total_people,
            "total_families": total_families,
            "alive": alive_count,
            "photos_count": photos_count,
            "last_updated": last_updated,
            "years_span": years_span,
        },
        "branches": [{"surname": b["surname"], "count": b["count"]} for b in branches],
        "birthdays": birthdays,
        "photos": [
            {
                "photo_id": p["photo_id"],
                "person_id": p["id"],
                "name": p["name"],
                "photo": p["local_file"],
                "title": p["title"],
                "date": convert_date_to_spanish(p["date"]),
                "place": p["place"],
            }
            for p in photo_people
        ],
        "featured": [{**dict(p), "birth_date": convert_date_to_spanish(p["birth_date"])} for p in featured],
        "documents": [{**dict(d), "date": convert_date_to_spanish(d["date"])} for d in documents],
        "recently_updated": recently_updated,
        "in_memoriam": in_memoriam,
        "anecdota": anecdota,
    }


def _stored_photo_dims(conn, filename):
    """(ancho, alto) guardados en la instantánea (tabla photo_dims, la crea
    la instantánea que publica godesia-jobs, donde las fotos no están en disco)."""
    try:
        row = conn.execute("SELECT w, h FROM photo_dims WHERE filename = ?", (filename,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return (row[0], row[1]) if row else None


def get_person_dossier(conn, person_id):
    """Return complete dossier data for a person."""
    # Main person
    person = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    if not person:
        return None

    person_dict = dict(person)

    # Override death_age with calculated value when we have enough data
    calc_age = calculate_age_at_death(person_dict)
    if calc_age is not None:
        person_dict["death_age"] = str(calc_age)

    # Parents
    father = None
    mother = None
    if person["father_id"]:
        father_row = conn.execute("SELECT * FROM people WHERE id = ?", (person["father_id"],)).fetchone()
        father = dict(father_row) if father_row else None
    if person["mother_id"]:
        mother_row = conn.execute("SELECT * FROM people WHERE id = ?", (person["mother_id"],)).fetchone()
        mother = dict(mother_row) if mother_row else None

    # Siblings (by both parents)
    siblings = []
    sibling_ids = set()
    if person["father_id"]:
        sibs = conn.execute(
            "SELECT * FROM people WHERE father_id = ? AND id != ? ORDER BY birth_year",
            (person["father_id"], person_id)
        ).fetchall()
        for s in sibs:
            sibling_ids.add(s["id"])
            siblings.append(dict(s))
    if person["mother_id"]:
        sibs = conn.execute(
            "SELECT * FROM people WHERE mother_id = ? AND id != ? ORDER BY birth_year",
            (person["mother_id"], person_id)
        ).fetchall()
        for s in sibs:
            if s["id"] not in sibling_ids:
                sibling_ids.add(s["id"])
                siblings.append(dict(s))

    # Sort by birth year
    siblings.sort(key=lambda x: x["birth_year"] or 0)

    # Spouses (all marriages with dates and places - exclude empty marriages)
    spouse = None
    spouses_list = []
    spouse_rows = conn.execute("""
        SELECT person2_id, date, place, divorce_date, divorce_place, divorce_note FROM marriages WHERE person1_id = ?
        UNION ALL
        SELECT person1_id, date, place, divorce_date, divorce_place, divorce_note FROM marriages WHERE person2_id = ?
        ORDER BY date
    """, (person_id, person_id)).fetchall()

    for row in spouse_rows:
        spouse_id = row[0]
        marriage_date = row[1]
        marriage_place = row[2]
        divorce_date = row[3]
        divorce_place = row[4]
        divorce_note = row[5]
        spouse_data = dict(conn.execute("SELECT * FROM people WHERE id = ?", (spouse_id,)).fetchone())
        spouse_data["marriage_date"] = marriage_date
        spouse_data["marriage_place"] = marriage_place
        if divorce_date:
            spouse_data["divorce"] = {
                "date": divorce_date,
                "place": divorce_place,
                "note": divorce_note
            }
        spouses_list.append(spouse_data)
        if not spouse:  # First spouse for backward compatibility
            spouse = spouse_data

    # Partnerships (non-marriage relationships)
    # Deduplicate: only add if not already in spouses_list (from marriages)
    partner_ids_in_list = {s["id"] for s in spouses_list}
    partnership_rows = conn.execute("""
        SELECT person2_id, date FROM partnerships WHERE person1_id = ?
        UNION ALL
        SELECT person1_id, date FROM partnerships WHERE person2_id = ?
        ORDER BY date
    """, (person_id, person_id)).fetchall()

    for row in partnership_rows:
        partner_id = row[0]
        partnership_date = row[1]
        if partner_id not in partner_ids_in_list:  # Skip if already in marriages
            partner_data = dict(conn.execute("SELECT * FROM people WHERE id = ?", (partner_id,)).fetchone())
            partner_data["partnership_date"] = partnership_date
            spouses_list.append(partner_data)

    # Children (with their marriages)
    children = conn.execute(
        "SELECT * FROM people WHERE father_id = ? OR mother_id = ? ORDER BY birth_year",
        (person_id, person_id)
    ).fetchall()
    children_list = []
    for c in children:
        child_dict = dict(c)
        # Get child's marriages (only with dates)
        marriages = conn.execute("""
            SELECT person2_id, date, place FROM marriages WHERE person1_id = ?
            UNION ALL
            SELECT person1_id, date, place FROM marriages WHERE person2_id = ?
            ORDER BY date
        """, (c["id"], c["id"])).fetchall()

        child_marriages = []
        for m in marriages:
            spouse_id = m[0]
            marriage_date = m[1]
            marriage_place = m[2]
            child_spouse_row = conn.execute("SELECT name, photo_file, nickname, given_name, surname FROM people WHERE id = ?", (spouse_id,)).fetchone()
            if child_spouse_row:
                child_marriages.append({
                    "spouse_name": child_spouse_row["name"],
                    "spouse_photo": child_spouse_row["photo_file"],
                    "spouse_nickname": child_spouse_row["nickname"],
                    "spouse_given_name": child_spouse_row["given_name"],
                    "spouse_surname": child_spouse_row["surname"],
                    "marriage_date": marriage_date,
                    "marriage_place": marriage_place
                })

        if child_marriages:
            child_dict["marriages"] = child_marriages

        # Get child's partnerships
        partnerships = conn.execute("""
            SELECT person2_id, date FROM partnerships WHERE person1_id = ?
            UNION ALL
            SELECT person1_id, date FROM partnerships WHERE person2_id = ?
            ORDER BY date
        """, (c["id"], c["id"])).fetchall()

        child_partnerships = []
        for p in partnerships:
            partner_id = p[0]
            partnership_date = p[1]
            partner_row = conn.execute("SELECT name, photo_file, nickname, given_name, surname FROM people WHERE id = ?", (partner_id,)).fetchone()
            if partner_row:
                child_partnerships.append({
                    "partner_name": partner_row["name"],
                    "partner_photo": partner_row["photo_file"],
                    "partner_nickname": partner_row["nickname"],
                    "partner_given_name": partner_row["given_name"],
                    "partner_surname": partner_row["surname"],
                    "partnership_date": partnership_date
                })

        if child_partnerships:
            child_dict["partnerships"] = child_partnerships

        children_list.append(child_dict)

    # Residences
    residences = conn.execute(
        "SELECT address, address2, city, country, date, lat, lng FROM residences WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()
    residences_list = [dict(r) for r in residences]

    # Occupations
    occupations = conn.execute(
        "SELECT title, date, place, 'Ocupación' as event_type FROM occupations WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()
    occupations_list = [dict(o) for o in occupations]

    # Education events (events with type = "Educación")
    education_events = conn.execute(
        "SELECT description as title, date, place FROM events WHERE person_id = ? AND type = 'Educación'",
        (person_id,)
    ).fetchall()
    education_list = [dict(e) for e in education_events]
    # Sort by earliest year found in the Spanish date string
    def _edu_year(e):
        import re as _re
        m = _re.search(r'\b(\d{4})\b', e.get('date', '') or '')
        return int(m.group(1)) if m else 9999
    education_list.sort(key=_edu_year)

    # Work events (events with type = "Trabajo") — displayed in Trayectoria Profesional
    work_events = conn.execute(
        "SELECT description as title, date, place, 'Trabajo' as event_type FROM events WHERE person_id = ? AND type = 'Trabajo' ORDER BY date",
        (person_id,)
    ).fetchall()
    work_list = [dict(w) for w in work_events]

    # Combine occupations and work events for career section
    career_list = occupations_list + work_list
    career_list.sort(key=lambda x: x.get('date') or '')

    # Military
    military = conn.execute(
        "SELECT description, date, place FROM military WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()
    military_list = [dict(m) for m in military]

    # Anecdotes
    anecdotes = conn.execute(
        "SELECT description, date, place FROM anecdotes WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()
    anecdotes_list = [dict(a) for a in anecdotes]

    # ALL events (Bautismo, Emigración, Educación, Ocupación, Residencia, Censo, etc.)
    events = conn.execute(
        "SELECT id, tag, type, description, date, place, age, note, cause, address, email, www, lat, lng FROM events WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()
    events_list = [dict(e) for e in events]

    # Enrich events with notes, sources, and photos from the extension tables
    event_ids = [e["id"] for e in events_list]
    if event_ids:
        ph = ",".join("?" * len(event_ids))
        notes_rows = conn.execute(
            f"SELECT event_id, content FROM event_notes WHERE event_id IN ({ph})",
            event_ids).fetchall()
        src_rows = conn.execute(
            f"SELECT event_id, source_ref, source_title, page, quay, data_date, data_text "
            f"FROM event_sources WHERE event_id IN ({ph})",
            event_ids).fetchall()
        photo_rows = conn.execute(
            f"SELECT ep.event_id, p.id, p.filename, p.title "
            f"FROM event_photos ep JOIN photos p ON ep.photo_id = p.id "
            f"WHERE ep.event_id IN ({ph})",
            event_ids).fetchall()

        from collections import defaultdict as _defaultdict
        notes_map   = _defaultdict(list)
        sources_map = _defaultdict(list)
        photos_map  = _defaultdict(list)
        for r in notes_rows:  notes_map[r["event_id"]].append(r["content"])
        for r in src_rows:
            src_dict = dict(r)
            if src_dict.get("data_date"):
                src_dict["data_date"] = convert_date_to_spanish(src_dict["data_date"])
            sources_map[r["event_id"]].append(src_dict)
        for r in photo_rows:  photos_map[r["event_id"]].append(dict(r))

        for ev in events_list:
            ev["notes"]   = notes_map.get(ev["id"], [])
            ev["sources"] = sources_map.get(ev["id"], [])
            ev["photos"]  = photos_map.get(ev["id"], [])

    # Burial
    burial = conn.execute(
        "SELECT place_detail, date, place FROM burial WHERE person_id = ? ORDER BY date",
        (person_id,)
    ).fetchall()
    burial_list = [dict(b) for b in burial]

    # Notes
    notes = conn.execute(
        "SELECT content FROM notes WHERE person_id = ?",
        (person_id,)
    ).fetchall()
    notes_list = [n[0] for n in notes]

    # Get nickname from people table (imported from GEDCOM NICK/_AKA fields)
    nickname = person_dict.get('nickname')

    # Documents (fotos marcades is_document=1, vinculades a la persona)
    documents = conn.execute("""
        SELECT ph.id, ph.filename, ph.title, ph.date, ph.place, ph.doc_type
        FROM photos ph
        JOIN photo_tags pt ON pt.photo_id = ph.id
        WHERE pt.person_id = ? AND ph.is_document = 1 AND ph.filename NOT LIKE '%.pdf'
        ORDER BY ph.date, ph.id
    """, (person_id,)).fetchall()
    import re as _re
    documents_list = []
    for doc in documents:
        doc_dict = dict(doc)
        doc_dict['date'] = convert_date_to_spanish(doc_dict.get('date'))
        title = doc_dict.get('title') or ''
        bracket_match = _re.search(r'\[([^\]]+)\]', title)
        if bracket_match:
            doc_dict['tag'] = bracket_match.group(1)
            doc_dict['title_clean'] = _re.sub(r'\s*\[[^\]]+\]\s*', '', title).strip()
        else:
            doc_dict['tag'] = ''
            doc_dict['title_clean'] = title
        documents_list.append(doc_dict)

    # Photos (all, no limit, excluding documents) — include id (for sorting), date fields, and position for face detection
    # Position is stored per person in photo_tags, not globally in photos
    photos = conn.execute("""
        SELECT ph.id, ph.filename, ph.title, ph.date, ph.place, pt.position
        FROM photos ph
        JOIN photo_tags pt ON pt.photo_id = ph.id
        WHERE pt.person_id = ? AND ph.filename NOT LIKE '%.pdf' AND ph.is_document = 0
        ORDER BY ph.date DESC
    """, (person_id,)).fetchall()
    photos_list = []
    from thumbs import original_size
    _photos_dir = _paths.ROOT / "data" / "photos"
    for p in photos:
        p_dict = dict(p)
        p_dict['date'] = convert_date_to_spanish(p_dict.get('date'))
        if p_dict.get('position'):
            # La galería muestra una miniatura: el recuadro de cara se escala con el ancho original
            size = original_size(_photos_dir / p_dict['filename']) or _stored_photo_dims(conn, p_dict['filename'])
            p_dict['ow'] = size[0] if size else None
        photos_list.append(p_dict)

    return {
        "person": person_dict,
        "nickname": nickname,
        "father": father,
        "mother": mother,
        "siblings": siblings,
        "spouse": spouse,
        "spouses": spouses_list,
        "children": children_list,
        "residences": residences_list,
        "occupations": occupations_list,
        "education": education_list,
        "career": career_list,
        "military": military_list,
        "anecdotes": anecdotes_list,
        "events": events_list,
        "burial": burial_list,
        "niche": get_person_niche(conn, person_id),
        "notes": notes_list,
        "documents": documents_list,
        "photos": photos_list,
    }


def get_documents(conn, limit=1):
    """Return documents (PDFs or tagged photos) for the home Arxiu section."""
    return conn.execute("""
        SELECT id, filename, title, date, place
        FROM photos
        WHERE filename LIKE '%.pdf' OR title LIKE '%[%]%'
        ORDER BY RANDOM() LIMIT ?
    """, (limit,)).fetchall()


def get_photo_details(conn, photo_id):
    """Return complete details for a photo including tagged people, notes, and album."""
    photo = conn.execute("""
        SELECT id, filename, title, date, place, album_id, note, is_document, doc_type
        FROM photos
        WHERE id = ?
    """, (photo_id,)).fetchone()

    if not photo:
        return None

    photo_dict = dict(photo)
    photo_dict["date"] = convert_date_to_spanish(photo_dict.get("date"))

    # Tagged people in this photo (with nicknames)
    tagged_people = conn.execute("""
        SELECT pt.person_id, p.name, p.given_name, p.surname, p.nickname, p.photo_file,
               p.sex, p.birth_year, p.death_year, pt.position
        FROM photo_tags pt
        JOIN people p ON p.id = pt.person_id
        WHERE pt.photo_id = ?
        ORDER BY p.name
    """, (photo_id,)).fetchall()

    photo_dict["tagged_people"] = [dict(tp) for tp in tagged_people]

    # Album title and cover if album_id exists
    if photo_dict.get("album_id"):
        album = conn.execute("""
            SELECT title FROM albums WHERE gedcom_id = ?
        """, (photo_dict["album_id"],)).fetchone()
        photo_dict["album_title"] = album["title"] if album else None

        # Pick an album cover: photo with most tagged people (representative group photo)
        # If tied, prefer earlier photo (by date or ID)
        album_cover = conn.execute("""
            SELECT ph.filename
            FROM photos ph
            LEFT JOIN photo_tags pt ON pt.photo_id = ph.id
            WHERE ph.album_id = ? AND ph.filename NOT LIKE '%.pdf'
            GROUP BY ph.id
            ORDER BY COUNT(pt.person_id) DESC, ph.id ASC
            LIMIT 1
        """, (photo_dict["album_id"],)).fetchone()
        photo_dict["album_cover"] = album_cover["filename"] if album_cover else None
    else:
        photo_dict["album_title"] = None
        photo_dict["album_cover"] = None

    return photo_dict


def update_all_parent_names(conn) -> int:
    """Rellena people.father_name / mother_name desde father_id / mother_id.

    sync_catalog solo guarda los IDs: las personas nuevas quedaban con los nombres
    vacíos y las existentes con el nombre de la importación antigua (el router,
    el motor LLM y el admin leen father_name/mother_name). Se llama al arrancar y
    al final de cada sync_catalog. Devuelve las filas cambiadas.
    """
    cur = conn.execute("""
        UPDATE people SET
            father_name = (SELECT f.name FROM people f WHERE f.id = people.father_id),
            mother_name = (SELECT m.name FROM people m WHERE m.id = people.mother_id)
        WHERE father_name IS NOT (SELECT f.name FROM people f WHERE f.id = people.father_id)
           OR mother_name IS NOT (SELECT m.name FROM people m WHERE m.id = people.mother_id)
    """)
    # Commit SIEMPRE: con 0 filas el UPDATE ya abrió la transacción implícita y,
    # sin commit, la conexión del servidor retenía el bloqueo de escritura
    # (sync_catalog fallaba con "database is locked").
    conn.commit()
    return cur.rowcount


def update_all_city_fields(conn) -> int:
    """Populate birth_city / death_city for people where they are NULL.

    Uses extract_city_from_place() — purely local, no external APIs.
    Called on startup as auto-heal and after each sync_catalog run.
    Returns the number of rows updated.
    """
    from geocode_utils import extract_city_from_place
    rows = conn.execute(
        "SELECT id, birth_place, death_place FROM people "
        "WHERE (birth_city IS NULL AND birth_place IS NOT NULL) "
        "   OR (death_city IS NULL AND death_place IS NOT NULL)"
    ).fetchall()
    updated = 0
    for row in rows:
        new_bc = extract_city_from_place(row["birth_place"] or "") or None
        new_dc = extract_city_from_place(row["death_place"] or "") or None
        conn.execute(
            "UPDATE people SET birth_city=?, death_city=? WHERE id=?",
            (new_bc, new_dc, row["id"]),
        )
        updated += 1
    if updated:
        conn.commit()
    return updated


def update_all_photo_files(conn):
    """
    Regenerate photo_file for all people using the 5-level selection algorithm.

    This should be called after photos table is updated to ensure profile photos are always correct.
    Selection priority (same as migrate_json_to_sqlite.py):
    1. is_primary = 1 (official primary photo)
    2. is_prim_cutout = 1 AND is_personal_photo = 1 (personal primary cutout)
    3. is_prim_cutout = 1 (any primary cutout)
    4. is_cutout = 1 (any cutout)
    5. Any non-PDF photo (fallback)
    """
    people = conn.execute("SELECT id FROM people").fetchall()
    updated = 0

    for person_row in people:
        person_id = person_row["id"]

        # Count all photos for this person
        photo_count = conn.execute("""
            SELECT COUNT(*) as cnt FROM photos ph
            JOIN photo_tags pt ON pt.photo_id = ph.id
            WHERE pt.person_id = ?
        """, (person_id,)).fetchone()["cnt"]

        # Find profile photo using 5-level selection algorithm
        # Only considers photos that are actually on disk (is_downloaded = 1)
        photo_file = None
        if photo_count > 0:
            # Priority 1: is_primary=1
            photo_row = conn.execute("""
                SELECT ph.filename FROM photos ph
                JOIN photo_tags pt ON pt.photo_id = ph.id
                WHERE pt.person_id = ? AND pt.is_primary = 1 AND ph.is_downloaded = 1
                ORDER BY ph.id LIMIT 1
            """, (person_id,)).fetchone()

            # Priority 2: is_prim_cutout=1 AND is_personal_photo=1
            if not photo_row:
                photo_row = conn.execute("""
                    SELECT ph.filename FROM photos ph
                    JOIN photo_tags pt ON pt.photo_id = ph.id
                    WHERE pt.person_id = ? AND ph.is_prim_cutout = 1 AND ph.is_personal_photo = 1
                      AND ph.is_downloaded = 1
                    ORDER BY ph.id LIMIT 1
                """, (person_id,)).fetchone()

            # Priority 3: is_prim_cutout=1
            if not photo_row:
                photo_row = conn.execute("""
                    SELECT ph.filename FROM photos ph
                    JOIN photo_tags pt ON pt.photo_id = ph.id
                    WHERE pt.person_id = ? AND ph.is_prim_cutout = 1 AND ph.is_downloaded = 1
                    ORDER BY ph.id LIMIT 1
                """, (person_id,)).fetchone()

            # Priority 4: is_cutout=1
            if not photo_row:
                photo_row = conn.execute("""
                    SELECT ph.filename FROM photos ph
                    JOIN photo_tags pt ON pt.photo_id = ph.id
                    WHERE pt.person_id = ? AND ph.is_cutout = 1 AND ph.is_downloaded = 1
                    ORDER BY ph.id LIMIT 1
                """, (person_id,)).fetchone()

            # Priority 5: any non-PDF photo on disk
            if not photo_row:
                photo_row = conn.execute("""
                    SELECT ph.filename FROM photos ph
                    JOIN photo_tags pt ON pt.photo_id = ph.id
                    WHERE pt.person_id = ? AND ph.filename NOT LIKE '%.pdf' AND ph.is_downloaded = 1
                    ORDER BY ph.id LIMIT 1
                """, (person_id,)).fetchone()

            if photo_row:
                photo_file = photo_row["filename"]

        # Update person's photo info
        if photo_count > 0 or photo_file:
            conn.execute(
                "UPDATE people SET photo_count = ?, photo_file = ? WHERE id = ?",
                (photo_count, photo_file, person_id)
            )
            updated += 1

    conn.commit()
    return updated


def get_albums_list(conn):
    """Return all albums with cover photo and aggregate stats, plus virtual 'Fotos Familiares'."""
    import re as _re

    def _extract_year(d):
        if not d:
            return None
        m = _re.search(r'\d{4}', d)
        return int(m.group()) if m else None

    def _album_cover(album_id_val):
        if album_id_val == "__unassigned__":
            clause = "ph.album_id IS NULL"
            params = []
        else:
            clause = "ph.album_id = ?"
            params = [album_id_val]
        row = conn.execute(f"""
            SELECT ph.filename FROM photos ph
            LEFT JOIN photo_tags pt ON pt.photo_id = ph.id
            WHERE {clause} AND ph.filename NOT LIKE '%.pdf' AND ph.is_cutout = 0
            GROUP BY ph.id ORDER BY COUNT(pt.person_id) DESC, ph.id ASC LIMIT 1
        """, params).fetchone()
        return row["filename"] if row else None

    def _year_range(album_id_val):
        if album_id_val == "__unassigned__":
            clause = "album_id IS NULL"
            params = []
        else:
            clause = "album_id = ?"
            params = [album_id_val]
        rows = conn.execute(
            f"SELECT date FROM photos WHERE {clause} AND date IS NOT NULL AND filename NOT LIKE '%.pdf'",
            params
        ).fetchall()
        years = [y for y in (_extract_year(r["date"]) for r in rows) if y]
        return (min(years), max(years)) if years else (None, None)

    rows = conn.execute("""
        SELECT a.gedcom_id, a.title,
               COUNT(DISTINCT ph.id) as photo_count,
               COUNT(DISTINCT pt.person_id) as person_count
        FROM albums a
        LEFT JOIN photos ph ON ph.album_id = a.gedcom_id
            AND ph.filename NOT LIKE '%.pdf' AND ph.is_cutout = 0
        LEFT JOIN photo_tags pt ON pt.photo_id = ph.id
        GROUP BY a.gedcom_id, a.title
        ORDER BY a.title
    """).fetchall()

    albums = []
    for r in rows:
        photo_count = r["photo_count"] or 0
        if photo_count == 0:
            continue
        min_y, max_y = _year_range(r["gedcom_id"])
        albums.append({
            "id": r["gedcom_id"],
            "title": r["title"],
            "photo_count": photo_count,
            "person_count": r["person_count"] or 0,
            "min_year": min_y,
            "max_year": max_y,
            "cover": _album_cover(r["gedcom_id"]),
        })

    ua_count = conn.execute(
        "SELECT COUNT(*) FROM photos WHERE album_id IS NULL AND filename NOT LIKE '%.pdf' AND is_cutout = 0"
    ).fetchone()[0]
    ua_persons = conn.execute("""
        SELECT COUNT(DISTINCT pt.person_id) FROM photo_tags pt
        JOIN photos ph ON ph.id = pt.photo_id
        WHERE ph.album_id IS NULL AND ph.filename NOT LIKE '%.pdf' AND ph.is_cutout = 0
    """).fetchone()[0]
    ua_min, ua_max = _year_range("__unassigned__")

    return {
        "albums": albums,
        "unassigned": {
            "id": "__unassigned__",
            "title": "Fotos Familiares",
            "photo_count": ua_count,
            "person_count": ua_persons,
            "min_year": ua_min,
            "max_year": ua_max,
            "cover": _album_cover("__unassigned__"),
        }
    }


def get_album_photos(conn, album_id, q="", sort="date", person_id="", page=1, limit=50, show_docs=False):
    """Return paginated photos for an album. album_id='__unassigned__' returns untagged photos."""
    import re as _re

    def _extract_year(d):
        if not d:
            return None
        m = _re.search(r'\d{4}', d)
        return int(m.group()) if m else None

    where = ["ph.filename NOT LIKE '%.pdf'", "ph.is_cutout = 0"]
    if not show_docs:
        where.append("ph.is_document = 0")
    params = []

    if album_id == "__unassigned__":
        where.append("ph.album_id IS NULL")
        album_title = "Fotos Familiares"
    elif album_id == "__all__":
        album_title = "Todas las fotos"
    else:
        where.append("ph.album_id = ?")
        params.append(album_id)
        row = conn.execute("SELECT title FROM albums WHERE gedcom_id = ?", (album_id,)).fetchone()
        album_title = row["title"] if row else album_id

    if person_id:
        where.append("ph.id IN (SELECT photo_id FROM photo_tags WHERE person_id = ?)")
        params.append(person_id)

    if q:
        where.append("""(
            ph.title LIKE '%' || ? || '%'
            OR ph.date LIKE '%' || ? || '%'
            OR ph.place LIKE '%' || ? || '%'
            OR ph.id IN (
                SELECT pt2.photo_id FROM photo_tags pt2
                JOIN people pe ON pe.id = pt2.person_id
                WHERE pe.name LIKE '%' || ? || '%'
            )
        )""")
        params.extend([q, q, q, q])

    where_sql = " AND ".join(where)

    total = conn.execute(
        f"SELECT COUNT(DISTINCT ph.id) FROM photos ph WHERE {where_sql}", params
    ).fetchone()[0]

    # For date sort: fetch all IDs + dates, sort in Python (handles mixed GEDCOM formats),
    # then paginate using a sorted ID list to get correct cross-page ordering.
    if sort == "date":
        id_date_rows = conn.execute(
            f"SELECT ph.id, ph.date FROM photos ph WHERE {where_sql}", params
        ).fetchall()
        sorted_ids = [r["id"] for r in sorted(
            id_date_rows,
            key=lambda r: (
                _extract_year(r["date"]) is None,
                _extract_year(r["date"]) or 0,
            )
        )]
        offset = (page - 1) * limit
        page_ids = sorted_ids[offset: offset + limit]
        if not page_ids:
            rows = []
        else:
            phs = ",".join("?" * len(page_ids))
            # Fetch details for this page's IDs, preserving Python sort order
            rows_unordered = {
                r["id"]: r for r in conn.execute(f"""
                    SELECT ph.id, ph.filename, ph.title, ph.date, ph.place, ph.inserted_at
                    FROM photos ph WHERE ph.id IN ({phs})
                """, page_ids).fetchall()
            }
            rows = [rows_unordered[pid] for pid in page_ids if pid in rows_unordered]
    else:
        sort_sql = {
            "added": "ph.inserted_at DESC",
            "title": "COALESCE(ph.title,'') ASC",
        }.get(sort, "ph.id ASC")
        offset = (page - 1) * limit
        rows = conn.execute(f"""
            SELECT DISTINCT ph.id, ph.filename, ph.title, ph.date, ph.place, ph.inserted_at
            FROM photos ph
            WHERE {where_sql}
            ORDER BY {sort_sql}
            LIMIT ? OFFSET ?
        """, params + [limit, offset]).fetchall()

    photo_ids = [r["id"] for r in rows]
    people_by_photo = {}
    if photo_ids:
        phs = ",".join("?" * len(photo_ids))
        for tr in conn.execute(f"""
            SELECT pt.photo_id, pt.person_id, p.name, p.given_name, p.surname, p.photo_file
            FROM photo_tags pt JOIN people p ON p.id = pt.person_id
            WHERE pt.photo_id IN ({phs})
            ORDER BY pt.photo_id, p.name
        """, photo_ids).fetchall():
            pid = tr["photo_id"]
            if pid not in people_by_photo:
                people_by_photo[pid] = []
            if len(people_by_photo[pid]) < 5:
                people_by_photo[pid].append({
                    "person_id": tr["person_id"],
                    "name": tr["name"],
                    "given_name": tr["given_name"],
                    "surname": tr["surname"],
                    "photo_file": tr["photo_file"],
                })

    photos = [{
        "id": r["id"],
        "filename": r["filename"],
        "title": r["title"],
        "date": convert_date_to_spanish(r["date"]) if r["date"] else None,
        "place": r["place"],
        "year": _extract_year(r["date"]),
        "people": people_by_photo.get(r["id"], []),
    } for r in rows]

    return {
        "album_id": album_id,
        "album_title": album_title,
        "total": total,
        "page": page,
        "limit": limit,
        "photos": photos,
    }


_DOC_TYPE_LABELS = {
    'bautisme':     'Bautismos',
    'matrimoni':    'Matrimonios',
    'defuncio':     'Defunciones',
    'naixement':    'Nacimientos',
    'certificat':   'Certificados',
    'padro':        'Padrones',
    'testament':    'Testamentos',
    'arbre':        'Árboles Genealógicos',
    'transcripcio': 'Transcripciones',
    'poema':        'Poemas',
    'invitacio':    'Invitaciones',
    'carta':        'Cartas',
    'dibuix':       'Dibujos y Planos',
    'biografia':    'Biografías',
    'document':     'Documentos',
}


def get_document_types(conn):
    """Return doc_type categories with counts and cover photo for the Documentos section."""
    rows = conn.execute("""
        SELECT doc_type, COUNT(*) as count, MIN(filename) as cover
        FROM photos
        WHERE is_document = 1
        GROUP BY doc_type
        ORDER BY count DESC
    """).fetchall()

    total = sum(r["count"] for r in rows)
    total_cover = rows[0]["cover"] if rows else None

    types = [{"type": "__all__", "label": "Todos los documentos", "count": total, "cover": total_cover}]
    for r in rows:
        dt = r["doc_type"]
        type_key = dt if dt else "__unclassified__"
        types.append({
            "type": type_key,
            "label": _DOC_TYPE_LABELS.get(dt, "Diversos") if dt else "Diversos",
            "count": r["count"],
            "cover": r["cover"],
        })
    return {"types": types}


def get_document_albums(conn):
    """Return albums that have at least one document, with count and cover."""
    rows = conn.execute("""
        SELECT a.gedcom_id as id, a.title,
               COUNT(DISTINCT ph.id) as count,
               MIN(ph.filename) as cover
        FROM albums a
        JOIN photos ph ON ph.album_id = a.gedcom_id
        WHERE ph.is_document = 1
        GROUP BY a.gedcom_id
        ORDER BY count DESC
    """).fetchall()
    return {"albums": [dict(r) for r in rows]}


def get_document_photos(conn, doc_type="__all__", q="", sort="date", person_id="", album_id="", page=1, limit=50):
    """Return paginated documents (is_document=1) optionally filtered by doc_type and/or album."""
    import re as _re

    def _extract_year(d):
        if not d:
            return None
        m = _re.search(r'\d{4}', d)
        return int(m.group()) if m else None

    where = ["ph.is_document = 1"]
    params = []

    if doc_type and doc_type != "__all__":
        if doc_type == "__unclassified__":
            where.append("ph.doc_type IS NULL")
        else:
            where.append("ph.doc_type = ?")
            params.append(doc_type)

    if album_id:
        where.append("ph.album_id = ?")
        params.append(album_id)

    if person_id:
        where.append("ph.id IN (SELECT photo_id FROM photo_tags WHERE person_id = ?)")
        params.append(person_id)

    if q:
        where.append("""(
            ph.title LIKE '%' || ? || '%'
            OR ph.date LIKE '%' || ? || '%'
            OR ph.place LIKE '%' || ? || '%'
            OR ph.id IN (
                SELECT pt2.photo_id FROM photo_tags pt2
                JOIN people pe ON pe.id = pt2.person_id
                WHERE pe.name LIKE '%' || ? || '%'
            )
        )""")
        params.extend([q, q, q, q])

    where_sql = " AND ".join(where)

    total = conn.execute(
        f"SELECT COUNT(DISTINCT ph.id) FROM photos ph WHERE {where_sql}", params
    ).fetchone()[0]

    if sort == "date":
        id_date_rows = conn.execute(
            f"SELECT ph.id, ph.date FROM photos ph WHERE {where_sql}", params
        ).fetchall()
        sorted_ids = [r["id"] for r in sorted(
            id_date_rows,
            key=lambda r: (
                _extract_year(r["date"]) is None,
                _extract_year(r["date"]) or 0,
            )
        )]
        offset = (page - 1) * limit
        page_ids = sorted_ids[offset: offset + limit]
        if not page_ids:
            rows = []
        else:
            phs = ",".join("?" * len(page_ids))
            rows_unordered = {
                r["id"]: r for r in conn.execute(f"""
                    SELECT ph.id, ph.filename, ph.title, ph.date, ph.place, ph.doc_type, ph.inserted_at
                    FROM photos ph WHERE ph.id IN ({phs})
                """, page_ids).fetchall()
            }
            rows = [rows_unordered[pid] for pid in page_ids if pid in rows_unordered]
    else:
        sort_sql = {
            "added": "ph.inserted_at DESC",
            "title": "COALESCE(ph.title,'') ASC",
        }.get(sort, "ph.id ASC")
        offset = (page - 1) * limit
        rows = conn.execute(f"""
            SELECT DISTINCT ph.id, ph.filename, ph.title, ph.date, ph.place, ph.doc_type, ph.inserted_at
            FROM photos ph
            WHERE {where_sql}
            ORDER BY {sort_sql}
            LIMIT ? OFFSET ?
        """, params + [limit, offset]).fetchall()

    photo_ids = [r["id"] for r in rows]
    people_by_photo = {}
    if photo_ids:
        phs = ",".join("?" * len(photo_ids))
        for tr in conn.execute(f"""
            SELECT pt.photo_id, pt.person_id, p.name, p.given_name, p.surname, p.photo_file
            FROM photo_tags pt JOIN people p ON p.id = pt.person_id
            WHERE pt.photo_id IN ({phs})
            ORDER BY pt.photo_id, p.name
        """, photo_ids).fetchall():
            pid = tr["photo_id"]
            if pid not in people_by_photo:
                people_by_photo[pid] = []
            if len(people_by_photo[pid]) < 5:
                people_by_photo[pid].append({
                    "person_id": tr["person_id"],
                    "name": tr["name"],
                    "given_name": tr["given_name"],
                    "surname": tr["surname"],
                    "photo_file": tr["photo_file"],
                })

    photos = [{
        "id": r["id"],
        "filename": r["filename"],
        "title": r["title"],
        "date": convert_date_to_spanish(r["date"]) if r["date"] else None,
        "place": r["place"],
        "doc_type": r["doc_type"],
        "year": _extract_year(r["date"]),
        "people": people_by_photo.get(r["id"], []),
    } for r in rows]

    return {
        "doc_type": doc_type,
        "total": total,
        "page": page,
        "limit": limit,
        "photos": photos,
    }


def get_documents_people_list(conn):
    """Return all people appearing in at least one document, ordered by doc count."""
    rows = conn.execute("""
        SELECT p.id, p.name, p.given_name, p.surname, p.nickname, p.photo_file,
               COUNT(DISTINCT pt.photo_id) as photo_count
        FROM people p
        JOIN photo_tags pt ON pt.person_id = p.id
        JOIN photos ph ON ph.id = pt.photo_id
        WHERE ph.is_document = 1
        GROUP BY p.id
        ORDER BY photo_count DESC
    """).fetchall()
    return {"people": [{
        "id": r["id"],
        "name": r["name"],
        "given_name": r["given_name"],
        "surname": r["surname"],
        "nickname": r["nickname"],
        "photo_file": r["photo_file"],
        "photo_count": r["photo_count"],
    } for r in rows]}


def get_photos_people_list(conn):
    """Return all people appearing in at least one non-cutout photo, ordered by photo count."""
    rows = conn.execute("""
        SELECT p.id, p.name, p.given_name, p.surname, p.nickname, p.photo_file,
               COUNT(DISTINCT pt.photo_id) as photo_count
        FROM people p
        JOIN photo_tags pt ON pt.person_id = p.id
        JOIN photos ph ON ph.id = pt.photo_id
        WHERE ph.filename NOT LIKE '%.pdf' AND ph.is_cutout = 0
        GROUP BY p.id
        ORDER BY photo_count DESC
    """).fetchall()
    return {"people": [{
        "id": r["id"],
        "name": r["name"],
        "given_name": r["given_name"],
        "surname": r["surname"],
        "nickname": r["nickname"],
        "photo_file": r["photo_file"],
        "photo_count": r["photo_count"],
    } for r in rows]}


def get_tree_data_flat(conn, person_id, generations_up=3, generations_down=3):
    """Flat array in family-chart format for arbol2."""
    from collections import deque

    if not person_id.startswith("@"):
        person_id = f"@{person_id}@"

    FULL_SELECT = (
        "SELECT id, name, given_name, surname, nickname, sex, "
        "birth_year, birth_date, birth_place, birth_city, death_year, death_date, "
        "father_id, mother_id, photo_file, is_alive FROM people WHERE id=?"
    )

    nodes = {}  # clean_id -> node dict

    def clean(pid):
        return pid.replace("@", "")

    def ensure_node(pid):
        cid = clean(pid)
        if cid in nodes:
            return nodes[cid]
        row = conn.execute(FULL_SELECT, (pid,)).fetchone()
        if not row:
            return None
        node = {
            "id": cid,
            "data": {
                "gender": row["sex"] if row["sex"] in ("M", "F") else "M",
                "first name": row["given_name"] or row["name"] or "",
                "last name": row["surname"] or "",
                "birth_year": row["birth_year"],
                "birth_date": row["birth_date"] or "",
                "birth_place": row["birth_place"] or "",
                "birth_city": row["birth_city"] or "",
                "death_year": row["death_year"],
                "death_date": row["death_date"] or "",
                "is_alive": bool(row["is_alive"]),
                "nickname": row["nickname"] or "",
                "avatar": f"/photos/{row['photo_file']}" if row["photo_file"] else (
                    f"/api/default-photo?sex={row['sex'] or ''}"
                    + (f"&birth_year={row['birth_year']}" if row["birth_year"] else "")
                    + (f"&death_year={row['death_year']}" if row["death_year"] else "")
                ),
                "db_id": row["id"],
            },
            "rels": {"parents": [], "spouses": [], "children": []},
        }
        nodes[cid] = node
        return node

    visited = set()
    queue = deque([(person_id, 0, "center")])

    while queue:
        pid, depth, direction = queue.popleft()
        if pid in visited:
            continue
        visited.add(pid)

        node = ensure_node(pid)
        if not node:
            continue

        row = conn.execute(FULL_SELECT, (pid,)).fetchone()
        if not row:
            continue

        cid = clean(pid)

        # Expand ancestors
        if direction in ("center", "up") and depth < generations_up:
            for par_id in filter(None, [row["father_id"], row["mother_id"]]):
                par_node = ensure_node(par_id)
                if par_node:
                    par_cid = clean(par_id)
                    if par_cid not in node["rels"]["parents"]:
                        node["rels"]["parents"].append(par_cid)
                    if cid not in par_node["rels"]["children"]:
                        par_node["rels"]["children"].append(cid)
                if par_id not in visited:
                    queue.append((par_id, depth + 1, "up"))

        # Expand siblings: when at an ancestor, also add their other children
        # as "down" nodes so siblings/uncles/aunts and their descendants appear.
        # Depth budget: children of ancestor at depth D get down-depth D-1,
        # so they can expand (generations_down - (D-1)) further levels.
        if direction == "up" and depth >= 1:
            sib_down_depth = depth - 1
            if sib_down_depth < generations_down:
                kids = conn.execute(
                    "SELECT child_id FROM children WHERE parent_id=?", (pid,)
                ).fetchall()
                for k in kids:
                    ch_id = k["child_id"]
                    if ch_id not in visited:
                        queue.append((ch_id, sib_down_depth, "down"))

        # Expand descendants
        if direction in ("center", "down") and depth < generations_down:
            kids = conn.execute(
                "SELECT child_id FROM children WHERE parent_id=?", (pid,)
            ).fetchall()
            for k in kids:
                ch_id = k["child_id"]
                ch_node = ensure_node(ch_id)
                if ch_node:
                    ch_cid = clean(ch_id)
                    if ch_cid not in node["rels"]["children"]:
                        node["rels"]["children"].append(ch_cid)
                    if cid not in ch_node["rels"]["parents"]:
                        ch_node["rels"]["parents"].append(cid)
                if ch_id not in visited:
                    queue.append((ch_id, depth + 1, "down"))

        # Always include spouses (don't BFS-expand their own families)
        spouses = conn.execute(
            "SELECT CASE WHEN person1_id=? THEN person2_id ELSE person1_id END AS sp_id "
            "FROM marriages WHERE person1_id=? OR person2_id=?",
            (pid, pid, pid)
        ).fetchall()
        for s in spouses:
            sp_id = s["sp_id"]
            sp_node = ensure_node(sp_id)
            if sp_node:
                sp_cid = clean(sp_id)
                if sp_cid not in node["rels"]["spouses"]:
                    node["rels"]["spouses"].append(sp_cid)
                if cid not in sp_node["rels"]["spouses"]:
                    sp_node["rels"]["spouses"].append(cid)

    # Cleanup: fix bidirectional parent-child links for all included nodes.
    # Always register parent IDs in rels.parents even when the parent node is not
    # in the tree — this makes isAllRelativeDisplayed() return false for nodes
    # with parents outside the rendered tree, so the mini-tree icon appears.
    for cid, node in list(nodes.items()):
        row = conn.execute(FULL_SELECT, (f"@{cid}@",)).fetchone()
        if not row:
            continue
        for par_id in filter(None, [row["father_id"], row["mother_id"]]):
            par_cid = clean(par_id)
            if par_cid not in node["rels"]["parents"]:
                node["rels"]["parents"].append(par_cid)
            if par_cid in nodes:
                par_node = nodes[par_cid]
                if cid not in par_node["rels"]["children"]:
                    par_node["rels"]["children"].append(cid)

    # Sibling closure: for any parent that IS in the tree, all their children
    # must also be in the tree ("always show the full width of the family").
    # Iterate until stable, then expand descendants of newly added nodes.
    sib_expand = deque()
    changed = True
    while changed:
        changed = False
        for cid in list(nodes.keys()):
            row = conn.execute(FULL_SELECT, (f"@{cid}@",)).fetchone()
            if not row:
                continue
            for par_id in filter(None, [row["father_id"], row["mother_id"]]):
                if clean(par_id) not in nodes:
                    continue
                kids = conn.execute(
                    "SELECT child_id FROM children WHERE parent_id=?", (par_id,)
                ).fetchall()
                for k in kids:
                    sib_id = k["child_id"]
                    if clean(sib_id) not in nodes:
                        if ensure_node(sib_id):
                            changed = True
                            sib_expand.append((sib_id, 0))

    # Expand descendants and spouses of newly added siblings
    while sib_expand:
        pid, depth = sib_expand.popleft()
        cid = clean(pid)
        node = nodes.get(cid)
        if not node:
            continue
        sp_rows = conn.execute(
            "SELECT CASE WHEN person1_id=? THEN person2_id ELSE person1_id END AS sp_id "
            "FROM marriages WHERE person1_id=? OR person2_id=?",
            (pid, pid, pid)
        ).fetchall()
        for s in sp_rows:
            sp_node = ensure_node(s["sp_id"])
            if sp_node:
                sp_cid = clean(s["sp_id"])
                if sp_cid not in node["rels"]["spouses"]:
                    node["rels"]["spouses"].append(sp_cid)
                if cid not in nodes[sp_cid]["rels"]["spouses"]:
                    nodes[sp_cid]["rels"]["spouses"].append(cid)
        if depth < generations_down:
            kids = conn.execute(
                "SELECT child_id FROM children WHERE parent_id=?", (pid,)
            ).fetchall()
            for k in kids:
                ch_id = k["child_id"]
                if clean(ch_id) not in nodes:
                    if ensure_node(ch_id):
                        sib_expand.append((ch_id, depth + 1))

    # Add divorce info: list of spouse IDs this person is divorced from
    for cid, node in nodes.items():
        divorced = conn.execute(
            "SELECT CASE WHEN person1_id=? THEN person2_id ELSE person1_id END AS sp_id "
            "FROM marriages WHERE (person1_id=? OR person2_id=?) "
            "AND (divorce_date IS NOT NULL OR divorce_note IS NOT NULL)",
            (f"@{cid}@", f"@{cid}@", f"@{cid}@")
        ).fetchall()
        node["data"]["divorced_spouses"] = [clean(s["sp_id"]) for s in divorced]

    # Sort children by birth year (ascending, unknown years last)
    for node in nodes.values():
        node["rels"]["children"].sort(
            key=lambda ch: nodes[ch]["data"]["birth_year"] or 9999
            if ch in nodes else 9999
        )

    return list(nodes.values())


def _person_to_node(person):
    """Convert a DB row to a tree node dict."""
    p = dict(person) if not isinstance(person, dict) else person
    return {
        "id": p["id"],
        "name": p["name"],
        "given_name": p.get("given_name"),
        "surname": p.get("surname"),
        "nickname": p.get("nickname"),
        "sex": p.get("sex"),
        "birth_year": p.get("birth_year"),
        "birth_place": p.get("birth_place"),
        "death_year": p.get("death_year"),
        "photo": p.get("photo_file"),
        "is_alive": bool(p.get("is_alive", 0)),
    }


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value))
    )
    conn.commit()
