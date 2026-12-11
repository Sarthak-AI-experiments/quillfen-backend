#!/usr/bin/env bash
# Run Redis + Celery worker + beat on this single-instance environment.
#
# The app's scheduled jobs (email-outbox drain, timesheet reminders/digests,
# cadences, leave nudges) run on Celery beat, and until this hook existed no
# worker ran anywhere in production. The environment is SingleInstance
# (min=max=1), so exactly one beat runs — no duplicate-schedule risk. Queue
# volume is tiny, so a local Redis broker on the same box is sufficient
# (config defaults already point at redis://localhost:6379).
#
# Idempotent: safe to re-run on every deploy; units are rewritten and
# restarted so they always run the freshly deployed code.

set -euo pipefail

LOG=/var/log/crm-api-celery-setup.log
exec > >(tee -a "$LOG") 2>&1

echo "[celery] $(date -u +%FT%TZ) configuring redis + celery services"

# 1. Broker. With CELERY_BROKER_URL pointing at a shared Redis (ElastiCache),
#    nothing runs locally and the environment can scale. Without it (a single
#    box, or local dev) the old local redis6 stays as the fallback.
BROKER=$(grep -E '^CELERY_BROKER_URL=' /opt/elasticbeanstalk/deployment/env 2>/dev/null | cut -d= -f2- | tr -d '"' || true)
if [ -n "$BROKER" ] && ! echo "$BROKER" | grep -qE 'localhost|127\.0\.0\.1'; then
  echo "[celery] shared broker configured ($BROKER) — local redis not needed"
  systemctl disable --now redis6 >/dev/null 2>&1 || true
  AFTER="network.target"
else
  if ! systemctl is-enabled redis6 >/dev/null 2>&1; then
    dnf install -y redis6
    systemctl enable redis6
  fi
  systemctl is-active redis6 >/dev/null 2>&1 || systemctl start redis6
  AFTER="network.target redis6.service"
fi
PYTHON=$(ls /var/app/venv/*/bin/python | head -1)

# 2. Resolve the EB-built venv's celery binary (glob -> concrete path).
CELERY=$(ls /var/app/venv/*/bin/celery | head -1)

# 3. Systemd units. EnvironmentFile hands them the same EB-managed env vars
#    (DATABASE_URL, SES_*, ...) the web process gets; systemd reads it as
#    root before dropping to the webapp user.
cat > /etc/systemd/system/crm-celery-worker.service <<UNIT
[Unit]
Description=CRM Celery worker
After=${AFTER}

[Service]
Type=simple
User=webapp
Group=webapp
WorkingDirectory=/var/app/current
EnvironmentFile=/opt/elasticbeanstalk/deployment/env
ExecStart=${CELERY} -A app.celery_app.celery_app worker -l info --concurrency 2
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/crm-celery-beat.service <<UNIT
[Unit]
Description=CRM Celery beat (leader-locked — one scheduler across all instances)
After=${AFTER}

[Service]
Type=simple
User=webapp
Group=webapp
WorkingDirectory=/var/app/current
EnvironmentFile=/opt/elasticbeanstalk/deployment/env
ExecStart=${PYTHON} scripts/beat_leader.py ${CELERY}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable crm-celery-worker crm-celery-beat
systemctl restart crm-celery-worker crm-celery-beat

echo "[celery] $(date -u +%FT%TZ) worker+beat (re)started"
