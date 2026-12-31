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

def call(path, method="GET", data=None, xml=False, timeout=35):
    url = BASE + path
    request = urllib.request.Request(url, method=method, data=json.dumps(data).encode() if data is not None else None,
                                     headers={"X-Api-Key": KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        # API error messages may contain credentials or protected download links.
        raise RuntimeError(f"{method} {path.split('?')[0]}: HTTP {e.code}") from None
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

def setup():
    host = call("/api/v1/config/host")
    if not host.get("username"):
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
        # One harmless metadata search per indexer; do not request media.
        # No empty response is silently reported as a populated success.
        def search(key):
            row=by_name[key]
            params={"t":"search","q":"ubuntu" if key.startswith("bt4g") or key=="52bt" else "2026"}
            feed=call(f"/{row['id']}/api?"+urllib.parse.urlencode(params),xml=True,timeout=25)
            assert feed.tag=="rss",key
            results=feed.findall(".//item")
            if any(x.findtext("title") is None for x in results):
                raise RuntimeError("Malformed items: "+key)
            print(f"LIVE {key}: {len(results)} results",flush=True)
            return key,len(results)
        with cf.ThreadPoolExecutor(max_workers=3) as pool:
            outcomes=dict(pool.map(search,EXPECTED))
        if not outcomes["bt4g-time"] or not outcomes["bt4g-size"] or not outcomes["52bt"]:
            raise RuntimeError("Expected nonempty Ubuntu search on BT4G-Time/Size and 52BT")
    return status

if __name__=="__main__":
    wait()
    if "--setup" in sys.argv:
        setup()
    verify("--live" in sys.argv)
