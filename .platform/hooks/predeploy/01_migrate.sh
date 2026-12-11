#!/usr/bin/env bash
# Run Alembic migrations on every deploy, before the new app version starts serving.
# Elastic Beanstalk runs this from the staging app dir (/var/app/staging) with
# the EB-managed env vars already loaded into our shell via /opt/elasticbeanstalk/deployment/env.
#
# If this exits non-zero, EB aborts the deploy and the previous version keeps serving —
# which is exactly what we want when a migration fails.

set -euo pipefail

LOG=/var/log/crm-api-migrate.log
exec > >(tee -a "$LOG") 2>&1

echo "[migrate] $(date -u +%FT%TZ) starting alembic upgrade head"

# Load EB env vars (DATABASE_URL, JWT_SECRET_KEY, …) into this shell.
if [ -f /opt/elasticbeanstalk/deployment/env ]; then
  set -a
  # shellcheck disable=SC1091
  source /opt/elasticbeanstalk/deployment/env
  set +a
fi

cd /var/app/staging

# Use the venv that EB built during the install phase.
PY=/var/app/venv/*/bin/python
ALEMBIC=/var/app/venv/*/bin/alembic

# Glob expands to the actual paths.
$ALEMBIC upgrade head

echo "[migrate] $(date -u +%FT%TZ) alembic upgrade head completed"
