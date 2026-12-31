#!/usr/bin/env python3
"""Idempotent bootstrap and verification using the local Prowlarr API."""
from pathlib import Path
import concurrent.futures as cf
import json, os, re, secrets, sys, time
import urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET

ROOT = Path(os.environ.get("PROWLARR_ROOT", "/home/ubuntu/prowlarr"))
BASE = os.environ.get("PROWLARR_LOCAL_URL", "http://127.0.0.1:9696")
KEY = ET.parse(ROOT / "config/config.xml").findtext("ApiKey")
EXPECTED = {"bt4g-time":"BT4G-Time", "bt4g-size":"BT4G-Size",
            "52bt":"52BT", "personal-torrentzota":"Torrentzota", "personal-stremthru":"Stremthru"}

class ApiHTTPError(RuntimeError):
    def __init__(self, method, path, status):
        self.status = status
        super().__init__(f"{method} {path.split('?')[0]}: HTTP {status}")

def call(path, method="GET", data=None, xml=False, timeout=35):
    url = BASE + path
    request = urllib.request.Request(url, method=method, data=json.dumps(data).encode() if data is not None else None,
                                     headers={"X-Api-Key": KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        # API error messages may contain credentials or protected download links.
        raise ApiHTTPError(method, path, e.code) from None
    return ET.fromstring(raw) if xml else json.loads(raw) if raw else None

def wait():
    for _ in range(60):
        try:
            return call("/api/v1/system/status", timeout=3)
        except (OSError, RuntimeError, ValueError):
            time.sleep(1)
    raise RuntimeError("Prowlarr startup timeout")

def set_field(resource, name, value):
    next(f for f in resource["fields"] if f["name"] == name)["value"] = value

def field_value(resource, name):
    return next((f.get("value") for f in resource.get("fields", []) if f.get("name")==name), None)

def refreshed_52bt_base(row):
    """Use Jackett's published address only if Prowlarr's default is retired.

    Keep the official Prowlarr definition and its automatic updates intact.
    This is an address migration, not fallback on a search/rate-limit error.
    """
    current=field_value(row,"baseUrl") or next(iter(row.get("indexerUrls") or []),None)
    if not current:
        return None
    url="https://raw.githubusercontent.com/Jackett/Jackett/master/src/Jackett.Common/Definitions/52bt.yml"
    try:
        with urllib.request.urlopen(url,timeout=10) as response:
            text=response.read(128*1024).decode("utf-8")
        def section(name):
            block=re.search(r"(?ms)^"+name+r":[ \t]*\n(.*?)(?=^[^ \t#\r\n]|\Z)",text)
            if not block:
                return []
            return re.findall(r"(?m)^[ \t]*-[ \t]+(https://[a-z0-9-]+\.52907[56]\.xyz/)[ \t]*(?:#.*)?$",block[1])
        published=section("links")
        retired=section("legacylinks")
        if current in retired and current not in published and published:
            return published[0]
    except (OSError,UnicodeError,ValueError) as exc:
        print("52BT published address check unavailable:",type(exc).__name__,flush=True)
    return None

def setup():
    host = call("/api/v1/config/host")
    if str(host.get("authenticationMethod","")).lower() not in ("external","3") and not host.get("username"):
        password_path = ROOT / "admin-password"
        if not password_path.exists():
            fd = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(32)+"\n")
        password = password_path.read_text().strip()
        host.update(username="admin",password=password,passwordConfirmation=password,
                    authenticationMethod="forms",authenticationRequired="enabled",updateMechanism="docker")
        call(f"/api/v1/config/host/{host['id']}", "PUT", host)
    tags = call("/api/v1/tag")
    tor = next((x for x in tags if x["label"]=="tor"),None)
    if not tor:
        tor = call("/api/v1/tag","POST",{"label":"tor"})
    tor_id=tor["id"]
    proxies=call("/api/v1/indexerproxy")
    proxy=next((p for p in proxies if p["name"]=="Existing Tor SOCKS5"),None)
    if not proxy:
        proxy = next(x for x in call("/api/v1/indexerproxy/schema") if x["implementation"]=="Socks5")
        proxy.update(name="Existing Tor SOCKS5",tags=[])
        set_field(proxy,"host","172.17.0.1")
        set_field(proxy,"port",9050)
        # Create untagged, attach the tag, then exercise the actual BT4G
        # route below. A failure is a failed installation, not a fallback
        # to the direct connection.
        proxy["id"]=call("/api/v1/indexerproxy","POST",proxy)["id"]
        proxy["tags"]=[tor_id]
        call(f"/api/v1/indexerproxy/{proxy['id']}?forceSave=true","PUT",proxy)
    else:
        if proxy["implementation"]!="Socks5" or tor_id not in proxy["tags"] or field_value(proxy,"host")!="172.17.0.1" or str(field_value(proxy,"port"))!="9050":
            raise RuntimeError("Unexpected existing Tor proxy configuration")
    items=call("/api/v1/indexer")
    schema={x["definitionName"]:x for x in call("/api/v1/indexer/schema") if x.get("definitionName")}
    if not EXPECTED.keys() <= schema.keys():
        raise RuntimeError("Missing required definitions: "+str(EXPECTED.keys()-schema.keys()))
    profile=next(x for x in call("/api/v1/appprofile") if x["name"]=="Standard")["id"]
    for definition,name in EXPECTED.items():
        current=[i for i in items if i["definitionName"]==definition]
        if len(current)>1:
            raise RuntimeError("Duplicate configured definition: "+definition)
        if current:
            continue
        row=schema[definition]
        row.update(name=name,enable=False,appProfileId=profile,priority=25,redirect=False,
                   tags=[tor_id] if definition=="bt4g-size" else [])
        set_field(row,"baseSettings.queryTimeout",20)
        set_field(row,"torrentBaseSettings.preferMagnetUrl",True)
        if definition=="52bt":
            updated=refreshed_52bt_base(row)
            if updated:
                set_field(row,"baseUrl",updated)
                print("52BT official retired address replaced:",updated,flush=True)
        # Keep user's current Torrentzota host when upgrading from Jackett.
        if definition=="personal-torrentzota":
            old=Path("/home/ubuntu/jackett/config/Jackett/Indexers/torrentzota.json")
            if old.exists():
                match=[x.get("value") for x in json.loads(old.read_text()) if x.get("id")=="sitelink"]
                if len(match)==1 and re.fullmatch(r"https://torrentzota[a-z0-9-]*\.[a-z0-9.-]+/",match[0] or ""):
                    set_field(row,"baseUrl",match[0])
        row["id"]=call("/api/v1/indexer","POST",row)["id"]
        row["enable"]=True
        call(f"/api/v1/indexer/{row['id']}?forceSave=true","PUT",row)
        print("Registered",name,flush=True)

def verify(live=False):
    status=wait()
    print("Prowlarr version:", status["version"],flush=True)
    definitions=call("/api/v1/indexer")
    if not isinstance(definitions,list):
        raise RuntimeError("Invalid Prowlarr indexer API response")
    if not live:
        # After initial bootstrap, indexer selection and tags belong to the user.
        # Routine deployment only checks that the local authenticated API works.
        print("Prowlarr API OK; existing indexer configuration preserved",flush=True)
        return status
    tags=call("/api/v1/tag")
    tor_id=next(t["id"] for t in tags if t["label"]=="tor")
    by_name={x["definitionName"]:x for x in definitions}
    if not EXPECTED.keys() <= by_name.keys():
        raise RuntimeError("Required indexers missing")
    for key in EXPECTED:
        row=by_name[key]
        if row["protocol"]!="torrent" or (tor_id in row["tags"]) != (key=="bt4g-size") or (live and not row["enable"]):
            raise RuntimeError("Unexpected enable/proxy state: "+key)
        if not row["enable"]:
            print("Configured, disabled:",key,flush=True)
            continue
        result=call(f"/{row['id']}/api?t=caps",xml=True)
        assert result.tag=="caps",key
        if key=="personal-stremthru":
            caps=result.find(".//tv-search")
            assert caps is not None and "imdbid" in caps.get("supportedParams",""),key
        print("CAPS OK:",key,"id",row["id"],flush=True)
    if live:
        # The comparison uses search metadata only. No playable video or
        # audio is requested. Each existing indexer is queried once.
        queries={
            "bt4g-time":{"t":"search","q":"ubuntu"},
            "bt4g-size":{"t":"search","q":"ubuntu"},
            "52bt":{"t":"search","q":"good partner"},
            "personal-torrentzota":{"t":"search","q":"굿파트너"},
            "personal-stremthru":{"t":"tvsearch","imdbid":"tt34993190","season":1,"ep":11},
        }
        old_ids={"bt4g-time":"bt4g","52bt":"52bt","personal-torrentzota":"torrentzota","personal-stremthru":"stremthru"}
        old_key=None
        old_path=Path("/home/ubuntu/jackett/config/Jackett/ServerConfig.json")
        if old_path.is_file():
            old=json.loads(old_path.read_text())
            old_key=next((v for k,v in old.items() if k.lower()=="apikey"),None)
        ns="{http://torznab.com/schemas/2015/feed}"
        def stats(rows):
            hashes=set()
            for row in rows:
                attr=row.find(f"{ns}attr[@name='infohash']")
                if attr is not None and attr.get("value"):
                    hashes.add(attr.get("value").lower())
                link=row.findtext("link") or ""
                match=re.search(r"(?i)btih:([a-f0-9]{40})",link)
                if match:hashes.add(match[1].lower())
            return len(rows),hashes
        def search(key):
            row=by_name[key]
            params=queries[key]
            start=time.monotonic()
            try:
                feed=call(f"/{row['id']}/api?"+urllib.parse.urlencode(params),xml=True,timeout=25)
            except ApiHTTPError as exc:
                # The user accepts temporary 52BT unavailability during deployment.
                # Do not retry, change routes, or query the old instance in this case.
                if key=="52bt" and exc.status in (403,429):
                    print(f"LIVE {key}: unavailable (HTTP {exc.status}); deployment permitted, not verified",flush=True)
                    return key,None
                raise
            assert feed.tag=="rss",key
            results=feed.findall(".//item")
            assert all(x.findtext("title") is not None for x in results),key
            n,h=stats(results)
            print(f"LIVE {key}: {n} results, {len(h)} unique known hashes, {time.monotonic()-start:.3f}s",flush=True)
            return key,results
        with cf.ThreadPoolExecutor(max_workers=3) as pool:
            outcomes=dict(pool.map(search,EXPECTED))
        # A successful XML response with no rows is an incomplete live check.
        empty=[k for k,v in outcomes.items() if v is not None and not v]
        if empty:
            raise RuntimeError("Empty live probes: "+", ".join(empty))
        if old_key:
            for key,idx in old_ids.items():
                if outcomes[key] is None:
                    print("Jackett baseline skipped: "+key+" (upstream unavailable)",flush=True)
                    continue
                params={**queries[key],"apikey":old_key}
                url="http://127.0.0.1:9117/api/v2.0/indexers/"+idx+"/results/torznab/api?"+urllib.parse.urlencode(params)
                start=time.monotonic()
                try:
                    with urllib.request.urlopen(url,timeout=22) as response:
                        old_feed=ET.fromstring(response.read())
                    assert old_feed.tag=="rss"
                    old_n,old_hash=stats(old_feed.findall(".//item"))
                    new_n,new_hash=stats(outcomes[key])
                    print(f"COMPARE {key}: Jackett={old_n}/{len(old_hash)} ({time.monotonic()-start:.3f}s), Prowlarr={new_n}/{len(new_hash)}, shared hashes={len(old_hash & new_hash)}",flush=True)
                except (OSError,ValueError,ET.ParseError,AssertionError):
                    print("Jackett baseline unavailable:",key,flush=True)
        # Verify Torrentzota's actual download response, not the media.
        row=outcomes["personal-torrentzota"][0]
        from email.utils import parsedate_to_datetime
        assert parsedate_to_datetime(row.findtext("pubDate"))
        link=row.findtext("link") or ""
        if re.match(r"magnet:\?xt=urn:btih:",link,re.I):
            print("Torrentzota: direct magnet",flush=True)
        else:
            assert urllib.parse.urlsplit(link).netloc==urllib.parse.urlsplit(BASE).netloc
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self,*args,**kwargs):return None
            try:
                with urllib.request.build_opener(NoRedirect).open(link,timeout=20) as response:
                    data=response.read(1024)
                    assert response.headers.get("Content-Type","").startswith("application/x-bittorrent") and data.startswith(b"d"), "Invalid torrent metadata response"
                print("Torrentzota: .torrent metadata endpoint OK",flush=True)
            except urllib.error.HTTPError as e:
                assert e.code in (301,302,307,308) and re.match(r"magnet:\?xt=urn:btih:",e.headers.get("Location",""),re.I), f"Torrentzota download HTTP {e.code}"
                print("Torrentzota: magnet redirect OK",flush=True)
    return status

def recover_legacy_bt4g_incident():
    """One-time recovery of the two known pre-patch false long cooldowns.

    Use the native indexer test, which records success only if the provider
    responds normally. Do not clear status when the test fails.
    """
    marker=ROOT / "recovery-20261231-bt4g-attempted"
    if marker.exists():
        return
    rows=call("/api/v1/indexer")
    statuses=call("/api/v1/indexerstatus")
    incident={x.get("indexerId") for x in statuses
              if str(x.get("initialFailure","")).startswith("2026-12-31T06:34:59")
              and str(x.get("disabledTill","")).startswith("2027-01-01T06:34:59")}
    targets=[x for x in rows if x.get("id") in incident and x.get("enable")
             and x.get("definitionName") in ("bt4g-time","bt4g-size")]
    marker.touch(mode=0o600,exist_ok=False)
    for row in targets:
        try:
            call("/api/v1/indexer/test","POST",row,timeout=30)
            print("Recovery test succeeded:",row["definitionName"],flush=True)
        except (OSError,RuntimeError,ValueError):
            print("Recovery test unavailable:",row["definitionName"],"; no further retry",flush=True)

def configure_bt4g_routes():
    """Configure named groups once; do not alter unrelated indexer tags."""
    marker=ROOT / "bt4g-route-groups-v1"
    if marker.exists():
        return
    rows={x.get("definitionName"):x for x in call("/api/v1/indexer")}
    names=("bt4g-time","bt4g-size")
    targets={n:rows[n] for n in names if n in rows}
    if not targets:
        print("No BT4G indexers configured; route setup skipped",flush=True)
        marker.touch(mode=0o600,exist_ok=True)
        return
    if call("/api/v1/config/host").get("proxyEnabled"):
        raise RuntimeError("Disable the global proxy before enabling direct BT4G route")
    tags={t["label"]:t["id"] for t in call("/api/v1/tag")}
    for label in ("bt4g-route-time","bt4g-route-size"):
        if label not in tags:
            tags[label]=call("/api/v1/tag","POST",{"label":label})["id"]
    proxies={p["name"]:p for p in call("/api/v1/indexerproxy")}
    schema=next(x for x in call("/api/v1/indexerproxy/schema") if x["implementation"]=="Socks5")
    import copy
    for name,port,label in (("BT4G Tor1",9050,"bt4g-route-time"),
                            ("BT4G Tor2",9052,"bt4g-route-size"),
                            ("BT4G Tor3",9053,"bt4g-route-size")):
        existing=proxies.get(name)
        if existing:
            if existing["implementation"]!="Socks5" or field_value(existing,"host")!="172.17.0.1" or str(field_value(existing,"port"))!=str(port) or tags[label] not in existing["tags"]:
                raise RuntimeError("Unexpected existing route proxy configuration: "+name)
            continue
        row=copy.deepcopy(schema)
        row.update(name=name,tags=[],enable=False)
        set_field(row,"host","172.17.0.1")
        set_field(row,"port",port)
        row["id"]=call("/api/v1/indexerproxy","POST",row)["id"]
        row["enable"]=True
        row["tags"]=[tags[label]]
        call(f"/api/v1/indexerproxy/{row['id']}?forceSave=true","PUT",row)
    for name,row in targets.items():
        label="bt4g-route-time" if name=="bt4g-time" else "bt4g-route-size"
        row["tags"]=list(dict.fromkeys([t for t in row["tags"] if t not in {tags.get("tor"),tags["bt4g-route-time"],tags["bt4g-route-size"]}]+[tags[label]]))
        call(f"/api/v1/indexer/{row['id']}?forceSave=true","PUT",row)
        print("Configured route group:",name,flush=True)
    marker.touch(mode=0o600,exist_ok=False)

if __name__=="__main__":
    wait()
    if "--configure-bt4g-routes" in sys.argv:
        configure_bt4g_routes()
        sys.exit(0)
    if "--recover-bt4g-incident" in sys.argv:
        recover_legacy_bt4g_incident()
        sys.exit(0)
    if "--setup" in sys.argv:
        setup()
    verify("--live" in sys.argv)
