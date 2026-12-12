# Subprocesos Python del contenedor (sync_catalog.py y otros scripts): fotos bajo demanda.
import os

if os.environ.get("JOBS_API_URL"):
    try:
        import lazy_photos
        lazy_photos.install()
    except Exception:  # noqa: BLE001
        pass
