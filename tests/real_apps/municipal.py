"""Try the public city app first, then qualify its reviewed layer on throwaway Honua."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import quote

import requests

from boundary import record_import_failure
from formats import published_snapshot
from honua_migrate.published_metadata import read_json
from honua_migrate.timing import timed
from run import JS, enable_test_reads, engine_env
from scratch import QualificationBlocked, disposable_server, qualify


CASES = {
    "cambridge-gardens": {
        "page": "https://cambridgegis.maps.arcgis.com/apps/mapviewer/index.html?layers=56333c503f3c401a99716ab045f74a63",
        "fallback": "https://cambridgegis.maps.arcgis.com/home/item.html?id=56333c503f3c401a99716ab045f74a63",
        "layer": "https://services1.arcgis.com/WnzC35krSYGuYov4/arcgis/rest/services/Community_Gardens/FeatureServer/0",
        "download": "56333c503f3c401a99716ab045f74a63_0",
    },
    "philly-wifi": {
        "page": "https://www.phila.gov/wifi/",
        "fallback": (
            "https://github.com/CityOfPhiladelphia/wifi-finder/tree/"
            "eb8ff2add456d38e56b8d9878781acb748593d21"
        ),
        "layer": (
            "https://services.arcgis.com/fLeGjb7u4uXqeF9q/arcgis/rest/services/"
            "free_city_wifi_locations/FeatureServer/0"
        ),
        "download": "9632f88253da4c03afeda9e8be5cb064_0",
    },
    "raleigh-art": {
        "page": "https://raleighnc.gov/arts/services/municipal-art-collection",
        "fallback": "https://www.arcgis.com/home/item.html?id=7bfb2fd16afc4fbbae5ce4ca39c7a89d",
        "layer": "https://services.arcgis.com/v400IkDOw1ad7Yad/arcgis/rest/services/Public_Art_view_publicc/FeatureServer/0",
        "file_url": "https://opendata.arcgis.com/datasets/4d4e7ef8231743c58d7823d481cc7b6c_0.geojson",
    },
    "seattle-p-patch": {
        "page": "https://www.seattle.gov/neighborhoods/p-patch-gardening/map-of-gardens",
        "fallback": (
            "https://seattlecitygis.maps.arcgis.com/apps/Embed/index.html"
            "?webmap=73a5e4bb473440e28778c4915851d7ed"
        ),
        "layer": "https://services.arcgis.com/ZOyb2t4B0UYuYNYH/arcgis/rest/services/P_Patch/FeatureServer/0",
        "download": "ff702d9bf6194de3909789e51bb3b937_0",
    },
}


def compare_download(case):
    source = read_json(
        case["layer"] + "/query",
        params={"f": "json", "where": "1=1", "returnIdsOnly": "true"},
    )
    ids = set(source["objectIds"])
    result = {"sourceRecords": len(ids)}
    url = case.get("file_url")
    params = None
    if url is None:
        url = (
            f"https://hub.arcgis.com/api/v3/datasets/{case['download']}/downloads/data"
        )
        params = {"format": "geojson", "spatialRefId": 4326, "where": "1=1"}
    # Hub redirects downloads to storage. Keep all contents and IDs in memory.
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(url, params=params, timeout=30, stream=True) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > 8 << 20:
                        raise ValueError("Download too large for this fixture")
        doc = json.loads(body)
        if doc["type"] != "FeatureCollection":
            raise ValueError("Expected GeoJSON")
        rows = doc["features"]
        file_ids = {row["properties"][source["objectIdFieldName"]] for row in rows}
        crs = doc.get("crs", {}).get("properties", {}).get("name")
        if crs in {"EPSG:3857", "EPSG:4326"}:
            result["downloadCrs"] = crs
        result.update(
            downloadRecords=len(rows),
            missingFromDownload=len(ids - file_ids),
            onlyInDownload=len(file_ids - ids),
            duplicateIdsInDownload=len(rows) - len(file_ids),
        )
    except (requests.RequestException, ValueError, KeyError, TypeError):
        result["downloadComparison"] = "unavailable"
    return result


def run(args, out, report):
    case = CASES[args.sample]
    report["sourceComparison"] = compare_download(case)
    times = report["timingsSeconds"]
    target = f"http://127.0.0.1:{args.port}"
    report["stage"] = "discovery"
    attempts = report["discoveryAttempts"] = {}
    with timed(times, "discovery"):
        for entry in ("page", "fallback"):
            cmd = [
                "honua-migrate",
                "app",
                case[entry],
                "--target",
                target,
                "--mode",
                args.mode,
            ]
            discovery = out / entry
            attempt = subprocess.run([*cmd, "--output", discovery])
            attempts[entry] = {"exit": attempt.returncode}
            if attempt.returncode:
                continue
            plan_file = discovery / "plan.json"
            plan = json.loads(plan_file.read_text())
            imports = [
                a["source"] for a in plan["actions"] if a["kind"] != "app-inventory"
            ]
            attempts[entry].update(
                imports=len(imports), holds=len(plan["actions"][0]["holds"])
            )
            if imports == [case["layer"]]:
                break
            if imports:
                raise QualificationBlocked(
                    "Discovered imports differ from the reviewed city layer."
                )
        else:
            raise QualificationBlocked(
                "Neither entry point discovered the reviewed city layer."
            )

    if args.sample == "raleigh-art":
        # Only public inventory features are in scope for this attachment-backed map.
        report["stage"] = "snapshot"
        with timed(times, "snapshot"):
            dest = out / "snapshot"
            fields = ["Title", "Artist", "Address"]
            receipt = published_snapshot(
                dest,
                case["layer"],
                layer_record_required=False,
                download_url=case["file_url"],
                point_fields=fields,
            )
            groups = read_json(
                case["layer"] + "/queryAttachments",
                params={
                    "definitionExpression": "1=1",
                    "returnCountOnly": "true",
                    "f": "json",
                },
            )["attachmentGroups"]
            report["snapshot"] = {
                "format": receipt["format"],
                "features": receipt["features"],
                "dataSource": receipt["dataSource"],
                "publishedMetadata": "matched",
                "featureIds": "matched",
                "catalogFields": fields,
                "locations": "matched",
                "publishedAttachments": sum(g["count"] for g in groups),
                "featuresWithAttachments": len(groups),
                "downloadedAttachments": 0,
            }
        report.update(stage="complete", status="partial", nativeBrowser="unverified")
        return 10

    report["stage"] = "deployment"
    with disposable_server(args.compose, args.port, 4173, times) as image:
        report["serverImageId"] = image
        dest = out / "migration"
        report["stage"] = "migration"
        with timed(times, "migration"):
            argv = [
                *cmd,
                "--output",
                dest,
                "--reviewed-plan",
                plan_file,
                "--yes",
                "--max-wait",
                "180",
            ]
            garden = args.sample == "seattle-p-patch"
            if garden:
                if entry != "page":
                    raise QualificationBlocked(
                        "The city page did not discover the map."
                    )
                module = JS / "upstream/scripts/municipal-browser.mjs"
                probe = out / "probe.mjs"
                probe.write_text(
                    "import { verifyGarden } from "
                    + json.dumps(module.as_uri())
                    + ";\nawait verifyGarden("
                    + json.dumps(str(out))
                    + ");\n"
                )
                argv.extend(["--browser-probe", probe, "--compare-browser"])
            env = engine_env(out)
            with subprocess.Popen(argv, env=env) as proc:
                try:
                    deadline = time.monotonic() + 480
                    if garden:
                        while proc.poll() is None and not (dest / "app.patch").exists():
                            if time.monotonic() >= deadline:
                                raise TimeoutError
                            time.sleep(0.25)
                        publications = dest / "app-published-metadata.json"
                        if publications.is_file():
                            layers = json.loads(publications.read_text())["layers"]
                            enable_test_reads(
                                target,
                                {case["layer"]: layers[case["layer"]]["binding"]},
                            )
                    proc.wait(timeout=max(1, deadline - time.monotonic()))
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
        report["cliExit"] = proc.returncode
        report["patchGenerated"] = (dest / "app.patch").is_file()
        metrics = dest / "app-metrics.json"
        if metrics.is_file():
            values = json.loads(metrics.read_text())
            report["model"] = values["model"]
            report["migrationTimingsSeconds"] = values.get("timingsSeconds", {})
        record_import_failure(target, plan, dest / "run.json", report)
        publications = dest / "app-published-metadata.json"
        if not publications.is_file():
            raise QualificationBlocked("No verified publication to read back.")
        layer = json.loads(publications.read_text())["layers"][case["layer"]]
        report["metadataGaps"] = layer["gaps"]
        if "fieldDifferences" in layer:
            report["fieldDifferences"] = layer["fieldDifferences"]
        binding = layer["binding"]
        path = quote(binding.get("servicePath") or binding["serviceId"], safe="/")
        count = read_json(
            f"{target}/rest/services/{path}/FeatureServer/{binding['layerId']}/query",
            headers={"X-API-Key": os.environ["HONUA_API_KEY"]},
            params={"f": "json", "where": "1=1", "returnCountOnly": "true"},
        )["count"]
        report["targetRecords"] = count
        if count != report["sourceComparison"]["sourceRecords"]:
            raise QualificationBlocked("Target count differs from the live source.")
        if proc.returncode not in (0, 10):
            raise RuntimeError("Unexpected migration exit")
        report["nativeBrowser"] = "unverified"
        if garden:
            checks = report["browserChecks"] = {}
            for phase in ("baseline", "honua-native"):
                receipt = out / (phase + "-checks.json")
                if receipt.is_file():
                    checks[phase] = json.loads(receipt.read_text())
            verification = dest / "app-verification.json"
            if verification.is_file():
                result = json.loads(verification.read_text())
                report["verificationStages"] = result["stages"]
                report["comparison"] = result["comparison"]
            if report.get("comparison", {}).get("status") != "passed":
                raise QualificationBlocked(
                    "Source and target browser comparison did not pass."
                )
            report["nativeBrowser"] = "passed"
    report.update(stage="complete", status="partial")
    return 10


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", choices=CASES)
    parser.add_argument("--compose", type=Path)
    parser.add_argument("--port", default=18880, type=int)
    parser.add_argument("--output", type=Path)
    parser.set_defaults(mode="honua-native")
    options = parser.parse_args()
    if options.sample != "raleigh-art" and options.compose is None:
        parser.error("--compose is required for a service import")
    raise SystemExit(qualify(options, run))
