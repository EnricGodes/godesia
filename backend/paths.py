"""Raíz del proyecto (la que contiene data/, frontend/ y docs/).

En Railway y en local es la raíz del repo, como siempre. El Worker de Cloudflare
(cloudflare/godesia/) define GODESIA_ROOT antes de importar nada para que los
datos vivan en su disco en memoria; ver cloudflare/godesia/runtime/replica.py.
"""

import os
from pathlib import Path

ROOT = Path(os.environ.get("GODESIA_ROOT") or Path(__file__).resolve().parent.parent)
