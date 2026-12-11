#!/usr/bin/env bash
# Install the Chromium browser binary for Playwright (HTML->PDF rendering).
# Runs postdeploy so the venv at /var/app/venv/*/bin/playwright exists.
# Idempotent: Playwright skips download if the matching version is cached.
set -euo pipefail

LOG=/var/log/crm-api-playwright.log
exec > >(tee -a "$LOG") 2>&1

echo "[playwright] $(date -u +%FT%TZ) starting chromium install"

# Resolve the venv playwright binary now (predeploy timing was fragile because
# the venv may not have been built yet).
PLAYWRIGHT=$(ls /var/app/venv/*/bin/playwright 2>/dev/null | head -1 || true)
if [ -z "${PLAYWRIGHT}" ] || [ ! -x "${PLAYWRIGHT}" ]; then
  echo "[playwright] no playwright binary found under /var/app/venv/*/bin — skipping"
  exit 0
fi

HOME_DIR=/home/webapp
CACHE_DIR="$HOME_DIR/.cache/ms-playwright"
mkdir -p "$CACHE_DIR"
chown -R webapp:webapp "$HOME_DIR/.cache"

# Fire-and-forget: launch the (slow, network-bound) Chromium download as an
# INDEPENDENT transient systemd unit so it can never block or fail the EB deploy
# command. Previously this ran inline and routinely exceeded the 600s EB command
# timeout (exit 124), which failed every deploy AND every instance self-startup
# and took the whole single-instance environment down. The API serves fine
# without Chromium — only the HTML->PDF feature needs it — so we detach the
# install and let the deploy finish immediately. Never fail the deploy here.
if systemd-run \
      --unit=crm-playwright-install --collect \
      --property=Type=oneshot --property=TimeoutStartSec=1800 \
      /usr/bin/sudo -n -u webapp \
        env PLAYWRIGHT_BROWSERS_PATH="$CACHE_DIR" "$PLAYWRIGHT" install chromium; then
  echo "[playwright] $(date -u +%FT%TZ) chromium install detached via systemd-run (unit crm-playwright-install)"
else
  echo "[playwright] $(date -u +%FT%TZ) WARN: could not schedule detached install ($?); continuing without failing deploy"
fi

exit 0
