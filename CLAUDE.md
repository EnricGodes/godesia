# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Godesia is a genealogical chatbot for the Godes family. It answers natural language questions (in Catalan, Spanish, and English) about a family tree of 922 people spanning the 19th and 20th centuries, primarily in Barcelona.

The app uses a two-tier query system:
1. **QueryRouter** — regex-based pattern matching that resolves questions directly from SQLite (free, instant)
2. **Respaldo IA (Gemini Flash Lite, tier gratuito)** — when the router can't answer, the user is offered an LLM query (needs confirmation, monthly per-user quota, living people anonymized). See «Respaldo IA con Gemini» below. The old Claude `QueryEngine` is no longer offered; `query_engine.py` now mainly provides the context builders.

## Project Structure

```
/
├── backend/
│   ├── app.py                    — FastAPI server, API routes
│   ├── database.py               — SQLite schema, connection, query helpers
│   ├── query_router.py           — Regex-based query routing (~20 patterns)
│   ├── query_engine.py           — LLM query engine with context reduction
│   ├── gedcom_parser.py          — GEDCOM file parser
│   ├── migrate_json_to_sqlite.py — JSON → SQLite migration script
│   ├── sync_photos.py            — Regenerate profile photos from photo metadata
│   └── requirements.txt
├── frontend/
│   ├── index.html                — Chat interface
│   ├── app.js                    — Frontend logic
│   ├── style.css                 — Styling
│   ├── tree.html                 — Family tree visualization
│   └── tree.js                   — Tree rendering logic
├── data/
│   ├── godesia.db                — SQLite database (922 people, 306 marriages)
│   ├── family_tree.json          — Source data (1.3MB, gitignored)
│   └── photos/                   — 1000+ JPEG images (gitignored)
├── docs/
│   └── *.ged                     — GEDCOM source file
└── scripts/
    └── download_photos.py        — Photo download utility
```

## Local Development

```bash
cd backend
pip3 install -r requirements.txt
python3 -m uvicorn app:app --port 8000
```

Then open http://localhost:8000 in your browser.

For LLM-powered queries, set `ANTHROPIC_API_KEY` in your environment before starting.

## Database

SQLite with WAL mode. Tables: `people`, `marriages`, `children`, `occupations`, `residences`, `photos`, `notes`.

To rebuild the database from source JSON:
```bash
cd backend
python3 migrate_json_to_sqlite.py
```

## API Endpoints

- `POST /api/query` — Main query endpoint (routes to DB or asks for LLM confirmation)
- `POST /api/query/confirm` — Execute LLM query after user confirms
- `GET /api/search?q=<name>` — Search people by name (autocomplete)
- `GET /api/tree/{person_id}` — Genealogical tree data centered on a person
- `GET /api/birthdays` — Birthdays in the next 7 days
- `GET /api/stats` — Total people and families count

## Key Constraints

- The QueryRouter handles Catalan, Spanish, and English question patterns
- Name matching uses case-insensitive SQL LIKE with `%` wildcards
- GEDCOM dates have special formats (ABT, BEF, AFT, BET...AND, FROM...TO)
- People born after 1900 with no death record are marked as `is_alive`
- The LLM engine builds reduced context (only relevant people + 2 generations of relatives) to keep costs low

## Profile Photo Selection Algorithm

Each person's profile photo is selected from the `photos` table using a 5-level priority algorithm. This is implemented in `database.py:update_all_photo_files()` and ensures photos are consistently assigned.

**Selection priority:**
1. `photo_tags.is_primary = 1` (highest priority — official MyHeritage primary)
2. `photos.is_prim_cutout = 1 AND photos.is_personal_photo = 1` (personal primary cutout)
3. `photos.is_prim_cutout = 1` (any primary cutout)
4. `photos.is_cutout = 1` (any cutout)
5. Any non-PDF photo (fallback)

**GEDCOM source flags:**
- `_PRIM Y`: Official MyHeritage primary photo (→ `photo_tags.is_primary`)
- `_PRIM_CUTOUT Y`: Official MyHeritage primary cutout (→ `photos.is_prim_cutout`)
- `_PERSONALPHOTO Y`: Personal photo (→ `photos.is_personal_photo`)

**Examples:**
- **I16** (Artur Godes Hurtado): `000132_9993585rac49e6n59h867t_V.jpg` (has `_PRIM_CUTOUT Y` + `_PERSONALPHOTO Y`)
- **I118** (Enric Godes Maté): `500437_181219rgo60418u59d7hk6_A.jpg` (has `_PRIM Y`)
- **I11** (Ernest Godes Hurtado): `000065_7080186cj59ek8u954c93m_V.jpg` (has `_PRIM_CUTOUT Y` + `_PERSONALPHOTO Y`)

### Ensuring Profile Photos Are Never Lost

**Root cause of past photo loss:** `scripts/sync_catalog.py` used `INSERT OR REPLACE INTO people` which DELETES the existing row and re-inserts only 19 columns — wiping `photo_file`, `photo_count`, and other columns not in the INSERT list. Fixed by switching to `INSERT ... ON CONFLICT DO UPDATE` that only updates the specific columns and preserves everything else.

**Multi-layer protection now in place:**

1. **sync_catalog.py preserves photo_file** — Uses `ON CONFLICT DO UPDATE` instead of `INSERT OR REPLACE`, and calls `update_all_photo_files()` at the end as belt-and-suspenders.
2. **migrate_json_to_sqlite.py syncs automatically** — Calls `update_all_photo_files()` after importing.
3. **Server startup auto-heals** — On every server start, app.py detects people with photo tags but NULL `photo_file` and runs `update_all_photo_files()` automatically. This is the final safety net: even if someone manually edits the DB or runs a broken script, restarting the server fixes it.
4. **Manual resync available** — `python3 backend/sync_photos.py` or `POST /api/admin/sync-photos`.

**If profile photos ever disappear:** just restart the server. The startup auto-heal will detect and fix it automatically. No more manual intervention needed.

## Face Detection Boxes (Green Overlays)

When viewing the photo gallery (Memoria Visual), green rectangles appear over the central person's face in photos where they're detected. These are called **face boxes**.

**How it works:**
- Each person tagged in a photo has a `_POSITION` coordinate in GEDCOM: `x1 y1 x2 y2` (pixel boundaries of their face)
- This position is stored **per-person** in the `photo_tags` table (NOT globally in photos)
- The frontend JavaScript function `applyFaceBox()` renders the green overlay box when the image loads
- Each person only sees their own face boxes, not other people's positions in group photos

**Example:**
- Photo `500012_545576g614boe6078m35n3_R.jpg` is a group photo
- I16 (Artur) in that photo has position `483 370 566 481` → green box at those coordinates for I16
- Other people in the same photo have different positions → their face boxes only appear when viewing their own dossier

**Critical:** Position data is stored in `photo_tags.position` (linked to person_id), not in `photos.position`. If face boxes show random people or wrong positions, verify that the query in `database.py` uses `photo_tags.position` not `photos.position`.

## Cementerios y Nichos (datos manuales)

La sección Cementerios (`frontend/cementerios.html`) muestra dónde está enterrada la familia: vista general sobre mapa CartoDB y, dentro de cada cementerio, satélite Esri con los nichos agrupados en clusters numerados (Leaflet.markercluster, el número suma las personas). Gestor en el panel admin (pestaña Cementerios, `frontend/admin/admin_cemeteries.js`).

**Crítico — persistencia:** las tablas `cemeteries`, `niches`, `niche_people`, `niche_photos` y `niche_records` contienen datos insertados a mano y NO deben tocarse desde `sync_catalog.py` ni scripts de importación. Desde el 28/09/2026 viven en `decisions.db` (en producción, D1; ver «Producción en Cloudflare»), no en godesia.db: sobreviven a deploys y reimportaciones, y **se editan en godes.org** (una edición en local ya no llega a producción por git). Las fotos de nichos viven en `data/cemetery_photos/` (gitignored, servido en `/cemetery_photos`), fuera de la tabla `photos` que se recrea en cada sync. `niche_people.person_id` usa los IDs GEDCOM estables (`@I16@`).

La tabla GEDCOM `burial` solo actúa como sugerencia en el gestor (`GET /api/admin/cemeteries/{id}/burial-suggestions`, matching por nombre sin acentos ni espacios); la verdad de los nichos es siempre la tabla manual. El dossier muestra la sección "Sepultura" cuando la persona tiene nicho asignado (clave `niche` en `/api/dossier/{id}`), con deep-link `?niche={id}` al mapa.

## Cabina de traspaso Palazuelos → Godes (MyHeritage)

Los dos árboles viven en el mismo sitio MyHeritage (`380341641`, "Arbol familiar Palazuelos-Salvadó"): Palazuelos = `familyTreeID=3`, Godes = `familyTreeID=5`. MyHeritage no tiene API de escritura, así que el traspaso de datos es manual; la Cabina (`backend/palazuelos_routes.py` `/api/admin/palazuelos/transfer/{godes_id}`, objeto `Transfer` en `frontend/admin/admin.js`) lo acelera: el botón **⇄** de una pareja confirmada de `palazuelos_map` (pestañas Sync Palazuelos y Comparador) abre dos ventanas de Chrome con nombre (`mh_palaz` izquierda, `mh_godes` derecha, media pantalla cada una) centradas en la persona en cada árbol y un panel inferior con los campos de ambos lados y botón «copiar» por valor.

- **URL a una persona**: `{mh_tree_url}` con `{tree}` y `{indiv}` = ID del árbol + número del xref GEDCOM a 6 cifras (`@I16@` en el árbol 5 → `rootIndividualID=5000016`; el número del xref es el `RIN MH:I16` de MyHeritage). Verificado el 21/09/2026. Plantilla e IDs de árbol son settings (`mh_tree_url`, `mh_tree_id_palazuelos`, `mh_tree_id_godes`, defaults en `MH_DEFAULTS`) editables en admin → Configuración.
- Se descartó la "vista dividida" de Chrome (no tiene API web) y los iframes (MyHeritage los bloquea): dos ventanas posicionadas es lo que funciona. No usar `alert()` en ese flujo: bloquea el renderer.
- `palazuelos_map.transferred_at` marca las parejas ya traspasadas («✓ Hecho y siguiente»); se exporta también a `data/palazuelos_map.json`.
- El GEDCOM Palazuelos parseado se cachea en memoria (`_palaz_data()`, invalidado por mtime).
- **Un solo criterio de diferencias**: para las personas emparejadas en `palazuelos_map`, el Comparador (`_run_comparison` en modo mapa) y la cola de la Cabina usan los dos `_transfer_fields` + `fields_to_diff`. El criterio es estricto a propósito (integridad documental): lugares escritos de otra forma, acentos, etc. SÍ cuentan como diferencia. Lo único que se ignora son los eventos `_UPD` (marca de última modificación de MyHeritage). `_compute_diff` solo queda para las personas emparejadas por nombre o sin pareja. Las dos listas respetan los descartes ✕ con la misma regla (vuelven si aparecen tipos de diferencia nuevos). Abierta desde el Comparador (`?scope=compare`), la Cabina navega por la lista del Comparador y en su mismo orden.
- **Contradicciones graves** (`_is_grave`): sexo opuesto, o fechas exactas separadas por 10 años o más (las aproximadas, tipo BEF/AFT/ABT/Aprox., no cuentan). Salen como tipo `conflict` (⚠ en rojo en las dos pantallas): suelen indicar una pareja mal emparejada, así que hay que revisar la pareja antes de copiar nada.
- **Parejas dobles** (`double_pairs()`): una persona Palazuelos emparejada (no rechazada) con dos o más personas Godes. Tipo `double_pair` en el Comparador y aviso en rojo en la Cabina con botón para abrir la otra pareja. **Parejas perdidas** (`pair_missing`, solo en el Comparador): la pareja del mapa apunta a una persona que ya no está en `palazuelos.ged` (borrada/renumerada en MyHeritage); sugiere el match por nombre y no entra en la cola de la Cabina.
- El Comparador tiene un filtro por tipo; la Cabina abierta con un filtro activo (`?scope=compare&type=…`) recorre solo esas filas.
- `sync_catalog.py` ignora las parejas de `palazuelos_map` cuya persona Godes ya no está en el GEDCOM (si no, se llevaban las fotos de Palazuelos). El importador NO borra personas que desaparecen del GEDCOM: hay que borrarlas a mano tras comprobar que no tienen familia ni nichos.
- **`palazuelos.ged` NO va al repo** (20 MB de datos personales de 20k personas y el repo es público). En producción vive en R2 (`godesia-photos/_gedcom/palazuelos.ged`, que el backend ve como `data/photos/_gedcom/palazuelos.ged`), subido desde admin → Sync Palazuelos → «Subir palazuelos.ged» (`POST /api/admin/palazuelos/upload-ged`). `_default_ged_path()` usa la copia de `data/photos/_gedcom/` si es más nueva que `docs/palazuelos.ged` (local). Todo `/photos/_*` devuelve 403.

## Crecer el árbol (expansión desde Palazuelos)

Pestaña **Crecer el árbol** del admin (`GET /api/admin/palazuelos/expansion?person_id=&distance=`, objeto `Expansion` en `admin.js`): responde "por dónde crecer" recorriendo **anillos de parentesco sobre el grafo de Palazuelos** (BFS; distancia 1 = padres, hermanos, cónyuges e hijos; cada anillo siguiente añade suegros, cuñados, nietos…) alrededor de una persona de Godes (por defecto Artur Godes Caballeria `@I4@`).

- Cada persona del anillo sale como **En Godes** (con los huecos de datos básicos: nacimiento fecha/lugar, matrimonio fecha, defunción fecha/lugar — en ámbar los que **Palazuelos puede rellenar**, en gris los que faltan en los dos árboles) o **Falta** (con el **ancla**: el pariente que ya está en Godes desde cuya ficha de MyHeritage se puede añadir, y en qué calidad: "añadir como madre de X").
- Acciones: **⇄** abre la Cabina de traspaso para las que ya están; **＋ Añadir** abre las dos ventanas de MyHeritage (Palazuelos con la persona nueva, Godes con el ancla).
- Solo recorre el anillo de Palazuelos (decisión explícita): las personas que solo existen en Godes no se listan.
- **Marcas «ya hecho»** (tabla `dec.expansion_marks`, clave = xref de Palazuelos; sobreviven a deploys e importaciones): botón ✓ por fila (persona añadida / todos sus datos) o clic en cada dato que falta. Al recargar se contrastan con los datos importados (`_mark_status`): ⏳ pendiente de importar, ◐ en parte, ✓ comprobado. Filtros «Sin hacer» y «Marcadas»; «✓ Limpiar comprobadas» borra las que la importación ya confirma.
- **Comparar fotos** (columna 📷 por persona y «📷 Comparar fotos del anillo», filtro «Fotos a revisar»; `GET /api/admin/palazuelos/photo-compare/{godes_id}`): compara las fotos de verdad, no su número. Como los dos árboles comparten sitio MyHeritage, la misma foto etiquetada en los dos tiene el mismo fichero (`número_hash_X.jpg`) → **doble etiquetado** (correcto). Ficheros distintos con la misma imagen → **duplicada** (subida dos veces): sha256 igual o dHash ≤3 probando los 4 giros (≤8 = «posible», revisar). También lista «solo en Palazuelos», «en Godes en otra persona» y duplicados dentro de cada árbol. Los recortes (`_CUTOUT`/`parent_photo_id`) se sustituyen por su original. Huellas en `dec.photo_hash_cache` (por filename) y miniaturas en `PHOTOS_DIR/_contrib/palaz_thumbs/` (sirven aunque caduque el enlace del CDN): cada foto de Palazuelos se descarga una sola vez, en serie y con pausa.

## QA automático del QueryRouter (banco de preguntas)

El banco de pruebas (`data/test_bank.json`, gestionado por `backend/test_bank.py`) tiene un verificador automático que sustituye la revisión manual de la pestaña Tests del admin:

- **`backend/test_oracle.py`** calcula la respuesta correcta de preguntas estructuradas (padres, hijos, hermanos, primos, abuelos, tíos, sobrinos, nietos, cónyuge, lugar de nacimiento/muerte) directamente desde las tablas (`people`, `children`, `marriages`) y la compara con los `people_mentioned` que devuelve el router. Es **independiente** del router: un PASS significa "coincide con la verdad de la BD".
- **`test_bank.auto_review(router)`** (endpoint `POST /api/tests/bank/auto-review`, botón "QA automático" en la pestaña Tests) ejecuta todo el banco y aplica veredictos solos: oráculo PASS → aprobado; oráculo FAIL → rechazado con motivo y tag `oracle-fail` (= bug real del router a corregir); no verificable (estadísticas, fraseos libres) → línea base congelada. Los `oracle-fail` son la lista de mejoras pendientes, generada sin trabajo manual.
- **`scripts/seed_questions.py`** filtra las meta-preguntas absurdas de `_resources/preguntas_reales_godes_500_*.md`, carga las genuinas, genera preguntas nuevas desde la BD (`test_bank.generate_questions`, solo para personas con esos datos → verificables) y ejecuta `auto_review`.
- Tras tocar el banco o el router, commitear `data/test_bank.json` (la `data/godesia.db` local no se commitea: es solo de desarrollo).

## Harness de regresión (banco GEDCOM de 1000 preguntas)

`data/gedcom_test_bank_es.json` es un banco de 1000 preguntas con la **respuesta correcta** y metacampos (`answer`, `answer_type`, `category`, `person_id`, `answer_entity_ids`), extraído del GEDCOM. Es la verdad de referencia para medir la cobertura real del router y **detectar regresiones al crear patrones nuevos**.

- **`scripts/regression_check.py`** enruta las 1000 preguntas y las clasifica PASS/FAIL/UNRESOLVED comparando por `answer_type`: personas (con `answer_entity_ids`) por **match exacto de IDs** (`people_mentioned − sujeto`), lugar/texto por **contención normalizada**, fecha a **nivel de año** (el router reduce fechas GEDCOM a año). Congela `data/gedcom_regression_baseline.json` (`{id: estado}`) y reporta **REGRESIONES** (pass→no) y **MEJORAS** (fail→pass) por categoría; sale con código ≠ 0 si hay regresiones (uso CI).
- **Flujo al tocar el router:** implementar → `python3 scripts/regression_check.py` (0 regresiones + subida de MEJORAS) → `--update-baseline` → commit del baseline. Tras añadir patrones, re-correr también `scripts/parity_check.py --lang ca|en|fr` (la paridad multiidioma debe seguir 100%).
- Es **independiente** de `test_bank.py`/`test_oracle.py` (banco viejo de parentesco), que no se toca.
- **Arbitrar un fallo antes de tocar el router**: `scripts/verify_kinship_answers.py` calcula el parentesco desde las tablas sin pasar por el router. Si coincide con el router, lo viejo es el banco (gente añadida en una importación posterior) y hay que refrescar sus `answer_entity_ids`; si al banco le faltan personas, el bug es del router.
- **Antes de dar un hueco por upstream, mira el .ged**: `sync_catalog.py` lee la etiqueta pero a veces descarta sus subetiquetas. Así estaban vacíos `marriages.divorce_*` (de `1 DIV`) y el testamento (de `1 WILL`), que SÍ venían en el GEDCOM. `scripts/backfill_gedcom_gaps.py` los aplica a la BD en uso sin reimportar el catálogo.

## Acceso privado (login + registro con aprobación)

Toda la web es privada: cada página, foto y API de datos requiere una sesión de un usuario **aprobado**. Implementado en `backend/auth.py` (solo stdlib: `hashlib.pbkdf2_hmac` + `secrets`, sin dependencias nuevas).

- **Dónde viven los usuarios:** BD SQLite APARTE, `PHOTOS_DIR/_auth/auth.db` (`data/photos/_auth/`); en producción sus tablas están en D1 `godesia-data` y la réplica las rehace como `auth.db` (ver «Producción en Cloudflare»). **Nunca** en `data/godesia.db`: el repo es público. El dir `_auth/` se crea solo al arrancar (`auth.init_auth(PHOTOS_DIR)` en el startup de `app.py`).
- **Flujo:** registro (nombre + email + contraseña) → cuenta `pending` → el usuario NO puede entrar hasta que se aprueba en el admin (pestaña **Usuarios**, badge con el nº de pendientes). Estados: `pending` | `approved` | `rejected`. Sesiones en tabla `sessions` (no JWT → revocables al rechazar/quitar acceso), cookie `godesia_session` HttpOnly, TTL 30 días.
- **Middleware** (`auth.auth_middleware`, registrado el ÚLTIMO en `app.py` para ser la capa MÁS EXTERNA, delante del i18n): sin sesión válida, las páginas HTML redirigen a `/{lang}/login.html` y las APIs/assets devuelven 401. Público sin sesión: `/api/auth/*`, `/admin` y `/api/admin/*` (**/admin queda sin proteger por decisión explícita**), la página de login y assets mínimos (`/i18n.js`, `/style.css`, `/locales/`, iconos…). Las rutas `/photos/_auth*` y `/cemetery_photos/_auth*` devuelven **403** siempre (la BD de auth no es descargable aunque viva en el volumen público). El endpoint `/api/admin/upload-photos` solo acepta imágenes por su nombre base → nunca escribe en `_auth/`.
- **Interruptor de emergencia:** env `AUTH_DISABLED=1` desactiva la puerta por completo (dev local / rescate).
- **"He olvidado mi contraseña":** `POST /api/auth/forgot-password` {email, lang} crea un token en la tabla `password_resets` (validez `RESET_TTL_HOURS`=2h, un solo uso) y envía por email un enlace `/{lang}/reset-password.html?token=…`. `POST /api/auth/reset-password` {token, password} valida el token, cambia el hash y **revoca todas las sesiones** del usuario. La respuesta de forgot es SIEMPRE `ok` (no revela qué emails existen); rate-limit 5/10min por IP. Página pública `frontend/reset-password.html`. El envío de correo está en `backend/mailer.py` (**Resend** vía `urllib`, solo stdlib): necesita env `RESEND_API_KEY` y opcionalmente `RESEND_FROM` (por defecto `onboarding@resend.dev`, el dominio de pruebas de Resend, que solo entrega al email de la cuenta; para producción hay que verificar un dominio propio). Sin `RESEND_API_KEY` el flujo funciona pero no manda email (lo registra en el log). El enlace usa `PUBLIC_BASE_URL` si está definida, si no lo deriva de la petición.
- Los harness (`regression_check.py`, `parity_check.py`) no pasan por HTTP → no les afecta la auth.

**Parentesco en el dossier:** el admin asocia cada usuario aprobado a una persona del árbol (admin → Usuarios → columna «Persona en el árbol», `POST /api/admin/users/{id}/person`; se guarda en `users.person_id` de auth.db). `/api/dossier/{id}` añade entonces `kinship` con el parentesco de la ficha visto desde el usuario («Su hijo», «Su prima segunda», «Su cuñada»…), calculado en `backend/kinship.py`: antepasado común más cercano para la consanguinidad (con primos/tíos/sobrinos de 2.º y 3.º grado) y afinidad cercana (cónyuge, suegros, cuñados, yernos, hijastros, padrastros, consuegros y «X político» hasta m+n=4). Trato de usted en es/ca/en/fr/de. Sin parentesco razonable no se muestra nada.

**Aportaciones y preguntas no resueltas también viven fuera de godesia.db** (`backend/contributions.py`, `PHOTOS_DIR/_contrib/`: `contrib.db`, `suggestions/<id>/` con adjuntos y `unresolved_queries.jsonl`), por la misma razón que auth.db: antes estaban en `data/` y **cada deploy las borraba** (se perdieron aportaciones reales el 21/09/2026). En producción: tablas en D1, adjuntos y `unresolved_queries.jsonl` en R2 `godesia-photos/_contrib/`. La tabla `suggestions` de godesia.db ya no se usa. Rutas `/photos/_contrib*` → 403.

**Decisiones del admin (`decisions.db`, adjunta como `dec`):** `palazuelos_map` (emparejamientos auto/manual/rechazado + `transferred_at`), `compare_dismissed` (descartes del Comparador), `photo_classifications` (clasificador de fotos, por filename), `settings` y las tablas de cementerios/nichos viven en `PHOTOS_DIR/_contrib/decisions.db` (en producción, tablas de D1), que `database.get_connection()` adjunta con `ATTACH … AS dec` a toda conexión (también la de `sync_catalog.py`). Las consultas las nombran sin cualificar; SQLite las resuelve en `dec` porque **ya no existen en main**: `attach_decisions()` migra las filas de main a `dec` (solo si `dec` está vacía) y borra la tabla de main. Al crear tablas de decisión hay que cualificar (`CREATE TABLE IF NOT EXISTS dec.x`), si no se crea una sombra vacía en main que tapa la buena. `data/palazuelos_map.json` sigue siendo la copia de seguridad (manual + rechazado + traspasado). Las clasificaciones de fotos se reaplican a `photos` en cada arranque (`restore_photo_classifications`), porque `photos` se recrea en cada importación: hasta el 28/09/2026 vivían en godesia.db y un push desde otro ordenador borró las de un fin de semana.

**Avisos por email al admin:** `backend/notifications.py` manda un email (vía [[mailer]] / Resend, en 2º plano, best-effort) cuando alguien **se registra** (`auth.register`) o **envía una aportación** (`app.submit_suggestion`). El destinatario es el setting **`notify_email`** (tabla `settings`, en decisions.db desde el 28/09/2026, editable en admin → Configuración → "Avisos por email"; defecto `egodes@vasava.es` en código, vacío = desactivado). Los settings (también `tree_default_person`/`active_languages`) sobreviven al deploy sin commitear nada; se cambian en godes.org.

## Fotos: miniaturas y caché


- **Miniaturas** (`backend/thumbs.py`): `GET /thumbs/{160|480|1200}/{fichero}` genera con Pillow una versión reducida la primera vez y la guarda en `PHOTOS_DIR/_thumbs/` (en producción, R2 `godesia-photos/_thumbs/`; `/photos/_*` → 403). Pide sesión como todo. En el frontend, `photoThumb(file, w)` (definido en `i18n.js`, inyectado en todas las páginas): avatares 160, galerías/tarjetas 480. El **visor y la descarga siguen usando el original** (`/photos/…`, zoom x4). PDF → 302 al original.
- **Recuadros de cara sobre miniaturas**: `/api/dossier` añade `ow` (ancho original, `thumbs.original_size`, solo lee la cabecera con el giro EXIF aplicado) a las fotos con `position`; `applyFaceBox` escala las coordenadas por `naturalWidth/ow` (`data-ow` en el `<img>`).
- **Caché de navegador**: `/photos`, `/cemetery_photos` y `/thumbs` envían `Cache-Control: private, max-age=2592000, immutable` (los nombres de MyHeritage llevan hash: si la foto cambia, cambia el nombre).
- **IP real**: `auth.client_ip()` usa `CF-Connecting-IP` / `X-Forwarded-For` para el límite de intentos de login y recuperación (detrás de un proxy, `request.client.host` es el mismo para todos).
- **Quién sirve las fotos:** el Worker `godesia` lee `/photos`, `/thumbs` y `/cemetery_photos` del bucket R2 `godesia-photos` tras comprobar la sesión (`cloudflare/godesia/runtime/cf_http.py`; miniatura que falte → 302 al original). El Worker antiguo `cloudflare/photo-worker/` (`godes-photos`) está desplegado **sin rutas**. No usar «Cache Rules» por cookie para las fotos: filtrarían fotos privadas a quien invente la cookie.
- `GET /api/admin/status` incluye `memory` (RSS del proceso y si están cargadas las cachés del palazuelos.ged).

## Respaldo IA con Gemini (cuando el router no sabe responder)

Cuando el router devuelve `unresolved` (`route.1`), `/api/query` añade `requires_llm` + `llm.quota` si hay cupo, y el chat ofrece preguntarlo a **Gemini Flash Lite** (tier gratuito, modelo por defecto `gemini-flash-lite-latest`) avisando de que es costoso y lento. `POST /api/query/confirm` hace la llamada. Todo en solo stdlib (`urllib`).

- **Clave:** secreto `GEMINI_API_KEY` del Worker `godesia` (y de `godesia-jobs`) o `.env` en la raíz del repo (local, gitignored). Sin clave la IA simplemente no se ofrece.
- **Privacidad (`backend/llm_anonymizer.py`)**: el tier gratuito permite a Google usar los datos, así que de los **vivos** (`is_alive`, o sin defunción y nacidos hace <105 años, o sin fechas pero con padre/cónyuge/hijo vivo) solo sale alias «Persona A» / `@X1@`, sexo, año y relaciones; sus nombres se sustituyen también en la pregunta, el historial y las notas de difuntos. Guardia final: si queda un nombre de vivo en el texto saliente, no se envía (`AnonymizationError`, 422). La respuesta se des-anonimiza, se escapa como HTML y se enlaza con `router._postprocess_answer`. Tests: `backend/tests/test_llm_anonymizer.py`.
- **Contexto acotado:** máx. 60 personas / 16 000 caracteres (≈4-5k tokens por pregunta).
- **Cupos (`backend/llm_quota.py`)**: tablas `llm_usage` y `llm_user_budget` en `PHOTOS_DIR/_contrib/contrib.db` (en producción, D1). Mes natural en hora del Este de EE. UU.; se renueva el día 1. Se comprueba antes y se descuenta el uso real (`usageMetadata`) después; 429/errores de red no descuentan. Settings en `dec.settings`: `gemini_user_monthly_tokens` (40 000 ≈ 10 preguntas), `gemini_pool_monthly_tokens` (bolsa global), `gemini_model`, `gemini_enabled`.
- **Admin → IA (Gemini)**: tokens gastados vs bolsa gratuita del mes, por usuario (gastado/cupo/quedan, cupo propio editable), últimas 50 consultas y ajustes. `GET /api/admin/llm/usage?month=`, `POST /api/admin/llm/user-budget`.
- La llamada de red va en `asyncio.to_thread`, pero la BD se toca solo en el hilo del event loop (la conexión SQLite no se comparte entre hilos).

## Git Workflow

This project uses GitHub (EnricGodes/godesia) for version control. As work is completed, commit changes with clean, descriptive commit messages and push to GitHub.

## Producción en Cloudflare (desde el 12/12/2026)

godes.org y www.godes.org los sirve el Worker Python **`godesia`** (`cloudflare/godesia/`), conectado como dominio personalizado y con rutas `godes.org/*`. **Railway ya no existe** (proyecto borrado el 19/12/2026 tras verificar que R2 y D1 tenían todos los datos). Plan y detalles de la migración: `~/.claude/plans/el-proyecto-godesia-se-abstract-charm-of-af38ca6f-0286-4fc8-a415-017bfb79547e.md`.

- **El backend se ejecuta sin reescribir.** `cloudflare/godesia/runtime/replica.py` rehace los ficheros SQLite en el disco en memoria del Worker: `godesia.db` = instantánea de R2 (`godesia-data/snapshots/…`, clave vigente en D1 `_meta.snapshot_key`); `auth.db`, `contrib.db` y `decisions.db` = tablas de la D1 **`godesia-data`**. Las escrituras se capturan con triggers y van a D1 en un `batch` por petición con versión por tabla (conflicto → 409); cada isolate recarga lo que haya cambiado otro.
- **Ficheros** (lo que antes era el volumen `data/photos/`): bucket R2 **`godesia-photos`**, con la misma ruta relativa (fotos en la raíz, `_thumbs/`, `_gedcom/`, `_contrib/…`); `_data/` guarda `anecdotas.json`, `minibios.json` y `test_bank.json`.
- **Rutas pesadas → contenedor `godesia-jobs`** (`cloudflare/godesia-jobs/`): el Worker reenvía por service binding las de `CONTAINER_PREFIXES` (`runtime/worker.py`: importar, Comparador, Palazuelos, fotos, dedup, geocoder, tests, escrituras de nichos y PDF). El contenedor ejecuta el backend tal cual (uvicorn) con la misma réplica; si una importación cambia mucho la genealogía publica una instantánea nueva (con `photo_dims` para los recuadros de cara). Fotos bajo demanda (`container/lazy_photos.py`).
- **Desplegar:** web → `cd cloudflare/godesia && python3 build.py && uv run pywrangler deploy`. Contenedor → GitHub Actions `deploy-godesia-jobs.yml` (automático al hacer push de `backend/`, `frontend/`, `scripts/`, `requirements.txt`…; nunca construir la imagen en local). El `requirements.txt` de la raíz es el de la imagen del contenedor.
- **Gasto (límite: 5 $/mes de Workers Paid):** spend policies de cuenta a 1 céntimo para Workers y Durable Objects; R2/D1/KV/Containers no tienen tope duro, así que todo debe caber en lo incluido. Contenedor `basic` con `max_instances` 1, presupuesto propio (`cost_ledger` ≤ 70 % de 25 GiB-h) y el vigilante **`godesia-guard`** (`cloudflare/godesia-guard/`, cron diario → KV `status`; `jobs_allowed: false` impide arrancar el contenedor). Revisar Billing → Billable usage.
- **DNS de godes.org** en Cloudflare: godes.org y www son registros «Worker» (gestionados por el dominio personalizado). Los subdominios de Pages y de otros Workers comparten la zona; los registros de Resend (`send`, `resend._domainkey`, `_dmarc`) no se tocan.

**Los datos se cambian en producción**: las importaciones GEDCOM se hacen en godes.org → admin → Importar (godes.ged) y Sync Palazuelos → «Subir palazuelos.ged». Una importación local NO llega a producción y **no hay que commitear `data/godesia.db`**: la copia local es solo de desarrollo (harness de regresión, tests).

- Nunca borrar `godesia-photos` ni `godesia-data` enteros (la opción «Borrar fotos antiguas» del Importar solo borra fotos sueltas). `/photos/_*` → 403.
- Los cambios de esquema se aplican al arrancar (`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE` en `database.py`): la BD de producción no se regenera desde el repo, así que cualquier columna o tabla nueva necesita su migración ahí.
