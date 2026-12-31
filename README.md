# Prowlarr custom ARM64 build

Official stable Prowlarr source and binary package from the same release. The
build checks exact patch matches, keeps the native/default request interval
unless Cardigann explicitly specifies a nonnegative interval. The installed
52BT definition has an explicit local zero-delay override without modifying its
official YAML or daily updates. The build preserves
already-available public magnet URLs without exposing private links.
For 3.2.1.5871 the build also replaces YamlDotNet 18.1.1 with fixed 18.1.2
(GHSA-r5w3-c3gf-w53h). All changes remain under patches/.

Indexer failure counts no longer create or escalate a local DisabledTill.
Explicit positive provider Retry-After and configured query/grab-limit waits
are preserved without escalating on duplicate failures. A 429 without a
provider wait is returned to the caller without scheduling an automatic retry.

The workflow checks stable releases every 30 minutes; only changes to the
release or build fingerprint generate a new image. It runs a real isolated
Prowlarr process against synthetic HTTP fixtures and checks the ARM64 image
before publishing. Exact patched source is distributed with each release
under the upstream GPL-3.0 license.

The VPS installer publishes TCP port 9696 on every IPv4 address and defaults
to Prowlarr's External authentication mode at the owner's explicit request.
WARNING: without upstream authentication, the entire management interface and
its credentials are accessible to every reachable client. The addon still
uses the internal Docker network. Custom definitions remain separate from the official daily
definition updates. Runtime credentials and data are never committed.

## VPS operation

Run `sudo /bin/bash /home/ubuntu/prowlarr-custom/deployment/install.sh` from
the checked-out repository only once the matching verified release exists.
The installer keeps runtime configuration on the VPS, not in Git. Only first
installation verifies all five initial indexer registrations, live searches
(except temporary 52BT 403/429). Subsequent
updates verify startup and the local authenticated API only; user-managed
indexers, enable state, and proxy tags are not deployment prerequisites. Jackett is intentionally not stopped.
The Torrentzota watcher accepts only a valid HTTPS Torrentzota host, tests the
new settings, and restores the previous settings if replacement fails.

## Optional indexer connection rotation

For a public indexer, open its existing edit form and enable Connection rotation.
Choose at least two distinct routes in the numbered Connection route dropdowns.
Direct and existing HTTP/SOCKS proxy entries are available; unused slots are ignored.
The selected ordered proxy IDs are stored in the existing Config table, without a
schema migration. All indexers default to disabled; no preset or migration is applied.
Existing proxy definitions, listeners and normal tag-based behavior are untouched.
When rotation is enabled, normal public search requests use the chosen routes in
order, without adding requests. Retries retain their selected route and provider
rate-limit waits remain binding. Authenticated/private indexers and tagged
FlareSolverr configurations retain normal behavior; Direct requires no global proxy.
