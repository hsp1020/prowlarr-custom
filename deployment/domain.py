#!/usr/bin/env python3
"""Update only Torrentzota after a verified redirect or Prowlarr hint."""
import fcntl, os, re, sys, subprocess, time
from pathlib import Path
from urllib.parse import urlsplit, urljoin
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler
from configure import ROOT, call, field_value, set_field, wait

def valid(url):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc == parts.hostname
            and re.fullmatch(r"torrentzota[a-z0-9-]*(?:\.[a-z0-9-]+)+", parts.hostname or "")
            and parts.path in ("","/") and not parts.query and not parts.fragment)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def check_redirect(old):
    try:
        with build_opener(NoRedirect).open(Request(old,headers={"User-Agent":"Mozilla/5.0"}),timeout=15):
            return None
    except HTTPError as e:
        if e.code in (301,302,303,307,308) and e.headers.get("Location"):
            target=urlsplit(urljoin(old,e.headers["Location"]))
            return f"{target.scheme}://{target.netloc}/"
        return None
    except URLError:
        return None

def replace_link(text,new_url):
    pattern=r"(?m)^(links:[ \t]*\n[ \t]*-[ \t]*)(https?://[^\s#]+)([ \t]*(?:#.*)?)$"
    new,n=re.subn(pattern,lambda m:m[1]+new_url+m[3],text)
    if n!=1:raise RuntimeError("Expected one primary links entry")
    return new

def atomic(path, text):
    temp=path.with_name(path.name+".tmp")
    temp.write_text(text)
    os.chown(temp,1001,1001)
    os.chmod(temp,0o644)
    os.replace(temp,path)

def main():
    with (ROOT/"update.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        rows=[i for i in call("/api/v1/indexer") if i["definitionName"]=="personal-torrentzota"]
        if len(rows)!=1 or not rows[0]["enable"]:
            return
        row=rows[0]
        old=field_value(row,"baseUrl") or row["indexerUrls"][0]
        if not valid(old):
            return
        if len(sys.argv)>1:
            if not sys.argv[1].startswith("--hint="):
                return
            candidate=sys.argv[1].split("=",1)[1]
        else:
            candidate=check_redirect(old)
        if not candidate or not valid(candidate):
            return
        candidate=candidate.rstrip("/")+"/"
        if candidate==old.rstrip("/")+"/":
            return
        # Prowlarr performs its own indexer validation against the new URL;
        # neither the current config nor the custom YAML is changed on failure.
        set_field(row,"baseUrl",candidate)
        call("/api/v1/indexer/test","POST",row,timeout=35)
        yaml=ROOT/"config/Definitions/Custom/personal-torrentzota.yml"
        original=yaml.read_text()
        updated=replace_link(original,candidate)
        call(f"/api/v1/indexer/{row['id']}?forceSave=true","PUT",row)
        try:
            atomic(yaml,updated)
            subprocess.run(["docker","restart","prowlarr"],check=True,stdout=subprocess.DEVNULL)
            wait()
            assert call(f"/{row['id']}/api?t=caps",xml=True).tag=="caps"
            atomic(ROOT/"torrentzota-current-url",candidate+"\n")
            print(f"Torrentzota host changed to {candidate}")
        except BaseException:
            atomic(yaml,original)
            subprocess.run(["docker","restart","prowlarr"],check=True,stdout=subprocess.DEVNULL)
            wait()
            set_field(row,"baseUrl",old)
            call(f"/api/v1/indexer/{row['id']}?forceSave=true","PUT",row)
            raise

if __name__=="__main__":
    main()
