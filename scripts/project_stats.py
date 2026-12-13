#!/usr/bin/env python3
"""Inventory GHOST at an immutable Git revision with cloc and the standard library."""

import argparse
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET


SOURCE_SUFFIXES = {
    ".py", ".kt", ".java", ".js", ".html", ".css", ".cpp", ".c", ".h",
    ".hpp", ".cu", ".cuh", ".sh", ".ps1", ".cmd", ".bat", ".sql",
    ".ptx", ".glsl", ".expect",
}
CONFIG_SUFFIXES = {".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".xml", ".gradle", ".properties"}
EXCLUDED_DIRS = {"vendor", "vendored", "third_party", "node_modules", "generated", "build", "dist", "__pycache__"}
EXCLUDED_NAMES = {"gradlew", "gradlew.bat", "package-lock.json", "gradle.lockfile"}
HTTP_DECORATORS = {"route", "get", "post", "put", "delete", "patch"}
PREFIX_MODULES = ("ghost_tesla_ai/", "genesis/", "release-sidecars/", "optional-intelligence/")
MOBILE = "companion/ghost-v10/"


def git(*args):
    return subprocess.check_output(["git", *args])


def classify(path):
    if path.name in EXCLUDED_NAMES or EXCLUDED_DIRS.intersection(path.parts):
        return None
    if path.suffix == ".md":
        return "documentation"
    if (path.suffix in CONFIG_SUFFIXES or path.name.endswith((".gradle.kts", ".service.in", ".timer.in",
            ".service", ".timer")) or path.name.startswith("requirements") or path.name in {"CMakeLists.txt", "CITATION.cff"}):
        return "configuration"
    if path.suffix in SOURCE_SUFFIXES:
        return "source"
    return None


def python_inventory(text, path):
    tree = ast.parse(text, str(path))
    tests = sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
                for node in ast.walk(tree))
    routes = set()
    if str(path).replace("\\", "/").startswith(PREFIX_MODULES):
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in node.decorator_list:
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                    continue
                if (call.func.attr in HTTP_DECORATORS and call.args and isinstance(call.args[0], ast.Constant)
                        and isinstance(call.args[0].value, str) and call.args[0].value.startswith("/")):
                    routes.add((ast.unparse(call.func.value), call.func.attr, call.args[0].value))
    return tests, len(routes)


def report(ref, cloc, release_assets):
    commit = git("rev-parse", f"{ref}^{{commit}}").decode().strip()
    listing = git("ls-tree", "-r", "-z", commit).decode().split("\0")
    blobs = {}
    for entry in filter(None, listing):
        attributes, name = entry.split("\t", 1)
        mode, kind, oid = attributes.split()
        path = Path(name)
        category = classify(path)
        if mode in {"100644", "100755"} and kind == "blob" and category:
            blobs[path] = (oid, category)

    # Git objects, not working-tree encodings or line endings.
    oids = list(dict.fromkeys(oid for oid, _ in blobs.values()))
    raw = subprocess.check_output(["git", "cat-file", "--batch"], input=("\n".join(oids) + "\n").encode())
    pos = 0
    files = {}
    for oid in oids:
        end = raw.index(b"\n", pos)
        size = int(raw[pos:end].split()[-1])
        files[oid] = raw[end + 1:end + 1 + size]
        pos = end + 2 + size

    totals = Counter()
    fingerprints = set()
    mobile = {}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for path, (oid, category) in sorted(blobs.items(), key=lambda item: item[0].as_posix()):
            data = files[oid].replace(b"\r\n", b"\n")
            if b"\0" in data:
                continue
            text = data.decode("utf-8-sig")
            name = path.as_posix()
            if category != "source":
                totals[f"{category}_files"] += 1
                totals[f"{category}_nonblank_lines"] += sum(bool(line.strip()) for line in text.splitlines())
                if name.startswith("systemd/templates/") and name.endswith((".service.in", ".timer.in")):
                    totals["service_templates" if name.endswith(".service.in") else "timer_templates"] += 1
                if name.startswith(MOBILE) and name.endswith("/src/main/AndroidManifest.xml"):
                    manifest = ET.fromstring(text).find("application")
                    if manifest is not None:
                        components = [node for node in manifest if node.tag in {"activity", "service", "receiver", "provider", "activity-alias"}]
                        counts = Counter(node.tag for node in components)
                        for node in components:
                            permission = node.get("{http://schemas.android.com/apk/res/android}permission", "")
                            if permission.endswith("BIND_TILE_PROVIDER"):
                                counts["tile_providers"] += 1
                            if permission.endswith("BIND_COMPLICATION_PROVIDER"):
                                counts["complication_providers"] += 1
                        mobile[path.parts[2]] = dict(sorted(counts.items()))
                continue
            fingerprint = hashlib.sha256(data.strip()).digest()
            if fingerprint in fingerprints:
                totals["identical_sources_excluded"] += 1
                continue
            fingerprints.add(fingerprint)
            local_file = root / path
            local_file.parent.mkdir(parents=True, exist_ok=True)
            local_file.write_bytes(data)
            if path.suffix == ".py":
                tests, routes = python_inventory(text, path)
                totals["python_modules"] += 1
                totals["python_test_declarations"] += tests
                totals["static_http_route_declarations"] += routes
            if path.suffix in {".kt", ".java"}:
                totals["jvm_test_annotations"] += len(re.findall(r"(?m)^\s*@(?:org\.junit\.)?Test\b", text))
            if path.suffix in {".cu", ".cuh", ".cpp", ".ptx", ".glsl"}:
                totals["cuda_and_native_sources"] += 1
        counts = json.loads(subprocess.check_output([*cloc, "--quiet", "--json", "--skip-uniqueness", "."], cwd=root))

    summary = counts.pop("SUM")
    tool_version = subprocess.check_output([*cloc, "--version"], text=True).strip()
    counts.pop("header")
    return {
        "source_commit": commit, "cloc_version": tool_version,
        "source_files": summary["nFiles"], "source_lines": summary["code"],
        "languages": {key: {"files": item["nFiles"], "code": item["code"]} for key, item in sorted(counts.items())},
        "inventory": dict(sorted(totals.items())), "mobile_manifest": mobile,
        "release_assets": release_assets,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD", help="Git tree to measure")
    parser.add_argument("--cloc-script", type=Path, help="Use Perl with this cloc script")
    parser.add_argument("--release-assets", type=Path, help="Optional GitHub release metadata JSON")
    options = parser.parse_args()
    cloc = ["perl", str(options.cloc_script.resolve())] if options.cloc_script else ["cloc"]
    assets = None
    if options.release_assets:
        release = json.loads(options.release_assets.read_text(encoding="utf-8-sig"))
        assets = {"tag": release["tag_name"], "uploaded": sum(a["state"] == "uploaded" for a in release["assets"])}
    print(json.dumps(report(options.ref, cloc, assets), indent=2))


if __name__ == "__main__":
    main()
