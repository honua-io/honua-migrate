"""Run one pinned sample through the public migration CLI and Chromium."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
from urllib.parse import quote, urlsplit

import requests

from drift import published_sample
from scratch import QualificationBlocked, disposable_server, qualify

from honua_migrate.app_run import verified_bindings

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
JS = ROOT / "packages/javascript"
MANIFEST = json.loads((HERE / "samples.json").read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def build_env():
    # Upstream install scripts and browser processes get no migration credentials.
    return {
        k: os.environ[k]
        for k in ("HOME", "PATH", "LANG", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH", "CI")
        if k in os.environ
    }


def prepare(sample, directory, mirror):
    spec = MANIFEST["samples"][sample]
    directory.mkdir()
    if "layout" in spec:
        repo = mirror or directory.parent / "upstream.git"
        if mirror is None:
            subprocess.run(
                ["git", "init", "--bare", repo], check=True, stdout=subprocess.DEVNULL
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    repo,
                    "fetch",
                    "--depth=1",
                    MANIFEST["repository"],
                    MANIFEST["revision"],
                ],
                check=True,
            )
        archive = directory.parent / "source.tar"
        subprocess.run(
            [
                "git",
                "-C",
                repo,
                "archive",
                "-o",
                archive,
                MANIFEST["revision"] + ":layouts/" + spec["layout"],
            ],
            check=True,
        )
        with tarfile.open(archive) as tar:
            if any(not (item.isdir() or item.isfile()) for item in tar):
                raise ValueError("Unexpected non-regular source entry")
            tar.extractall(directory, filter="data")
        archive.unlink()
        return MANIFEST["revision"]
    if "sourcePage" in spec:
        page = published_sample(spec["sourcePage"])
        if hashlib.sha256(page.encode()).hexdigest() != spec["pageSha256"]:
            raise ValueError("Published demo differs from the registered digest")
        (directory / "index.html").write_bytes(page.encode())
        return spec["pageSha256"]
    fixture = JS / "upstream/test/fixtures/esri-current-samples" / sample / "index.html"
    if digest(fixture) != spec["sha256"]:
        raise ValueError("Demo snapshot differs from the registered digest")
    page = fixture.read_text().replace("%CDN%", MANIFEST["demoCdn"])
    (directory / "index.html").write_text(
        page.replace("%title%", sample).replace(
            "%PROD_NAME_LONG%", "ArcGIS Maps SDK for JavaScript"
        )
    )
    return spec["sha256"]


def build(source, dest, sample, *, migrated=False):
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".git"))
    package = dest / "package.json"
    if not package.exists():
        return dest, None
    spec = MANIFEST["samples"][sample]
    lock = dest / "package-lock.json"
    if not lock.exists() and "lock" in spec:
        shutil.copyfile(HERE / "locks" / (spec["lock"] + ".json"), lock)
    options = dict(cwd=dest, env=build_env(), check=True)
    # Let npm reconcile only a changed manifest in the generated patch. Capture its lock digest.
    manifest = json.loads(package.read_text())
    locked = json.loads(lock.read_text())["packages"][""] if lock.is_file() else {}
    if migrated and any(
        manifest.get(key, {}) != locked.get(key, {})
        for key in (
            "dependencies",
            "devDependencies",
            "optionalDependencies",
            "peerDependencies",
        )
    ):
        subprocess.run(
            [
                "npm",
                "install",
                "--package-lock-only",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
            ],
            **options,
        )
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], **options)
    subprocess.run(["npm", "run", "build"], **options)
    if not (dest / "dist/index.html").is_file():
        raise ValueError("Build did not produce dist/index.html")
    return dest / "dist", digest(lock)


def snapshot_evidence(site, delivery, interaction):
    """Independently decode the operational assets shipped in the patched build."""
    if delivery == "feature-service":
        return {}
    required = (
        {"cog": (".tif", ".tiff")}
        if delivery == "cog"
        else {"pmtiles": (".pmtiles",), "geoparquet": (".parquet", ".geoparquet")}
    )
    evidence = {}
    for kind, suffixes in required.items():
        files = [
            p for p in site.rglob("*") if p.suffix.lower() in suffixes and p.is_file()
        ]
        if not files:
            raise QualificationBlocked(f"Patched build contains no {kind} asset")
        if len(files) != 1:
            raise ValueError(f"Expected one operational {kind} asset for this sample")
        path = files[0]
        if not path.resolve().is_relative_to(site.resolve()):
            raise ValueError("Snapshot asset escapes the build directory")
        asset = {
            "path": "/" + path.relative_to(site).as_posix(),
            "size": path.stat().st_size,
        }
        if kind == "cog":
            info = json.loads(subprocess.check_output(["gdalinfo", "-json", path]))
            if (
                info.get("metadata", {}).get("IMAGE_STRUCTURE", {}).get("LAYOUT")
                != "COG"
            ):
                raise ValueError("Raster lacks COG layout")
            lon, lat = interaction["lonLat"]
            value = subprocess.check_output(
                [
                    "gdallocationinfo",
                    "-b",
                    "1",
                    "-wgs84",
                    "-valonly",
                    path,
                    str(lon),
                    str(lat),
                ]
            )
            asset["temperature"] = float(value)
            if not math.isfinite(asset["temperature"]):
                raise ValueError("COG lacks a temperature at the baseline location")
        else:
            info = json.loads(
                subprocess.check_output(["ogrinfo", "-ro", "-json", "-al", "-so", path])
            )
            driver = {"geoparquet": "Parquet", "pmtiles": "PMTiles"}[kind]
            layers = info["layers"]
            if (
                info["driverShortName"] != driver
                or len(layers) != 1
                or not layers[0]["geometryFields"]
            ):
                raise ValueError(f"Invalid {kind} spatial layer")
            if kind == "geoparquet":
                layer = layers[0]["name"].replace('"', '""')
                sql = f'SELECT fuel1, COUNT(*) AS n FROM "{layer}" GROUP BY fuel1'
                result = json.loads(
                    subprocess.check_output(
                        [
                            "ogrinfo",
                            "-ro",
                            "-json",
                            "-features",
                            "-dialect",
                            "SQLite",
                            "-sql",
                            sql,
                            path,
                        ]
                    )
                )
                asset["fuelCounts"] = [
                    f["properties"] for f in result["layers"][0]["features"]
                ]
            else:
                with path.open("rb") as stream:
                    header = stream.read(127)
                if len(header) != 127 or header[:8] != b"PMTiles\x03":
                    raise ValueError("Expected a PMTiles v3 header")
                start, length = struct.unpack_from("<QQ", header, 56)
                if start < 127 or not length or start + length > asset["size"]:
                    raise ValueError("Invalid PMTiles tile data section")
                asset.update(tileStart=start, tileEnd=start + length - 1)
        evidence[kind] = asset
    return evidence


def observe(
    site,
    sample,
    out,
    phase,
    target=None,
    bindings=None,
    interaction=None,
    delivery="feature-service",
):
    config = out / (phase + "-config.json")
    result = out / (phase + ".json")
    write_json(
        config,
        dict(
            site=str(site),
            sample=sample,
            phase=phase,
            delivery=delivery,
            snapshots=snapshot_evidence(site, delivery, interaction or {})
            if phase != "baseline"
            else {},
            target=target,
            bindings=bindings or {},
            expectedLayers=MANIFEST["samples"]
            .get(sample, {})
            .get("expectedLayers", []),
            interaction=interaction or {},
            output=str(result),
        ),
    )
    subprocess.run(
        ["node", JS / "upstream/scripts/real-app-browser.mjs", config],
        env=build_env(),
        check=True,
    )
    return json.loads(result.read_text())


def check_inventory(plan, expected):
    discovered = {
        action["source"]
        for action in plan["actions"]
        if action["kind"] == "submit-layer"
    }
    missing = set(expected) - discovered
    if missing:
        raise ValueError(
            "Discovery missed registered layers: " + ", ".join(sorted(missing))
        )


def check_formats(plan, spec):
    found = {
        item["source"]: item["candidates"]
        for item in plan["actions"][0]["formatCandidates"]
    }
    for source, formats in spec.get("formatCandidates", {}).items():
        if not set(formats).issubset(found.get(source, ())):
            raise ValueError("Discovery missed an expected format candidate")
    return found


def check_sources(plan, rights, additional=()):
    """Only import layers whose data reuse grant the operator has recorded."""
    approved = json.loads(rights.read_text()) if rights else {}
    if not isinstance(approved, dict):
        raise ValueError("Expected a JSON object mapping layer URLs to reuse grants")
    sources = {a["source"] for a in plan["actions"][1:]}.union(additional)
    missing = [
        s
        for s in sources
        if not isinstance(approved.get(s), str) or not approved[s].strip()
    ]
    if missing:
        raise QualificationBlocked(
            f"{len(missing)} planned source layers lack a recorded data reuse grant"
        )
    if not sources:
        raise ValueError("Plan discovered no importable source layers")


def enable_test_reads(target, bindings):
    """Make verified publications readable by the browser on a disposable loopback server."""
    if urlsplit(target).hostname not in {"127.0.0.1", "::1"}:
        raise ValueError("Test read access requires a disposable loopback target")
    with requests.Session() as session:
        session.trust_env = False
        for service in sorted({binding["serviceId"] for binding in bindings.values()}):
            response = session.put(
                f"{target.rstrip('/')}/api/v1/admin/services/{quote(service, safe='')}/access-policy",
                headers={"X-API-Key": os.environ["HONUA_API_KEY"]},
                json={"allowAnonymous": True, "allowAnonymousWrite": False},
                timeout=15,
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise ValueError(
                    f"Could not enable browser reads for {service} (HTTP {response.status_code})"
                )


def engine_env(out):
    engine = JS / "dist/migration/cli.js"
    if not engine.is_file():
        raise ValueError("Install the Python CLI and build packages/javascript")
    binary = out / "bin"
    binary.mkdir()
    shim = binary / "honua-js-migrate"
    shim.write_text("#!/bin/sh\nexec node " + shlex.quote(str(engine)) + ' "$@"\n')
    shim.chmod(0o700)
    return {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"]}


def run(args, out, report):
    source = out / "original"
    report["sourceRevision"] = prepare(args.sample, source, args.git_mirror)
    cli = shutil.which("honua-migrate")
    migration = out / "migration"
    discovery = out / "discovery"
    plan_file = discovery / "plan.json"
    run_file = migration / "run.json"
    if args.target:
        if not cli:
            raise ValueError("Put the installed honua-migrate CLI on PATH")
        report["stage"] = "discovery"
        subprocess.run(
            [
                cli,
                "app",
                source,
                "--target",
                args.target,
                "--mode",
                args.mode,
                "--output",
                discovery,
            ],
            check=True,
        )
        plan = json.loads(plan_file.read_text())
        report["plannedLayers"] = len(plan["actions"]) - 1
        report["inventoryHolds"] = len(plan["actions"][0]["holds"])
        check_inventory(plan, MANIFEST["samples"][args.sample]["expectedLayers"])
        formats = check_formats(plan, MANIFEST["samples"][args.sample])
        report["formatCandidates"] = sorted(
            {f for values in formats.values() for f in values}
        )
        if args.plan_only:
            report["status"] = "plan-only"
            return
    report["stage"] = "baseline-build"
    baseline, report["baselineLock"] = build(
        source, out / "baseline-build", args.sample
    )
    report["stage"] = "baseline-browser"
    original = observe(baseline, args.sample, out, "baseline")
    if args.baseline_only:
        report["status"] = "baseline-only"
        return
    report["stage"] = "source-rights"
    check_sources(
        plan, args.source_rights, formats if args.delivery != "feature-service" else ()
    )
    report["stage"] = "deployment"
    with disposable_server(args.compose, args.port, 4173) as image:
        report["serverImageId"] = image
        run_migration(
            args,
            out,
            report,
            cli,
            source,
            migration,
            plan,
            plan_file,
            run_file,
            original,
        )


def run_migration(
    args, out, report, cli, source, migration, plan, plan_file, run_file, original
):
    report["stage"] = "migrate"
    env = engine_env(out)
    proc = subprocess.run(
        [
            cli,
            "app",
            source,
            "--target",
            args.target,
            "--mode",
            args.mode,
            "--output",
            migration,
            "--reviewed-plan",
            plan_file,
            "--yes",
            "--max-wait",
            str(args.max_wait),
        ],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    report["migrationExit"] = proc.returncode
    if proc.returncode not in (0, 10) or not (migration / "app.patch").is_file():
        raise ValueError("Migration did not produce a patch")
    bindings = verified_bindings(plan, run_file, args.max_wait)
    if set(bindings) != {a["source"] for a in plan["actions"][1:]}:
        raise ValueError("Published layer bindings differ from the approved imports")
    report["publishedLayers"] = len(bindings)
    report["metadataGaps"] = json.loads(proc.stdout.splitlines()[-1])["metadataGaps"]
    if args.allow_test_reads:
        report["stage"] = "browser-access"
        enable_test_reads(args.target, bindings)
    report["stage"] = "patch"
    copy = out / "patched"
    shutil.copytree(source, copy)
    # An isolated repository anchors git apply even when output is inside another checkout.
    subprocess.run(["git", "init", "-q", copy], check=True)
    patch = migration / "app.patch"
    if patch.stat().st_size:
        subprocess.run(["git", "-C", copy, "apply", "--recount", patch], check=True)
    if args.mode == "honua-native":
        subprocess.run(
            ["node", JS / "upstream/scripts/real-app-native.mjs", copy], check=True
        )
    report["stage"] = "target-build"
    site, report["targetLock"] = build(
        copy, out / "target-build", args.sample, migrated=True
    )
    report["stage"] = "target-browser"
    target = observe(
        site,
        args.sample,
        out,
        args.mode,
        args.target,
        bindings,
        original.get("interaction"),
        args.delivery,
    )
    report["verifiedQueries"] = target["verifiedQueries"]
    report["verifiedAssetReads"] = target["verifiedAssetReads"]
    if original["behaviorDigest"] != target["behaviorDigest"]:
        raise ValueError("User-visible results differ from the upstream baseline")
    if proc.returncode == 10:
        holds = json.loads(proc.stdout.splitlines()[-1])["holds"]
        covered = {"Pending browser verification."}
        if report["targetLock"]:
            covered.update(
                {"Pending install verification.", "Pending build verification."}
            )
        if not holds:
            raise ValueError("Partial CLI result is missing its holds")
        report["holdCount"] = len(set(holds) - covered)
        if report["holdCount"]:
            report["stage"] = "manual-work"
            raise QualificationBlocked("CLI reported outstanding migration work")
    report.update(status="passed", stage="complete")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("sample", choices=MANIFEST["samples"])
    p.add_argument("--output", type=Path, help="New directory for the summary only")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--baseline-only", action="store_true")
    group.add_argument("--target", help="Target URL for discovery only")
    group.add_argument(
        "--compose", type=Path, help="Honua Compose file for a disposable import"
    )
    p.add_argument("--port", type=int, default=18480)
    p.add_argument(
        "--plan-only",
        action="store_true",
        help="Run discovery against the sample without writing imports",
    )
    p.add_argument(
        "--source-rights",
        type=Path,
        help="JSON mapping exact source layer URLs to data reuse grants",
    )
    p.add_argument(
        "--mode", choices=["honua-native", "honua-compat"], default="honua-native"
    )
    p.add_argument(
        "--git-mirror", type=Path, help="Local checkout containing the pinned commit"
    )
    p.add_argument("--delivery", choices=["feature-service", "vector-snapshots", "cog"])
    p.add_argument("--max-wait", default=300, type=int)
    p.add_argument(
        "--allow-test-reads",
        action="store_true",
        help="Enable anonymous reads on imported services on a disposable loopback target",
    )
    args = p.parse_args()
    imagery = args.sample == "layers-imagery-pixelvalues"
    args.delivery = args.delivery or ("cog" if imagery else "feature-service")
    if (args.delivery == "cog") != imagery or (
        args.delivery == "vector-snapshots" and args.sample != "dashboard"
    ):
        p.error(
            "COG applies to the imagery sample and vector snapshots apply to Dashboard"
        )
    if args.target and not args.plan_only:
        p.error("Full imports require --compose")
    if args.compose:
        if args.plan_only:
            p.error("--plan-only takes --target")
        args.target = f"http://127.0.0.1:{args.port}"
    if args.allow_test_reads and (
        args.plan_only
        or urlsplit(args.target or "").hostname not in {"127.0.0.1", "::1"}
    ):
        p.error("--allow-test-reads requires a live target at 127.0.0.1 or [::1]")
    if args.plan_only and not args.target:
        p.error("--plan-only needs --target")
    if args.target:
        u = urlsplit(args.target)
        if (
            u.scheme not in {"http", "https"}
            or not u.hostname
            or u.username
            or u.password
            or u.query
            or u.fragment
        ):
            p.error("Use a credential-free HTTP(S) target URL")
        if u.hostname in {"127.0.0.1", "localhost", "::1"} and u.port == 4173:
            p.error("Port 4173 belongs to the sample app")
    return qualify(args, run)


if __name__ == "__main__":
    sys.exit(main())
