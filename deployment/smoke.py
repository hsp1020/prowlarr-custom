#!/usr/bin/env python3
"""Run against synthetic local Torznab/HTML fixtures, not real downloads."""
import concurrent.futures as cf
import json
import os
from pathlib import Path
import re
import subprocess
import socket
import socketserver
import select
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent
KEY = "0123456789abcdef0123456789abcdef"
HASH = "1234567890abcdef1234567890abcdef12345678"
MAGNET = f"magnet:?xt=urn:btih:{HASH}"
requests_seen = []
lock = threading.Lock()

class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(path.query)
        with lock:
            requests_seen.append((time.monotonic(), path.path, query))
        token = (query.get("q") or [""])[0]
        if token.startswith("rate-local-") or token.startswith("rate-provider-"):
            self.send_response(429)
            if token.startswith("rate-provider-"):
                self.send_header("Retry-After", "120")
            self.end_headers()
            self.wfile.write(b"synthetic rate limit")
            return
        body = f"""<rss version="2.0"><channel><title>Fixture</title><item><title>Ubuntu 24.04 ISO</title><guid>http://127.0.0.1:{self.server.server_port}/detail</guid><link>{MAGNET}</link><description><![CDATA[<br>1 GB<br>]]></description><pubDate>Wed, 30 Dec 2026 12:00:00 +0000</pubDate></item></channel></rss>"""
        if path.path == "/v0/torznab/api":
            body = f"""<rss version="2.0"><channel><title>Fixture</title><item><title>Fixture.S02E11</title><guid>{HASH}</guid><link>{MAGNET}</link><category>TV</category><enclosure length="12345678" url="{MAGNET}"/><pubDate>Wed, 30 Dec 2026 12:00:00 +0000</pubDate></item></channel></rss>"""
        elif path.path == "/search/index":
            body = """<html><body><div class="topic-item"><span class="badge">한국드라마</span><div><a class="item-link" title="Fixture S02E11" href="/detail">Fixture S02E11</a></div><div>1 GB</div><div>26.12.30</div></div></body></html>"""
        elif path.path.startswith("/search-"):
            body = f'<html><body><article class="resource-card"><a href="/hash/{HASH}"><span>【Video】</span>Ubuntu 24.04 ISO</a><div class="meta"><span>Added：2026-12-30</span><span>Size：1 GB</span></div></article></body></html>'
        elif path.path == "/detail":
            body = f'<html><body><a href="{MAGNET}">Magnet</a></body></html>'
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if (path.path in ("/search/index", "/detail") or path.path.startswith("/search-")) else "application/xml")
        self.end_headers()
        self.wfile.write(body.encode())

class LocalSocks(socketserver.BaseRequestHandler):
    """Fixture-only SOCKS5 relay. Refuse any non-fixture destination."""
    def handle(self):
        client=self.request
        client.settimeout(10)
        def read_exact(n):
            data=b""
            while len(data)<n:
                part=client.recv(n-len(data))
                if not part: raise EOFError()
                data+=part
            return data
        target=None
        try:
            ver,n=read_exact(2)
            assert ver==5 and 0 in read_exact(n)
            client.sendall(b"\x05\x00")
            ver,cmd,_,atyp=read_exact(4)
            assert ver==5 and cmd==1
            if atyp==1: host=socket.inet_ntoa(read_exact(4))
            elif atyp==3: host=read_exact(read_exact(1)[0]).decode()
            elif atyp==4: host=socket.inet_ntop(socket.AF_INET6,read_exact(16))
            else: raise AssertionError("unexpected address type")
            port=struct.unpack("!H",read_exact(2))[0]
            assert host in ("127.0.0.1","localhost") and port==self.server.fixture_port, (host,port)
            target=socket.create_connection(("127.0.0.1",port),timeout=5)
            with lock:self.server.hits+=1
            client.sendall(b"\x05\x00\x00\x01"+b"\x00"*6)
            while True:
                ready,_,_=select.select([client,target],[],[],10)
                if not ready:return
                for a in ready:
                    data=a.recv(65536)
                    if not data:return
                    (target if a is client else client).sendall(data)
        except (OSError,EOFError):
            pass
        finally:
            if target:target.close()

class LocalSocksServer(socketserver.ThreadingTCPServer):
    daemon_threads=True
    allow_reuse_address=True
    def __init__(self,fixture_port):
        self.fixture_port=fixture_port
        self.hits=0
        super().__init__(("127.0.0.1",0),LocalSocks)

def req(base, path, method="GET", data=None, xml=False):
    r = urllib.request.Request(base + path, data=json.dumps(data).encode() if data is not None else None,
                               method=method, headers={"X-Api-Key": KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=30) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path.split('?')[0]}: {e.code}: {e.read().decode()[:300]}") from None
    return ET.fromstring(body) if xml else json.loads(body) if body else None

def set_field(item, name, value):
    field = next(f for f in item["fields"] if f["name"] == name)
    field["value"] = value

def add(base, schema, definition, url, name=None):
    row = json.loads(json.dumps(schema[definition]))
    row.update(name=name or definition, enable=False, appProfileId=1, priority=25, redirect=False)
    set_field(row, "baseUrl", url)
    set_field(row, "torrentBaseSettings.preferMagnetUrl", True)
    saved = req(base, "/api/v1/indexer", "POST", row)
    row["id"] = saved["id"]
    row["enable"] = True
    req(base, f"/api/v1/indexer/{row['id']}?forceSave=true", "PUT", row)
    return row["id"]

def main():
    binary = Path(sys.argv[1]).resolve()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        definitions = directory / "Definitions/Custom"
        definitions.mkdir(parents=True)
        for path in (HERE.parent / "definitions").glob("*.yml"):
            s = path.read_text()
            text = re.sub(r"(?m)^(links:\s*\n\s*- )https?://[^\s]+", lambda m: m[1] + url, s, count=1)
            (definitions / path.name).write_text(text)
        # Leave an otherwise identical fixture at the stock default.
        stock = (definitions / "bt4g-time.yml").read_text().replace("bt4g-time", "bt4g-stock").replace("BT4G-Time", "BT4G-Stock").replace("requestDelay: 0\n", "")
        (definitions / "bt4g-stock.yml").write_text(stock)
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        (directory / "config.xml").write_text(f"<Config><BindAddress>127.0.0.1</BindAddress><Port>{port}</Port><ApiKey>{KEY}</ApiKey><AuthenticationMethod>Forms</AuthenticationMethod><AuthenticationRequired>Enabled</AuthenticationRequired><LaunchBrowser>False</LaunchBrowser><LogLevel>info</LogLevel></Config>")
        log = directory / "runtime.log"
        with log.open("w") as output:
            process = subprocess.Popen([str(binary), "-nobrowser", f"-data={tmp}"], stdout=output, stderr=subprocess.STDOUT, env={**os.environ,"HOME":tmp,"XDG_DATA_HOME":tmp})
            try:
                for i in range(60):
                    if process.poll() is not None:
                        raise RuntimeError("Prowlarr exited")
                    try:
                        status = req(base, "/api/v1/system/status")
                        break
                    except (OSError, RuntimeError):
                        time.sleep(1)
                else:
                    raise RuntimeError("Prowlarr did not start")
                print("Prowlarr runtime", status["version"], flush=True)
                explicit_low=[]
                for definition in (directory/"Definitions").glob("*.yml"):
                    match=re.search(r"(?m)^requestDelay:\s*([0-9.]+)",definition.read_text())
                    if match and float(match[1])<2:
                        explicit_low.append((definition.stem,match[1]))
                print("Official definitions with explicit sub-2s delay:",sorted(explicit_low),flush=True)
                schema = {x["definitionName"]: x for x in req(base, "/api/v1/indexer/schema") if x.get("definitionName")}
                names = ["bt4g-time", "bt4g-size", "bt4g-stock", "personal-stremthru", "personal-torrentzota"]
                assert set(names+["52bt"]) <= schema.keys(), set(names)-schema.keys()
                ids = {name: add(base, schema, name, url) for name in names + ["52bt"]}
                def lookup(i, query, t="search", extra=None):
                    return req(base, f"/{i}/api?" + urllib.parse.urlencode({"t":t,"q":query,**(extra or {})}), xml=True)
                def entries(feed):
                    assert feed.tag == "rss", ET.tostring(feed)
                    return feed.findall(".//item")
                started = time.monotonic()
                with cf.ThreadPoolExecutor(max_workers=10) as pool:
                    feeds = list(pool.map(lambda n: lookup(ids["bt4g-time"], f"ubuntu{n}"), range(10)))
                elapsed = time.monotonic() - started
                assert all(len(entries(f)) == 1 for f in feeds)
                for item in [entries(f)[0] for f in feeds]:
                    assert item.findtext("link") == MAGNET, item.findtext("link")
                    assert item.find(".//{http://torznab.com/schemas/2015/feed}attr[@name='infohash']").get("value").lower() == HASH
                with lock:
                    relevant = [t for t,p,q in requests_seen if p == "/search" and (q.get("q") or [""])[0].startswith("ubuntu")]
                assert len(relevant) == 10, len(relevant)
                assert max(relevant)-min(relevant) < 2.0, relevant
                print(f"10 parallel explicit-zero searches in {elapsed:.3f}s; arrival span {max(relevant)-min(relevant):.3f}s", flush=True)
                assert len(entries(lookup(ids["bt4g-size"], "size-check"))) == 1
                assert any(q.get("orderby") == ["size"] for _,_,q in requests_seen)
                with cf.ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(lambda n: lookup(ids["bt4g-stock"], f"default{n}"), range(2)))
                with lock:
                    stamps = [t for t,p,q in requests_seen if (q.get("q") or [""])[0].startswith("default")]
                assert len(stamps)==2 and max(stamps)-min(stamps) >= 1.8, stamps
                f=lookup(ids["personal-stremthru"], "", "tvsearch", {"imdbid":"tt1234567","season":2,"ep":11})
                assert len(entries(f)) == 1
                assert any(q.get("imdbid")==["tt1234567"] and q.get("season")==["2"] and q.get("ep")==["11"] for _,_,q in requests_seen)
                f=lookup(ids["personal-torrentzota"], "Fixture")
                rows=entries(f)
                assert rows and "2026" in rows[0].findtext("pubDate"), ET.tostring(f)
                assert "30 Dec" in rows[0].findtext("pubDate"), rows[0].findtext("pubDate")
                assert any(q.get("page")==["1"] for _,p,q in requests_seen if p=="/search/index") and any(q.get("page")==["2"] for _,p,q in requests_seen if p=="/search/index")
                link=rows[0].findtext("link")
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self,*args,**kwargs):
                        return None
                try:
                    urllib.request.build_opener(NoRedirect).open(link,timeout=10)
                    raise AssertionError("Expected magnet redirect")
                except urllib.error.HTTPError as e:
                    assert e.code in (301,302,307,308) and e.headers.get("Location")==MAGNET,(e.code,e.headers.get("Location"))
                started=time.monotonic()
                with cf.ThreadPoolExecutor(max_workers=2) as pool:
                    feeds=list(pool.map(lambda n: lookup(ids["52bt"], f"ubuntu52-{n}"), range(2)))
                elapsed=time.monotonic()-started
                assert all(entries(f) for f in feeds)
                assert all(entries(f)[0].findtext("link").startswith("magnet:") for f in feeds)
                with lock:
                    stamps=[t for t,p,q in requests_seen if p.startswith("/search-ubuntu52")]
                assert len(stamps)>=2 and max(stamps)-min(stamps)<2.0, stamps
                print(f"Official 52BT definition, two parallel searches with zero local delay: {elapsed:.3f}s",flush=True)
                print("Custom definitions, default delay, direct public magnet, IMDb and HTML download: OK", flush=True)
                # 429 without a provider Retry-After must not create a local
                # disabled state; explicit Retry-After remains enforced.
                from datetime import datetime, timezone
                def limited_lookup(i, q):
                    try:
                        assert not entries(lookup(i, q)), "429 must never produce results"
                    except RuntimeError as exc:
                        assert re.search(r": (429|503|500):", str(exc)), str(exc)
                with cf.ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(lambda n: limited_lookup(ids["bt4g-time"], f"rate-local-{n}"), range(6)))
                status_rows=req(base, "/api/v1/indexerstatus")
                local=next((x for x in status_rows if x.get("indexerId")==ids["bt4g-time"]),{})
                assert not local.get("disabledTill"), local
                assert len(entries(lookup(ids["bt4g-time"], "recovered"))) == 1
                with cf.ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(lambda n: limited_lookup(ids["bt4g-size"], f"rate-provider-{n}"), range(6)))
                status_rows=req(base, "/api/v1/indexerstatus")
                provider=next(x for x in status_rows if x.get("indexerId")==ids["bt4g-size"])
                remaining=(datetime.fromisoformat(provider["disabledTill"].replace("Z","+00:00"))-datetime.now(timezone.utc)).total_seconds()
                assert 100 <= remaining <= 125, (remaining,provider)
                print("Local auto-disable off; provider Retry-After preserved without escalation: OK", flush=True)
                # Route fixtures use three local SOCKS relays only. They must
                # not create additional upstream requests or switch away from
                # a rate-limited path, and provider waits are shared by host.
                proxies=[LocalSocksServer(server.server_port) for _ in range(3)]
                for proxy in proxies: threading.Thread(target=proxy.serve_forever,daemon=True).start()
                try:
                    tt=add(base,schema,"bt4g-time",url,name="bt4g-time-route-fixture")
                    ss=add(base,schema,"bt4g-size",url,name="bt4g-size-route-fixture")
                    proxy_schema=next(x for x in req(base,"/api/v1/indexerproxy/schema") if x["implementation"]=="Socks5")
                    proxy_ids=[]
                    for p,n in zip(proxies,("Fixture route A","Fixture route B","Fixture route C")):
                        row=json.loads(json.dumps(proxy_schema))
                        row.update(name=n,enable=False,tags=[])
                        set_field(row,"host","127.0.0.1");set_field(row,"port",p.server_address[1])
                        proxy_ids.append(req(base,"/api/v1/indexerproxy","POST",row)["id"])
                    for i,order in ((tt,[0,proxy_ids[0]]),(ss,proxy_ids[1:])):
                        row=req(base,f"/api/v1/indexer/{i}")
                        assert next(f["value"] for f in row["fields"] if f["name"]=="customConnectionRotation") is False
                        set_field(row,"customConnectionRotation",True)
                        for n,rid in enumerate(order,1):set_field(row,f"customConnectionRoute{n}",rid)
                        req(base,f"/api/v1/indexer/{i}?forceSave=true","PUT",row)
                        saved=req(base,f"/api/v1/indexer/{i}")
                        assert next(f["value"] for f in saved["fields"] if f["name"]=="customConnectionRotation") is True
                        assert [next(f["value"] for f in saved["fields"] if f["name"]==f"customConnectionRoute{n}") for n in range(1,len(order)+1)]==order
                    with cf.ThreadPoolExecutor(max_workers=6) as pool:
                        assert all(len(entries(f))==1 for f in pool.map(lambda n:lookup(tt,f"route-time-{n}"),range(6)))
                        assert all(len(entries(f))==1 for f in pool.map(lambda n:lookup(ss,f"route-size-{n}"),range(6)))
                    assert [p.hits for p in proxies]==[3,3,3],[p.hits for p in proxies]
                    with lock:
                        observed=[q for _,_,q in requests_seen if (q.get("q") or [""])[0].startswith("route-")]
                    assert len(observed)==12,len(observed)
                    # Unrelated Cardigann indexer, no BT4G name or RSS URL checks.
                    other=req(base,f"/api/v1/indexer/{ids['personal-stremthru']}")
                    set_field(other,"customConnectionRotation",True)
                    set_field(other,"customConnectionRoute1",0)
                    set_field(other,"customConnectionRoute2",proxy_ids[0])
                    req(base,f"/api/v1/indexer/{other['id']}?forceSave=true","PUT",other)
                    other_hits=proxies[0].hits
                    assert len(entries(lookup(other["id"],"non-bt4g-first")))==1
                    assert len(entries(lookup(other["id"],"non-bt4g-second")))==1
                    assert proxies[0].hits==other_hits+1,proxies[0].hits
                    # Disable again: the stock path must no longer use rotation.
                    other=req(base,f"/api/v1/indexer/{other['id']}")
                    set_field(other,"customConnectionRotation",False)
                    req(base,f"/api/v1/indexer/{other['id']}?forceSave=true","PUT",other)
                    assert len(entries(lookup(other["id"],"non-bt4g-off")))==1
                    assert proxies[0].hits==other_hits+1
                    # First route is direct; a no-header 429 must stick to the
                    # failing path for the next user-initiated request.
                    limited_lookup(tt,"rate-local-route")
                    assert len(entries(lookup(tt,"route-recovered")))==1
                    assert proxies[0].hits==other_hits+1,proxies[0].hits
                    assert len(entries(lookup(tt,"route-next")))==1
                    assert proxies[0].hits==other_hits+2,proxies[0].hits
                    limited_lookup(tt,"rate-provider-route")
                    before=len(requests_seen)
                    limited_lookup(ss,"route-blocked-other")
                    assert len(requests_seen)==before,"explicit provider wait was bypassed"
                    print("Generic indexer routes: persisted UI fields, exact counts, shared provider wait: OK",flush=True)
                finally:
                    for proxy in proxies: proxy.shutdown();proxy.server_close()
            except BaseException:
                print(log.read_text()[-3500:], file=sys.stderr)
                raise
            finally:
                process.terminate()
                try: process.wait(timeout=10)
                except subprocess.TimeoutExpired: process.kill()
    server.shutdown()
if __name__=="__main__":
    main()
