#!/usr/bin/env bash
# Install OS shared libs that headless Chromium (Playwright) needs.
# Idempotent: skips entirely if all packages are already present, so this
# runs ~instantly on every deploy after the first.
#
# Replaces a previous .ebextensions yum block whose `yum makecache` step
# occasionally hung for >10 min and aborted deploys.
set -euo pipefail

LOG=/var/log/crm-api-chromium-deps.log
exec > >(tee -a "$LOG") 2>&1

PKGS=(
  nss nspr atk at-spi2-atk cups-libs libdrm libxkbcommon
  libXcomposite libXdamage libXfixes libXrandr mesa-libgbm
  pango cairo alsa-lib fontconfig freetype liberation-fonts
)

# Quick check: if every package is already installed, skip yum entirely.
missing=()
for p in "${PKGS[@]}"; do
  if ! rpm -q "$p" >/dev/null 2>&1; then
    missing+=("$p")
  fi
done

if [ "${#missing[@]}" -eq 0 ]; then
  echo "[chromium-deps] $(date -u +%FT%TZ) all packages already installed, skipping"
  exit 0
fi

echo "[chromium-deps] $(date -u +%FT%TZ) installing missing: ${missing[*]}"

# Bound the install with a timeout so a stuck dnf mirror cannot hang the deploy.
# --skip-broken keeps going if any single package can't be resolved.
timeout 300 dnf install -y --skip-broken "${missing[@]}"

echo "[chromium-deps] $(date -u +%FT%TZ) install complete"
