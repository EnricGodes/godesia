"""FastAPI server para Godesia - consulta genealógica en lenguaje natural."""

import os
import json
from datetime import datetime
from pathlib import Path
from typing import Optional

# Antes de que ningún import abra la BD: en Railway data/godesia.db pasa a ser un
# enlace a la BD del volumen (ver db_volume.py), así los deploys no borran datos.
import db_volume
print(f"[db] {db_volume.ensure_volume_db(Path(__file__).parent.parent)}")

import re
import shutil
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from database import (
    get_connection, get_tree_data, get_tree_data_flat, get_birthdays_this_week, search_people,
    get_dashboard_data, get_documents, get_person_dossier, convert_date_to_spanish,
    update_all_photo_files, update_all_city_fields, update_all_parent_names, get_photo_details,
    restore_photo_classifications,
    get_albums_list, get_album_photos, get_photos_people_list,
    get_document_types, get_document_photos, get_document_albums, get_documents_people_list,
    get_setting, set_setting,
    get_cemeteries_summary, get_cemetery_detail, get_person_niche, get_cemeteries_overview,
)
from query_router import QueryRouter
from query_engine import QueryEngine
import i18n as i18n_pages
from i18n_dates import format_gedcom_date, localize_dates_deep, validate_lang
import test_bank
from admin_routes import router as admin_router, init_admin, init_log_capture
import palazuelos_routes
from palazuelos_routes import router as palazuelos_router, init_palazuelos
from r2_export import router as r2_export_router  # temporal: migración a Cloudflare (Fase 1)
from d1_export import router as d1_export_router  # temporal: migración a Cloudflare (Fase 2)
import auth
from kinship import kinship_label
import contributions
import notifications
import gemini_client
import llm_anonymizer
import llm_quota
from geocode_utils import normalize_place, build_queries, geocode_with_cache

import paths
BASE_DIR = paths.ROOT
DATA_DIR = BASE_DIR / "data"
PHOTOS_DIR = DATA_DIR / "photos"
FRONTEND_DIR = BASE_DIR / "frontend"
DB_PATH = DATA_DIR / "godesia.db"
CEMETERY_PHOTOS_DIR = DATA_DIR / "cemetery_photos"

app = FastAPI(title="Godesia", description="Consulta genealógica en lenguaje natural")
app.include_router(admin_router)
app.include_router(r2_export_router)
app.include_router(d1_export_router)
app.include_router(palazuelos_router)
app.include_router(auth.auth_router)
app.include_router(auth.auth_admin_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.middleware("http")(i18n_pages.i18n_middleware)
# La puerta de acceso se registra la ÚLTIMA para ser la capa MÁS EXTERNA: debe
# gatear ANTES de que el i18n redirija/sirva páginas localizadas.
app.middleware("http")(auth.auth_middleware)
# Temporal (corte a Cloudflare): modo mudanza = Railway en solo lectura. La más externa.
import r2_export as _r2_export  # noqa: E402
app.middleware("http")(_r2_export.maintenance_middleware)

db_conn = None
router = None
engine = None
gedcom_export_date = None       # formateada en español (usos legado)
gedcom_export_date_raw = None   # cruda, para formatear por idioma


def _lang_param(lang: str) -> str:
    """Normaliza el parámetro lang contra los idiomas activos (fallback es)."""
    return validate_lang(lang, set(i18n_pages.active_codes()))


@app.on_event("startup")
async def startup():
    global db_conn, router, engine, gedcom_export_date, gedcom_export_date_raw
    init_log_capture()
    if not DB_PATH.exists():
        raise RuntimeError(f"No se encuentra {DB_PATH}. Ejecuta primero migrate_json_to_sqlite.py")
    db_conn = get_connection(str(DB_PATH))
    router = QueryRouter(db_conn)
    count = db_conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    print(f"SQLite cargado: {count} personas")

    # AUTO-HEAL: If any person has photos tagged but no photo_file set,
    # regenerate photo_file for everyone. This protects against photo loss
    # from any script that updates the people table without preserving photo_file.
    try:
        missing = db_conn.execute("""
            SELECT COUNT(DISTINCT p.id) FROM people p
            JOIN photo_tags pt ON pt.person_id = p.id
            WHERE (p.photo_file IS NULL OR p.photo_file = '')
        """).fetchone()[0]
        if missing > 0:
            print(f"⚠ Detectadas {missing} personas con fotos sin photo_file. Auto-reparando...")
            updated = update_all_photo_files(db_conn)
            print(f"✓ Fotos de perfil restauradas para {updated} personas")
    except Exception as e:
        print(f"  Auto-heal de fotos falló: {e}")

    # Las clasificaciones del clasificador de fotos viven en decisions.db (volumen);
    # photos vuelve a la copia del repo en cada deploy, así que se reaplican aquí.
    try:
        restore_photo_classifications(db_conn)
    except Exception as e:
        print(f"  Restaurar clasificaciones de fotos falló: {e}")

    # AUTO-HEAL: Push geocache lat/lng to residences/events if any rows have null coords.
    # sync_catalog.py wipes and re-inserts residences without lat/lng; this restores them.
    try:
        from geocode_utils import propagate_geocache as _propagate_geocache
        missing_geo = db_conn.execute(
            "SELECT COUNT(*) FROM residences WHERE lat IS NULL"
        ).fetchone()[0]
        if missing_geo > 0:
            propagated = _propagate_geocache(db_conn)
            if propagated:
                print(f"✓ Coordenadas restauradas en {propagated} residencias/eventos")
    except Exception as e:
        print(f"  Auto-heal de geocoordinadas falló: {e}")

    # AUTO-HEAL: Extract birth_city/death_city for people where they are NULL.
    try:
        missing_cities = db_conn.execute(
            "SELECT COUNT(*) FROM people "
            "WHERE (birth_city IS NULL AND birth_place IS NOT NULL) "
            "   OR (death_city IS NULL AND death_place IS NOT NULL)"
        ).fetchone()[0]
        if missing_cities > 0:
            city_updated = update_all_city_fields(db_conn)
            if city_updated:
                print(f"✓ Ciudades extraídas para {city_updated} personas")
    except Exception as e:
        print(f"  Auto-heal de ciudades falló: {e}")

    # AUTO-HEAL: father_name/mother_name desde father_id/mother_id (sync_catalog
    # solo guarda los IDs; el router y el admin leen los nombres).
    try:
        n_parents = update_all_parent_names(db_conn)
        if n_parents:
            print(f"✓ Nombres de padres actualizados para {n_parents} personas")
    except Exception as e:
        print(f"  Auto-heal de nombres de padres falló: {e}")

    # Read GEDCOM export date from header (auto-detect most recent .ged file)
    ged_files = sorted((BASE_DIR / "docs").glob("*.ged"), key=lambda p: p.stat().st_mtime, reverse=True)
    gedcom_path = ged_files[0] if ged_files else None
    if gedcom_path and gedcom_path.exists():
        try:
            with open(gedcom_path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("1 DATE"):
                        raw = line.strip().replace("1 DATE", "").strip()
                        gedcom_export_date_raw = raw
                        gedcom_export_date = convert_date_to_spanish(raw)
                        print(f"Fecha GEDCOM: {gedcom_export_date}")
                        break
        except Exception as e:
            print(f"  Error leyendo fecha GEDCOM: {e}")

    init_admin(db_conn, BASE_DIR)
    init_palazuelos(db_conn, BASE_DIR)
    auth.init_auth(PHOTOS_DIR)   # BD de usuarios en el volumen (PHOTOS_DIR/_auth)
    auth.person_name_resolver = _person_name
    contributions.init(PHOTOS_DIR)  # aportaciones + consultas no resueltas (PHOTOS_DIR/_contrib)
    print(f"Auth: {'DESACTIVADA (AUTH_DISABLED=1)' if auth.AUTH_DISABLED else 'activa'}")
    notifications.init_notifications(db_conn)   # avisos por email al admin
    i18n_pages.init_i18n(db_conn, BASE_DIR)

    # LLM engine (optional, only if API key is set)
    if os.environ.get("ANTHROPIC_API_KEY"):
        engine = QueryEngine(db_conn)
        print("Motor LLM inicializado")
    else:
        print("ANTHROPIC_API_KEY no configurada. Solo consultas directas disponibles.")
    print(f"Respaldo IA (Gemini): {'configurado' if gemini_client.is_configured() else 'sin GEMINI_API_KEY'}")


class QueryRequest(BaseModel):
    question: str
    history: list = []
    lang: str = "es"


class ConfirmRequest(BaseModel):
    question: str
    history: list = []
    lang: str = "es"


def log_unresolved_query(question, lang="es", user=None):
    """Anota una consulta sin respuesta en el volumen persistente."""
    try:
        contributions.log_query(question, lang, user)
    except Exception as e:
        print(f"Error logging unresolved query: {e}")


@app.post("/api/query")
async def query(req: QueryRequest, request: Request):
    """Intenta responder desde SQLite. Si no puede, anota la consulta."""
    if not router:
        raise HTTPException(status_code=503, detail="Motor no inicializado")

    # Try direct DB answer
    lang = _lang_param(req.lang)
    result = router.route(req.question, lang=lang)

    # Check if router couldn't resolve the question (flag estructural,
    # independiente del idioma de la respuesta)
    if result and result.get("unresolved"):
        user = getattr(request.state, "user", None)
        log_unresolved_query(req.question, lang, user)
        # Respaldo con IA (Gemini, tier gratuito): se OFRECE, el usuario confirma.
        if _llm_available():
            quota = llm_quota.status(db_conn, user)
            result["llm"] = {"available": quota["can_ask"], "quota": quota}
            if quota["can_ask"]:
                result["requires_llm"] = True

    return result


def _llm_available():
    return bool(db_conn) and gemini_client.is_configured() and llm_quota.is_enabled(db_conn)


@app.get("/api/query/quota")
async def query_quota(request: Request):
    """Cupo mensual de consultas a la IA del usuario actual."""
    if not _llm_available():
        return {"available": False}
    return {"available": True, **llm_quota.status(db_conn, getattr(request.state, "user", None))}


@app.post("/api/query/confirm")
async def query_confirm(req: ConfirmRequest, request: Request):
    """Consulta a Gemini (vivos anonimizados) tras confirmación del usuario."""
    if not _llm_available():
        raise HTTPException(status_code=503, detail="llm_unavailable")
    user = getattr(request.state, "user", None)
    lang = _lang_param(req.lang)
    question = (req.question or "").strip()[:1000]
    if not question:
        raise HTTPException(status_code=400, detail="empty")
    quota = llm_quota.status(db_conn, user)
    if not quota["can_ask"]:
        llm_quota.record(db_conn, user, question, lang, None, None, "blocked")
        return JSONResponse(status_code=402, content={"error": "quota_exhausted", "quota": quota})
    model = llm_quota.setting(db_conn, "gemini_model") or gemini_client.DEFAULT_MODEL
    import asyncio
    try:
        # BD en este hilo (la conexión no se comparte); solo la red va a otro
        # hilo para no bloquear el servidor mientras Gemini piensa.
        anon, system, contents = llm_anonymizer.build_request(db_conn, question, req.history, lang)
        text, usage = await gemini_client.agenerate(system, contents, model)
        result = llm_anonymizer.finish(db_conn, anon, text)
    except llm_anonymizer.AnonymizationError as e:
        llm_quota.record(db_conn, user, question, lang, model, None, "anon_blocked", str(e))
        return JSONResponse(status_code=422, content={"error": "anonymization", "quota": quota})
    except gemini_client.GeminiRateLimited as e:
        llm_quota.record(db_conn, user, question, lang, model, None, "rate_limited", str(e))
        return JSONResponse(status_code=429, content={"error": "rate_limited", "quota": quota})
    except gemini_client.GeminiError as e:
        # Si Google llegó a contar tokens (respuesta vacía/bloqueada), se descuentan.
        usage = getattr(e, "usage", None)
        llm_quota.record(db_conn, user, question, lang, model, usage, "error", str(e))
        return JSONResponse(status_code=502, content={"error": "llm_error",
                                                      "quota": llm_quota.status(db_conn, user)})
    llm_quota.record(db_conn, user, question, lang, model, usage, "ok",
                     anonymized=result.pop("anonymized_living", 0))
    # Texto del modelo → HTML seguro + enlaces a las fichas como el router.
    import html as _html
    answer = _html.escape(result["answer"], quote=False)
    if router:
        try:
            answer = router._postprocess_answer(answer, result["people_mentioned"])
        except Exception:
            pass
    result["answer"] = answer
    result["usage"] = {"total_tokens": usage.get("total", 0)}
    result["quota"] = llm_quota.status(db_conn, user)
    return result


@app.get("/api/admin/llm/usage")
async def admin_llm_usage(month: str = ""):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    if month and not re.fullmatch(r"\d{4}-\d{2}", month):
        raise HTTPException(status_code=400, detail="month = YYYY-MM")
    users = []
    try:
        conn = auth._connect()
        try:
            users = [dict(r) for r in conn.execute(
                "SELECT id, name, email FROM users WHERE status = 'approved' ORDER BY name")]
        finally:
            conn.close()
    except Exception as e:
        print(f"[llm] no se pudo leer auth.db: {e}")
    report = llm_quota.usage_report(db_conn, month or None, users)
    report["configured"] = gemini_client.is_configured()
    return report


class LlmBudgetBody(BaseModel):
    user_id: str
    monthly_tokens: Optional[int] = None   # None → vuelve al cupo por defecto


@app.post("/api/admin/llm/user-budget")
async def admin_llm_user_budget(body: LlmBudgetBody):
    if body.monthly_tokens is not None and body.monthly_tokens < 0:
        raise HTTPException(status_code=400, detail="monthly_tokens >= 0")
    llm_quota.set_user_budget(body.user_id, body.monthly_tokens)
    return {"ok": True}


@app.get("/api/birthdays")
async def birthdays(lang: str = "es"):
    """Cumpleaños de esta semana."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return localize_dates_deep({"birthdays": get_birthdays_this_week(db_conn)}, _lang_param(lang))


@app.get("/api/tree/{person_id}")
async def tree(person_id: str, generations_up: int = 3, generations_down: int = 2):
    """Datos del árbol genealógico centrado en una persona."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    # Decode person_id: frontend sends I1 instead of @I1@
    if not person_id.startswith("@"):
        person_id = "@%s@" % person_id
    data = get_tree_data(db_conn, person_id, generations_up, generations_down)
    if not data:
        raise HTTPException(status_code=404, detail="Persona no encontrada")
    return data


@app.get("/api/tree2/{person_id}")
async def tree2(person_id: str, up: int = 3, down: int = 3):
    """Datos del árbol en formato flat para family-chart (arbol2)."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    if not person_id.startswith("@"):
        person_id = f"@{person_id}@"
    data = get_tree_data_flat(db_conn, person_id, generations_up=up, generations_down=down)
    if not data:
        raise HTTPException(status_code=404, detail="Persona no encontrada")
    clean_id = person_id.replace("@", "")
    return {"nodes": data, "main_id": clean_id}


@app.get("/api/search")
async def search(q: str = Query(..., min_length=2), limit: int = Query(20, ge=1, le=100)):
    """Buscar personas por nombre."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    results = search_people(db_conn, q, limit=limit)
    return {"results": [dict(r) for r in results]}


@app.get("/api/stats")
async def stats():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    total = db_conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    families = db_conn.execute("SELECT COUNT(*) FROM marriages").fetchone()[0]
    return {"total_people": total, "total_families": families}


@app.get("/api/dashboard")
async def dashboard(lang: str = "es"):
    """All data needed for the dashboard landing page."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    lang = _lang_param(lang)
    data = get_dashboard_data(db_conn)
    # Anécdota multiidioma {titulo: {es,...}} → campos resueltos por idioma
    anecdota = data.get("anecdota")
    if isinstance(anecdota, dict):
        data["anecdota"] = {
            field: (value.get(lang) or value.get("es") or "") if isinstance(value, dict) else (value or "")
            for field, value in anecdota.items()
        }
    return localize_dates_deep(data, lang)


def _person_name(person_id):
    row = db_conn.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()
    return " ".join(row[0].split()) if row else None


@app.get("/api/dossier/{person_id}")
async def dossier(person_id: str, request: Request, lang: str = "es"):
    """Complete dossier data for a person."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    lang = _lang_param(lang)
    # Decode person_id: frontend sends I16 instead of @I16@
    if not person_id.startswith("@"):
        person_id = "@%s@" % person_id
    dossier_data = get_person_dossier(db_conn, person_id)
    if not dossier_data:
        raise HTTPException(status_code=404, detail="Persona no encontrada")
    person_updated_at = dossier_data.get("person", {}).get("updated_at", "")
    if person_updated_at:
        dossier_data["gedcom_date"] = format_gedcom_date(person_updated_at, lang)
    elif gedcom_export_date_raw:
        dossier_data["gedcom_date"] = format_gedcom_date(gedcom_export_date_raw, lang)
    else:
        dossier_data["gedcom_date"] = gedcom_export_date or ""
    dossier_data["vital_points"] = _build_vital_points(db_conn, dossier_data)
    # Parentesco con el usuario registrado asociado a una persona del árbol
    user = getattr(request.state, "user", None)
    if user and user.get("person_id"):
        dossier_data["kinship"] = kinship_label(db_conn, user["person_id"], person_id, lang)
    return localize_dates_deep(dossier_data, lang)


def _lookup_geocache(conn, raw_place: str):
    if not raw_place or not raw_place.strip():
        return None
    lat, lng = geocode_with_cache(conn, raw_place, cache_only=True)
    if lat is not None:
        return {"lat": lat, "lng": lng}
    return None


def _build_vital_points(conn, dossier_data: dict) -> list:
    person = dossier_data.get("person", {})
    points = []
    coords = _lookup_geocache(conn, person.get("birth_place"))
    if coords:
        points.append({"type": "birth", "label": person["birth_place"], **coords})
    seen_marriage = set()
    for sp in dossier_data.get("spouses", []):
        mp = sp.get("marriage_place")
        if mp and mp not in seen_marriage:
            seen_marriage.add(mp)
            coords = _lookup_geocache(conn, mp)
            if coords:
                points.append({"type": "marriage", "label": mp, **coords})
    coords = _lookup_geocache(conn, person.get("death_place"))
    if coords:
        points.append({"type": "death", "label": person["death_place"], **coords})
    for b in dossier_data.get("burial", []):
        bp = b.get("place")
        if bp:
            coords = _lookup_geocache(conn, bp)
            if coords:
                points.append({"type": "burial", "label": bp, **coords})
    return points


@app.get("/api/photo/{photo_id}")
async def photo_details(photo_id: int, lang: str = "es"):
    """Get complete details for a photo (title, date, place, tagged people, notes, album)."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    photo_data = get_photo_details(db_conn, photo_id)
    if not photo_data:
        raise HTTPException(status_code=404, detail="Foto no encontrada")
    return localize_dates_deep(photo_data, _lang_param(lang))


@app.get("/api/photo/by-file/{filename}")
async def photo_details_by_file(filename: str, lang: str = "es"):
    """Igual que /api/photo/{id} pero busca por nombre de archivo (estable).
    Las páginas de saga referencian por filename porque los id autoincrement
    de la tabla photos cambian al reimportar el GEDCOM."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    row = db_conn.execute("SELECT id FROM photos WHERE filename = ?", (filename,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Foto no encontrada")
    photo_data = get_photo_details(db_conn, row[0])
    return localize_dates_deep(photo_data, _lang_param(lang))


@app.post("/api/admin/sync-photos")
async def sync_photos_endpoint():
    """
    Regenerate photo_file for all people using the 5-level selection algorithm.

    This ensures profile photos are correctly set after any photo table updates.
    Should be called after importing new GEDCOM or updating photo metadata.
    """
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    try:
        updated = update_all_photo_files(db_conn)
        return {
            "status": "ok",
            "message": f"Fotos sincronizadas para {updated} personas",
            "updated_count": updated
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error sincronizando fotos: {str(e)}")


# ---------------------------------------------------------------------------
# Test bank endpoints
# ---------------------------------------------------------------------------

class AddQuestionsRequest(BaseModel):
    questions: list
    tags: list = []

class RunTestsRequest(BaseModel):
    mode: str = "all"  # all | new | regressions | selected
    case_ids: list = []
    lang: str = "es"

class VerdictRequest(BaseModel):
    case_id: str
    verdict: str  # approved | rejected | pending

class DeleteCasesRequest(BaseModel):
    case_ids: list

class ImportBankRequest(BaseModel):
    data: dict


@app.get("/api/tests/bank")
async def get_test_bank():
    return test_bank.get_bank()

@app.get("/api/tests/stats")
async def get_test_stats():
    return test_bank.get_stats()

@app.post("/api/tests/bank/add")
async def add_test_questions(req: AddQuestionsRequest):
    return test_bank.add_questions(req.questions, req.tags)

@app.post("/api/tests/bank/run")
async def run_test_bank(req: RunTestsRequest):
    if not router:
        raise HTTPException(status_code=503, detail="Router no inicializado")
    return test_bank.run_tests(router, req.mode, req.case_ids, lang=_lang_param(req.lang))

@app.post("/api/tests/bank/verdict")
async def set_test_verdict(req: VerdictRequest):
    result = test_bank.set_verdict(req.case_id, req.verdict)
    if not result:
        raise HTTPException(status_code=404, detail="Caso no encontrado")
    return result

@app.post("/api/tests/bank/delete")
async def delete_test_cases(req: DeleteCasesRequest):
    deleted = test_bank.delete_cases(req.case_ids)
    return {"deleted": deleted}

@app.post("/api/tests/bank/bootstrap")
async def bootstrap_test_bank():
    if not router:
        raise HTTPException(status_code=503, detail="Router no inicializado")
    return test_bank.bootstrap_from_router(router)

@app.post("/api/tests/bank/auto-review")
async def auto_review_test_bank():
    if not router:
        raise HTTPException(status_code=503, detail="Router no inicializado")
    return test_bank.auto_review(router)

@app.get("/api/tests/bank/export")
async def export_test_bank():
    return test_bank.export_bank()

@app.post("/api/tests/bank/import")
async def import_test_bank(req: ImportBankRequest):
    return test_bank.import_bank(req.data)


@app.get("/api/albums")
async def albums_list():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_albums_list(db_conn)


@app.get("/api/albums/people")
async def albums_people():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_photos_people_list(db_conn)


@app.get("/api/album/{album_id}/photos")
async def album_photos(
    album_id: str,
    q: str = Query(""),
    sort: str = Query("date"),
    person_id: str = Query(""),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    show_docs: bool = Query(False),
    lang: str = Query("es"),
):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    if album_id not in ("__unassigned__", "__all__") and not album_id.startswith("@"):
        album_id = f"@{album_id}@"
    if person_id and not person_id.startswith("@"):
        person_id = f"@{person_id}@"
    result = get_album_photos(db_conn, album_id, q=q, sort=sort, person_id=person_id, page=page, limit=limit, show_docs=show_docs)
    return localize_dates_deep(result, _lang_param(lang))


@app.get("/api/cemeteries")
async def cemeteries_list():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_cemeteries_summary(db_conn)


@app.get("/api/cemeteries/overview")
async def cemeteries_overview():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_cemeteries_overview(db_conn)


@app.get("/api/cemeteries/locate/{person_id}")
async def cemeteries_locate(person_id: str):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    if not person_id.startswith("@"):
        person_id = "@%s@" % person_id
    niche = get_person_niche(db_conn, person_id)
    if not niche:
        raise HTTPException(status_code=404, detail="Sin sepultura registrada")
    return niche


@app.get("/api/cemeteries/{cemetery_id}")
async def cemetery_detail(cemetery_id: int):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    cemetery = get_cemetery_detail(db_conn, cemetery_id)
    if not cemetery:
        raise HTTPException(status_code=404, detail="Cementerio no encontrado")
    return cemetery


@app.get("/api/admin/cemeteries/{cemetery_id}/pdf")
async def cemetery_pdf(cemetery_id: int):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    data = get_cemetery_detail(db_conn, cemetery_id, include_disabled=False)
    if not data:
        raise HTTPException(status_code=404, detail="Cementerio no encontrado")
    from pdf_cemetery import generate_cemetery_pdf
    import io as _io
    pdf_bytes = generate_cemetery_pdf(data, photos_dir=str(PHOTOS_DIR))
    safe = data["name"].lower().replace(" ", "-")
    return StreamingResponse(
        _io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="guia-{safe}.pdf"'},
    )


@app.get("/api/documents")
async def documents_types():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_document_types(db_conn)


@app.get("/api/documents/people")
async def documents_people():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_documents_people_list(db_conn)


@app.get("/api/documents/albums")
async def documents_albums():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    return get_document_albums(db_conn)


@app.get("/api/documents/photos")
async def documents_photos(
    doc_type: str = Query("__all__"),
    q: str = Query(""),
    sort: str = Query("date"),
    person_id: str = Query(""),
    album_id: str = Query(""),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    lang: str = Query("es"),
):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    if person_id and not person_id.startswith("@"):
        person_id = f"@{person_id}@"
    result = get_document_photos(db_conn, doc_type=doc_type, q=q, sort=sort,
                                 person_id=person_id, album_id=album_id, page=page, limit=limit)
    return localize_dates_deep(result, _lang_param(lang))


# ---------------------------------------------------------------------------
# Admin geocoder endpoints
# ---------------------------------------------------------------------------

from geocode_utils import nominatim_search, propagate_geocache
from geocode_vital_places import seed_vital_places, geocode_vital_places as _geocode_vital_places


class GeoResolveRequest(BaseModel):
    query: str
    lat: float
    lng: float
    display_name: str = ""


class GeoSearchRequest(BaseModel):
    query: str


@app.get("/api/admin/geocoder/pending")
async def geocoder_pending():
    """List geocache entries that could not be geocoded (lat IS NULL)."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    rows = db_conn.execute(
        "SELECT query, raw_place, geocoded_at FROM geocache WHERE lat IS NULL ORDER BY geocoded_at DESC"
    ).fetchall()
    result = []
    for row in rows:
        query = row[0]
        raw_place = row[1] or ""
        # Count residences and events using this raw_place
        r_count = db_conn.execute(
            "SELECT COUNT(*) FROM residences WHERE lat IS NULL "
            "AND (address || ', ' || city || ', ' || country LIKE ?)",
            (f"%{raw_place[:30]}%",)
        ).fetchone()[0]
        e_count = db_conn.execute(
            "SELECT COUNT(*) FROM events WHERE lat IS NULL AND place=?",
            (raw_place,)
        ).fetchone()[0]
        result.append({
            "query": query,
            "raw_place": raw_place,
            "affected": r_count + e_count,
            "geocoded_at": row[2],
        })
    return result


@app.get("/api/admin/geocoder/resolved")
async def geocoder_resolved():
    """List geocache entries that have been successfully geocoded (lat IS NOT NULL)."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    rows = db_conn.execute(
        "SELECT query, raw_place, lat, lng, geocoded_at, display_name FROM geocache "
        "WHERE lat IS NOT NULL AND (validated IS NULL OR validated = 0) ORDER BY geocoded_at DESC"
    ).fetchall()
    return [
        {"query": row[0], "raw_place": row[1] or "", "lat": row[2],
         "lng": row[3], "geocoded_at": row[4], "display_name": row[5] or ""}
        for row in rows
    ]


@app.get("/api/admin/geocoder/validated")
async def geocoder_validated():
    """List geocache entries that have been validated by a human."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    rows = db_conn.execute(
        "SELECT query, raw_place, lat, lng, geocoded_at, display_name FROM geocache "
        "WHERE validated = 1 ORDER BY geocoded_at DESC"
    ).fetchall()
    return [
        {"query": row[0], "raw_place": row[1] or "", "lat": row[2],
         "lng": row[3], "geocoded_at": row[4], "display_name": row[5] or ""}
        for row in rows
    ]


@app.post("/api/admin/geocoder/validate")
async def geocoder_validate(req: GeoSearchRequest):
    """Mark a geocache entry as validated (query field used as key)."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    db_conn.execute("UPDATE geocache SET validated=1 WHERE query=?", (req.query,))
    db_conn.commit()
    return {"status": "ok"}


@app.get("/api/admin/geocoder/reverse")
async def geocoder_reverse(lat: float, lng: float):
    """Reverse geocode a lat/lng via Nominatim and return a display_name."""
    from geocode_utils import nominatim_search
    results = nominatim_search(f"{lat}, {lng}")
    if results:
        name = results[0].get("display_name", "")
        # Also persist in geocache if we find the matching entry
        if db_conn and name:
            db_conn.execute(
                "UPDATE geocache SET display_name=? WHERE lat=? AND lng=? AND (display_name IS NULL OR display_name='')",
                (name, lat, lng)
            )
            db_conn.commit()
        return {"display_name": name}
    return {"display_name": ""}


@app.post("/api/admin/geocoder/search")
async def geocoder_search(req: GeoSearchRequest):
    """Search Nominatim for candidates (for the CMS)."""
    candidates = nominatim_search(req.query)
    return [
        {
            "display_name": c.get("display_name", ""),
            "lat": float(c["lat"]),
            "lng": float(c["lon"]),
            "type": c.get("type", ""),
            "class": c.get("class", ""),
        }
        for c in candidates
    ]


@app.post("/api/admin/geocoder/resolve")
async def geocoder_resolve(req: GeoResolveRequest):
    """Save a resolved lat/lng for a geocache entry and propagate to DB rows."""
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicializada")
    db_conn.execute(
        "UPDATE geocache SET lat=?, lng=?, display_name=? WHERE query=?",
        (req.lat, req.lng, req.display_name or None, req.query)
    )
    db_conn.commit()
    updated = propagate_geocache(db_conn)
    return {"status": "ok", "propagated": updated}


_vital_geocoding_status = {"running": False, "resolved": 0, "total": 0, "done": False}

def _run_vital_geocoding():
    global _vital_geocoding_status
    _vital_geocoding_status = {"running": True, "resolved": 0, "total": 0, "done": False}
    try:
        seed_vital_places(db_conn)
        total = db_conn.execute("SELECT COUNT(*) FROM geocache WHERE lat IS NULL").fetchone()[0]
        _vital_geocoding_status["total"] = total
        resolved = _geocode_vital_places(db_conn)
        propagate_geocache(db_conn)
        _vital_geocoding_status["resolved"] = resolved
    finally:
        _vital_geocoding_status["running"] = False
        _vital_geocoding_status["done"] = True


@app.post("/api/admin/geocoder/run-vital")
async def geocoder_run_vital():
    from fastapi.concurrency import run_in_threadpool
    if _vital_geocoding_status.get("running"):
        return {"status": "already_running"}
    import threading
    threading.Thread(target=_run_vital_geocoding, daemon=True).start()
    return {"status": "started"}


@app.get("/api/admin/geocoder/vital-status")
async def geocoder_vital_status():
    return _vital_geocoding_status


@app.post("/api/suggestions")
async def submit_suggestion(
    name: str = Form(""),
    email: str = Form(""),
    type: str = Form(""),
    person_id: str = Form(""),
    message: str = Form(...),
    context: str = Form("{}"),
    files: list[UploadFile] = File(default=[]),
):
    """Save a user suggestion with optional file attachments."""
    if person_id:
        person_id = "@" + person_id.strip("@") + "@"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^a-z0-9]", "_", name.lower())[:20].strip("_") or "anonimo"
    submission_id = f"{ts}_{slug}"

    sub_dir = contributions.suggestions_dir() / submission_id
    sub_dir.mkdir(parents=True, exist_ok=True)

    saved_files = []
    for f in files:
        if f.filename:
            safe_name = re.sub(r"[^\w.\-]", "_", f.filename)
            dest = sub_dir / safe_name
            with dest.open("wb") as out:
                shutil.copyfileobj(f.file, out)
            saved_files.append(safe_name)

    try:
        ctx = json.loads(context)
    except Exception:
        ctx = {}

    payload = {
        "id": submission_id,
        "name": name,
        "email": email,
        "type": type,
        "person_id": person_id,
        "message": message,
        "files": saved_files,
        "context": ctx,
    }
    (sub_dir / "submission.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    contributions.add_suggestion(submission_id, name, email, type, person_id, message, saved_files)

    notifications.notify_new_suggestion(name, email, type, person_id, message)

    return {"status": "ok", "id": submission_id}


# ── Default photo ─────────────────────────────────────────────────────────────

def _default_photo_filename(sex: str, birth_year: Optional[int], death_year: Optional[int]) -> str:
    """Select the era-appropriate silhouette image based on sex and birth year."""
    current_year = datetime.now().year
    is_child = (
        (birth_year and death_year and (death_year - birth_year) < 15)
        or (birth_year and birth_year >= current_year - 15)
    )
    if birth_year:
        if birth_year < 1875:
            era = 1900
        elif birth_year < 1900:
            era = 1925
        elif birth_year < 1925:
            era = 1950
        elif birth_year < 1950:
            era = 1975
        elif birth_year < 1975:
            era = 2000
        else:
            era = 2025
    else:
        era = 2025
    if is_child:
        prefix = 'niño' if sex == 'M' else 'niña' if sex == 'F' else 'niño_neutro'
    else:
        prefix = 'hombre' if sex == 'M' else 'mujer' if sex == 'F' else 'adulto_neutro'
    # Handle missing files
    if prefix == 'niña' and era == 1900:
        era = 1925
    if prefix == 'adulto_neutro' and era == 2025:
        era = 2026
    return f"{prefix}_{era}.jpg"


@app.get("/api/default-photo")
async def api_default_photo(
    sex: Optional[str] = None,
    birth_year: Optional[int] = None,
    death_year: Optional[int] = None,
):
    filename = _default_photo_filename(sex or '', birth_year, death_year)
    return RedirectResponse(url=f"/img/{filename}", status_code=302)


@app.get("/api/minibio/{person_id}")
async def api_get_minibio(person_id: str, lang: str = "es"):
    p = BASE_DIR / "data" / "minibios.json"
    if not p.exists():
        return {}
    try:
        items = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    lang = _lang_param(lang)
    for m in items:
        if m.get("id") == person_id:
            out = dict(m)
            # Campo resuelto por idioma con fallback a español
            bios = m.get("bio") if isinstance(m.get("bio"), dict) else {}
            out["bio"] = (bios.get(lang) or bios.get("es")
                          or m.get(f"bio_{lang}") or m.get("bio_es") or m.get("bio_ca") or "")
            return out
    return {}


# ── Settings ──────────────────────────────────────────────────────────────────

@app.get("/api/settings")
async def api_get_settings():
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicialitzada")
    return {
        "tree_default_person": get_setting(db_conn, "tree_default_person", "I4"),
        "active_languages": i18n_pages.get_active_languages(),
        "notify_email": get_setting(db_conn, "notify_email", notifications.DEFAULT_NOTIFY_EMAIL),
        **{k: get_setting(db_conn, k, v) for k, v in palazuelos_routes.MH_DEFAULTS.items()},
        **{k: get_setting(db_conn, k, v) for k, v in llm_quota.DEFAULTS.items()},
    }


class SettingBody(BaseModel):
    key: str
    value: str


@app.post("/api/settings")
async def api_post_settings(body: SettingBody):
    if not db_conn:
        raise HTTPException(status_code=503, detail="BD no inicialitzada")
    allowed_keys = {"tree_default_person", "active_languages", "notify_email",
                    *palazuelos_routes.MH_DEFAULTS, *llm_quota.DEFAULTS}
    if body.key in ("gemini_user_monthly_tokens", "gemini_pool_monthly_tokens"):
        if not re.fullmatch(r"\d{1,10}", (body.value or "").strip()):
            raise HTTPException(status_code=400, detail="Debe ser un número entero de tokens")
    if body.key == "gemini_model" and not re.fullmatch(r"[a-z0-9.\-]{3,80}", (body.value or "").strip()):
        raise HTTPException(status_code=400, detail="Modelo no válido")
    if body.key not in allowed_keys:
        raise HTTPException(status_code=400, detail=f"Clau no permesa: {body.key}")
    if body.key == "notify_email":
        email = (body.value or "").strip()
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise HTTPException(status_code=400, detail="Email de aviso no válido")
        body = SettingBody(key=body.key, value=email)
    if body.key == "active_languages":
        try:
            langs = json.loads(body.value)
            assert isinstance(langs, list) and langs
            assert all(isinstance(l, dict) and re.fullmatch(r"[a-z]{2,3}", l.get("code", ""))
                       and l.get("label") for l in langs)
        except Exception:
            raise HTTPException(status_code=400, detail="active_languages debe ser una lista [{code,label}]")
        if not any(l["code"] == "es" for l in langs):
            raise HTTPException(status_code=400, detail="El español (es) no se puede eliminar")
    set_setting(db_conn, body.key, body.value)
    if body.key == "active_languages":
        i18n_pages.invalidate_languages_cache()
    return {"ok": True, "key": body.key, "value": body.value}


# ── i18n: idiomas activos, sitemap y robots ──────────────────────────────────

@app.get("/api/languages")
async def api_languages():
    """Idiomas activos para el selector del frontend."""
    return {"languages": i18n_pages.get_active_languages(), "default": i18n_pages.DEFAULT_LANG}


@app.get("/sitemap.xml")
async def sitemap(request: Request):
    base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/") or f"{request.url.scheme}://{request.url.netloc}"
    return Response(i18n_pages.build_sitemap(base), media_type="application/xml")


@app.get("/robots.txt")
async def robots(request: Request):
    base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/") or f"{request.url.scheme}://{request.url.netloc}"
    return PlainTextResponse(f"User-agent: *\nDisallow: /admin/\n\nSitemap: {base}/sitemap.xml\n")


# La web de Emili Godes vive ahora en su propio proyecto (EnricGodes/emili-godes, Cloudflare Pages).
# Los enlaces antiguos /emili-godes/* redirigen allí de forma permanente.
EMILI_GODES_URL = "https://emili.godes.org/"


@app.get("/emili-godes")
@app.get("/emili-godes/{rest:path}")
async def emili_godes_redirect(rest: str = ""):
    return RedirectResponse(EMILI_GODES_URL, status_code=301)


# Serve photos (con caché de navegador: los nombres llevan hash, ver thumbs.py)
import thumbs
thumbs.register(app, PHOTOS_DIR)
if PHOTOS_DIR.exists():
    app.mount("/photos", thumbs.CachedStaticFiles(directory=str(PHOTOS_DIR)), name="photos")

# Serve niche/registry photos. Conviven con las GEDCOM en data/photos/ (el volumen
# persistente de Railway); la ruta /cemetery_photos/ se mantiene por compatibilidad.
PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/cemetery_photos", thumbs.CachedStaticFiles(directory=str(PHOTOS_DIR)), name="cemetery_photos")

# Serve frontend
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
