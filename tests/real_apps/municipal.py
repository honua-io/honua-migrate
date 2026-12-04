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
from honua_migrate.services import sdk_import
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


def published_ids(inventory):
    ids = inventory.get("objectIds")
    if (
        inventory.get("exceededTransferLimit")
        or not isinstance(ids, list)
        or any(type(i) is not int for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise QualificationBlocked("Object ID inventory is incomplete or invalid.")
    return set(ids)


def compare_download(case):
    source = read_json(
        case["layer"] + "/query",
        params={"f": "json", "where": "1=1", "returnIdsOnly": "true"},
    )
    ids = published_ids(source)
    oid = source.get("objectIdFieldName")
    if not isinstance(oid, str) or not oid:
        raise QualificationBlocked("Source object ID field is unavailable.")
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
        file_ids = {row["properties"][oid] for row in rows}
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
    return result, ids, oid


def page_metadata_error(page, source_oid, source_display):
    fields = page.get("fields")
    if (
        page.get("objectIdFieldName") != source_oid
        or not isinstance(fields, list)
        or [
            (field.get("name"), field.get("type"))
            for field in fields
            if isinstance(field, dict)
            and (
                field.get("type") == "esriFieldTypeOID"
                or (
                    isinstance(field.get("name"), str)
                    and field["name"].casefold() == source_oid.casefold()
                )
            )
        ]
        != [(source_oid, "esriFieldTypeOID")]
    ):
        return "Paged target ID metadata differs from the live source."
    if (
        isinstance(source_display, str)
        and page.get("displayFieldName") != source_display
    ):
        return "Paged target display field differs from the live source."
    return None


def verify_target_ids(query, headers, expected, source_oid, source_display, report):
    params = {"f": "json", "where": "1=1"}
    report["sourceIdProjectionVerified"] = False
    count = read_json(
        query, headers=headers, params={**params, "returnCountOnly": "true"}
    ).get("count")
    report["targetRecords"] = count if type(count) is int else None
    if type(count) is not int or count != len(expected):
        raise QualificationBlocked("Target count differs from the live source.")
    inventory = read_json(
        query, headers=headers, params={**params, "returnIdsOnly": "true"}
    )
    report["targetIdFieldMatches"] = inventory.get("objectIdFieldName") == source_oid
    target_ids = published_ids(inventory)
    report["missingTargetIds"] = len(expected - target_ids)
    report["unexpectedTargetIds"] = len(target_ids - expected)
    if target_ids != expected:
        raise QualificationBlocked("Target object IDs differ from the live source.")
    # Even small city layers must exercise the same offset boundary as a client.
    page_size = min(32, max(1, (count + 1) // 2))
    ordered = sorted(expected)
    folded_oid = source_oid.casefold()
    offset = 0
    report["targetIdPages"] = 0
    report["targetPagedIdsMatch"] = False
    projection_error = None
    while True:
        page = read_json(
            query,
            headers=headers,
            params={
                **params,
                "outFields": source_oid,
                "returnGeometry": "false",
                "orderByFields": source_oid + " ASC",
                "resultOffset": offset,
                "resultRecordCount": page_size,
            },
        )
        projection_error = projection_error or page_metadata_error(
            page, source_oid, source_display
        )
        rows = page.get("features")
        if not isinstance(rows, list) or len(rows) > page_size:
            raise QualificationBlocked("Target feature page is invalid.")
        actual = []
        for row in rows:
            attributes = row.get("attributes") if isinstance(row, dict) else None
            matching_keys = (
                [key for key in attributes if key.casefold() == folded_oid]
                if isinstance(attributes, dict)
                else []
            )
            if len(matching_keys) != 1:
                raise QualificationBlocked(
                    "Paged target features differ from the live source."
                )
            key = matching_keys[0]
            if key != source_oid and projection_error is None:
                projection_error = (
                    "Paged target ID field name differs from the live source."
                )
            actual.append(attributes[key])
        end = offset + len(actual)
        if (
            any(type(i) is not int for i in actual)
            or actual != ordered[offset:end]
            or (not actual and offset < count)
        ):
            raise QualificationBlocked(
                "Paged target features differ from the live source."
            )
        more = page.get("exceededTransferLimit", False)
        if type(more) is not bool:
            raise QualificationBlocked(
                "Target feature page has an invalid continuation flag."
            )
        report["targetIdPages"] += 1
        if not more:
            if end != count:
                raise QualificationBlocked(
                    "Paged target features differ from the live source."
                )
            report["targetPagedIdsMatch"] = True
            if projection_error:
                raise QualificationBlocked(projection_error)
            report["sourceIdProjectionVerified"] = True
            break
        if not actual:
            raise QualificationBlocked("Target feature paging did not terminate.")
        offset = end


def generated_patch(path):
    return path.is_file() and path.stat().st_size > 0


def municipal_qualified(report):
    source_count = report.get("sourceComparison", {}).get("sourceRecords", 0)
    stages = report.get("verificationStages", {})
    comparison = report.get("comparison", {})
    model = report.get("model")
    if not (
        all(
            type(report.get(key)) is int
            for key in (
                "cliExit",
                "targetRecords",
                "missingTargetIds",
                "unexpectedTargetIds",
                "targetIdPages",
            )
        )
        and report["cliExit"] == 0
        and report.get("patchGenerated") is True
        and isinstance(model, dict)
        and all(
            type(model.get(key)) is int and model[key] >= 0
            for key in (
                "invocations",
                "completedTurns",
                "inputTokens",
                "cachedInputTokens",
                "outputTokens",
            )
        )
        and report.get("importState") == "succeeded"
        and report.get("metadataGaps") == []
        and type(source_count) is int
        and source_count >= 2
        and report.get("targetRecords") == source_count
        and report.get("missingTargetIds") == 0
        and report.get("unexpectedTargetIds") == 0
        and report.get("targetIdFieldMatches") is True
        and report.get("sourceIdProjectionVerified") is True
        and report.get("targetPagedIdsMatch", True) is True
        and report.get("targetIdPages", 0) >= min(2, source_count)
        and all(
            stages.get(step) == "passed"
            for step in ("patch", "install", "build", "browser")
        )
        and comparison.get("status") == "passed"
        and type(comparison.get("verifiedQueries")) is int
    ):
        return False
    checks = report.get("browserChecks", {})
    baseline = checks.get("baseline", {})
    native = checks.get("honua-native", {})
    if baseline.get("stage") != "passed" or native.get("stage") != "passed":
        return False
    expected_counts = (
        baseline.get("devices", {}).get("desktop", {}).get("overlayCounts")
    )
    total_queries = 0
    for device in ("desktop", "mobile"):
        counts = baseline.get("devices", {}).get(device, {}).get("overlayCounts")
        result = native.get("devices", {}).get(device, {})
        native_counts = result.get("overlayCounts")
        if (
            not isinstance(counts, list)
            or len(counts) != 2
            or not all(type(count) is int and count > 0 for count in counts)
            or sum(counts) != source_count
            or counts != expected_counts
            or not isinstance(native_counts, list)
            or not all(type(count) is int for count in native_counts)
            or native_counts != counts
            or type(result.get("verifiedQueries")) is not int
            or result["verifiedQueries"] < len(counts)
        ):
            return False
        total_queries += result["verifiedQueries"]
    return total_queries == comparison["verifiedQueries"]


def run(args, out, report):
    case = CASES[args.sample]
    report.update(applyAttempts=0, discoveryRetries=0, humanEdits=0, firstPass=False)
    if args.sample != "raleigh-art":
        report["stage"] = "prerequisites"
        try:
            sdk_import.executable()
        except sdk_import.SdkImportError as error:
            raise QualificationBlocked(str(error)) from error
    report["stage"] = "source"
    report["sourceComparison"], source_ids, source_oid = compare_download(case)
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
            report["discoveryRetries"] = len(attempts)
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
                    + ", "
                    + json.dumps(
                        {"oid": source_oid, "ids": sorted(map(str, source_ids))}
                    )
                    + ");\n"
                )
                argv.extend(["--browser-probe", probe, "--compare-browser"])
            env = engine_env(out)
            report["applyAttempts"] += 1
            report["model"] = None  # Only the CLI receipt can account for this attempt.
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
        report["patchGenerated"] = generated_patch(dest / "app.patch")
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
            if report.get("comparison", {}).get("status") == "passed":
                report["nativeBrowser"] = "passed"
        report["stage"] = "targetReadback"
        binding = layer["binding"]
        path = quote(binding.get("servicePath") or binding["serviceId"], safe="/")
        verify_target_ids(
            f"{target}/rest/services/{path}/FeatureServer/{binding['layerId']}/query",
            {"X-API-Key": os.environ["HONUA_API_KEY"]},
            source_ids,
            source_oid,
            layer.get("layer", {}).get("displayField"),
            report,
        )
        if garden and report["nativeBrowser"] != "passed":
            report["stage"] = "browserComparison"
            raise QualificationBlocked(
                "Source and target browser comparison did not pass."
            )
    passed = municipal_qualified(report)
    report.update(
        stage="complete",
        status="passed" if passed else "partial",
        firstPass=(
            passed
            and report["applyAttempts"] == 1
            and report["discoveryRetries"] == 0
            and all(value == 0 for value in report["model"].values())
            and report["humanEdits"] == 0
        ),
    )
    return 0 if passed else 10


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
