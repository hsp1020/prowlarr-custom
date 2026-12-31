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

# Opt-in BT4G RSS routing groups, without response-triggered route switching.
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
    "using System.Collections.Generic;",
    "using System.Collections.Generic;\nusing System.Net;\nusing HttpMethod = System.Net.Http.HttpMethod;")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
    "using NzbDrone.Core.IndexerProxies.FlareSolverr;",
    "using NzbDrone.Core.IndexerProxies.FlareSolverr;\nusing NzbDrone.Core.Indexers.Definitions.Cardigann;\nusing NzbDrone.Core.IndexerProxies.Socks5;")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
    "        private readonly IIndexerProxyFactory _indexerProxyFactory;",
    "        private readonly IIndexerProxyFactory _indexerProxyFactory;\n\n        // Routing applies only to public BT4G RSS requests with explicitly\n        // configured proxy groups. No extra requests or automatic failover.\n        private static readonly object Bt4gRouteLock = new();\n        private static readonly Dictionary<int, int> Bt4gRouteCounters = new();\n        private static readonly Dictionary<int, string> Bt4gRestrictedRoute = new();\n        private static readonly Dictionary<string, (DateTime Until, HttpResponse Response)> Bt4gProviderWait = new(StringComparer.OrdinalIgnoreCase);\n\n        private sealed record Bt4gRoute(IIndexerProxy Proxy, string Name);\n        private const string DirectRoute = \"direct\";\n        private static readonly Logger Bt4gRouteLogger = LogManager.GetLogger(\"BT4GRoute\");\n\n        private static bool IsBt4gRss(HttpRequest request, ProviderDefinition definition)\n        {\n            return definition is IndexerDefinition { Privacy: IndexerPrivacy.Public }\n                && definition.Settings is CardigannSettings { DefinitionFile: \"bt4g-time\" or \"bt4g-size\" }\n                && request.Method == HttpMethod.Get\n                && string.Equals(request.Url.Path, \"/search\", StringComparison.Ordinal)\n                && request.Url.Query?.Split('&').Any(q => q == \"page=rss\") == true;\n        }\n\n        private Bt4gRoute[] ConfiguredBt4gRoutes(HttpRequest request, ProviderDefinition definition)\n        {\n            if (!IsBt4gRss(request, definition) || definition.Id <= 0 || definition.Tags.Count == 0)\n            {\n                return null;\n            }\n\n            var matching = _indexerProxyFactory.GetAvailableProviders()\n                .OfType<Socks5>()\n                .Where(proxy => definition.Tags.Intersect(proxy.Definition.Tags).Any())\n                .ToDictionary(proxy => proxy.Definition.Name, StringComparer.Ordinal);\n            if (((CardigannSettings)definition.Settings).DefinitionFile == \"bt4g-time\")\n            {\n                return matching.TryGetValue(\"BT4G Tor1\", out var tor1)\n                    ? new[] { new Bt4gRoute(null, DirectRoute), new Bt4gRoute(tor1, \"BT4G Tor1\") }\n                    : null;\n            }\n\n            if (!matching.ContainsKey(\"BT4G Tor2\") && !matching.ContainsKey(\"BT4G Tor3\"))\n            {\n                return null;\n            }\n\n            if (!matching.TryGetValue(\"BT4G Tor2\", out var tor2)\n                || !matching.TryGetValue(\"BT4G Tor3\", out var tor3))\n            {\n                throw new InvalidOperationException(\"BT4G size route group requires both configured proxies\");\n            }\n\n            return new[] { new Bt4gRoute(tor2, \"BT4G Tor2\"), new Bt4gRoute(tor3, \"BT4G Tor3\") };\n        }\n\n        private static Bt4gRoute SelectBt4gRoute(HttpRequest request, ProviderDefinition definition, Bt4gRoute[] routes)\n        {\n            lock (Bt4gRouteLock)\n            {\n                if (Bt4gProviderWait.TryGetValue(request.Url.Host, out var wait))\n                {\n                    var remaining = wait.Until - DateTime.UtcNow;\n                    if (remaining > TimeSpan.Zero)\n                    {\n                        throw new TooManyRequestsException(request, wait.Response, remaining);\n                    }\n\n                    Bt4gProviderWait.Remove(request.Url.Host);\n                }\n\n                // A rate-limited route is not replaced by a different route.\n                // The next normal request may recover on the same route.\n                if (Bt4gRestrictedRoute.TryGetValue(definition.Id, out var restricted))\n                {\n                    var route = routes.FirstOrDefault(r => r.Name == restricted);\n                    if (route != null)\n                    {\n                        return route;\n                    }\n                }\n\n                Bt4gRouteCounters.TryGetValue(definition.Id, out var next);\n                var selected = routes[next % routes.Length];\n                Bt4gRouteCounters[definition.Id] = (next + 1) % routes.Length;\n                return selected;\n            }\n        }\n\n        private static void ObserveBt4gResponse(HttpRequest request, ProviderDefinition definition, Bt4gRoute route, HttpResponse response, TimeSpan? retryAfter = null)\n        {\n            lock (Bt4gRouteLock)\n            {\n                if (response.StatusCode == HttpStatusCode.TooManyRequests)\n                {\n                    Bt4gRestrictedRoute.TryAdd(definition.Id, route.Name);\n                    var delay = retryAfter ?? new TooManyRequestsException(request, response).RetryAfter;\n                    if (delay > TimeSpan.Zero)\n                    {\n                        var until = DateTime.UtcNow + delay;\n                        if (!Bt4gProviderWait.TryGetValue(request.Url.Host, out var existing) || existing.Until < until)\n                        {\n                            Bt4gProviderWait[request.Url.Host] = (until, response);\n                        }\n                    }\n                }\n                else if (!response.HasHttpError && Bt4gRestrictedRoute.TryGetValue(definition.Id, out var restricted) && restricted == route.Name)\n                {\n                    Bt4gRestrictedRoute.Remove(definition.Id);\n                }\n            }\n        }\n\n        private async Task<HttpResponse> ExecuteBt4gRoutedAsync(HttpRequest request, ProviderDefinition definition, Bt4gRoute[] routes)\n        {\n            var route = SelectBt4gRoute(request, definition, routes);\n            request = route.Proxy == null ? request : route.Proxy.PreRequest(request);\n            Bt4gRouteLogger.Info(\"indexer={0} route={1} query={2}\", definition.Name, route.Name, request.Url.Query);\n            try\n            {\n                var response = await ExecuteAsync(request);\n                ObserveBt4gResponse(request, definition, route, response);\n                return route.Proxy == null ? response : route.Proxy.PostResponse(response);\n            }\n            catch (TooManyRequestsException ex)\n            {\n                ObserveBt4gResponse(request, definition, route, ex.Response, ex.RetryAfter);\n                throw;\n            }\n        }")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
    "        public async Task<HttpResponse> ExecuteProxiedAsync(HttpRequest request, ProviderDefinition definition)\n        {\n            var selectedProxies = GetProxies(definition);",
    "        public async Task<HttpResponse> ExecuteProxiedAsync(HttpRequest request, ProviderDefinition definition)\n        {\n            var routes = ConfiguredBt4gRoutes(request, definition);\n            if (routes != null)\n            {\n                return await ExecuteBt4gRoutedAsync(request, definition, routes);\n            }\n\n            var selectedProxies = GetProxies(definition);")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
    "        public HttpResponse ExecuteProxied(HttpRequest request, ProviderDefinition definition)\n        {\n            var selectedProxies = GetProxies(definition);",
    "        public HttpResponse ExecuteProxied(HttpRequest request, ProviderDefinition definition)\n        {\n            var routes = ConfiguredBt4gRoutes(request, definition);\n            if (routes != null)\n            {\n                return ExecuteBt4gRoutedAsync(request, definition, routes).GetAwaiter().GetResult();\n            }\n\n            var selectedProxies = GetProxies(definition);")
