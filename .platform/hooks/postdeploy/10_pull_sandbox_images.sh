#!/bin/bash
# Pre-pull code-runner images in the background so the first candidate "Run"
# doesn't eat a cold multi-hundred-MB pull. Best-effort by design.
(
  docker pull -q python:3.12-alpine || true
  docker pull -q node:20-alpine || true
  docker pull -q amazoncorretto:21-alpine || true
) >/var/log/sandbox-image-pull.log 2>&1 &
exit 0
