#!/usr/bin/env bash
# Copia variables de Railway (servicio godesia) a secretos de un Worker de Cloudflare
# sin que el valor se vea en pantalla: va de `railway` a `wrangler` por una tubería.
#
# Uso:   scripts/copy_railway_secret.sh <worker> <VARIABLE> [VARIABLE...]
# Ej.:   scripts/copy_railway_secret.sh godesia-guard RESEND_FROM
#        scripts/copy_railway_secret.sh godesia GEMINI_API_KEY RESEND_API_KEY RESEND_FROM
#
# Requisitos: `railway login` y `railway link` (proyecto empathetic-warmth),
#             `npx wrangler login` en la cuenta de Cloudflare.
set -euo pipefail

if [ $# -lt 2 ]; then
  echo "Uso: $0 <worker> <VARIABLE> [VARIABLE...]" >&2
  exit 1
fi
WORKER="$1"; shift
export WRANGLER_HIDE_BANNER=true

for VAR in "$@"; do
  # --kv imprime NOMBRE=valor; nos quedamos con el valor de esa variable.
  VALUE_LEN=$(railway variables --service godesia --kv | grep -m1 "^${VAR}=" | cut -d= -f2- | tr -d '\n' | wc -c | tr -d ' ')
  if [ "$VALUE_LEN" = "0" ]; then
    echo "✗ ${VAR}: no existe o está vacía en Railway; no se copia." >&2
    continue
  fi
  railway variables --service godesia --kv | grep -m1 "^${VAR}=" | cut -d= -f2- | tr -d '\n' \
    | npx wrangler@4 secret put "$VAR" --name "$WORKER" >/dev/null
  echo "✓ ${VAR} → ${WORKER} (${VALUE_LEN} caracteres)"
done
