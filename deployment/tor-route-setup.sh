#!/usr/bin/env bash
# Add two internal SOCKS listeners to the existing daemon; do not rotate exits.
set -Eeuo pipefail
[[ $EUID == 0 ]] || exit 1
conf=/etc/tor/torrc
root=/home/ubuntu/prowlarr
[[ -f "$conf" ]]
mkdir -p "$root"
has_listener() {
  ss -lntp | grep -F "172.17.0.1:$1 " | grep -q '"tor"'
}
has_listener 9050 || { echo "Existing Tor SOCKS listener not found"; exit 1; }
if has_listener 9052 && has_listener 9053; then
  echo "Internal Tor SOCKS listeners ready"
  exit 0
fi
for p in 9052 9053; do
  if ss -lntH | awk '{print $4}' | grep -Eq ":$p$"; then
    echo "Port $p already in use; refusing to change it"; exit 1
  fi
done
backup="$root/torrc-before-bt4g-routes"
[[ ! -e "$backup" ]] || { echo "Existing Tor backup requires review"; exit 1; }
umask 077
cp -p "$conf" "$backup"
tmp="$(mktemp /etc/tor/torrc.bt4g.XXXXXXXX)"
trap 'rm -f "$tmp"' EXIT
cat "$conf" > "$tmp"
printf '\n# Begin Prowlarr internal SOCKS routes\nSocksPort 172.17.0.1:9052\nSocksPort 172.17.0.1:9053\n# End Prowlarr internal SOCKS routes\n' >> "$tmp"
tor --verify-config -f "$tmp"
cat "$tmp" > "$conf"
if systemctl reload tor@default.service; then
  for i in {1..20}; do
    if has_listener 9050 && has_listener 9052 && has_listener 9053; then
      echo "Tor SOCKS 9050/9052/9053 ready"
      exit 0
    fi
    sleep 1
  done
fi
cat "$backup" > "$conf"
systemctl reload tor@default.service || true
echo "Tor listener reload failed; original configuration restored"
exit 1
