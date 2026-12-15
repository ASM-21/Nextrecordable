#!/usr/bin/env bash
# Restart the app when Docker marks it unhealthy, and warn when the disk is filling.
#
# `restart: unless-stopped` restarts a container that exits, but not one that is
# running and failing its health check (hung, or out of file handles). Run this
# from cron every five minutes on the host:
#   */5 * * * * /home/ubuntu/nextrecordable/deploy/healthwatch.sh
# It writes to syslog under the tag nextrecordable-healthwatch:
#   journalctl -t nextrecordable-healthwatch
set -euo pipefail

cd "$(dirname "$0")"
TAG=nextrecordable-healthwatch
DISK_WARN_PERCENT=${DISK_WARN_PERCENT:-85}

container=$(docker compose ps -q app 2>/dev/null || true)
if [ -z "$container" ]; then
  logger -t "$TAG" "app container is not running; starting it"
  docker compose --env-file .env up -d app
  exit 0
fi

status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$container")
if [ "$status" = "unhealthy" ]; then
  logger -t "$TAG" "app is unhealthy; restarting it"
  docker compose restart app
fi

used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
if [ "${used:-0}" -ge "$DISK_WARN_PERCENT" ]; then
  logger -t "$TAG" "root disk is ${used}% full (warn at ${DISK_WARN_PERCENT}%)"
fi
