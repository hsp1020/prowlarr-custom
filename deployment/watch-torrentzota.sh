#!/usr/bin/env bash
set -Eeuo pipefail
# Unlike the old script, this never runs a container updater itself.
docker logs --follow --tail 0 prowlarr 2>&1 | while IFS= read -r line; do
  if [[ "$line" =~ Try\ changing\ the\ indexer\ URL\ to\ (https://torrentzota[a-z0-9-]*\.[a-z0-9.-]+/) ]]; then
    candidate="${BASH_REMATCH[1]}"
    if [[ -n "${fix_pid:-}" ]] && kill -0 "$fix_pid" 2>/dev/null; then continue; fi
    (sleep 60; python3 /home/ubuntu/prowlarr-custom/deployment/domain.py "--hint=$candidate") </dev/null &
    fix_pid=$!
  fi
done
