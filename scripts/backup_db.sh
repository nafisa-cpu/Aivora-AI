#!/usr/bin/env bash
set -euo pipefail

# Production PostgreSQL + Uploads Backup Script
STAMP=$(date +%Y%m%d_%H%M%S)
BACKUP_DIR="${BACKUP_DIR:-./backups/aivora_backup_${STAMP}}"
UPLOAD_DIR="${UPLOAD_DIR:-/var/lib/aivora/uploads}"

mkdir -p "${BACKUP_DIR}"

if [[ -n "${DATABASE_URL:-}" ]]; then
  # Strip sqlalchemy driver suffix (+psycopg) for pg_dump
  PG_URL="${DATABASE_URL/postgresql+psycopg:/postgresql:}"
  pg_dump "${PG_URL}" --format=custom --file="${BACKUP_DIR}/aivora.dump"
  echo "[OK] PostgreSQL backup written to ${BACKUP_DIR}/aivora.dump"
else
  echo "[ERROR] DATABASE_URL is not set." >&2
  exit 1
fi

if [[ -d "${UPLOAD_DIR}" ]]; then
  tar -czf "${BACKUP_DIR}/uploads.tar.gz" -C "${UPLOAD_DIR}" .
  echo "[OK] Uploads archive written to ${BACKUP_DIR}/uploads.tar.gz"
fi
