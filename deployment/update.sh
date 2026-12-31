#!/usr/bin/env bash
# Run as root on the VPS. Keep the old service and config on any failure.
set -Eeuo pipefail
umask 077
ROOT=/home/ubuntu/prowlarr
REPO=/home/ubuntu/prowlarr-custom
CONFIG="$ROOT/config"
mkdir -p "$ROOT" "$CONFIG"
exec 9>"$ROOT/update.lock"
flock -w 120 9 || exit 0
cd "$REPO"
git fetch -q --depth 1 origin main
git checkout -q --detach FETCH_HEAD
fingerprint="$(git ls-files -z patches deployment/build.sh deployment/smoke.py Dockerfile .github/workflows/build.yml | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)"
definitions_hash="$(sha256sum definitions/*.yml | sha256sum | cut -d' ' -f1)"
tmp="$(mktemp -d "$ROOT/update.XXXXXXXX")"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --retry 2 --max-time 20 https://api.github.com/repos/hsp1020/prowlarr-custom/releases/latest -o "$tmp/release.json"
release="$(python3 - "$tmp/release.json" "$fingerprint" <<'PY'
import json,re,sys
d=json.load(open(sys.argv[1])); tag=d["tag_name"]
assert not d["draft"] and not d["prerelease"]
assert re.fullmatch(r"v\d+\.\d+\.\d+\.\d+-custom-"+sys.argv[2],tag), "Latest verified image does not yet contain the current patch"
print(tag)
PY
)"
image="ghcr.io/hsp1020/prowlarr-custom:$release"
if ! docker image inspect "$image" >/dev/null 2>&1; then
  if ! docker pull "$image"; then
    # GHCR may initially be private even for a public repo. Use the
    # immutable verified release archive, without storing a token.
    python3 - "$tmp/release.json" > "$tmp/urls" <<'PY'
import json,sys
d=json.load(open(sys.argv[1])); assets={a["name"]:a["browser_download_url"] for a in d["assets"]}
for name in ("prowlarr-arm64.tar.gz","prowlarr-arm64.tar.gz.sha256"): print(assets[name])
PY
    mapfile -t urls < "$tmp/urls"
    curl -fsSL --retry 2 --max-time 300 "${urls[0]}" -o "$tmp/prowlarr-arm64.tar.gz"
    curl -fsSL --retry 2 --max-time 20 "${urls[1]}" -o "$tmp/prowlarr-arm64.tar.gz.sha256"
    (cd "$tmp" && sha256sum -c prowlarr-arm64.tar.gz.sha256)
    gzip -dc "$tmp/prowlarr-arm64.tar.gz" | docker load
  fi
fi
[[ "$(docker image inspect "$image" --format '{{.Architecture}}')" == arm64 ]]
current="$(docker inspect prowlarr -f '{{.Config.Image}}' 2>/dev/null || true)"
current_bind="$(docker inspect prowlarr -f '{{with index .HostConfig.PortBindings "9696/tcp"}}{{(index . 0).HostIp}}{{end}}' 2>/dev/null || true)"
public_bind=0.0.0.0
if [[ "$current_bind" == "$public_bind" && "$current" == "$image" && "$(cat "$ROOT/definitions-sha" 2>/dev/null || true)" == "$definitions_hash" ]] && [[ "$(docker inspect prowlarr -f '{{.State.Running}}')" == true ]]; then
  python3 deployment/configure.py
  exit 0
fi
backup=""
previous=""
first=false
if [[ -n "$current" ]]; then
  previous="prowlarr-previous-$(date +%s)"
  docker stop --time 30 prowlarr >/dev/null
  backup="$ROOT/config-backup-$(date +%Y%m%d%H%M%S).tar.gz"
  if ! tar -czf "$backup" -C "$ROOT" config; then docker start prowlarr; exit 1; fi
  if ! docker rename prowlarr "$previous"; then docker start prowlarr; exit 1; fi
else
  first=true
  [[ ! -e "$CONFIG/prowlarr.db" ]] || { echo "Unexpected existing config without container"; exit 1; }
fi
rollback() {
  echo "Prowlarr candidate failed; restoring previous instance"
  docker rm -f prowlarr >/dev/null 2>&1 || true
  if [[ -n "$previous" ]]; then
    mv "$CONFIG" "$ROOT/config-failed-$(date +%s)"
    tar -xzf "$backup" -C "$ROOT"
    docker rename "$previous" prowlarr
    docker start prowlarr
  elif [[ -e "$CONFIG" ]]; then
    mv "$CONFIG" "$ROOT/config-failed-$(date +%s)"
  fi
}
trap 'rc=$?; trap - ERR; rollback; exit "$rc"' ERR
mkdir -p "$CONFIG/Definitions/Custom"
for file in definitions/*.yml; do
  install -o 1001 -g 1001 -m 644 "$file" "$CONFIG/Definitions/Custom/$(basename "$file")"
done
# Preserve the runtime URL across custom definitions/image refreshes.
if [[ -s "$ROOT/torrentzota-current-url" ]]; then
  python3 - "$CONFIG/Definitions/Custom/personal-torrentzota.yml" "$ROOT/torrentzota-current-url" <<'PYCODE'
import re,sys
from pathlib import Path
path=Path(sys.argv[1]); url=Path(sys.argv[2]).read_text().strip()
assert re.fullmatch(r"https://torrentzota[a-z0-9-]*(?:\.[a-z0-9-]+)+/",url)
s,n=re.subn(r"(?m)^(links:[ \t]*\n[ \t]*-[ \t]*)(https?://[^\s#]+)",lambda m:m[1]+url,path.read_text())
assert n==1
path.write_text(s)
PYCODE
fi
if [[ ! -f "$CONFIG/config.xml" ]]; then
  python3 - "$CONFIG/config.xml" <<'PY'
import secrets,sys,xml.etree.ElementTree as ET
root=ET.Element("Config")
for k,v in {"BindAddress":"*","Port":"9696","ApiKey":secrets.token_hex(16),"AuthenticationMethod":"External","AuthenticationRequired":"Enabled","LaunchBrowser":"False","LogLevel":"info","UpdateMechanism":"Docker"}.items():
    ET.SubElement(root,k).text=v
ET.ElementTree(root).write(sys.argv[1],encoding="utf-8")
PY
elif [[ "$current_bind" != "$public_bind" ]]; then
  # Explicit opt-in to public unauthenticated UI by the installation owner.
  # This migration runs only when changing the published binding; preserve
  # subsequent administrator changes across routine upgrades.
  python3 - "$CONFIG/config.xml" <<'PY'
import sys,xml.etree.ElementTree as ET
path=sys.argv[1]; tree=ET.parse(path); root=tree.getroot()
for tag,value in {"AuthenticationMethod":"External","AuthenticationRequired":"Enabled"}.items():
    node=root.find(tag)
    if node is None: node=ET.SubElement(root,tag)
    node.text=value
tree.write(path,encoding="utf-8")
PY
fi
chown -R 1001:1001 "$CONFIG"
chmod 600 "$CONFIG/config.xml"
docker run -d --name prowlarr --restart unless-stopped --network traefik_default -p "$public_bind:9696:9696" \
  -e TZ=Asia/Seoul -v "$CONFIG:/config" "$image" >/dev/null
docker network connect bridge prowlarr
if [[ "$first" == true ]]; then
  # Validate Tor only when bootstrapping the initial indexer configuration.
  docker exec prowlarr bash -c 'timeout 5 bash -c "exec 3<>/dev/tcp/172.17.0.1/9050"'
  python3 deployment/configure.py --setup --live
else
  python3 deployment/configure.py
  # One-time non-gating recovery for the known pre-patch BT4G incident.
  python3 deployment/configure.py --recover-bt4g-incident || echo "BT4G recovery check unavailable; normal deployment retained"
fi
# One-time route-group setup after the new image is available.
if [[ ! -e "$ROOT/bt4g-route-groups-v1" ]]; then
  bash deployment/tor-route-setup.sh
  python3 deployment/configure.py --configure-bt4g-routes
fi
printf '%s\n' "$definitions_hash" > "$ROOT/definitions-sha"
trap - ERR
if [[ -n "$previous" ]]; then
  docker rm "$previous" # configuration archive and old image remain
fi
echo "Prowlarr ready: $release"
