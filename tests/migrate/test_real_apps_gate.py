"""Offline controls for the live app gate, including unapproved writes and fixture drift."""

import json
import runpy
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import responses

from honua_migrate.app_repair import read_candidate, repair_module
from honua_migrate.app_verify import verify_checkout

with pytest.MonkeyPatch.context() as imports:
    harness = Path(__file__).resolve().parents[1] / "real_apps"
    imports.syspath_prepend(str(harness))
    from scratch import harness_revision
    import municipal

    runner = runpy.run_path(str(harness / "run.py"))
    repair = runpy.run_path(str(harness / "repair.py"))


def test_service_prerequisite_failure_avoids_publisher_requests(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(
        municipal, "compare_download", lambda _: pytest.fail("publisher access")
    )
    report = {}
    with pytest.raises(municipal.QualificationBlocked, match="honua-migrate-import"):
        municipal.run(SimpleNamespace(sample="seattle-p-patch"), tmp_path, report)
    assert report["stage"] == "prerequisites" and report["applyAttempts"] == 0


@pytest.mark.parametrize("receipt", ["complete", "missing", "malformed"])
def test_municipal_records_metered_apply_on_browser_setup_failure(
    monkeypatch, tmp_path, receipt
):
    sample = "seattle-p-patch"
    layer = municipal.CASES[sample]["layer"]
    plan = {"actions": [{"kind": "layer", "source": layer, "holds": []}]}
    model = dict(
        invocations=1, completedTurns=1, inputTokens=27, cachedInputTokens=8, outputTokens=5
    )
    metrics = json.dumps({"model": model, "timingsSeconds": {"repair": 1.5}})

    def discover(cmd):
        dest = cmd[cmd.index("--output") + 1]
        dest.mkdir()
        (dest / "plan.json").write_text(json.dumps(plan))
        return SimpleNamespace(returncode=0)

    real_popen = subprocess.Popen

    def apply(cmd, *, env):
        dest = cmd[cmd.index("--output") + 1]
        dest.mkdir()
        (dest / "app-published-metadata.json").write_text(
            json.dumps({"layers": {layer: {"binding": {}}}})
        )
        script = """
from pathlib import Path
import sys
if sys.argv[1] != "missing":
    Path("app-metrics.json").write_text(sys.argv[2])
Path("app.patch").touch()
"""
        payload = metrics if receipt == "complete" else "{"
        return real_popen([sys.executable, "-c", script, receipt, payload], cwd=dest)

    def fail_reads(*args):
        raise municipal.QualificationBlocked("Browser setup failed.")

    monkeypatch.setattr(municipal.sdk_import, "executable", lambda: "test-helper")
    monkeypatch.setattr(municipal, "compare_download", lambda _: ({}, {1, 3}, "OID"))
    monkeypatch.setattr(
        municipal, "disposable_server", lambda *args: nullcontext("test")
    )
    monkeypatch.setattr(municipal, "engine_env", lambda _: {})
    monkeypatch.setattr(municipal, "enable_test_reads", fail_reads)
    monkeypatch.setattr(subprocess, "run", discover)
    monkeypatch.setattr(subprocess, "Popen", apply)
    report = {"timingsSeconds": {}}
    args = SimpleNamespace(sample=sample, mode="honua-native", port=18880, compose=None)
    with pytest.raises(municipal.QualificationBlocked, match="Browser setup failed"):
        municipal.run(args, tmp_path, report)
    assert report["applyAttempts"] == 1
    assert report["firstPass"] is False
    assert report["timingsSeconds"]["migration"] > 0
    assert report["model"] == (model if receipt == "complete" else None)
    if receipt == "complete":
        assert report["migrationTimingsSeconds"] == {"repair": 1.5}


@pytest.mark.parametrize(
    "exported_id", [1, True, 1.0], ids=["integer", "boolean", "float"]
)
@responses.activate
def test_download_id_comparison_requires_integer_identity(monkeypatch, exported_id):
    case = {
        "layer": "https://data.example/0",
        "file_url": "https://data.example/sites.geojson",
    }
    monkeypatch.setattr(
        municipal,
        "read_json",
        lambda *args, **kwargs: {"objectIds": [1], "objectIdFieldName": "OID"},
    )
    feature = {"type": "Feature", "geometry": None, "properties": {"OID": exported_id}}
    responses.get(
        case["file_url"], json={"type": "FeatureCollection", "features": [feature]}
    )
    result, ids, oid = municipal.compare_download(case)
    assert (ids, oid) == ({1}, "OID")
    if type(exported_id) is int:
        assert result["missingFromDownload"] == result["onlyInDownload"] == 0
    else:
        assert result == {
            "sourceRecords": 1,
            "downloadRecords": 1,
            "downloadComparison": "invalidIds",
        }


@pytest.mark.parametrize(
    "fault", [None, "omitted", "duplicate", "wrong-crs", "boolean-id"]
)
@pytest.mark.parametrize("viewer_item", ["layers", "webmap"])
def test_publisher_point_popup_pages(monkeypatch, fault, viewer_item):
    item = "a" * 32
    case = {
        "page": f"https://portal.example/apps/mapviewer/?{viewer_item}={item}",
        "layer": "https://data.example/0",
    }
    ids = {1, 3, 5, 7}
    requests = []

    def read(url, *, params):
        if url.endswith(f"/items/{item}/data"):
            popup = {"title": "{Name}", "description": "{Notes}"}
            if viewer_item == "webmap":
                return {"operationalLayers": [{"url": case["layer"], "popupInfo": popup, "minScale": 200000, "layerDefinition": {"minScale": 1}}]}
            return {"layers": [{"id": 0, "popupInfo": popup}]}
        if url == case["layer"]:
            return {"name": "Sites", "extent": {}, "maxRecordCount": 3}
        assert url == case["layer"] + "/query"
        assert params["outFields"] == "OID,Name,Notes"
        requested = [int(i) for i in params.get("objectIds", "1,3,5,7").split(",")]
        requests.append(requested)
        # A response can report a tighter transfer limit than the layer advertises.
        keys = requested[:2]
        if fault == "boolean-id" and 1 in keys:
            keys[0] = True
        if len(requests) == 2:
            if fault == "omitted":
                keys = keys[:-1]
            if fault == "duplicate":
                keys[-1] = keys[0]
        return {
            "spatialReference": {
                "wkid": 3857 if fault == "wrong-crs" and len(requests) == 2 else 4326
            },
            "features": [
                {
                    "attributes": {"OID": i, "Name": f"Site {i}", "Notes": "Open"},
                    "geometry": {"x": i, "y": 30},
                }
                for i in reversed(keys)
            ],
            "exceededTransferLimit": len(requested) > 2,
        }

    monkeypatch.setattr(municipal, "read_json", read)
    if fault:
        with pytest.raises(municipal.QualificationBlocked):
            municipal.point_popup_inventory(case, "OID", ids)
        return
    result = municipal.point_popup_inventory(case, "OID", ids)
    assert requests == [[1, 3, 5], [5, 7]]
    assert set(result["pointRows"]) == ids
    assert result["pointCamera"]["minScale"] == (200000 if viewer_item == "webmap" else 0)
    for key, row in result["pointRows"].items():
        assert row == {"title": f"Site {key}", "body": "Open", "xy": [key, 30]}


@pytest.mark.parametrize(
    "entries",
    [
        [],
        [{"url": "https://data.example/1"}],
        [{"url": "https://data.example/0"}, {"url": "https://data.example/1"}],
    ],
)
def test_saved_map_point_proof_requires_the_reviewed_layer(monkeypatch, entries):
    item = "a" * 32
    case = {
        "page": "https://portal.example/apps/mapviewer/?webmap=" + item,
        "layer": "https://data.example/0",
    }

    def read(url, *, params):
        assert url.endswith(f"/items/{item}/data")
        return {"operationalLayers": entries}

    monkeypatch.setattr(municipal, "read_json", read)
    with pytest.raises(municipal.QualificationBlocked, match="reviewed layer"):
        municipal.point_popup_inventory(case, "OID", {1})


@pytest.mark.parametrize(
    ("mutation", "failure"),
    [
        ("none", None),
        ("replace-id", "Target object IDs differ"),
        ("repeat-page", "Paged target features differ"),
        ("omit-last", "Paged target features differ"),
        ("premature-end", "Paged target features differ"),
        ("non-boolean", "invalid continuation flag"),
        ("renamed-declaration", None),
        ("renamed-everywhere", "Paged target ID field name differs"),
        ("case-and-missing-row", "Paged target features differ"),
        ("case-and-duplicate", "Paged target features differ"),
        ("last-page-case", "Paged target ID field name differs"),
        ("last-page-oid-declaration", "Paged target ID metadata differs"),
        ("last-page-oid-type", "Paged target ID metadata differs"),
        ("extra-oid", "Paged target ID metadata differs"),
        ("conflicting-oid-type", "Paged target ID metadata differs"),
        ("case-aliased-oid-type", "Paged target ID metadata differs"),
        ("case-aliased-value", "Paged target features differ"),
        ("last-page-display", "Paged target display field differs"),
        ("missing-empty-display", "Paged target display field differs"),
        ("extra-display", "Paged target display field differs"),
        ("null-instead-of-omitted", "Paged target display field differs"),
        ("different-named-display", "Paged target display field differs"),
        ("invalid-display", "Paged target display field differs"),
        ("both-omit-display", None),
        ("publisher-changes-display", None),
        ("publisher-changes-id", "The source feature page is unavailable or changed"),
        (
            "publisher-truncated-final",
            "The source feature page is unavailable or changed",
        ),
        (
            "publisher-truncated-first",
            "The source feature page is unavailable or changed",
        ),
        ("publisher-skipped-id", "The source feature page is unavailable or changed"),
        ("target-client-loses-row", "Paged target features differ"),
        (
            "publisher-client-loses-row",
            "The source feature page is unavailable or changed",
        ),
        (
            "publisher-signals-end-early",
            "The source feature page is unavailable or changed",
        ),
        ("publisher-gained-row", "The source feature page is unavailable or changed"),
        (
            "publisher-grew-after-count",
            "The source feature page is unavailable or changed",
        ),
        ("publisher-full-final-page", None),
        (
            "publisher-inventory-missed-row",
            "The live source count differs from its ID inventory",
        ),
        ("publisher-endless", "The source feature page is unavailable or changed"),
        ("publisher-empty-terminal", None),
        ("publisher-caps-pages", None),
        ("target-caps-pages", None),
    ],
)
def test_municipal_readback_requires_every_published_id(monkeypatch, mutation, failure):
    expected = [10, 30, 50, 70, 90]
    if mutation in {"publisher-grew-after-count", "publisher-full-final-page"}:
        expected.append(100)
    ids = expected[:-1] + [91] if mutation == "replace-id" else expected
    offsets = []
    source_offsets = []
    target_projections = {}
    source_projections = {}

    def query(url, *, params, headers=None):
        if url == "https://publisher.example/query":
            assert headers is None
            if params.get("returnCountOnly") == "true":
                return {
                    "count": len(expected)
                    + (mutation == "publisher-inventory-missed-row")
                }
            start, size = params["resultOffset"], params["resultRecordCount"]
            source_offsets.append(start)
            source_projections[start] = dict(params)
            reference = {
                "features": [
                    {"attributes": {"FID": i}} for i in expected[start : start + size]
                ]
            }
            if start == len(expected) and mutation == "publisher-grew-after-count":
                reference["features"].append({"attributes": {"FID": 110}})
            if mutation not in {
                "both-omit-display",
                "null-instead-of-omitted",
                "extra-display",
            }:
                reference["displayFieldName"] = (
                    "" if mutation == "missing-empty-display" else "FID"
                )
            if start and mutation == "publisher-changes-display":
                reference.pop("displayFieldName")
            if mutation == "different-named-display":
                reference["displayFieldName"] = "SourceLabel"
            if mutation == "invalid-display":
                reference["displayFieldName"] = False
            if start and mutation == "publisher-changes-id":
                reference["features"][-1]["attributes"]["FID"] = 99
            if (start and mutation == "publisher-truncated-final") or (
                not start and mutation == "publisher-truncated-first"
            ):
                reference["features"].pop()
            if mutation in {
                "publisher-caps-pages",
                "publisher-skipped-id",
                "target-client-loses-row",
            }:
                reference["features"] = reference["features"][:2]
                reference["exceededTransferLimit"] = start + len(
                    reference["features"]
                ) < len(expected)
                if start == 2 and mutation == "publisher-skipped-id":
                    reference["features"][0]["attributes"]["FID"] = 99
            if start == 3 and mutation == "publisher-client-loses-row":
                reference["features"].pop(0)
            if start == 0 and mutation == "publisher-signals-end-early":
                reference["exceededTransferLimit"] = False
            if start >= 3 and mutation in {
                "publisher-empty-terminal",
                "publisher-gained-row",
                "publisher-endless",
            }:
                reference["exceededTransferLimit"] = (
                    start == 3 or mutation == "publisher-endless"
                )
                if start == len(expected) and mutation == "publisher-gained-row":
                    reference["features"] = [{"attributes": {"FID": 100}}]
            return reference
        assert url == "http://localhost/query"
        assert headers == {"X-API-Key": "synthetic"}
        if params.get("returnCountOnly") == "true":
            return {"count": len(expected)}
        if params.get("returnIdsOnly") == "true":
            declaration = (
                "fid"
                if mutation in {"renamed-declaration", "renamed-everywhere"}
                else "FID"
            )
            return {"objectIds": ids[::-1], "objectIdFieldName": declaration}
        assert params["orderByFields"] == "FID ASC"
        assert params["outFields"] == "FID" and params["returnGeometry"] == "false"
        offset, size = params["resultOffset"], params["resultRecordCount"]
        target_projections[offset] = dict(params)
        offsets.append(offset)
        if offset and mutation == "repeat-page":
            offset = 0
        records = ids[:-1] if mutation in {"omit-last", "case-and-missing-row"} else ids
        rows = records[offset : offset + size]
        if mutation in {"target-caps-pages", "publisher-client-loses-row"}:
            rows = rows[:2]
        if offset == 3 and mutation == "target-client-loses-row":
            rows = rows[1:]
        if offset and mutation == "case-and-duplicate":
            rows[0] = records[offset - 1]
        more = offset + len(rows) < len(records)
        if mutation == "premature-end":
            more = False
        if mutation == "non-boolean":
            more = "true"
        key = (
            "fid"
            if mutation
            in {"renamed-everywhere", "case-and-missing-row", "case-and-duplicate"}
            or (offset and mutation == "last-page-case")
            else "FID"
        )
        schema = [{"name": "FID", "type": "esriFieldTypeOID"}]
        if offset and mutation == "last-page-oid-type":
            schema[0]["type"] = "esriFieldTypeInteger"
        if mutation == "extra-oid":
            schema.append({"name": "fid", "type": "esriFieldTypeOID"})
        if offset and mutation in {"conflicting-oid-type", "case-aliased-oid-type"}:
            other = "FID" if mutation == "conflicting-oid-type" else "fid"
            schema.append({"name": other, "type": "esriFieldTypeInteger"})
        page = {
            "objectIdFieldName": "fid"
            if offset and mutation == "last-page-oid-declaration"
            else "FID",
            "fields": schema,
            "displayFieldName": "fid"
            if offset and mutation == "last-page-display"
            else "FID",
            "features": [{"attributes": {key: value}} for value in rows],
            "exceededTransferLimit": more,
        }
        if mutation in {"missing-empty-display", "both-omit-display"} or (
            offset and mutation == "publisher-changes-display"
        ):
            page.pop("displayFieldName")
        if mutation == "null-instead-of-omitted":
            page["displayFieldName"] = None
        if mutation == "different-named-display":
            page["displayFieldName"] = "TargetLabel"
        if mutation == "invalid-display":
            page["displayFieldName"] = 0
        if offset and mutation == "case-aliased-value":
            page["features"][-1]["attributes"]["fid"] = -1
        return page

    monkeypatch.setattr(municipal, "read_json", query)
    report = {}

    def verify():
        municipal.verify_target_ids(
            "http://localhost/query",
            {"X-API-Key": "synthetic"},
            set(expected),
            "FID",
            "https://publisher.example/query",
            report,
        )

    if failure:
        with pytest.raises(municipal.QualificationBlocked, match=failure):
            verify()
        display_differences = {
            "last-page-display": {"caseOnly": 1},
            "missing-empty-display": {"empty/omitted": 2},
            "null-instead-of-omitted": {"omitted/null": 2},
            "extra-display": {"omitted/objectId": 2},
            "different-named-display": {"named/named": 2},
            "invalid-display": {"invalid/invalid": 2},
        }.get(mutation, {})
        display_fault = bool(display_differences)
        assert report["displayProjectionDifferences"] == display_differences
        assert report["sourceIdProjectionVerified"] is display_fault
        assert report["sourceDisplayProjectionVerified"] is (
            report.get("targetPagedIdsMatch") is True and not display_fault
        )
        if mutation in {
            "renamed-everywhere",
            "last-page-case",
            "last-page-oid-declaration",
            "last-page-display",
            "missing-empty-display",
        }:
            assert offsets == [0, 3]
            assert report["targetPagedIdsMatch"] is True
        if mutation in {
            "case-and-missing-row",
            "case-and-duplicate",
            "repeat-page",
            "case-aliased-value",
        }:
            assert report["targetPagedIdsMatch"] is False
    else:
        verify()
        expected_offsets = [0, 2, 4] if mutation == "target-caps-pages" else [0, 3]
        assert offsets == expected_offsets
        expected_source_offsets = (
            [0, 2, 3, 4]
            if mutation in {"publisher-caps-pages", "target-caps-pages"}
            else expected_offsets
        )
        if mutation == "publisher-empty-terminal":
            expected_source_offsets = [0, 3, 5]
        if mutation == "publisher-full-final-page":
            expected_source_offsets = [0, 3, 6]
        assert source_offsets == expected_source_offsets
        for offset, projection in target_projections.items():
            assert source_projections[offset] == projection
        assert report["targetIdPages"] == len(expected_offsets)
        assert report["targetPagedIdsMatch"] is True
        assert report["sourceIdProjectionVerified"] is True
        assert report["sourceDisplayProjectionVerified"] is True
        assert report["displayProjectionDifferences"] == {}
        assert report["targetIdFieldMatches"] is (mutation != "renamed-declaration")
    assert report["targetRecords"] == len(expected)
    assert (
        report["missingTargetIds"]
        == report["unexpectedTargetIds"]
        == int(mutation == "replace-id")
    )


@pytest.mark.parametrize(
    ("path", "replacement"),
    [
        ((), None),
        (("metadataGaps",), ["service.fullExtent"]),
        (("missingTargetIds",), 1),
        (("unexpectedTargetIds",), 1),
        (("targetRecords",), 2),
        (("targetIdPages",), 1),
        (("targetIdPages",), None),
        (("targetIdFieldMatches",), False),
        (("targetPagedIdsMatch",), False),
        (("sourceIdProjectionVerified",), None),
        (("sourceDisplayProjectionVerified",), False),
        (("sourceDisplayProjectionVerified",), None),
        (("missingTargetIds",), False),
        (("targetRecords",), 3.0),
        (
            ("browserChecks", "honua-native", "devices", "mobile", "overlayCounts"),
            [2, True],
        ),
        (
            ("browserChecks", "honua-native", "devices", "mobile", "overlayCounts"),
            [2.0, 1.0],
        ),
        (("cliExit",), 10),
        (("model",), None),
        (("model", "inputTokens"), None),
        (("patchGenerated",), False),
        (("comparison", "verifiedQueries"), 0),
        (("comparison", "verifiedQueries"), None),
        (("comparison", "status"), "different"),
        (("targetPagedIdsMatch",), None),
        (("browserChecks", "honua-native", "devices", "mobile", "paintedMarkers"), 2),
        (("browserChecks", "honua-native", "devices", "mobile", "cityCreditVisible"), False),
        (("browserChecks", "honua-native", "devices", "mobile", "basemapStylesMatched"), False),
        (("browserChecks", "honua-native", "devices", "desktop", "basemapPaint"), {}),
        (("browserChecks", "honua-native", "devices", "mobile", "basemapPaint", "tile-pane"), True),
        (("browserChecks", "honua-native", "devices", "mobile", "basemapPaint", "basemap-reference-pane"), 0),
        (("verificationStages", "browser"), "unverified"),
        (("browserChecks", "baseline", "devices", "mobile", "overlayCounts"), []),
        (("browserChecks", "honua-native", "devices", "mobile", "verifiedQueries"), 0),
        (
            ("browserChecks", "honua-native", "devices", "desktop", "overlayCounts"),
            [1, 2],
        ),
    ],
)
def test_municipal_qualification_requires_full_service_and_browser_evidence(
    path, replacement
):
    report = garden_report()
    if path:
        section = report
        for key in path[:-1]:
            section = section[key]
        section[path[-1]] = replacement
    assert municipal.municipal_qualified(report) is (not path)


def test_municipal_requires_nonempty_patch(tmp_path):
    patch = tmp_path / "app.patch"
    assert not municipal.generated_patch(patch)
    patch.touch()
    assert not municipal.generated_patch(patch)
    patch.write_text("diff --git a/map.js b/map.js\n")
    assert municipal.generated_patch(patch)


def garden_report():
    return {
        "sample": "seattle-p-patch",
        "cliExit": 0,
        "metadataGaps": [],
        "importState": "succeeded",
        "sourceComparison": {"sourceRecords": 3},
        "targetRecords": 3,
        "targetIdPages": 2,
        "targetPagedIdsMatch": True,
        "targetIdFieldMatches": True,
        "sourceIdProjectionVerified": True,
        "sourceDisplayProjectionVerified": True,
        "missingTargetIds": 0,
        "unexpectedTargetIds": 0,
        "comparison": {"status": "passed", "verifiedQueries": 4},
        "patchGenerated": True,
        "model": dict.fromkeys(
            (
                "inputTokens",
                "cachedInputTokens",
                "outputTokens",
                "invocations",
                "completedTurns",
            ),
            0,
        ),
        "verificationStages": dict.fromkeys(
            ("patch", "install", "build", "browser"), "passed"
        ),
        "browserChecks": {
            phase: {
                "stage": "passed",
                "devices": {
                    device: {
                        "overlayCounts": [2, 1],
                        "verifiedQueries": reads,
                        "paintedMarkers": 3,
                        "basemapPaint": {"tile-pane": 0.6, "basemap-reference-pane": 0.02},
                        "basemapStylesMatched": True,
                        "cityCreditVisible": True,
                    }
                    for device in ("desktop", "mobile")
                },
            }
            for phase, reads in (("baseline", 0), ("honua-native", 2))
        },
    }


@pytest.mark.parametrize(
    ("phase", "key", "value"),
    [
        ("baseline", None, None),
        ("baseline", "initialInView", None),
        ("honua-native", "initialInView", 1),
        ("honua-native", "initialInView", False),
        ("honua-native", "popupMatchedSource", False),
        ("honua-native", "cameraMatchedSource", False),
        ("honua-native", "cameraMatchedSource", None),
        ("honua-native", "cameraErrorPixels", None),
        ("honua-native", "cameraErrorPixels", 40),
        ("honua-native", "cameraErrorPixels", -1),
        ("honua-native", "cameraErrorPixels", False),
    ],
)
@pytest.mark.parametrize("sample", ["cambridge-gardens", "synthetic-publisher"])
def test_single_layer_qualification_requires_paired_browser_evidence(
    monkeypatch, sample, phase, key, value
):
    monkeypatch.setitem(
        municipal.CASES, sample, municipal.CASES["cambridge-gardens"].copy()
    )
    report = garden_report()
    report["sample"] = sample
    for mode, checks in report["browserChecks"].items():
        for device in checks["devices"].values():
            device["overlayCounts"] = [3]
            device["initialInView"] = 0
            if mode == "honua-native":
                device["popupMatchedSource"] = True
                device["cameraMatchedSource"] = True
                device["cameraErrorPixels"] = 2
    assert municipal.municipal_qualified(report)
    devices = report["browserChecks"][phase]["devices"]
    if key is None:
        del devices["mobile"]
    else:
        devices["mobile"][key] = value
    assert not municipal.municipal_qualified(report)


@pytest.mark.parametrize("profile", [None, "unsupported"])
def test_unrecognized_browser_profile_cannot_qualify(monkeypatch, profile):
    report = garden_report()
    report["sample"] = "synthetic-publisher"
    monkeypatch.setitem(
        municipal.CASES, report["sample"], {"overlays": 2, "browser": profile}
    )
    assert not municipal.municipal_qualified(report)


@pytest.mark.parametrize(
    ("desktop", "mobile", "queries"),
    [
        ([3], [3], 1),
        ([99, 99], [99, 99], 2),
        ([2, 1], [1, 2], 2),
        ([2, 1], [2, 1], 1),
    ],
)
def test_municipal_qualification_rejects_internally_matched_bad_counts(
    desktop, mobile, queries
):
    report = garden_report()
    for phase, browser in report["browserChecks"].items():
        for device, counts in (("desktop", desktop), ("mobile", mobile)):
            browser["devices"][device]["overlayCounts"] = counts
            if phase == "honua-native":
                browser["devices"][device]["verifiedQueries"] = queries
    report["comparison"]["verifiedQueries"] = 2 * queries
    assert not municipal.municipal_qualified(report)


def test_browser_failure_report_preserves_only_bounded_diagnostics(
    tmp_path, monkeypatch
):
    evidence = tmp_path / "browser-result.json"
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"build": "vite", "proof": "probe"}})
    )
    calls = []

    def run(cmd, **options):
        assert not evidence.exists()
        assert options["cwd"] == tmp_path
        assert "HONUA_API_KEY" not in options["env"]
        calls.append(cmd)
        if cmd[-1] == "build":
            return subprocess.CompletedProcess(cmd, 0)
        evidence.write_text(
            json.dumps(
                {
                    "failure": {"location": "real-app-evidence.mjs:120"},
                    "blocked": ["https://example.test/private"],
                    "polygonDiagnostics": {
                        "maps": 2,
                        "identified": 0,
                        "drawn": -1,
                        "visible": "private",
                        "polygons": True,
                        "private": 3,
                    },
                    "errors": [
                        "queryEvidence",
                        "application",
                        "queryEvidence",
                        "private",
                    ],
                }
            )
        )
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setenv("HONUA_API_KEY", "test-admin")
    monkeypatch.setattr(subprocess, "run", run)
    report = {}
    request = {"target": "http://localhost", "mode": "honua-native", "bindings": {}}
    stages, failures = verify_checkout(
        tmp_path, None, "proof", request, {}, installed=True
    )
    assert failures
    repair["record_browser_failure"](evidence, report)
    assert [list(cmd) for cmd in calls] == [
        ["npm", "--ignore-scripts", "run", "build"],
        ["npm", "--ignore-scripts", "run", "proof"],
    ]
    assert stages["build"] == "passed" and stages["browser"] == "failed"
    assert report["browserFailureLocation"] == "real-app-evidence.mjs:120"
    assert report["blockedEndpointCount"] == 1
    assert report["browserErrors"] == 4
    assert report["polygonDiagnostics"] == {"maps": 2, "identified": 0}
    assert report["browserErrorCounts"] == {
        "queryEvidence": 2,
        "application": 1,
        "other": 1,
    }
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize("result", ["accepted", "different", "failed-write"])
def test_repair_promotes_only_a_verified_checkout_and_patch(
    tmp_path, monkeypatch, result
):
    from honua_migrate import app_repair, app_verify

    url = "https://example.test/towns/FeatureServer/0"
    original = f"L.esri.featureLayer({{url: '{url}'}});\n"
    replacement = "export const bound = true;\n"
    stage = tmp_path / "stage"
    checkout = tmp_path / "checkout"
    for root in (stage, checkout):
        root.mkdir()
        (root / "main.js").write_text(original)
    lock = checkout / "package-lock.json"
    lock.write_text("installed")
    patch = tmp_path / "app.patch"
    patch.touch()
    evidence = tmp_path / "proof.json"
    digest = "a" * 64
    request = {
        "target": "http://localhost",
        "bindings": {url: {"serviceId": "towns", "layerId": 1}},
    }
    calls = []

    def repair_once(work, auth, model, metrics, payload):
        calls.append(model)
        assert payload["source"] == original
        return replacement

    def verify(trial, trial_patch, script, bound_request, times, installed):
        assert trial != checkout and trial_patch is None and installed
        assert bound_request == request and script == "proof"
        assert (trial / "main.js").read_text() == replacement
        (trial / "package-lock.json").write_text("replayed")
        evidence.write_text(
            json.dumps(
                {
                    "behaviorDigest": "b" * 64 if result == "different" else digest,
                    "verifiedQueries": 1,
                }
            )
        )
        return {"browser": "passed"}, []

    monkeypatch.setattr(app_repair, "repair_module", repair_once)
    monkeypatch.setattr(app_verify, "verify_checkout", verify)
    if result == "failed-write":

        def fail_write(*args):
            raise OSError("failed to write patch")

        monkeypatch.setattr(app_repair, "persist_repair", fail_write)
    report = {"timingsSeconds": {}}
    accepted, failure = app_repair.repair_and_replay(
        stage, checkout, patch, "proof", request, digest, evidence, "model", report
    )
    assert calls == ["model"] and "prepareReplay" in report["timingsSeconds"]
    assert (stage / "main.js").read_text() == original
    if result == "accepted":
        assert accepted and not failure
        assert lock.read_text() == "replayed"
        subprocess.run(
            ["git", "apply", "--no-index", str(patch)], cwd=stage, check=True
        )
        assert (
            (stage / "main.js").read_text()
            == (checkout / "main.js").read_text()
            == replacement
        )
    else:
        assert failure and not accepted
        assert not patch.read_text()
        assert (checkout / "main.js").read_text() == original
        assert lock.read_text() == "installed"


def test_discovery_detects_substituted_layers_even_if_count_matches():
    registered = runner["MANIFEST"]["samples"]["finder"]["expectedLayers"]
    actions = [{"kind": "submit-layer", "source": src} for src in registered]
    runner["check_inventory"]({"actions": actions}, registered)
    actions[0]["source"] = registered[0] + "9"
    with pytest.raises(ValueError, match="Discovery missed registered layers"):
        runner["check_inventory"]({"actions": actions}, registered)


def test_every_planned_layer_needs_its_own_reuse_grant(tmp_path):
    layers = [
        "https://sample.example/FeatureServer/0",
        "https://sample.example/FeatureServer/1",
    ]
    plan = {"actions": [{}] + [{"source": url} for url in layers]}
    rights = tmp_path / "rights.json"
    check = runner["check_sources"]
    for approvals in [
        {},
        {"*": "blanket"},
        {layers[0]: "licensed"},
        dict.fromkeys(layers, " "),
    ]:
        rights.write_text(json.dumps(approvals))
        with pytest.raises(ValueError, match="reuse grant"):
            check(plan, rights)
    rights.write_text(json.dumps(dict.fromkeys(layers, "approved test dataset")))
    check(plan, rights)
    with pytest.raises(ValueError, match="no importable"):
        check({"actions": [{}]}, rights)


def test_snapshots_match_registered_digests_and_materialize_outside_the_checkout(
    tmp_path,
):
    manifest = runner["MANIFEST"]
    for sample, spec in manifest["samples"].items():
        if "sha256" not in spec:
            continue
        source = tmp_path / sample
        assert runner["prepare"](sample, source, None) == spec["sha256"]
        html = (source / "index.html").read_text()
        assert "%CDN%" not in html and manifest["demoCdn"] in html


def test_modified_demo_fails_before_the_browser_starts(tmp_path, monkeypatch):
    prepare = runner["prepare"]
    monkeypatch.setitem(prepare.__globals__, "JS", tmp_path)
    fixture = (
        tmp_path
        / "upstream/test/fixtures/esri-current-samples/popup-actions/index.html"
    )
    fixture.parent.mkdir(parents=True)
    fixture.write_text("<html></html>")
    with pytest.raises(ValueError, match="digest"):
        prepare("popup-actions", tmp_path / "original", None)


def test_sample_subprocess_environment_omits_operator_credentials(monkeypatch):
    for key in ["HONUA_API_KEY", "GITHUB_TOKEN", "APPROVED_SOURCES"]:
        monkeypatch.setenv(key, "private")
        assert key not in runner["build_env"]()


@responses.activate
def test_browser_read_access_is_scoped_to_verified_services(monkeypatch):
    target = "http://127.0.0.1:8080"
    policy = target + "/api/v1/admin/services/app_123/access-policy"
    responses.put(policy, status=200)
    monkeypatch.setenv("HONUA_API_KEY", "test-admin")
    bindings = {
        "first": {"serviceId": "app_123", "layerId": 1},
        "second": {"serviceId": "app_123", "layerId": 2},
    }
    enable = runner["enable_test_reads"]
    with pytest.raises(ValueError, match="loopback"):
        enable("https://shared.example.org", bindings)
    enable(target, bindings)
    assert len(responses.calls) == 1
    request = responses.calls[0].request
    assert request.headers["X-API-Key"] == "test-admin"
    assert json.loads(request.body) == {
        "allowAnonymous": True,
        "allowAnonymousWrite": False,
    }

    responses.replace(
        responses.PUT,
        policy,
        status=307,
        headers={"Location": "https://elsewhere.example/policy"},
    )
    with pytest.raises(ValueError, match="HTTP 307"):
        enable(target, bindings)
    assert len(responses.calls) == 2


def test_imagery_digest_is_checked_before_materializing_the_sample(
    tmp_path, monkeypatch
):
    prepare = runner["prepare"]
    monkeypatch.setitem(prepare.__globals__, "published_sample", lambda url: "changed")
    with pytest.raises(ValueError, match="registered digest"):
        prepare("layers-imagery-pixelvalues", tmp_path / "original", None)
    assert not (tmp_path / "original/index.html").exists()


def test_discovery_requires_the_registered_formats_for_the_exact_source():
    spec = runner["MANIFEST"]["samples"]["dashboard"]
    source, formats = next(iter(spec["formatCandidates"].items()))
    item = {"source": source, "candidates": list(formats)}
    plan = {"actions": [{"formatCandidates": [item]}]}
    assert runner["check_formats"](plan, spec) == {source: formats}
    item["candidates"].pop()
    with pytest.raises(ValueError, match="expected format"):
        runner["check_formats"](plan, spec)


def test_imagery_only_plan_requires_the_image_service_grant(tmp_path):
    rights = tmp_path / "rights.json"
    source = next(
        iter(
            runner["MANIFEST"]["samples"]["layers-imagery-pixelvalues"][
                "formatCandidates"
            ]
        )
    )
    check = runner["check_sources"]
    plan = {"actions": [{}]}
    rights.write_text("[]")
    with pytest.raises(ValueError, match="JSON object"):
        check(plan, rights, [source])
    rights.write_text(json.dumps({source + "/0": "reviewed"}))
    with pytest.raises(runner["QualificationBlocked"], match="reuse grant"):
        check(plan, rights, [source])
    rights.write_text(json.dumps({source: "reviewed"}))
    check(plan, rights, [source])


def test_missing_operational_asset_blocks_snapshot_qualification(tmp_path):
    with pytest.raises(runner["QualificationBlocked"], match="no cog asset"):
        runner["snapshot_evidence"](tmp_path, "cog", {})


def test_routine_live_runs_use_the_authored_open_data_app():
    jobs = runpy.run_path(str(harness / "matrix.py"))["jobs"]
    native = dict(
        sample="city-count", mode="honua-native", delivery="feature-service", attempt=1
    )
    both = [native, {**native, "mode": "honua-compat"}]
    assert jobs("workflow_dispatch") == both
    for suite in ("open-data", "upstream"):
        assert jobs("pull_request", suite) == [native]
        assert jobs("schedule", suite) == both


def test_upstream_dispatch_keeps_the_extended_app_and_format_coverage():
    jobs = runpy.run_path(str(harness / "matrix.py"))["jobs"]
    cases = jobs("workflow_dispatch", "upstream")
    samples = {"city-count", "finder-boundary", *runner["MANIFEST"]["samples"]}
    assert {(c["sample"], c["mode"]) for c in cases} == {
        (s, mode) for s in samples for mode in ("honua-native", "honua-compat")
    }
    assert len(cases) == 2 * len(samples) + 3
    assert {
        c["sample"] for c in cases if c["attempt"] == 2 and c["mode"] == "honua-native"
    } == {"finder", "dashboard"}
    assert all(
        c["delivery"] == "cog"
        for c in cases
        if c["sample"] == "layers-imagery-pixelvalues"
    )
    assert any(
        c["sample"] == "dashboard" and c["delivery"] == "vector-snapshots"
        for c in cases
    )


@pytest.mark.parametrize("fail", [False, True])
def test_qualification_erases_scratch_and_emits_only_summary(tmp_path, fail):
    from types import SimpleNamespace
    import os
    import tempfile

    roots = []
    out = tmp_path / "verdict"

    def execute(args, root, report):
        roots.append(root)
        (root / "app.js").write_text("private-data")
        Path(os.environ["HOME"], "build.log").write_text("private-data")
        assert Path(tempfile.gettempdir()).is_relative_to(root)
        print("private-data")
        if fail:
            raise ValueError("private-data")
        report.update(status="passed", stage="complete")

    args = SimpleNamespace(sample="city-count", mode="honua-native", output=out)
    assert runner["qualify"](args, execute) == int(fail)
    assert roots and not roots[0].exists()
    assert list(out.iterdir()) == [out / "result.json"]
    summary = (out / "result.json").read_text()
    assert "private-data" not in summary
    assert json.loads(summary)["status"] == ("failed" if fail else "passed")


def test_harness_revision_identifies_the_commit_and_tracked_changes(tmp_path):
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", tmp_path, *args], text=True
        ).strip()

    git("init", "--quiet")
    assert harness_revision(tmp_path) is None
    source = tmp_path / "tracked"
    source.write_text("one")
    git("add", "tracked")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "base",
    )
    commit = git("rev-parse", "HEAD")
    (tmp_path / "untracked").touch()
    assert harness_revision(tmp_path) == {"commit": commit, "trackedChanges": False}
    source.write_text("two")
    assert harness_revision(tmp_path) == {"commit": commit, "trackedChanges": True}


@pytest.mark.parametrize("inspect_result", ["valid", "invalid", "unavailable"])
def test_deployment_records_only_actual_image_id_and_still_cleans_up(
    monkeypatch, tmp_path, inspect_result
):
    image_id = "sha256:" + "3" * 64
    calls = []

    def check_output(cmd, **kwargs):
        if cmd[-3:] == ["ps", "-q", "honua"]:
            return "a" * 64
        assert cmd == ["docker", "inspect", "--format", "{{.Image}}", "a" * 64]
        if inspect_result == "unavailable":
            raise subprocess.CalledProcessError(1, cmd)
        return image_id if inspect_result == "valid" else "private-image-name"

    monkeypatch.setattr(subprocess, "check_output", check_output)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: calls.append(cmd))
    with runner["disposable_server"](tmp_path / "compose.yml", 18000, 4000) as image:
        assert image == (image_id if inspect_result == "valid" else None)
    assert calls[-1][-3:] == ["down", "--volumes", "--remove-orphans"]


def test_repair_submits_only_the_scoped_prompt_and_marks_missing_usage(
    tmp_path, monkeypatch
):
    root = tmp_path / "app"
    root.mkdir()
    (root / "filter.js").write_text("unresolved query")
    (root / "main.js").write_text("converted caller")
    (root / "browser-result.json").write_text("private response")
    report = {"timingsSeconds": {}}
    monkeypatch.setenv("HONUA_API_KEY", "private credential")

    def timeout(cmd, **options):
        payload = json.loads(options["input"])
        assert set(payload) == {"skill", "task", "filter.js", "main.js"}
        assert payload["filter.js"] == "unresolved query"
        assert payload["main.js"] == "converted caller"
        assert "Preserve the public interface" in payload["skill"]
        assert "content snapshot" not in payload["skill"]
        assert "private" not in options["input"]
        assert "HONUA_API_KEY" not in options["env"]
        assert report["model"]["promptBytes"] == len(options["input"].encode())
        raise subprocess.TimeoutExpired(cmd, 180)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ValueError, match="unavailable or timed out"):
        repair_module(
            tmp_path,
            tmp_path,
            "test-model",
            report,
            {
                "task": "repair",
                "filter.js": "unresolved query",
                "main.js": "converted caller",
            },
        )
    assert report["model"]["invocations"] == 1
    for field in ("inputTokens", "cachedInputTokens", "outputTokens"):
        assert report["model"][field] is None


def test_repair_meter_keeps_reported_usage_even_if_a_candidate_is_rejected():
    message = {
        "type": "item.completed",
        "item": {
            "type": "agent_message",
            "text": json.dumps({"source": "export default 1;"}),
        },
    }
    done = {
        "type": "turn.completed",
        "usage": {"input_tokens": 70, "cached_input_tokens": 50, "output_tokens": 9},
    }
    command = {"type": "item.started", "item": {"type": "command_execution"}}

    def parse(events, metrics):
        return read_candidate("\n".join(map(json.dumps, events)), metrics)

    metrics = {"completedTurns": 0}
    assert parse([message, done], metrics) == "export default 1;"
    assert metrics == {
        "completedTurns": 1,
        "inputTokens": 70,
        "cachedInputTokens": 50,
        "outputTokens": 9,
    }
    for events in (
        [command, message, done],
        [message, done, done],
        [{}, message, done],
    ):
        rejected = {"completedTurns": 0}
        with pytest.raises(ValueError):
            parse(events, rejected)
        assert rejected["outputTokens"] == 9 * rejected["completedTurns"]
    for events in (
        [message],
        [message, {**done, "usage": {**done["usage"], "input_tokens": 1}}],
    ):
        missing = {"completedTurns": 0}
        with pytest.raises(ValueError):
            parse(events, missing)
        assert "inputTokens" not in missing
