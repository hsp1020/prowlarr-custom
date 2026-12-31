#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
tag="${1:?Release tag}"
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]
version="${tag#v}"
case "$(uname -m)" in aarch64) arch=arm64;; x86_64) arch=x64;; *) exit 2;; esac
[[ -d upstream/.git ]]
[[ "$(git -C upstream describe --tags --exact-match)" == "$tag" ]]
export NUGET_PACKAGES="${NUGET_PACKAGES:-$HOME/.nuget/packages}"
python3 patches/patch-upstream.py upstream
# Native architecture and the official SDK/assembly version, no UI rebuild.
(
  cd upstream
  dotnet build src/Prowlarr.Api.V1/Prowlarr.Api.V1.csproj -c Release -m:1 \
    -p:AssemblyVersion="$version" -p:AssemblyConfiguration=master \
    -p:RuntimeIdentifiers="linux-$arch" -p:EnableAnalyzers=false -p:ContinuousIntegrationBuild=true
)
mkdir -p dist
python3 - "$tag" "$arch" <<'PY'
import hashlib,json,sys,urllib.request
from pathlib import Path
tag,arch=sys.argv[1:]
base=f"https://api.github.com/repos/Prowlarr/Prowlarr/releases/tags/{tag}"
with urllib.request.urlopen(base) as r: release=json.load(r)
name=f"Prowlarr.master.{tag[1:]}.linux-core-{arch}.tar.gz"
asset=next(x for x in release["assets"] if x["name"]==name)
assert asset["digest"].startswith("sha256:")
archive=Path("dist/official.tar.gz")
with urllib.request.urlopen(asset["browser_download_url"], timeout=120) as r, archive.open("wb") as f:
    import shutil;shutil.copyfileobj(r,f)
with archive.open("rb") as f: actual=hashlib.file_digest(f,"sha256").hexdigest()
assert actual==asset["digest"].split(":")[1], "upstream package digest mismatch"
PY
tar -xzf dist/official.tar.gz -C dist --no-same-owner
python3 patches/overlay.py upstream dist/Prowlarr "$NUGET_PACKAGES"
rm dist/official.tar.gz
python3 deployment/smoke.py dist/Prowlarr/Prowlarr
