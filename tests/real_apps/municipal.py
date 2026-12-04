"""Try the public city app first, then qualify its reviewed layer on throwaway Honua."""

import argparse
from collections import Counter, deque
import json
import os
import re
from pathlib import Path
import subprocess
import time
from urllib.parse import parse_qs, quote, urlsplit

import requests

from boundary import record_import_failure
from formats import published_snapshot
from honua_migrate.published_metadata import read_json
from honua_migrate.services import sdk_import
from honua_migrate.timing import timed
from run import JS, enable_test_reads, engine_env
from scratch import QualificationBlocked, disposable_server, qualify


POINT_VIEWER = "single-layer-point-viewer"
SEATTLE_OVERLAYS = "seattle-p-patch-overlays"
# The Seattle probe checks its two named, filtered overlays; the point probe checks one layer.
BROWSER_OVERLAYS = {POINT_VIEWER: 1, SEATTLE_OVERLAYS: 2}

CASES = {
    "cambridge-gardens": {
        "browser": POINT_VIEWER,
        "page": "https://cambridgegis.maps.arcgis.com/apps/mapviewer/index.html?layers=56333c503f3c401a99716ab045f74a63",
        "fallback": "https://cambridgegis.maps.arcgis.com/home/item.html?id=56333c503f3c401a99716ab045f74a63",
        "layer": "https://services1.arcgis.com/WnzC35krSYGuYov4/arcgis/rest/services/Community_Gardens/FeatureServer/0",
        "download": "56333c503f3c401a99716ab045f74a63_0",
    },
    "kentucky-libraries": {
        "page": "https://www.arcgis.com/apps/mapviewer/index.html?webmap=25955f3c24924155b6b3cc23af00bd21",
        "fallback": "https://www.arcgis.com/home/item.html?id=25955f3c24924155b6b3cc23af00bd21",
        "layer": "https://services3.arcgis.com/ghsX9CKghMvyYjBU/arcgis/rest/services/Ky_Libraries/FeatureServer/0",
        "download": "74a6e8a2b7b44ba2973a28ad51e9bdcb_0",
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
        "browser": SEATTLE_OVERLAYS,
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
        if not isinstance(rows, list):
            raise ValueError("Expected GeoJSON features")
        result["downloadRecords"] = len(rows)
        file_ids = set()
        for row in rows:
            key = row["properties"][oid]
            if type(key) is not int:
                result["downloadComparison"] = "invalidIds"
                return result, ids, oid
            file_ids.add(key)
        crs = doc.get("crs", {}).get("properties", {}).get("name")
        if crs in {"EPSG:3857", "EPSG:4326"}:
            result["downloadCrs"] = crs
        result.update(
            missingFromDownload=len(ids - file_ids),
            onlyInDownload=len(file_ids - ids),
            duplicateIdsInDownload=len(rows) - len(file_ids),
        )
    except (requests.RequestException, ValueError, KeyError, TypeError):
        result["downloadComparison"] = "unavailable"
    return result, ids, oid


def point_popup_inventory(case, oid, expected_ids):
    viewer = urlsplit(case["page"])
    query = parse_qs(viewer.query, keep_blank_values=True)
    items = [(kind, item) for kind in ("layers", "webmap") for item in query.get(kind, [])]
    if len(items) != 1 or not re.fullmatch(r"[a-fA-F0-9]{32}", items[0][1]):
        raise QualificationBlocked("The point proof requires one Map Viewer item.")
    kind, item = items[0]
    data = read_json(
        f"https://{viewer.netloc}/sharing/rest/content/items/{item}/data",
        params={"f": "json"},
    )
    layers = data.get("operationalLayers" if kind == "webmap" else "layers")
    if not isinstance(layers, list) or len(layers) != 1 or not isinstance(layers[0], dict):
        raise QualificationBlocked("The point proof requires one reviewed layer.")
    layer = layers[0]
    reviewed_url = case["layer"].rstrip("/")
    if kind == "webmap":
        if not isinstance(layer.get("url"), str) or layer["url"].rstrip("/") != reviewed_url:
            raise QualificationBlocked("The point proof requires the reviewed layer URL.")
    elif type(layer.get("id")) is not int or str(layer["id"]) != reviewed_url.rsplit("/", 1)[-1]:
        raise QualificationBlocked("The point proof requires the reviewed layer ID.")
    popup = layer.get("popupInfo")
    template_keys = ("title", "description")
    if not isinstance(popup, dict) or not all(isinstance(popup.get(k), str) for k in template_keys):
        raise QualificationBlocked("The point popup is outside the browser proof's supported shape.")
    fields = [
        re.fullmatch(r"\{(\w+)\}", popup[key]) for key in template_keys
    ]
    if not all(fields):
        raise QualificationBlocked(
            "The point popup is outside the browser proof's supported shape."
        )
    title, body = (field[1] for field in fields)
    leaf = read_json(case["layer"], params={"f": "json"})
    limit = leaf.get("maxRecordCount")
    size = min(100, limit) if type(limit) is int and limit > 0 else 100
    pending = deque(sorted(expected_ids))
    rows = {}
    while pending:
        batch = [pending.popleft() for _ in range(min(size, len(pending)))]
        response = read_json(
            case["layer"] + "/query",
            params={
                "f": "json",
                "objectIds": ",".join(map(str, batch)),
                "outFields": ",".join(dict.fromkeys((oid, title, body))),
                "returnGeometry": "true",
                "outSR": 4326,
            },
        )
        reference = response.get("spatialReference") or {}
        if (reference.get("latestWkid") or reference.get("wkid")) != 4326:
            raise QualificationBlocked("The source point page has an unexpected CRS.")
        outstanding = set(batch)
        for feature in response["features"]:
            attrs, point = feature["attributes"], feature["geometry"]
            key = attrs.get(oid)
            if type(key) is not int or key not in outstanding:
                raise QualificationBlocked(
                    "Source point IDs differ from the published inventory."
                )
            outstanding.remove(key)
            rows[key] = {
                "title": attrs[title] or "",
                "body": attrs[body] or "",
                "xy": [point["x"], point["y"]],
            }
        if outstanding:
            received = len(batch) - len(outstanding)
            if response.get("exceededTransferLimit") is not True or not received:
                raise QualificationBlocked("The source point page is incomplete.")
            size = received
            pending.extendleft(key for key in reversed(batch) if key in outstanding)
    # The browser compares popups at the layer extent and records the landing view separately.
    definition = layer.get("layerDefinition", {})
    camera = {
        key: layer.get(key, definition.get(key, leaf.get(key, 0))) for key in ("minScale", "maxScale")
    }
    camera.update(extent=leaf["extent"], title=layer.get("title") or leaf["name"])
    return {
        "pointRows": rows,
        "pointCamera": camera,
        "pointViewer": case["page"],
        "pointLayer": case["layer"],
    }


def page_id_metadata_error(page, source_oid):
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
    return None


def next_source_offset(page, offset, size, ordered, source_oid):
    rows = page.get("features")
    failure = "The source feature page is unavailable or changed."
    if not isinstance(rows, list) or len(rows) > size:
        raise QualificationBlocked(failure)
    ids = []
    for row in rows:
        attributes = row.get("attributes") if isinstance(row, dict) else None
        value = attributes.get(source_oid) if isinstance(attributes, dict) else None
        if type(value) is not int:
            raise QualificationBlocked(failure)
        ids.append(value)
    end = offset + len(ids)
    if ids != ordered[offset:end]:
        raise QualificationBlocked(failure)
    # Without a transfer flag, only a full requested page supports continuing.
    more = page.get("exceededTransferLimit", len(rows) == size)
    if (
        type(more) is not bool
        or (more and not ids)
        or (not more and end != len(ordered))
    ):
        raise QualificationBlocked(failure)
    return end if more else None


def verify_target_ids(query, headers, expected, source_oid, source_query, report):
    params = {"f": "json", "where": "1=1"}
    report["sourceIdProjectionVerified"] = False
    report["sourceDisplayProjectionVerified"] = False
    display_differences = Counter()
    report["displayProjectionDifferences"] = display_differences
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
    source_count = read_json(
        source_query, params={**params, "returnCountOnly": "true"}
    ).get("count")
    if type(source_count) is not int or source_count != len(expected):
        raise QualificationBlocked(
            "The live source count differs from its ID inventory."
        )
    # Even small city layers must exercise the same offset boundary as a client.
    page_size = min(32, max(1, (count + 1) // 2))
    ordered = sorted(expected)
    folded_oid = source_oid.casefold()
    source_offset = target_offset = 0
    report["targetIdPages"] = 0
    report["targetPagedIdsMatch"] = False
    projection_error = None
    # Each endpoint can cap pages independently. Visit the offsets its own client
    # would request, and read the same publisher projection at every target offset.
    while source_offset is not None or target_offset is not None:
        offset = min(i for i in (source_offset, target_offset) if i is not None)
        projection = {
            **params,
            "outFields": source_oid,
            "returnGeometry": "false",
            "orderByFields": source_oid + " ASC",
            "resultOffset": offset,
            "resultRecordCount": page_size,
        }
        reference = read_json(source_query, params=projection)
        reference_next = next_source_offset(
            reference, offset, page_size, ordered, source_oid
        )
        if offset == source_offset:
            source_offset = reference_next
        if offset != target_offset:
            continue
        page = read_json(query, headers=headers, params=projection)
        projection_error = projection_error or page_id_metadata_error(page, source_oid)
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
        difference = display_projection_difference(reference, page, folded_oid)
        if difference:
            display_differences[difference] += 1
        report["targetIdPages"] += 1
        if not more and end != count:
            raise QualificationBlocked(
                "Paged target features differ from the live source."
            )
        if more and not actual:
            raise QualificationBlocked("Target feature paging did not terminate.")
        target_offset = end if more else None
    report["targetPagedIdsMatch"] = True
    report["sourceIdProjectionVerified"] = projection_error is None
    report["sourceDisplayProjectionVerified"] = not display_differences
    if projection_error:
        raise QualificationBlocked(projection_error)
    if display_differences:
        raise QualificationBlocked("Paged target display field differs from the live source.")


def display_projection_difference(source, target, folded_oid):
    """Describe a difference without retaining either publisher or target field names."""
    def kind(page):
        if "displayFieldName" not in page:
            return "omitted"
        value = page["displayFieldName"]
        if value is None:
            return "null"
        if not isinstance(value, str):
            return "invalid"
        if not value:
            return "empty"
        return "objectId" if value.casefold() == folded_oid else "named"

    source_kind, target_kind = kind(source), kind(target)
    if source_kind == target_kind and source_kind != "invalid":
        left, right = source.get("displayFieldName"), target.get("displayFieldName")
        if left == right:
            return None
        if left.casefold() == right.casefold():
            return "caseOnly"
    return f"{source_kind}/{target_kind}"


def generated_patch(path):
    return path.is_file() and path.stat().st_size > 0


def record_apply_metrics(dest, report):
    try:
        metrics = json.loads((dest / "app-metrics.json").read_bytes())
    except (OSError, ValueError):
        return
    if isinstance(metrics, dict) and isinstance(metrics.get("model"), dict):
        report["model"] = metrics["model"]
        report["migrationTimingsSeconds"] = metrics.get("timingsSeconds", {})


def municipal_qualified(report):
    browser = CASES.get(report.get("sample"), {}).get("browser")
    if browser not in BROWSER_OVERLAYS:
        return False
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
        and report.get("sourceDisplayProjectionVerified") is True
        and report.get("targetPagedIdsMatch") is True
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
        original = baseline.get("devices", {}).get(device, {})
        counts = original.get("overlayCounts")
        result = native.get("devices", {}).get(device, {})
        native_counts = result.get("overlayCounts")
        if browser == POINT_VIEWER:
            initial = original.get("initialInView")
            camera_error = result.get("cameraErrorPixels")
            if (
                type(initial) is not int
                or not 0 <= initial <= source_count
                or type(result.get("initialInView")) is not int
                or result["initialInView"] != initial
                or result.get("popupMatchedSource") is not True
                or result.get("cameraMatchedSource") is not True
                or type(camera_error) not in (int, float)
                or not 0 <= camera_error <= 2
            ):
                return False
        elif browser == SEATTLE_OVERLAYS:
            paint = result.get("basemapPaint")
            if (
                result.get("basemapStylesMatched") is not True
                or result.get("cityCreditVisible") is not True
                or not isinstance(paint, dict)
                or any(
                    type(paint.get(pane)) not in (int, float)
                    or not 0.0001 < paint[pane] <= 1
                    for pane in ("tile-pane", "basemap-reference-pane")
                )
            ):
                return False
        if (
            not isinstance(counts, list)
            or len(counts) != BROWSER_OVERLAYS[browser]
            or not all(type(count) is int and count > 0 for count in counts)
            or sum(counts) != source_count
            or counts != expected_counts
            or not isinstance(native_counts, list)
            or not all(type(count) is int for count in native_counts)
            or native_counts != counts
            or type(result.get("paintedMarkers")) is not int
            or result["paintedMarkers"] != source_count
            or type(result.get("verifiedQueries")) is not int
            or result["verifiedQueries"] < len(counts)
        ):
            return False
        total_queries += result["verifiedQueries"]
    return total_queries == comparison["verifiedQueries"]


def run(args, out, report):
    case = CASES[args.sample]
    report.update(applyAttempts=0, discoveryRetries=0, humanEdits=0, firstPass=False)
    browser = case.get("browser")
    if browser is not None and browser not in BROWSER_OVERLAYS:
        raise QualificationBlocked("The case specifies an unsupported browser probe.")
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
            if browser:
                if entry != "page":
                    raise QualificationBlocked(
                        "The city page did not discover the map."
                    )
                inventory = {"oid": source_oid, "ids": sorted(map(str, source_ids))}
                if browser == POINT_VIEWER:
                    inventory.update(point_popup_inventory(case, source_oid, source_ids))
                module = JS / "upstream/scripts/municipal-browser.mjs"
                probe = out / "probe.mjs"
                probe.write_text(
                    "import { verifyGarden } from "
                    + json.dumps(module.as_uri())
                    + ";\nawait verifyGarden("
                    + json.dumps(str(out))
                    + ", "
                    + json.dumps(inventory)
                    + ");\n"
                )
                argv.extend(["--browser-probe", probe, "--compare-browser"])
            env = engine_env(out)
            report["applyAttempts"] += 1
            report["model"] = None  # Only the CLI receipt can account for this attempt.
            with subprocess.Popen(argv, env=env) as proc:
                try:
                    deadline = time.monotonic() + 480
                    if browser:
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
                    record_apply_metrics(dest, report)
        report["patchGenerated"] = generated_patch(dest / "app.patch")
        record_import_failure(target, plan, dest / "run.json", report)
        publications = dest / "app-published-metadata.json"
        if not publications.is_file():
            raise QualificationBlocked("No verified publication to read back.")
        layer = json.loads(publications.read_text())["layers"][case["layer"]]
        report["metadataGaps"] = layer["gaps"]
        for key in ("fieldDifferences", "spatialDifferences"):
            if key in layer:
                report[key] = layer[key]
        if proc.returncode not in (0, 10):
            raise RuntimeError("Unexpected migration exit")
        report["nativeBrowser"] = "unverified"
        if browser:
            checks = report["browserChecks"] = {}
            for phase in ("baseline", "honua-native"):
                receipt = out / (phase + "-checks.json")
                if receipt.is_file():
                    checks[phase] = json.loads(receipt.read_text())
            verification = dest / "app-verification.json"
            if verification.is_file():
                result = json.loads(verification.read_text())
                report["verificationStages"] = result["stages"]
                if "comparison" in result:
                    report["comparison"] = result["comparison"]
            if report.get("comparison", {}).get("status") == "passed":
                report["nativeBrowser"] = "passed"
            if browser == POINT_VIEWER:
                native = checks.get("honua-native", {})
                source = checks.get("baseline", {})
                report["sourceBrowser"] = (
                    "passed" if source.get("stage") == "passed"
                    and set(source.get("devices", {})) == {"desktop", "mobile"}
                    else "unverified"
                )
                if native.get("stage") == "passed" and set(native.get("devices", {})) == {"desktop", "mobile"}:
                    report["nativeBrowser"] = "passed"
        report["stage"] = "targetReadback"
        binding = layer["binding"]
        path = quote(binding.get("servicePath") or binding["serviceId"], safe="/")
        verify_target_ids(
            f"{target}/rest/services/{path}/FeatureServer/{binding['layerId']}/query",
            {"X-API-Key": os.environ["HONUA_API_KEY"]},
            source_ids,
            source_oid,
            case["layer"] + "/query",
            report,
        )
        if browser == SEATTLE_OVERLAYS and report["nativeBrowser"] != "passed":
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
