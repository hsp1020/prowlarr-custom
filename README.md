# Prowlarr custom ARM64 build

Official stable Prowlarr source and binary package from the same release. The
build checks exact patch matches, keeps the native/default request interval
unless Cardigann explicitly specifies a nonnegative interval, and preserves
already-available public magnet URLs without exposing private links.
For 3.2.1.5871 the build also replaces YamlDotNet 18.1.1 with fixed 18.1.2
(GHSA-r5w3-c3gf-w53h). All changes remain under patches/.

The workflow checks stable releases every 30 minutes; only changes to the
release or build fingerprint generate a new image. It runs a real isolated
Prowlarr process against synthetic HTTP fixtures and checks the ARM64 image
before publishing. Exact patched source is distributed with each release
under the upstream GPL-3.0 license.

The VPS installer keeps management on localhost; the addon uses the internal
Docker network. Custom definitions remain separate from the official daily
definition updates. Runtime credentials and data are never committed.
