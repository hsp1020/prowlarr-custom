#!/usr/bin/env python3
"""Fail closed when the upstream contract changes; never patch unrelated providers."""
from pathlib import Path
import sys

root = Path(sys.argv[1])
def replace(path, old, new):
    file = root / path
    text = file.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise SystemExit(f"Upstream changed: {path}; expected one exact match")
    file.write_text(text.replace(old, new), encoding="utf-8")

replace("src/NzbDrone.Core/Indexers/Definitions/Cardigann/Cardigann.cs",
        "definition.RequestDelay.HasValue && definition.RequestDelay.Value > base.RateLimit.TotalSeconds",
        "definition.RequestDelay.HasValue && definition.RequestDelay.Value >= 0 && double.IsFinite(definition.RequestDelay.Value)")
# The user's existing 52BT setting is explicitly zero; retain the official
# definition/update path and override its local request interval only.
replace("src/NzbDrone.Core/Indexers/Definitions/Cardigann/Cardigann.cs",
        "var definition = _definitionService.GetCachedDefinition(Settings.DefinitionFile);\n\n                if (definition.RequestDelay.HasValue",
        """var definition = _definitionService.GetCachedDefinition(Settings.DefinitionFile);

                if (string.Equals(Settings.DefinitionFile, "52bt", StringComparison.OrdinalIgnoreCase))
                {
                    return TimeSpan.Zero;
                }

                if (definition.RequestDelay.HasValue""")
# Keep already-available public magnet links as-is. Do not alter private or
# semi-private links, protected HTTP downloads, or provider-side limits.
replace("src/Prowlarr.Api.V1/Indexers/NewznabController.cs",
        "result.DownloadUrl = result.DownloadUrl.IsNotNullOrWhiteSpace() ? _downloadMappingService.ConvertToProxyLink(new Uri(result.DownloadUrl), request.server, indexerDef.Id, result.Title).AbsoluteUri : null;",
        """result.DownloadUrl = result.DownloadUrl.IsNotNullOrWhiteSpace()
                            ? result.IndexerPrivacy == IndexerPrivacy.Public && new Uri(result.DownloadUrl).Scheme == "magnet"
                                ? result.DownloadUrl
                                : _downloadMappingService.ConvertToProxyLink(new Uri(result.DownloadUrl), request.server, indexerDef.Id, result.Title).AbsoluteUri
                            : null;""")
replace("src/Prowlarr.Api.V1/Indexers/NewznabController.cs",
        "((TorrentInfo)result).MagnetUrl = ((TorrentInfo)result).MagnetUrl.IsNotNullOrWhiteSpace() ? _downloadMappingService.ConvertToProxyLink(new Uri(((TorrentInfo)result).MagnetUrl), request.server, indexerDef.Id, result.Title).AbsoluteUri : null;",
        """var magnet = ((TorrentInfo)result).MagnetUrl;
                            ((TorrentInfo)result).MagnetUrl = magnet.IsNotNullOrWhiteSpace()
                                ? result.IndexerPrivacy == IndexerPrivacy.Public && new Uri(magnet).Scheme == "magnet"
                                    ? magnet
                                    : _downloadMappingService.ConvertToProxyLink(new Uri(magnet), request.server, indexerDef.Id, result.Title).AbsoluteUri
                                : null;""")
replace("src/NzbDrone.Core/IndexerSearch/NewznabResults.cs",
        'GetNabElement("infohash", RemoveInvalidXMLChars(t.InfoHash), protocol),',
        '''GetNabElement("infohash", RemoveInvalidXMLChars(t.InfoHash), protocol),
                            r.IndexerPrivacy == IndexerPrivacy.Public && t.MagnetUrl != null && t.MagnetUrl.StartsWith("magnet:", StringComparison.OrdinalIgnoreCase)
                                ? GetNabElement("magneturl", t.MagnetUrl, protocol) : null,''')

# Stable 3.2.1 still includes a high-severity recursive YAML-node DoS.
# Upgrade just that dependency when the exact vulnerable pin is present.
core_project = root / "src/NzbDrone.Core/Prowlarr.Core.csproj"
if 'Include="YamlDotNet" Version="18.1.1"' in core_project.read_text():
    replace("src/NzbDrone.Core/Prowlarr.Core.csproj",
            'Include="YamlDotNet" Version="18.1.1"',
            'Include="YamlDotNet" Version="18.1.2"')

# No artificial indexer disable/escalation on local failures. A positive
# explicit wait (provider Retry-After or configured query/grab quota) remains
# binding. Record the failure without turning concurrent requests into
# progressively longer local backoffs.
replace("src/NzbDrone.Core/Indexers/IndexerStatusService.cs",
        "using NzbDrone.Core.ThingiProvider.Status;",
        "using NzbDrone.Core.ThingiProvider.Status;\nusing NzbDrone.Core.ThingiProvider.Events;")
replace("src/NzbDrone.Core/Indexers/IndexerStatusService.cs",
        "        public ReleaseInfo GetLastRssSyncReleaseInfo(int indexerId)",
        """        public override void RecordFailure(int providerId, TimeSpan minimumBackOff = default(TimeSpan))
        {
            if (providerId <= 0)
            {
                return;
            }

            lock (_syncRoot)
            {
                var status = GetProviderStatus(providerId);
                var now = DateTime.UtcNow;
                status.InitialFailure = status.EscalationLevel == 0 ? now : status.InitialFailure ?? now;
                status.MostRecentFailure = now;
                status.EscalationLevel = 1;

                // Preserve an existing explicit wait. Never invent or
                // escalate a cooldown based only on local failure counts.
                if (status.DisabledTill <= now)
                {
                    status.DisabledTill = null;
                }

                if (minimumBackOff > TimeSpan.Zero)
                {
                    var until = now + minimumBackOff;
                    if (!status.DisabledTill.HasValue || status.DisabledTill.Value < until)
                    {
                        status.DisabledTill = until;
                    }
                }

                _providerStatusRepository.Upsert(status);
                _eventAggregator.PublishEvent(new ProviderStatusChangedEvent<IIndexer>(providerId, status));
            }
        }

        public override void RecordConnectionFailure(int providerId)
        {
            RecordFailure(providerId);
        }

        public ReleaseInfo GetLastRssSyncReleaseInfo(int indexerId)""")
replace("src/NzbDrone.Core/Indexers/HttpIndexerBase.cs",
        "var retryTime = ex.RetryAfter != TimeSpan.Zero ? ex.RetryAfter : minimumBackoff;",
        "var retryTime = ex.RetryAfter > TimeSpan.Zero ? ex.RetryAfter : TimeSpan.Zero;")
replace("src/NzbDrone.Core/Indexers/HttpIndexerBase.cs",
        '_logger.Warn(ex, "Request Limit reached for {0}. Disabled for {1}", this, retryTime);',
        '_logger.Warn(ex, "Request Limit reached for {0}. Provider retry wait: {1}", this, retryTime);')
