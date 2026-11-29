#!/usr/bin/env bash
set -Eeuo pipefail

# Start removing unused Docker resources at 70% filesystem usage. Keep recent
# images available for rollback. If the disk remains at 80% after pruning,
# emit an error to the systemd journal.
CLEANUP_AT_PERCENT=70
ALERT_AT_PERCENT=80
MIN_UNUSED_AGE=168h
LOCK_FILE=/run/lock/nhp-docker-disk-guard.lock

exec 9>"$LOCK_FILE"
flock -n 9 || exit 0

log() {
  local level="$1"
  shift
  local message="$(date -Is) $*"
  printf '%s\n' "$message"
  logger -t nhp-docker-disk-guard -p "$level" -- "$message"
}

usage_percent() {
  df -P / | awk 'NR == 2 { gsub(/%/, "", $5); print $5 }'
}

available_human() {
  df -hP / | awk 'NR == 2 { print $4 }'
}

usage="$(usage_percent)"
available="$(available_human)"
log user.info "Disk check: / is ${usage}% used; ${available} free."

if (( usage < CLEANUP_AT_PERCENT )); then
  exit 0
fi

if ! docker info >/dev/null 2>&1; then
  log daemon.err "Disk usage reached ${usage}% but Docker is unavailable; automatic cleanup was skipped."
  exit 1
fi

log user.warning "Disk usage reached ${usage}%; pruning unused Docker resources older than ${MIN_UNUSED_AGE}. Volumes are excluded."
docker system prune --all --force --filter "until=${MIN_UNUSED_AGE}"

usage="$(usage_percent)"
available="$(available_human)"
log user.info "After Docker cleanup: / is ${usage}% used; ${available} free."

if (( usage >= ALERT_AT_PERCENT )); then
  log daemon.err "Disk remains at ${usage}% after safe Docker cleanup. Check non-Docker files and persistent volumes."
fi
