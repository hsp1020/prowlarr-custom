#!/usr/bin/env python3
"""Overlay only the changed assemblies on the exact same upstream release."""
from pathlib import Path
import json, shutil, sys
src, release, packages = map(Path, sys.argv[1:])
output = src / "_output" / "net10.0"
for assembly in ("Prowlarr.Core", "Prowlarr.Api.V1"):
    shutil.copy2(output / (assembly + ".dll"), release / (assembly + ".dll"))
core = (src / "src/NzbDrone.Core/Prowlarr.Core.csproj").read_text()
if 'Include="YamlDotNet" Version="18.1.2"' in core:
    old, new = "18.1.1", "18.1.2"
    pkg = packages / "yamldotnet" / new
    # If the upstream release already ships 18.1.2, these updates are no-ops.
    shutil.copy2(pkg / "lib/net10.0/YamlDotNet.dll", release / "YamlDotNet.dll")
    for file in release.glob("*.deps.json"):
        deps = json.loads(file.read_text())
        oldkey = "YamlDotNet/" + old
        newkey = "YamlDotNet/" + new
        libs = deps.get("libraries", {})
        if oldkey not in libs:
            continue
        meta = libs.pop(oldkey)
        meta.update(path="yamldotnet/" + new, hashPath="yamldotnet." + new + ".nupkg.sha512",
                    sha512="sha512-" + (pkg / ("yamldotnet." + new + ".nupkg.sha512")).read_text().strip())
        libs[newkey] = meta
        for target in deps["targets"].values():
            if oldkey in target:
                target[newkey] = target.pop(oldkey)
                for runtime in target[newkey].get("runtime", {}).values():
                    runtime["fileVersion"] = new + ".0"
            for node in target.values():
                if node.get("dependencies", {}).get("YamlDotNet") == old:
                    node["dependencies"]["YamlDotNet"] = new
        file.write_text(json.dumps(deps, indent=2) + "\n")
