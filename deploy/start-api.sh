#!/bin/sh
# VaaniShield API. Needs the persistent disk mounted at the folder of
# VAANISHIELD_DEMO_DB_PATH (default /var/data).
set -eu

DB="${VAANISHIELD_DEMO_DB_PATH:-/var/data/vaanishield.db}"
mkdir -p "$(dirname "$DB")" "${VAANISHIELD_DOCUMENT_ROOT:-/var/data/kyc_documents}"

# First boot on an empty disk creates the synthetic demo bank; later boots only
# run idempotent top-ups (existing customers, tickets and Voice IDs are kept).
python -m services.seed_data --rich
python -m scripts.add_current_month_activity --db "$DB"

# One worker on purpose: SQLite, spoken-reply audio and rate limits live in
# this process. Scale up the instance size, not the worker count.
# --no-proxy-headers: uvicorn would otherwise take the client address from the
# client-written left end of X-Forwarded-For; the rate limiter reads the
# proxy-added entry itself (VAANISHIELD_TRUSTED_PROXY_HOPS).
exec uvicorn backend.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --workers 1 \
  --no-proxy-headers \
  --timeout-keep-alive 75 \
  --no-server-header
