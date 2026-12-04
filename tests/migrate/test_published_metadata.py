"""Prove file-first imports retain the publisher's description and verify public readback."""

import json
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest
import responses

from honua_migrate import app_snapshot, published_metadata
from honua_migrate.cli import main
from honua_migrate.contracts import MigrationError

ROOT = "https://publisher.example/rest/services/Roads/MapServer"
LAYER = ROOT + "/7"
FILE = "https://publisher.example/roads.geojson"
XML = "<metadata><abstract>Roads survey record</abstract></metadata>"
FIELD = {"name": "id", "type": "esriFieldTypeOID", "alias": "Road ID"}
RENDERER = {"renderer": {"type": "simple", "label": "Survey roads"}}
CARD = {"title": "Streets", "accessInformation": "Survey team", "licenseInfo": "CC BY"}


def publisher():
    service = {"serviceDescription": "Survey roads", "hasMetadata": True}
    layer = {
        "id": 7,
        "name": "Roads",
        "hasMetadata": True,
        "geometryType": "esriGeometryPoint",
        "objectIdField": "id",
        "fields": [FIELD],
        "drawingInfo": RENDERER,
        "editingInfo": {"lastEditDate": 10000},
        "links": [
            {
                "href": "/roads.geojson",
                "rel": "alternate",
                "type": "application/geo+json",
            }
        ],
    }
    responses.get(ROOT, json=service)
    responses.get(LAYER, json=layer)
    for prefix in (ROOT + "/info", LAYER):
        responses.get(prefix + "/metadata", body=XML, content_type="application/xml")
        responses.get(prefix + "/iteminfo", json=CARD)


def features(properties):
    return {
        "type": "FeatureCollection",
        "description": "Untrusted export description",
        "features": [
            {
                "type": "Feature",
                "properties": properties,
                "geometry": {"type": "Point", "coordinates": [2, 3]},
            }
        ],
    }


@pytest.mark.parametrize("empty_first", [False, True])
@pytest.mark.parametrize("flag_location", ["collection", "properties"])
@responses.activate
def test_snapshot_recovers_only_outstanding_ids_after_a_short_page(
    flag_location, empty_first
):
    ids = [2, 7, 13, 21, 35, 58, 90]
    requests = []

    def query(request):
        params = parse_qs(urlsplit(request.url).query)
        if "returnIdsOnly" in params:
            result = {"objectIds": ids}
        elif "returnCountOnly" in params:
            result = {"count": len(ids)}
        else:
            page = [int(key) for key in params["objectIds"][0].split(",")]
            requests.append(page)
            returned = page[1::2] if len(page) > 2 else page
            if empty_first and len(requests) == 1:
                returned = []
            result = {
                "type": "FeatureCollection",
                "features": [features({"id": key})["features"][0] for key in returned],
            }
            flags = (
                result
                if flag_location == "collection"
                else result.setdefault("properties", {})
            )
            flags["exceededTransferLimit"] = len(returned) < len(page)
        return 200, {}, json.dumps(result)

    responses.add_callback(responses.GET, LAYER + "/query", callback=query)
    layer = {
        "fields": [FIELD],
        "geometryType": "esriGeometryPoint",
        "maxRecordCount": 4,
    }
    rows, transport = app_snapshot.collect(LAYER, layer, None)
    assert transport == "service"
    assert sorted(row["properties"]["id"] for row in rows) == ids
    expected = [[2, 7], [13, 21]] if empty_first else [[2, 13]]
    assert requests == [[2, 7, 13, 21], *expected, [35, 58], [90]]


@pytest.mark.parametrize(
    "flags,returned",
    [
        ({}, [2]),
        ({"properties": {"exceededTransferLimit": False}}, [2]),
        ({"properties": {"exceededTransferLimit": "false"}}, [2, 7]),
        (
            {
                "exceededTransferLimit": False,
                "properties": {"exceededTransferLimit": True},
            },
            [2, 7],
        ),
        ({"exceededTransferLimit": True}, [2, 2]),
        ({"exceededTransferLimit": True}, [35]),
        ({"exceededTransferLimit": True}, []),
    ],
)
@responses.activate
def test_unprovable_service_pages_cannot_produce_a_snapshot(flags, returned):
    def query(request):
        params = parse_qs(urlsplit(request.url).query)
        if "returnIdsOnly" in params:
            result = {"objectIds": [2, 7]}
        elif "returnCountOnly" in params:
            result = {"count": 2}
        else:
            result = {
                "type": "FeatureCollection",
                "features": [features({"id": key})["features"][0] for key in returned],
                **flags,
            }
        return 200, {}, json.dumps(result)

    responses.add_callback(responses.GET, LAYER + "/query", callback=query)
    layer = {"fields": [FIELD], "geometryType": "esriGeometryPoint"}
    with pytest.raises(MigrationError):
        app_snapshot.collect(LAYER, layer, None)
    assert len(responses.calls) <= 4


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "wrong-id",
        "bad-schema",
        "stale",
        "wrong-geometry",
        "partial-export",
        "invalid-date",
        "missing-file",
    ],
)
@responses.activate
def test_file_and_service_paths_keep_the_same_published_metadata(
    case, monkeypatch, tmp_path
):
    publisher()
    exported = features({"id": 8} if case == "wrong-id" else {"id": 7})
    if case == "wrong-geometry":
        exported["features"][0]["geometry"]["coordinates"] = [5, 6]
    if case == "bad-schema":
        exported["features"][0]["properties"]["extra"] = 9
    if case == "partial-export":
        exported["properties"] = {"exceededTransferLimit": True}
    responses.get(
        FILE,
        json=exported,
        headers={
            "Last-Modified": {
                "stale": "Thu, 01 Jan 1970 00:00:01 GMT",
                "invalid-date": "unknown",
            }.get(case, "Wed, 21 Oct 2015 07:28:00 GMT")
        },
        status=404 if case == "missing-file" else 200,
    )
    calls = []

    def query(request):
        params = parse_qs(urlsplit(request.url).query)
        if "returnCountOnly" in params:
            calls.append("count")
            return 200, {}, json.dumps({"count": 1})
        calls.append(params["f"][0])
        result = (
            {"objectIds": [7], "objectIdFieldName": "id"}
            if params["f"] == ["json"]
            else features({"id": 7})
        )
        return 200, {}, json.dumps(result)

    responses.add_callback(responses.GET, LAYER + "/query", callback=query)
    monkeypatch.setattr(
        app_snapshot,
        "convert_dataset",
        lambda src, dst, fmt, **kwargs: dst.write_bytes(src.read_bytes()),
    )
    monkeypatch.setattr(app_snapshot, "verify_asset_ids", lambda *args: None)
    monkeypatch.setenv("HONUA_API_KEY", "destination-only")
    out = tmp_path / "snapshot"
    assert (
        main(
            [
                "content",
                "snapshot",
                LAYER,
                "--output",
                str(out),
                "--format",
                "geoparquet",
            ]
        )
        == 0
    )
    metadata = json.loads((out / "metadata.json").read_text())
    assert metadata["dataSource"] == ("download" if case == "valid" else "service")
    assert calls == ["json", "count", "geojson"]
    asset = json.loads((out / "features.parquet").read_text())
    assert asset["features"] == [dict(features({"id": 7})["features"][0], id=7)]
    assert metadata["service"]["serviceDescription"] == "Survey roads"
    for scope in ["service", "layer"]:
        assert metadata[scope]["authoredMetadata"] == XML
        assert metadata[scope]["itemInfo"] == CARD
    assert metadata["layer"]["fields"] == [FIELD]
    assert metadata["layer"]["drawingInfo"] == RENDERER
    assert all("X-API-Key" not in call.request.headers for call in responses.calls)


@pytest.mark.parametrize(
    "truncated,count", [(True, 1), (False, 2), (False, True), (0, 1)]
)
@responses.activate
def test_partial_or_unconfirmed_id_inventory_leaves_no_snapshot(
    tmp_path, truncated, count
):
    publisher()

    def query(request):
        params = parse_qs(urlsplit(request.url).query)
        if "returnIdsOnly" in params:
            result = {"objectIds": [7], "exceededTransferLimit": truncated}
        else:
            assert "returnCountOnly" in params
            result = {"count": count}
        return 200, {}, json.dumps(result)

    responses.add_callback(responses.GET, LAYER + "/query", callback=query)
    out = tmp_path / "incomplete"
    assert (
        main(
            ["content", "snapshot", LAYER, "--output", str(out), "--format", "pmtiles"]
        )
        != 0
    )
    assert not out.exists()


def test_null_geometry_cannot_disappear_into_a_successful_pmtiles_snapshot(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(app_snapshot, "published_layer", lambda url: ({}, {}))
    monkeypatch.setattr(
        app_snapshot, "collect", lambda *args: ([{"geometry": None}], "service")
    )
    out = tmp_path / "tiles"
    assert (
        main(
            ["content", "snapshot", LAYER, "--output", str(out), "--format", "pmtiles"]
        )
        != 0
    )
    assert not out.exists()


@pytest.mark.parametrize(
    "format_name,driver,latitude,multipart",
    [
        ("geoparquet", "Parquet", 89, False),
        ("pmtiles", "PMTiles", 47, False),
        ("pmtiles", "PMTiles", 89, False),
        ("pmtiles", "PMTiles", -89, True),
        ("geoparquet", "Parquet", -89, True),
    ],
)
@responses.activate
def test_gdal_snapshot_preserves_published_identity_and_fields(
    format_name, driver, latitude, multipart, tmp_path, capsys
):
    if not shutil.which("ogrinfo") or not shutil.which("ogr2ogr"):
        pytest.skip("GDAL command-line tools are required")
    if subprocess.run(["ogrinfo", "--format", driver], capture_output=True).returncode:
        pytest.skip(f"GDAL {driver} driver is required")
    publisher()
    columns = [
        FIELD,
        {"name": "label", "type": "esriFieldTypeString"},
        {"name": "nullable_count", "type": "esriFieldTypeInteger"},
    ]
    responses.replace(
        responses.GET,
        LAYER,
        json={
            "id": 7,
            "name": "Roads",
            "geometryType": "esriGeometryMultipoint"
            if multipart
            else "esriGeometryPoint",
            "objectIdField": "id",
            "fields": columns,
        },
    )
    label = "2022-01-01T10:11:12.123456-05:00"
    ids = [3, 9007199254740993]
    rows = []
    for oid, lat in zip(ids, [0, latitude]):
        row = features({"id": oid, "label": label, "nullable_count": None})["features"][
            0
        ]
        if multipart:
            row["geometry"] = {"type": "MultiPoint", "coordinates": [[1, 1], [12, lat]]}
        else:
            row["geometry"]["coordinates"] = [12, lat]
        rows.append(row)

    def query(request):
        params = parse_qs(urlsplit(request.url).query)
        if "returnIdsOnly" in params:
            result = {"objectIds": ids}
        elif "returnCountOnly" in params:
            result = {"count": len(rows)}
        else:
            requested = params["objectIds"][0]
            if requested == ",".join(map(str, ids)):
                result = {
                    "type": "FeatureCollection",
                    "properties": {"exceededTransferLimit": True},
                    "features": rows[1:],
                }
            else:
                assert requested == str(ids[0])
                result = {"type": "FeatureCollection", "features": rows[:1]}
        return 200, {}, json.dumps(result)

    responses.add_callback(responses.GET, LAYER + "/query", callback=query)
    out = tmp_path / "snapshot"
    code = main(
        ["content", "snapshot", LAYER, "--output", str(out), "--format", format_name]
    )
    if driver == "PMTiles" and abs(latitude) == 89:
        assert code != 0
        assert "Web Mercator latitude limit" in capsys.readouterr().err
        assert not out.exists()
        return
    assert code == 0
    assert json.loads((out / "metadata.json").read_text())["layer"]["fields"] == columns
    asset = next(out.glob("features.*"))
    data = json.loads(
        subprocess.check_output(
            ["ogrinfo", "-ro", "-json", "-al", "-features", str(asset)]
        )
    )
    layer = data["layers"][0]
    props = [feature["properties"] for feature in layer["features"]]
    assert {row["id"] for row in props} == set(ids)
    assert all(
        row["label"] == label and row.get("nullable_count") is None for row in props
    )
    if driver == "PMTiles":
        assert all(row["mvt_id"] == row["id"] for row in props)
    else:
        assert len(props) == len(ids)
        if multipart:
            assert {
                row["properties"]["id"]: row["geometry"] for row in layer["features"]
            } == {row["properties"]["id"]: row["geometry"] for row in rows}
        assert {f["name"]: f["type"] for f in layer["fields"]} == {
            "id": "Integer64",
            "label": "String",
            "nullable_count": "Integer",
        }


@responses.activate
@pytest.mark.parametrize(
    "name,value",
    [
        ("Summary", "Surveyed roads"),
        ("typekeywords", ["Service"]),
        ("spatialreference", "WGS 84"),
        ("accessinformation", "Survey team"),
        ("licenseinfo", "Credit the survey team"),
    ],
)
def test_service_item_info_readback_detects_dropped_publisher_fields(name, value):
    source = ROOT + "/info"
    target = "https://honua.example/rest/services/roads/FeatureServer/info"
    item = {"title": "Roads", name: value}
    responses.get(source + "/iteminfo", json={**item, "catalogpath": "/private/path"})
    responses.get(target + "/iteminfo", json={"title": "Roads"})
    baseline = {"service": published_metadata.authored(source, False, None)}
    assert baseline == {"service": {"itemInfo": item}}
    actual = {"service": published_metadata.authored(target, False, None)}
    assert published_metadata.metadata_gaps(baseline, actual) == ["service.itemInfo"]
    responses.replace(responses.GET, target + "/iteminfo", json=item)
    actual = {"service": published_metadata.authored(target, False, None)}
    assert published_metadata.metadata_gaps(baseline, actual) == []


@responses.activate
def test_inline_card_cannot_replace_missing_public_item_resource():
    responses.get(
        ROOT,
        json={
            "serviceDescription": "Road survey",
            "hasMetadata": False,
            "itemInfo": CARD,
        },
    )
    responses.get(
        LAYER,
        json={
            "id": int(LAYER.rsplit("/", 1)[1]),
            "name": "Roads",
            "fields": [FIELD],
            "hasMetadata": False,
            "itemInfo": CARD,
        },
    )
    responses.get(ROOT + "/info/iteminfo", status=404)
    responses.get(LAYER + "/iteminfo", status=404)
    service, layer = published_metadata.published_layer(LAYER)
    source = {"service": {"itemInfo": CARD}, "layer": {"itemInfo": CARD}}
    assert published_metadata.metadata_gaps(
        source, {"service": service, "layer": layer}
    ) == ["layer.itemInfo", "service.itemInfo"]


def test_unexpected_license_on_published_card_is_a_gap():
    source = {"service": {"itemInfo": {"title": "Roads"}}}
    target = {"service": {"itemInfo": {"title": "Roads", "licenseinfo": "stale"}}}
    assert published_metadata.metadata_gaps(source, target) == ["service.itemInfo"]


@responses.activate
def test_declared_utf8_with_byte_order_mark_preserves_authored_xml():
    document = '<?xml version="1.0" encoding="utf-8"?>' + XML
    responses.get(LAYER + "/iteminfo", json=CARD)
    responses.get(
        LAYER + "/metadata",
        body=document.encode("utf-8-sig"),
        content_type="application/xml",
    )
    assert (
        published_metadata.authored(LAYER, True, None)["authoredMetadata"] == document
    )


@responses.activate
def test_unreadable_advertised_record_prevents_incomplete_snapshot(tmp_path):
    publisher()
    responses.replace(responses.GET, LAYER + "/metadata", status=404)
    out = tmp_path / "missing-record"
    assert (
        main(
            ["content", "snapshot", LAYER, "--output", str(out), "--format", "pmtiles"]
        )
        != 0
    )
    assert not out.exists()


@responses.activate
def test_empty_hosted_metadata_is_absent_only_if_optional():
    responses.get(LAYER + "/iteminfo", json={"error": {"code": 400}})
    responses.get(LAYER + "/metadata", body=b"")
    assert published_metadata.authored(LAYER, None, None) == {}
    with pytest.raises(published_metadata.MigrationError, match="Invalid published"):
        published_metadata.authored(LAYER, True, None)


@pytest.mark.parametrize(
    ("kind", "source_roster", "target_roster", "matched"),
    [
        (
            "Feature Layer",
            {"layers": [{"id": 7}]},
            {"layers": [{"id": 9}, {"id": 1}]},
            True,
        ),
        ("Table", {"tables": [{"id": 7}]}, {"tables": [{"id": 1}]}, True),
        (
            "Feature Layer",
            {"layers": [{"id": 7, "subLayerIds": None}]},
            {"layers": [{"id": 1, "type": "Feature Layer", "subLayerIds": []}]},
            True,
        ),
        (
            "Feature Layer",
            {"layers": [{"id": 7}]},
            {"layers": [{"id": 1, "type": "Table"}]},
            False,
        ),
        (
            "Table",
            {"tables": [{"id": 7}]},
            {"tables": [{"id": 1, "type": "Feature Layer"}]},
            False,
        ),
        (
            "Feature Layer",
            {"layers": [{"id": 7}]},
            {"layers": [{"id": 1, "subLayerIds": [17]}]},
            False,
        ),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"layers": [{"id": 7}]}, False),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"tables": [{"id": 1}]}, False),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"layers": [{"id": 1}] * 2}, False),
        (
            "Feature Layer",
            {"layers": [{"id": 7}]},
            {"layers": [{"id": 1}], "tables": [{"id": 1}]},
            False,
        ),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"layers": [{"id": True}]}, False),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"layers": [{"id": 1.0}]}, False),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"layers": [{"id": "1"}]}, False),
        ("Feature Layer", {"layers": [{"id": 7}]}, {"layers": {"id": 1}}, False),
        ("Feature Layer", {}, {}, False),
        ("Feature Layer", {"tables": [{"id": 7}]}, {"tables": [{"id": 1}]}, False),
    ],
)
@responses.activate
def test_review_requires_discoverable_member_in_the_correct_collection(
    kind, source_roster, target_roster, matched
):
    target = "https://honua.example"
    destination = target + "/rest/services/roads/FeatureServer"
    for root, layer_id, roster in (
        (ROOT, 7, source_roster),
        (destination, 1, target_roster),
    ):
        responses.get(
            root, json={"description": "Survey", "hasMetadata": False, **roster}
        )
        responses.get(root + "/info/iteminfo", status=404)
        url = f"{root}/{layer_id}"
        responses.get(
            url,
            json={
                "id": layer_id,
                "name": "Roads",
                "type": kind,
                "fields": [FIELD],
                "hasMetadata": False,
            },
        )
        responses.get(url + "/iteminfo", status=404)
    bindings = {LAYER: {"serviceId": "roads", "layerId": 1}}
    records, gaps = published_metadata.review_publications(bindings, target)
    assert (
        gaps
        == records[LAYER]["gaps"]
        == ([] if matched else ["service.layerMembership"])
    )
    assert len(responses.calls) == 8


@responses.activate
def test_multilayer_review_reads_shared_publisher_metadata_once_per_review(monkeypatch):
    target = "https://honua.example"
    destination = target + "/rest/services/roads/FeatureServer"
    monkeypatch.setenv("HONUA_API_KEY", "destination-only")
    bindings = {f"{ROOT}/{n}": {"serviceId": "roads", "layerId": n} for n in (3, 7)}
    roster = {"layers": [{"id": 3}, {"id": 7}]}
    for root in (ROOT, destination):
        responses.get(
            root, json={"description": "Survey", "hasMetadata": True, **roster}
        )
        responses.get(root + "/info/iteminfo", json=CARD)
        responses.get(root + "/info/metadata", body=XML)
        for n in (3, 7):
            layer = f"{root}/{n}"
            details = {
                "id": n,
                "name": f"Roads {n}",
                "fields": [FIELD],
                "hasMetadata": True,
            }
            responses.get(layer, json=details)
            responses.get(layer + "/iteminfo", json=CARD)
            responses.get(layer + "/metadata", body=XML)
    responses.get(
        destination, json={"description": "Changed", "hasMetadata": True, **roster}
    )

    records, gaps = published_metadata.review_publications(bindings, target)
    assert gaps == ["service.description"]
    assert [entry["gaps"] for entry in records.values()] == [[], gaps]
    for root, count in ((ROOT, 1), (destination, 2)):
        for suffix in ("?f=json", "/info/iteminfo?f=json", "/info/metadata"):
            responses.assert_call_count(root + suffix, count)
    source_calls = [c for c in responses.calls if c.request.url.startswith(ROOT)]
    assert all("X-API-Key" not in c.request.headers for c in source_calls)
    assert len(source_calls) == 9

    responses.replace(
        responses.GET,
        ROOT,
        json={"description": "Changed", "hasMetadata": True, **roster},
    )
    _, gaps = published_metadata.review_publications(bindings, target)
    assert gaps == []
    responses.assert_call_count(ROOT + "?f=json", 2)


@pytest.mark.parametrize(
    ("served", "still_listed", "put_status"),
    [(True, True, 200), (False, True, 200), (True, False, 200), (True, True, 502)],
)
@responses.activate
def test_only_public_readback_clears_renderer_gap(
    served, still_listed, put_status, monkeypatch
):
    target = "https://honua.example"
    dest = target + "/rest/services/roads/FeatureServer/1"
    endpoint = target + "/api/v1/admin/metadata/layers/11/drawing-info"
    impacts = [{"serviceName": "roads", "identifier": "1", "previewStorageLayerId": 11}]
    for path in ("services/roads", "metadata/layers/11"):
        responses.get(
            f"{target}/api/v1/admin/{path}/discovery",
            json={"data": {"affectedPublications": impacts}},
        )
    layer = {"name": "Roads", "fields": [FIELD], "drawingInfo": RENDERER}
    applied = []

    def read_layer(url, headers=None, *, service_reader=None):
        if url == LAYER:
            assert headers is None
            return {"layers": [{"id": 7}]}, dict(layer, id=7)
        assert url == dest and headers == {"X-API-Key": "destination-only"}
        result = dict(layer)
        if not applied or not served:
            result.pop("drawingInfo")
        roster = [{"id": 1}] if not applied or still_listed else []
        return {"layers": roster}, dict(result, id=1)

    def apply(request):
        applied.append(json.loads(request.body))
        return put_status, {}, "{}"

    responses.add_callback(responses.PUT, endpoint, callback=apply)
    monkeypatch.setattr(published_metadata, "published_layer", read_layer)
    monkeypatch.setenv("HONUA_API_KEY", "destination-only")
    bindings = {LAYER: {"serviceId": "roads", "layerId": 1}}
    _, gaps = published_metadata.review_publications(bindings, target)
    assert gaps == ["layer.drawingInfo"] and not applied
    records, gaps = published_metadata.review_publications(bindings, target, apply=True)
    assert applied == [RENDERER]
    expected = [] if served else ["layer.drawingInfo"]
    if not still_listed:
        expected.append("service.layerMembership")
    assert gaps == expected
    assert records[LAYER]["layer"]["drawingInfo"] == RENDERER


def test_display_authoring_includes_false_and_zero_only_for_observed_gaps():
    calls = []

    class Client:
        def request(self, method, path, *, payload):
            calls.append((method, path, payload))

    published_metadata.apply_layer_metadata(
        Client(),
        "/api/v1/admin/services/roads",
        7,
        27,
        {
            "defaultVisibility": False,
            "minScale": 0,
            "displayField": "Town",
            "maxScale": 200,
        },
        ["layer.minScale", "layer.defaultVisibility", "layer.displayField"],
    )
    assert calls == [
        (
            "PUT",
            "/api/v1/admin/metadata/layers/27/display",
            {"defaultVisibility": False, "minScale": 0, "displayField": "Town"},
        )
    ]


@pytest.mark.parametrize(
    "target", [{}, {"displayField": None}, {"displayField": "name"}]
)
def test_empty_display_field_requires_explicit_public_readback(target):
    source = {"layer": {"displayField": ""}}
    assert published_metadata.metadata_gaps(source, {"layer": target}) == [
        "layer.displayField"
    ]
    assert published_metadata.metadata_gaps(source, source) == []
    calls = []

    class Client:
        def request(self, method, path, *, payload):
            calls.append(payload)

    published_metadata.apply_layer_metadata(
        Client(), "/admin/roads", 1, 4, source["layer"], ["layer.displayField"]
    )
    assert calls == [{"displayField": "", "suppressDisplayField": True}]


@pytest.mark.parametrize("key", ["hasZ", "hasM"])
@pytest.mark.parametrize("source", [None, False, True])
@pytest.mark.parametrize("target", [None, False, True])
def test_public_readback_preserves_dimension_declarations(key, source, target):
    def layer(declaration):
        return {"layer": {} if declaration is None else {key: declaration}}

    expected = [] if source == target else [f"layer.{key}"]
    assert published_metadata.metadata_gaps(layer(source), layer(target)) == expected


@pytest.mark.parametrize("malformed", [None, 0, 1, "false"])
def test_public_readback_rejects_invalid_dimension_declarations(malformed):
    invalid = {"layer": {"hasM": malformed}}
    omitted = {"layer": {}}
    for source, target in ((invalid, omitted), (omitted, invalid), (invalid, invalid)):
        assert published_metadata.metadata_gaps(source, target) == ["layer.hasM"]


@pytest.mark.parametrize("unexpected", [{"name": "other"}, {"name": "id"}])
def test_public_readback_detects_added_or_duplicate_fields(unexpected):
    fields = [{"name": "id"}, {"name": "label"}]
    source = {"layer": {"fields": fields}}
    assert (
        published_metadata.metadata_gaps(
            source, {"layer": {"fields": list(reversed(fields))}}
        )
        == []
    )
    assert published_metadata.metadata_gaps(
        source, {"layer": {"fields": [*fields, unexpected]}}
    ) == ["layer.fields"]


def test_spatial_readback_explains_gaps_without_emitting_publisher_values(monkeypatch):
    reference = {"wkid": 102100, "latestWkid": 3857}
    extent = {
        "xmin": 1.25,
        "xmax": 2,
        "spatialReference": {**reference, "wkt": "publisher reference text"},
    }
    service = {"layers": [{"id": 7}], "initialExtent": extent, "fullExtent": extent}
    layer = {
        "id": 7,
        "name": "Roads",
        "fields": [FIELD],
        "extent": extent,
        "spatialReference": reference,
        "sourceSpatialReference": {**reference, "publisher custom key": 123},
    }
    published_service = {
        **service,
        "initialExtent": {
            "xmin": 1.5,
            "xmax": 2.0,
            "spatialReference": {"wkid": 3857, "latestWkid": 3857},
        },
    }
    published_layer = {
        **layer,
        "extent": None,
        "sourceSpatialReference": reference,
    }
    del published_layer["spatialReference"]
    calls = []

    def read(url, *args, **kwargs):
        calls.append(url)
        return (
            (service, layer) if url == LAYER else (published_service, published_layer)
        )

    monkeypatch.setattr(published_metadata, "published_layer", read)
    target = "https://honua.example"
    records, gaps = published_metadata.review_publications(
        {LAYER: {"serviceId": "roads", "layerId": 7}}, target
    )
    expected = {
        "layer.extent": {"different": {"value": 1}},
        "layer.spatialReference": {"missing": {"value": 1}},
        "layer.sourceSpatialReference": {"missing": {"other": 1}},
        "service.initialExtent": {
            "different": {"xmin": 1, "spatialReference.wkid": 1},
            "missing": {"spatialReference.wkt": 1},
            "targetWkidMatchesSourceLatest": True,
        },
    }
    assert gaps == sorted(expected)
    assert records[LAYER]["spatialDifferences"] == expected
    assert calls == [LAYER, target + "/rest/services/roads/FeatureServer/7"]


@pytest.mark.parametrize(
    ("latest", "target_code", "expected"),
    [
        (3857, 3857, True),
        (3857, 4326, False),
        (True, 1, None),
        (3857, "3857", None),
        (None, 3857, None),
        (0, 3857, None),
    ],
)
def test_service_reference_wkid_diagnostic_preserves_exact_verdict(
    latest, target_code, expected
):
    key = "service.spatialReference"
    source = {"service": {"spatialReference": {"wkid": 102100, "latestWkid": latest}}}
    target = {"service": {"spatialReference": {"wkid": target_code}}}
    gaps = published_metadata.metadata_gaps(source, target)
    assert gaps == [key]
    diagnostics = published_metadata._spatial_differences(source, target, gaps)[key]
    if expected is None:
        assert "targetWkidMatchesSourceLatest" not in diagnostics
    else:
        assert diagnostics["targetWkidMatchesSourceLatest"] is expected


@pytest.mark.parametrize("extra_code", [3857, 4326])
def test_service_reference_rejects_a_target_only_latest_wkid(extra_code):
    source = {"service": {"spatialReference": {"wkid": 102100}}}
    target = {
        "service": {"spatialReference": {"wkid": 102100, "latestWkid": extra_code}}
    }
    gaps = published_metadata.metadata_gaps(source, target)
    assert gaps == ["service.spatialReference"]
    assert published_metadata._spatial_differences(source, target, gaps) == {
        "service.spatialReference": {"unexpected": {"latestWkid": 1}}
    }


def test_field_differences_are_content_free_and_do_not_relax_readback():
    source = [
        {"name": "Id", "type": "integer", "precision": 2, "domain": None},
        {"name": "CODE", "nullable": False, "publisherExtension": "private"},
        {"name": "code", "alias": "private"},
        {"name": "X"},
        {"name": "x"},
        {"name": "gone"},
        None,
    ]
    target = [
        {"name": "id", "type": "integer", "precision": 2.0},
        {"name": "CODE", "nullable": 0},
        {"name": "Code"},
        {"name": "x"},
        {"name": "x"},
        {"name": "extra"},
    ]
    assert published_metadata.field_differences(source, target) == {
        "invalidSource": 1,
        "ambiguousSource": 2,
        "ambiguousTarget": 2,
        "nameCase": 2,
        "missingFromTarget": 1,
        "targetOnly": 1,
        "properties": {"alias": 1, "nullable": 1, "other": 1},
    }
    assert published_metadata.metadata_gaps(
        {"layer": {"fields": source}}, {"layer": {"fields": target}}
    ) == ["layer.fields"]


@pytest.mark.parametrize(
    "case",
    [
        "dedicated",
        "shared",
        "dedicated-resource-in-shared-service",
        "shared-local-resource",
        "ambiguous-local-id",
        "legacy-shared",
        "numeric-protocol-alias",
        "alias-on-other-storage",
        "named-feature-sibling",
        "map-visible-alias",
        "shared-resource",
        "unknown",
        "older-plan",
        "etag-conflict",
    ],
)
@responses.activate
def test_service_edits_need_a_reviewed_dedicated_binding_and_public_readback(
    case, monkeypatch
):
    target = "https://honua.example"
    path = target + "/api/v1/admin/services/roads"
    discovery_path = path + "/discovery"

    def impact(identifier, index, storage, feature=True):
        return {
            "serviceName": "roads",
            "identifier": identifier,
            "layerIndex": index,
            "isFeatureServerLayer": feature,
            "previewStorageLayerId": storage,
        }

    rows = [impact("1", 1, 11)]
    if case in {"shared", "dedicated-resource-in-shared-service", "legacy-shared"}:
        rows.append(impact("2", 2, 12))
        if case == "legacy-shared":
            for row in rows:
                del row["layerIndex"], row["isFeatureServerLayer"]
    elif case in {"shared-local-resource", "ambiguous-local-id"}:
        rows.append(
            impact("2", 2, 11)
            if case == "shared-local-resource"
            else impact("1", 1, 12)
        )
    elif case in {"numeric-protocol-alias", "alias-on-other-storage"}:
        rows[0]["identifier"] = "legacy-feature"
        rows.append(
            impact("1", None, 12 if case == "alias-on-other-storage" else 11, False)
        )
    elif case == "named-feature-sibling":
        rows.append(impact("legacy-feature", 37, 11))
    elif case == "map-visible-alias":
        rows.append(impact("catalog", 37, 11, False))
    elif case == "unknown":
        rows[0]["previewStorageLayerId"] = None
    doc = {
        "etag": "original",
        "title": "Keep title",
        "keywords": ["keep"],
        "customFields": {"keep": "unchanged"},
        "affectedPublications": rows,
    }
    responses.get(discovery_path, json={"data": doc})
    resource_rows = (
        rows[:1]
        if case
        in {
            "dedicated-resource-in-shared-service",
            "alias-on-other-storage",
            "legacy-shared",
        }
        else list(rows)
    )
    if case == "shared-resource":
        resource_rows.append(
            {"serviceName": "parks", "identifier": "5", "previewStorageLayerId": 11}
        )
    responses.get(
        target + "/api/v1/admin/metadata/layers/11/discovery",
        json={"data": {"affectedPublications": resource_rows}},
    )
    writes = []

    def edit(request):
        writes.append((request.url, json.loads(request.body)))
        return (
            (409 if case == "etag-conflict" and request.url == discovery_path else 200),
            {},
            "{}",
        )

    responses.add_callback(responses.PUT, discovery_path, callback=edit)
    responses.add_callback(responses.PUT, path + "/layers/1/metadata", callback=edit)
    renderer_path = target + "/api/v1/admin/metadata/layers/11/drawing-info"
    responses.add_callback(responses.PUT, renderer_path, callback=edit)
    layer = {"name": "Roads", "copyrightText": "Publisher", "drawingInfo": RENDERER}
    target_reads = []

    def read(url, headers=None, *, service_reader=None):
        if url == LAYER:
            return {"serviceDescription": "Survey roads", "layers": [{"id": 7}]}, dict(
                layer, id=7
            )
        target_reads.append(url)
        result = {"id": 1, "name": "Roads"}
        public_ids = {1} | {
            row["layerIndex"]
            for row in rows
            if row.get("isFeatureServerLayer") and row["layerIndex"] is not None
        }
        service = {"layers": [{"id": index} for index in sorted(public_ids)]}
        for url, _ in writes:
            if url == discovery_path and case != "etag-conflict":
                service["serviceDescription"] = "Survey roads"
            elif url == renderer_path:
                result["drawingInfo"] = RENDERER
            elif url == path + "/layers/1/metadata":
                result["copyrightText"] = "Publisher"
        return service, result

    monkeypatch.setattr(published_metadata, "published_layer", read)
    monkeypatch.setenv("HONUA_API_KEY", "destination-only")
    bindings = {LAYER: {"serviceId": "roads", "layerId": 1}}
    options = (
        {} if case == "older-plan" else {"service_properties": ["serviceDescription"]}
    )
    _, gaps = published_metadata.review_publications(
        bindings, target, apply=True, **options
    )
    assert len(target_reads) == (2 if writes else 1)
    assert ("service.serviceDescription" in gaps) == (
        case not in {"dedicated", "shared-resource", "numeric-protocol-alias"}
    )
    assert ("layer.drawingInfo" in gaps) == (
        case
        in {
            "shared",
            "shared-resource",
            "shared-local-resource",
            "ambiguous-local-id",
            "unknown",
            "named-feature-sibling",
            "map-visible-alias",
            "legacy-shared",
        }
    )
    assert [body for url, body in writes if url == renderer_path] == (
        [] if "layer.drawingInfo" in gaps else [RENDERER]
    )
    assert ("layer.copyrightText" in gaps) == ("layer.drawingInfo" in gaps)
    assert bool([url for url, _ in writes if url == path + "/layers/1/metadata"]) == (
        "layer.copyrightText" not in gaps
    )
    assert all("/layers/12/" not in call.request.url for call in responses.calls)
    assert [body for url, body in writes if url == discovery_path] == (
        [
            {
                "etag": "original",
                "title": "Keep title",
                "keywords": ["keep"],
                "description": "Survey roads",
            }
        ]
        if case
        in {"dedicated", "shared-resource", "etag-conflict", "numeric-protocol-alias"}
        else []
    )


@pytest.mark.parametrize(
    "supports, reviewed, public_readback",
    [
        (True, True, True),
        (True, True, False),
        (False, True, False),
        (True, False, False),
    ],
)
@responses.activate
def test_service_view_requires_support_review_and_independent_public_readback(
    monkeypatch, supports, reviewed, public_readback
):
    target = "https://honua.example"
    path = target + "/api/v1/admin/services/roads/discovery"
    discovery = {
        "etag": "original",
        "title": "Roads",
        "description": "Keep this",
        "keywords": [],
        "supportsGeoServicesExtents": supports,
        "supportsGeoServicesItemInfo": supports,
        "geoServicesSpatialReferenceWkid": 3857 if supports else None,
        "affectedPublications": [
            {
                "serviceName": "roads",
                "identifier": "7",
                "layerIndex": 7,
                "isFeatureServerLayer": True,
                "previewStorageLayerId": 19,
            }
        ],
    }
    responses.get(path, json={"data": discovery})
    responses.put(path, json={"data": {"etag": "after-view"}})
    initial = dict(
        xmin=0,
        ymin=1,
        xmax=2,
        ymax=3,
        spatialReference={"wkid": 102100, "latestWkid": 3857},
    )
    full = dict(xmin=-10, ymin=-11, xmax=20, ymax=21, spatialReference={"wkid": 4326})
    reference = {"wkid": 102100, "latestWkid": 3857}
    source_view = {
        "initialExtent": initial,
        "fullExtent": full,
        "spatialReference": reference,
        "itemInfo": {"Summary": "Road survey", "licenseinfo": "Public domain"},
    }

    def read(url, *args, **kwargs):
        written = any(call.request.method == "PUT" for call in responses.calls)
        view = source_view if url == LAYER or (written and public_readback) else {}
        return {"layers": [{"id": 7}], **view}, {"id": 7, "name": "Roads"}

    monkeypatch.setattr(published_metadata, "published_layer", read)
    monkeypatch.setenv("HONUA_API_KEY", "destination-only")
    _, gaps = published_metadata.review_publications(
        {LAYER: {"serviceId": "roads", "layerId": 7}},
        target,
        apply=True,
        service_properties=tuple(source_view) if reviewed else (),
    )
    writes = [
        json.loads(call.request.body)
        for call in responses.calls
        if call.request.method == "PUT"
    ]
    assert writes == (
        [
            {
                "etag": "original",
                "title": "Roads",
                "description": "Keep this",
                "keywords": [],
                "geoServicesInitialExtent": initial,
                "geoServicesFullExtent": full,
                "geoServicesSpatialReference": reference,
            },
            {
                "etag": "after-view",
                "title": "Roads",
                "description": "Keep this",
                "keywords": [],
                "geoServicesItemInfo": source_view["itemInfo"],
            },
        ]
        if supports and reviewed
        else []
    )
    assert gaps == (
        []
        if public_readback
        else [
            "service.fullExtent",
            "service.initialExtent",
            "service.itemInfo",
            "service.spatialReference",
        ]
    )


@responses.activate
def test_rejected_item_card_preserves_reviewed_description():
    target = "https://honua.example"
    path = "/api/v1/admin/services/roads/discovery"
    client = published_metadata.GeoServicesClient(target, api_key="test")
    card = {"title": "Roads", "tags": [None]}
    responses.put(target + path, json={"data": {"etag": "v2"}})
    responses.put(target + path, status=400, json={"error": "invalid card"})
    with client.session:
        assert published_metadata.apply_service_metadata(
            client,
            path,
            {"etag": "v1", "keywords": [], "supportsGeoServicesItemInfo": True},
            {"serviceDescription": "Roads", "itemInfo": card},
        )
    first, second = [json.loads(call.request.body) for call in responses.calls]
    assert first == {
        "etag": "v1",
        "keywords": [],
        "description": "Roads",
        "title": None,
    }
    assert second == {**first, "etag": "v2", "geoServicesItemInfo": card}


@responses.activate
def test_rejected_view_does_not_replay_description_on_card_update():
    target = "https://honua.example"
    path = "/api/v1/admin/services/roads/discovery"
    client = published_metadata.GeoServicesClient(target, api_key="test")
    card = {"title": "Roads"}
    responses.put(target + path, status=400, json={"error": "invalid view"})
    responses.put(target + path, json={"data": {"etag": "v2"}})
    with client.session:
        assert published_metadata.apply_service_metadata(
            client,
            path,
            {
                "etag": "v1",
                "description": "Original",
                "keywords": [],
                "supportsGeoServicesItemInfo": True,
            },
            {"serviceDescription": "Rejected", "itemInfo": card},
        )
    first, second = [json.loads(call.request.body) for call in responses.calls]
    assert first["description"] == "Rejected"
    assert second == {**first, "description": "Original", "geoServicesItemInfo": card}


@pytest.mark.parametrize(
    "target_wkid, reference, eligible",
    [
        (2926, {"wkid": 2926, "latestWkid": 2926}, True),
        (3857, {"wkid": 102100}, True),
        (3857, None, True),
        (None, {"wkid": 3857}, False),
        (None, None, False),
        (4326, {"wkid": 3857}, False),
        (3857, {"wkid": 3857, "latestWkid": 4326}, False),
        (3857, {"wkid": 3857, "vcsWkid": 5703}, False),
        (3857, {"wkid": 3857, "latestWkid": None}, False),
        (1, {"wkid": True}, False),
    ],
)
@responses.activate
def test_service_reference_does_not_block_an_independent_description(
    target_wkid, reference, eligible
):
    target = "https://honua.example"
    path = "/api/v1/admin/services/roads/discovery"
    client = published_metadata.GeoServicesClient(target, api_key="test")
    responses.put(target + path, json={"data": {}})
    try:
        assert published_metadata.apply_service_metadata(
            client,
            path,
            {
                "etag": "v1",
                "keywords": [],
                "geoServicesSpatialReferenceWkid": target_wkid,
            },
            {"spatialReference": reference, "serviceDescription": "Roads"},
        )
        body = json.loads(responses.calls[0].request.body)
        assert body["description"] == "Roads"
        assert ("geoServicesSpatialReference" in body) == eligible
        if eligible:
            assert body["geoServicesSpatialReference"] == reference
    finally:
        client.session.close()


@responses.activate
def test_reviewed_null_extent_clears_only_the_named_declaration():
    target = "https://honua.example"
    path = "/api/v1/admin/services/roads/discovery"
    client = published_metadata.GeoServicesClient(target, api_key="test")
    responses.put(target + path, json={"data": {}})
    discovery = {"etag": "v1", "keywords": [], "supportsGeoServicesExtents": True}
    try:
        assert published_metadata.apply_service_metadata(
            client, path, discovery, {"initialExtent": None}
        )
        body = json.loads(responses.calls[0].request.body)
        assert body["geoServicesInitialExtent"] is None
        assert "geoServicesFullExtent" not in body
    finally:
        client.session.close()


def test_xml_readback_accepts_equivalent_serialization_and_detects_edits():
    def record(xml):
        return {"service": {"authoredMetadata": xml}, "layer": {}}

    source = record('<metadata a="1" b="2"><title>Roads</title><empty/></metadata>')
    target = record(
        '<?xml version="1.0"?><metadata b="2" a="1"><title>Roads</title><empty></empty></metadata>'
    )
    assert published_metadata.metadata_gaps(source, target) == []
    target["service"]["authoredMetadata"] = (
        "<metadata><title>Bridges</title></metadata>"
    )
    assert published_metadata.metadata_gaps(source, target) == [
        "service.authoredMetadata"
    ]


def test_range_domain_does_not_block_other_field_updates():
    coded = {
        "type": "codedValue",
        "name": "Code",
        "codedValues": [{"name": "A", "code": 1}],
    }

    class Client:
        def request(self, method, path):
            assert (method, path) == ("GET", "/fields")
            return {
                "data": {
                    "fields": [
                        {
                            "name": "height",
                            "alias": "H",
                            "domain": coded,
                            "hidden": True,
                        },
                        {"name": "class", "alias": "Class"},
                    ]
                }
            }

    fields = [
        {
            "name": "HEIGHT",
            "alias": "Height",
            "domain": {"type": "range", "range": [0, 100]},
        },
        {"name": "class", "alias": "Class", "domain": coded},
    ]
    assert published_metadata.field_updates(Client(), "/fields", fields) == [
        {"name": "height", "alias": "Height", "domain": coded},
        {"name": "class", "alias": "Class", "domain": coded},
    ]


@responses.activate
def test_catalog_resolves_exact_logical_service_on_later_page():
    target = "https://honua.example"
    url = target + "/api/v1/admin/services"

    def page(request):
        params = parse_qs(urlsplit(request.url).query)
        assert params["q"] == ["roads"]
        current = int(params["page"][0])
        items = (
            [{"serviceName": "roads-copy"}]
            if current == 1
            else [
                {
                    "serviceName": "roads",
                    "folderName": "Public",
                    "publicName": "Streets",
                }
            ]
        )
        return (
            200,
            {},
            json.dumps({"data": {"page": current, "total": 2, "items": items}}),
        )

    responses.add_callback(responses.GET, url, callback=page)
    assert (
        published_metadata.public_service_path(target, "roads", 2) == "Public/Streets"
    )
    assert len(responses.calls) == 2


@pytest.mark.parametrize("folder", ["../Public", None])
@responses.activate
def test_incomplete_or_invalid_catalog_path_holds_binding(folder):
    target = "https://honua.example"
    responses.get(
        target + "/api/v1/admin/services",
        json={
            "data": {
                "items": [
                    {
                        "serviceName": "roads",
                        "publicName": "roads",
                        "folderName": folder,
                        "folderId": "id",
                    }
                ]
            }
        },
    )
    with pytest.raises(published_metadata.MigrationError):
        published_metadata.public_service_path(target, "roads", 2)


@pytest.mark.parametrize(
    "root", [{"error": {"code": 404}}, {"id": 1, "fields": []}, {"id": 2, "fields": []}]
)
@responses.activate
def test_older_target_root_binding_requires_public_layer_readback(root):
    target = "https://honua.example"
    responses.get(target + "/api/v1/admin/services", status=404)
    responses.get(target + "/rest/services/roads/FeatureServer/2", json=root)
    if root.get("id") == 2:
        assert published_metadata.public_service_path(target, "roads", 2) == "roads"
    else:
        with pytest.raises(published_metadata.MigrationError):
            published_metadata.public_service_path(target, "roads", 2)
