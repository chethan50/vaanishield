#!/bin/sh
# VaaniShield web UI (Streamlit). VAANISHIELD_API_BASE must be the API's HTTPS address.
set -eu

case "${VAANISHIELD_API_BASE:-}" in
  https://*) ;;
  *) echo "VAANISHIELD_API_BASE must be the API's https:// address (session cookies are Secure)." >&2; exit 1 ;;
esac

exec streamlit run frontend/app.py \
  --server.port "${PORT:-8501}" \
  --server.address 0.0.0.0 \
  --server.headless true \
  --server.fileWatcherType none \
  --server.runOnSave false \
  --server.enableXsrfProtection true \
  --server.maxUploadSize 10 \
  --client.showErrorDetails type \
  --browser.gatherUsageStats false
