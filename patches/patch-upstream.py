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


# Optional per-indexer connection routing in the existing Config table.
# No DB schema change, no indexer-name checks, and all indexers default OFF.
replace("src/NzbDrone.Core/Configuration/IConfigService.cs",
        "        // Indexers\n",
        "        // Indexers\n        string GetIndexerConnectionRoutes(int id);\n        void SetIndexerConnectionRoutes(int id, string routes);\n")
replace("src/NzbDrone.Core/Configuration/ConfigService.cs",
        "        private string GetValue(string key)",
        """        public string GetIndexerConnectionRoutes(int id)
        {
            return id > 0 ? GetValue($"custom.indexer.routes.{id}", string.Empty) : string.Empty;
        }

        public void SetIndexerConnectionRoutes(int id, string routes)
        {
            if (id > 0)
            {
                SetValue($"custom.indexer.routes.{id}", routes ?? string.Empty);
            }
        }

        private string GetValue(string key)""")
replace("src/NzbDrone.Core/Indexers/IndexerDefinition.cs",
        "        public List<SettingsField> ExtraFields",
        "        public string ConnectionRoutes { get; set; }\n\n        public List<SettingsField> ExtraFields")
replace("src/NzbDrone.Core/Datastore/TableMapping.cs",
        "                  .Ignore(i => i.Capabilities)\n",
        "                  .Ignore(i => i.Capabilities)\n                  .Ignore(i => i.ConnectionRoutes)\n")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "using NzbDrone.Core.Datastore;",
        "using NzbDrone.Core.Datastore;\nusing NzbDrone.Core.Configuration;")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "        private readonly Logger _logger;",
        "        private readonly Logger _logger;\n        private readonly IConfigService _routeConfig;")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "                              Logger logger)\n",
        "                              Logger logger,\n                              IConfigService routeConfig)\n")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "            _logger = logger;",
        "            _logger = logger;\n            _routeConfig = routeConfig;")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "            foreach (var definition in definitions)\n            {",
        "            foreach (var definition in definitions)\n            {\n                definition.ConnectionRoutes = _routeConfig.GetIndexerConnectionRoutes(definition.Id);")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "            var definition = base.Get(id);",
        "            var definition = base.Get(id);\n            definition.ConnectionRoutes = _routeConfig.GetIndexerConnectionRoutes(id);")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "            return base.Create(definition);",
        """            var result = base.Create(definition);
            if (!string.IsNullOrEmpty(definition.ConnectionRoutes))
            {
                _routeConfig.SetIndexerConnectionRoutes(result.Id, definition.ConnectionRoutes);
            }

            return result;""")
replace("src/NzbDrone.Core/Indexers/IndexerFactory.cs",
        "            base.Update(definition);",
        """            base.Update(definition);
            if (definition.ConnectionRoutes != null)
            {
                _routeConfig.SetIndexerConnectionRoutes(definition.Id, definition.ConnectionRoutes);
            }""")

# The native provider form already renders arbitrary checkbox/select schema fields.
# Persist stable proxy IDs and order, not names or tag combinations.
replace("src/Prowlarr.Api.V1/Indexers/IndexerResource.cs",
        "using NzbDrone.Common.Extensions;",
        "using NzbDrone.Common.Extensions;\nusing NzbDrone.Core.Configuration;\nusing NzbDrone.Core.IndexerProxies;\nusing FluentValidation;\nusing FluentValidation.Results;")
replace("src/Prowlarr.Api.V1/Indexers/IndexerResource.cs",
        "        public IndexerResourceMapper(IIndexerDefinitionUpdateService definitionService)\n        {\n            _definitionService = definitionService;\n        }",
        """        private readonly IConfigService _routeConfig;
        private readonly IIndexerProxyFactory _proxyFactory;
        private const string RouteEnabled = "customConnectionRotation";
        private const string RoutePrefix = "customConnectionRoute";

        public IndexerResourceMapper(IIndexerDefinitionUpdateService definitionService, IConfigService routeConfig, IIndexerProxyFactory proxyFactory)
        {
            _definitionService = definitionService;
            _routeConfig = routeConfig;
            _proxyFactory = proxyFactory;
        }

        private List<SelectOption> RouteOptions()
        {
            var options = new List<SelectOption>
            {
                new() { Value = -1, Name = "(Not used)" },
                new() { Value = 0, Name = "Direct" }
            };
            options.AddRange(_proxyFactory.All()
                .Where(p => p.Implementation is "Http" or "Socks4" or "Socks5")
                .OrderBy(p => p.Name)
                .Select(p => new SelectOption { Value = p.Id, Name = p.Name }));
            return options;
        }

        private void AddRouteFields(IndexerResource resource, IndexerDefinition definition)
        {
            if (definition.Privacy != IndexerPrivacy.Public)
            {
                return;
            }

            var setting = definition.ConnectionRoutes ?? _routeConfig.GetIndexerConnectionRoutes(definition.Id) ?? string.Empty;
            var enabled = setting.StartsWith("1:");
            var routes = setting.Contains(':') ? setting.Split(':', 2)[1].Split(',', StringSplitOptions.RemoveEmptyEntries).Select(int.Parse).ToList() : new List<int>();
            var options = RouteOptions();
            foreach (var id in routes.Where(id => options.All(o => o.Value != id)))
            {
                options.Add(new SelectOption { Value = id, Name = $"Unavailable proxy #{id}" });
            }

            resource.Fields.Add(new Field
            {
                Name = RouteEnabled, Label = "Connection rotation", Type = "checkbox", Value = enabled,
                HelpText = "Rotate ordinary public search connections in the selected order. Disabled uses normal proxy tags."
            });

            for (var i = 0; i < Math.Max(options.Count - 1, routes.Count); i++)
            {
                resource.Fields.Add(new Field
                {
                    Name = RoutePrefix + (i + 1), Label = $"Connection route {i + 1}", Type = "select",
                    Value = i < routes.Count ? routes[i] : -1, SelectOptions = options,
                    HelpText = i == 0 ? "Select Direct or a registered HTTP/SOCKS proxy. Unused slots are skipped." : null
                });
            }
        }

        private string ReadRouteFields(IndexerResource resource)
        {
            var enabled = resource.Fields.FirstOrDefault(f => f.Name == RouteEnabled);
            if (enabled == null)
            {
                return null;
            }

            var isEnabled = bool.TryParse(enabled.Value?.ToString(), out var state) && state;
            var routes = resource.Fields.Where(f => f.Name.StartsWith(RoutePrefix) && f.Name != RouteEnabled)
                .Select(f => new { Field = f, Slot = int.TryParse(f.Name[RoutePrefix.Length..], out var slot) ? slot : 0 })
                .Where(f => f.Slot > 0).OrderBy(f => f.Slot)
                .Select(f => int.TryParse(f.Field.Value?.ToString(), out var id) ? id : -1)
                .Where(id => id >= 0).ToList();
            var valid = RouteOptions().Select(o => o.Value).ToHashSet();
            if (isEnabled && (resource.Privacy != IndexerPrivacy.Public || routes.Count < 2 ||
                routes.Distinct().Count() != routes.Count || routes.Any(id => !valid.Contains(id)) ||
                (routes.Contains(0) && _routeConfig.ProxyEnabled) ||
                _proxyFactory.All().Any(p => p.Implementation == "FlareSolverr" && p.Tags.Intersect(resource.Tags ?? new HashSet<int>()).Any())))
            {
                throw new ValidationException(new[] { new ValidationFailure("fields." + RouteEnabled,
                    "Select at least two different available routes for a public indexer. Direct requires the global proxy to be off. Rotation is not compatible with a tagged FlareSolverr proxy.") });
            }

            return (isEnabled ? "1:" : "0:") + string.Join(",", routes);
        }""")
replace("src/Prowlarr.Api.V1/Indexers/IndexerResource.cs",
        "            resource.SortName = definition.Name.NormalizeTitle();",
        "            resource.SortName = definition.Name.NormalizeTitle();\n            AddRouteFields(resource, definition);")
replace("src/Prowlarr.Api.V1/Indexers/IndexerResource.cs",
        "            var definition = base.ToModel(resource, existingDefinition);",
        """            var connectionRoutes = ReadRouteFields(resource);
            resource.Fields = resource.Fields.Where(f => f.Name != RouteEnabled && !f.Name.StartsWith(RoutePrefix)).ToList();
            var definition = base.ToModel(resource, existingDefinition);
            definition.ConnectionRoutes = connectionRoutes;""")

# Mark search requests explicitly, not by protocol-specific URL or names.
replace("src/NzbDrone.Core/Indexers/HttpIndexerBase.cs",
        "            var response = await RetryStrategy\n",
        "            IndexerHttpClient.MarkSearch(request.HttpRequest);\n            var response = await RetryStrategy\n")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
        "using System.Collections.Generic;",
        "using System.Collections.Generic;\nusing System.Net;\nusing System.Runtime.CompilerServices;\nusing NzbDrone.Core.Configuration;")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
        "        private readonly IIndexerProxyFactory _indexerProxyFactory;",
        """        private readonly IIndexerProxyFactory _indexerProxyFactory;
        private readonly IConfigService _routeConfig;
        private static readonly Logger RouteLogger = LogManager.GetLogger("IndexerConnectionRoute");
        private static readonly object RouteLock = new();
        private static readonly Dictionary<int, int> RouteCounters = new();
        private static readonly Dictionary<string, (DateTime Until, HttpResponse Response)> ProviderWaits = new(StringComparer.OrdinalIgnoreCase);
        private static readonly Dictionary<string, int> RestrictedRoutes = new(StringComparer.OrdinalIgnoreCase);

        private sealed record ConnectionRoute(int Id, IIndexerProxy Proxy, string Name);
        private sealed class RequestSelection
        {
            public int? Id { get; set; }
        }
        private static readonly ConditionalWeakTable<HttpRequest, RequestSelection> SearchRequests = new();

        internal static void MarkSearch(HttpRequest request)
        {
            SearchRequests.GetValue(request, _ => new RequestSelection());
        }

        private ConnectionRoute[] ConfiguredRoutes(HttpRequest request, ProviderDefinition definition)
        {
            if (!SearchRequests.TryGetValue(request, out _) || definition is not IndexerDefinition { Privacy: IndexerPrivacy.Public } indexer)
            {
                return null;
            }

            var setting = indexer.ConnectionRoutes ?? _routeConfig.GetIndexerConnectionRoutes(indexer.Id) ?? string.Empty;
            if (!setting.StartsWith("1:"))
            {
                return null;
            }

            var ids = setting[2..].Split(',', StringSplitOptions.RemoveEmptyEntries).Select(int.Parse).ToArray();
            var definitions = _indexerProxyFactory.All();
            if (definitions.Any(p => p.Implementation == "FlareSolverr" && p.Tags.Intersect(definition.Tags).Any()))
            {
                throw new InvalidOperationException("Connection rotation is not compatible with a tagged FlareSolverr proxy.");
            }
            var proxies = definitions
                .Where(p => p.Implementation is "Http" or "Socks4" or "Socks5")
                .Where(p => p.Settings.Validate().IsValid)
                .ToDictionary(p => p.Id);
            if (ids.Length < 2 || ids.Distinct().Count() != ids.Length ||
                ids.Any(id => id != 0 && !proxies.ContainsKey(id)) ||
                (ids.Contains(0) && _routeConfig.ProxyEnabled))
            {
                throw new InvalidOperationException("Invalid connection rotation configuration; select available routes.");
            }

            return ids.Select(id => id == 0
                ? new ConnectionRoute(0, null, "Direct")
                : new ConnectionRoute(id, _indexerProxyFactory.GetInstance(proxies[id]), proxies[id].Name)).ToArray();
        }

        private static ConnectionRoute SelectRoute(HttpRequest request, ProviderDefinition definition, ConnectionRoute[] routes)
        {
            lock (RouteLock)
            {
                var host = request.Url.Host;
                var selection = SearchRequests.GetValue(request, _ => new RequestSelection());
                if (ProviderWaits.TryGetValue(host, out var wait))
                {
                    var remaining = wait.Until - DateTime.UtcNow;
                    if (remaining > TimeSpan.Zero)
                    {
                        throw new TooManyRequestsException(request, wait.Response, remaining);
                    }

                    ProviderWaits.Remove(host);
                }

                // Preserve the connection on any retry and do not rotate in
                // response to provider throttling.
                if (RestrictedRoutes.TryGetValue(host, out var restricted))
                {
                    if (selection.Id.HasValue && selection.Id.Value != restricted)
                    {
                        throw new InvalidOperationException("Provider throttled; existing request cannot switch route.");
                    }

                    return routes.FirstOrDefault(r => r.Id == restricted)
                        ?? throw new InvalidOperationException("Provider throttled on another route; retry after recovery.");
                }

                if (selection.Id.HasValue)
                {
                    return routes.Single(r => r.Id == selection.Id.Value);
                }

                RouteCounters.TryGetValue(definition.Id, out var next);
                var route = routes[next % routes.Length];
                RouteCounters[definition.Id] = (next + 1) % routes.Length;
                selection.Id = route.Id;
                return route;
            }
        }

        private static void ObserveResponse(HttpRequest request, ConnectionRoute route, HttpResponse response, TimeSpan? retryAfter = null)
        {
            lock (RouteLock)
            {
                var host = request.Url.Host;
                if (response.StatusCode == HttpStatusCode.TooManyRequests)
                {
                    RestrictedRoutes.TryAdd(host, route.Id);
                    var delay = retryAfter ?? new TooManyRequestsException(request, response).RetryAfter;
                    if (delay > TimeSpan.Zero)
                    {
                        var until = DateTime.UtcNow + delay;
                        if (!ProviderWaits.TryGetValue(host, out var existing) || existing.Until < until)
                        {
                            ProviderWaits[host] = (until, response);
                        }
                    }
                }
                else if (!response.HasHttpError && RestrictedRoutes.TryGetValue(host, out var restricted) && restricted == route.Id)
                {
                    RestrictedRoutes.Remove(host);
                }
            }
        }

        private async Task<HttpResponse> ExecuteRoutedAsync(HttpRequest request, ProviderDefinition definition, ConnectionRoute[] routes)
        {
            var route = SelectRoute(request, definition, routes);
            SearchRequests.GetValue(request, _ => new RequestSelection()).Id = route.Id;
            // Clear a previous proxy only for the explicitly selected direct route.
            request.ProxySettings = null;
            var selected = new List<IIndexerProxy>();
            if (route.Proxy != null)
            {
                selected.Add(route.Proxy);
            }
            request = PreRequest(request, selected);
            // Never log arbitrary query values such as API keys or credentials.
            var searchQuery = request.Url.Query?.TrimStart('?').Split('&').FirstOrDefault(q => q.StartsWith("q=", StringComparison.OrdinalIgnoreCase));
            RouteLogger.Info("indexer={0} route={1} id={2} query={3}", definition.Name, route.Name, route.Id, searchQuery ?? string.Empty);
            try
            {
                var response = await ExecuteAsync(request);
                ObserveResponse(request, route, response);
                return PostResponse(response, selected);
            }
            catch (TooManyRequestsException ex)
            {
                ObserveResponse(request, route, ex.Response, ex.RetryAfter);
                throw;
            }
        }""")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
        "            Logger logger)\n            : base",
        "            Logger logger,\n            IConfigService routeConfig)\n            : base")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
        "            _indexerProxyFactory = indexerProxyFactory;",
        "            _indexerProxyFactory = indexerProxyFactory;\n            _routeConfig = routeConfig;")
replace("src/NzbDrone.Core/Indexers/IndexerHttpClient.cs",
        "        public async Task<HttpResponse> ExecuteProxiedAsync(HttpRequest request, ProviderDefinition definition)\n        {\n            var selectedProxies = GetProxies(definition);",
        """        public async Task<HttpResponse> ExecuteProxiedAsync(HttpRequest request, ProviderDefinition definition)
        {
            var routes = ConfiguredRoutes(request, definition);
            if (routes != null)
            {
                return await ExecuteRoutedAsync(request, definition, routes);
            }

            var selectedProxies = GetProxies(definition);""")
