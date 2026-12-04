"""Public CLI contracts for synthetic deployments, maps and ordered stop exports."""

import json
from copy import deepcopy

import pytest

from honua_migrate import app_plan, app_source
from honua_migrate.cli import main
from honua_migrate.map_tour import tour_options

ITEM = "a" * 32
MAP = "b" * 32
TARGET = "https://honua.example"
LOADER = '<script>loadJS("app/maptour-config.js");</script>'
OPTIONS = f'<script>var configOptions = {{webmap: "{MAP}", title: "Sample", firstRecordAsIntro: false}};</script>'


@pytest.mark.parametrize(
    "page",
    [
        LOADER + OPTIONS + '<script>configOptions.webmap = "new";</script>',
        LOADER + OPTIONS + OPTIONS,
        LOADER + OPTIONS.replace("<script>", '<script type="module">'),
        LOADER + OPTIONS.replace("<script>", '<script type="application/json">'),
        "<template>" + LOADER + "</template>" + OPTIONS,
        LOADER.replace("loadJS", "// loadJS") + OPTIONS,
        LOADER.replace("loadJS", "if (false) loadJS") + OPTIONS,
        LOADER.replace("loadJS", "inert.loadJS") + OPTIONS,
        LOADER.replace("loadJS", "function later() { loadJS").replace(";</", ";}</")
        + OPTIONS,
        """<script>'loadJS("app/maptour-config.js")';</script>""" + OPTIONS,
    ],
)
def test_tour_requires_unambiguous_classic_scripts(page):
    assert tour_options(page) is None


def test_reviewed_plan_binds_deployment_and_webmap(tmp_path, monkeypatch):
    deployment = (LOADER + OPTIONS).encode()
    layers = [
        {"styleUrl": "https://styles.example/one"},
        {"url": "https://tiles.example/map?token=secret"},
        {"url": "https://tiles.example/map;token=secret/tiles"},
        {"styleUrl": "https://styles.example/map%3btoken=secret"},
        {"layerType": "WebTiledLayer", "templateUrl": "https://tiles.example/{level}/{col}/{row}.png",
         "visibility": False, "isReference": True, "opacity": 0, "minScale": 12000, "maxScale": 0},
        {"templateUrl": "https://tiles.example/{level}?token=secret", "visibility": "false",
         "isReference": 0, "minScale": True, "maxScale": -1, "opacity": 2},
    ]
    docs = {
        f"content/items/{MAP}": {"type": "Web Map"},
        f"content/items/{MAP}/data": {"baseMap": {"baseMapLayers": layers}},
    }
    monkeypatch.setattr(app_source, "read_body", lambda *a, **kw: deployment)
    monkeypatch.setattr(app_plan.PortalClient, "get_json", lambda _, path: docs[path])

    def plan(name):
        output = tmp_path / name
        assert (
            main(
                [
                    "plan",
                    "create",
                    "https://city.example/tour",
                    "--target",
                    TARGET,
                    "--output",
                    str(output),
                ]
            )
            == 0
        )
        return json.loads(output.read_text())["actions"][0]

    first = plan("one")
    assert first["basemapLayers"][MAP] == [
        {"styleUrl": "https://styles.example/one"},
        {},
        {},
        {},
        layers[4],
        {},
    ]
    assert "secret" not in json.dumps(first)
    layers.reverse()
    second = plan("two")
    assert second["basemapLayers"][MAP] == list(reversed(first["basemapLayers"][MAP]))
    assert first["portalDocumentDigests"] != second["portalDocumentDigests"]
    deployment = deployment.replace(b"Sample", b"Sample 2")
    third = plan("three")
    assert second["deploymentPageDigest"] != third["deploymentPageDigest"]
    assert second["portalDocumentDigests"] == third["portalDocumentDigests"]


def test_ordered_series_visits_only_published_active_maps(tmp_path, monkeypatch):
    def view(key, **changes):
        return {
            "status": "PUBLISHED",
            "media": {"type": "webmap", "webmap": {"id": key}},
            **changes,
        }

    inactive = view("c" * 32, status="HIDDEN")
    image = {
        "status": "PUBLISHED",
        "media": {"type": "image", "image": {}, "webmap": {"id": "d" * 32}},
    }
    entries = [view(MAP), inactive, image, view(MAP), view("broken")]
    config = {
        "values": {
            "template": {"name": "Map Series"},
            "story": {"storage": "WEBAPP", "entries": entries},
        }
    }
    docs = {
        f"content/items/{ITEM}": {"type": "Web Mapping Application"},
        f"content/items/{ITEM}/data": config,
        f"content/items/{MAP}": {"type": "Web Map"},
        f"content/items/{MAP}/data": {},
    }
    paths = []

    def get(_, path):
        paths.append(path)
        return docs[path]

    monkeypatch.setattr(app_plan.PortalClient, "get_json", get)

    def plan(path):
        assert (
            main(["plan", "create", ITEM, "--target", TARGET, "--output", str(path)])
            == 0
        )
        return json.loads(path.read_text())["actions"][0]

    first = plan(tmp_path / "plan")
    assert sorted(paths) == sorted(docs)
    assert first["mapSeriesEntries"][ITEM] == [
        {"entry": 0, "mediaType": "webmap", "itemId": MAP},
        {"entry": 2, "mediaType": "image"},
        {"entry": 3, "mediaType": "webmap", "itemId": MAP},
        {"entry": 4, "mediaType": "unresolved"},
    ]
    assert any("unpublished" in h for h in first["holds"])
    assert any("unresolved Map Series" in h for h in first["holds"])
    entries[0]["media"]["webmap"]["extent"] = {"xmin": 1}
    assert (
        first["portalDocumentDigests"]
        != plan(tmp_path / "changed")["portalDocumentDigests"]
    )


def test_reviewed_plan_binds_read_schema_and_item_terms(tmp_path, monkeypatch):
    root = "https://gis.example/rest/services/Parks/FeatureServer"
    layer = root + "/3"
    item = {"type": "Feature Service", "url": root, "licenseInfo": "Sample terms"}
    field = {"name": "Count", "type": "esriFieldTypeInteger"}
    catalog = {
        "layers": [
            {
                "id": 3,
                "geometryType": "esriGeometryPoint",
                "spatialReference": {"wkid": 4326},
            }
        ]
    }
    leaf = {
        "type": "Feature Layer",
        "geometryType": "esriGeometryPoint",
        "fields": [field],
    }
    docs = {f"content/items/{ITEM}": item, root: catalog, layer: leaf}
    monkeypatch.setattr(app_plan.PortalClient, "get_json", lambda _, path: docs[path])

    def plan(name):
        path = tmp_path / name
        assert (
            main(["plan", "create", ITEM, "--target", TARGET, "--output", str(path)])
            == 0
        )
        return json.loads(path.read_text())["actions"][0]

    first = plan("one")
    item["licenseInfo"] = "New sample terms"
    second = plan("two")
    assert first["portalDocumentDigests"] != second["portalDocumentDigests"]
    assert "sample terms" not in json.dumps(second).lower()
    field["type"] = "esriFieldTypeString"
    third = plan("three")
    assert (
        second["serviceMetadataDigests"][layer]
        != third["serviceMetadataDigests"][layer]
    )
    catalog["maxRecordCount"] = 2000
    assert (
        third["serviceMetadataDigests"][root]
        != plan("four")["serviceMetadataDigests"][root]
    )


@pytest.fixture
def preview(tmp_path):
    page = tmp_path / "entry.html"
    page.write_text(LOADER + OPTIONS)
    layer = {
        "id": "parks",
        "layerType": "ArcGISFeatureLayer",
        "popupInfo": {"fieldInfos": [{"fieldName": "Label"}, {"fieldName": "Notes"}]},
    }
    data = {
        "geometryType": "esriGeometryPoint",
        "objectIdFieldName": "FID",
        "spatialReference": {"wkid": 4326},
        "features": [
            {
                "attributes": {"FID": 31, "Label": "Test", "Notes": "<p>Caption</p>"},
                "geometry": {"x": -84, "y": 37},
            }
        ],
    }
    output = tmp_path / "tour.html"

    def run(*args):
        webmap, export = tmp_path / "map.json", tmp_path / "points.json"
        webmap.write_text(json.dumps({"operationalLayers": [layer]}))
        export.write_text(json.dumps(data))
        return main(
            [
                "code",
                "map-tour-preview",
                str(page),
                "--web-map",
                str(webmap),
                "--web-map-id",
                MAP,
                "--layer-id",
                "parks",
                "--name-field",
                "Label",
                "--caption-field",
                "Notes",
                "--points",
                str(export),
                "--output",
                str(output),
                *args,
            ]
        )

    return layer, data, run, output


def test_preview_uses_selected_fields_and_preserves_output(preview):
    _, _, run, output = preview
    assert run("--synthetic-stops") == 0
    html = output.read_text()
    assert '["31", "Test", "Caption", "37, -84"]' in html
    assert "Synthetic stop rehearsal" in html
    assert run() != 0
    assert output.read_text() == html


@pytest.mark.parametrize(
    "problem",
    [
        "polygon",
        "declared_fields",
        "duplicate",
        "truncated",
        "projection",
        "large_coordinate",
    ],
)
def test_preview_rejects_mismatched_geometry_schema_and_incomplete_points(
    preview, problem
):
    layer, data, run, output = preview
    if problem == "polygon":
        layer["layerDefinition"] = {"geometryType": "esriGeometryPolygon"}
    elif problem == "declared_fields":
        layer["layerDefinition"] = {"fields": [{"name": "Wrong"}]}
    elif problem == "duplicate":
        data["features"] *= 2
    elif problem == "truncated":
        data["exceededTransferLimit"] = True
    elif problem == "projection":
        data["features"][0]["geometry"]["spatialReference"] = {"wkid": 3857}
    else:
        data["features"][0]["geometry"]["x"] = 10**400
    assert run() != 0 and not output.exists()


def test_embedded_collection_compared_with_export(preview):
    layer, data, run, output = preview
    layer["featureCollection"] = {
        "layers": [
            {
                "layerDefinition": {
                    "geometryType": "esriGeometryPoint",
                    "fields": [{"name": "Label"}, {"name": "Notes"}],
                    "objectIdField": "FID",
                },
                "featureSet": deepcopy(data),
            }
        ]
    }
    feature = data["features"][0]
    feature["attributes"]["FID"] = 88
    assert run() != 0 and not output.exists()
    feature["attributes"]["FID"] = 31
    feature["geometry"]["x"] = -84.0000001
    assert run() != 0 and not output.exists()
    feature["geometry"]["x"] = -84.0
    assert run() == 0 and output.exists()


def test_offline_map_draws_boundary_holes_and_labeled_pins(preview, tmp_path):
    _, _, run, output = preview
    shell = [[-86, 36], [-82, 36], [-82, 38], [-86, 36]]
    hole = [[-85, 36.2], [-84, 36.2], [-84, 36.4], [-85, 36.2]]
    boundary = tmp_path / "outline.geojson"
    boundary.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Polygon", "coordinates": [shell, hole]},
                    }
                ],
            }
        )
    )
    assert run("--boundaries", str(boundary), "--attribution", "Maps & Co") == 0
    page = output.read_text()
    assert 'fill-rule="evenodd"' in page and "Z M" in page
    assert "<title>Test</title><circle" in page
    assert "<figcaption>Maps &amp; Co</figcaption>" in page


def test_embedded_web_mercator_matches_wgs84_export(preview):
    layer, data, run, _ = preview
    embedded = deepcopy(data)
    embedded["spatialReference"] = {"wkid": 102100, "latestWkid": 3857}
    embedded["features"][0]["geometry"] = {
        "x": -9350837.226634981,
        "y": 4439106.787250586,
    }
    layer["featureCollection"] = {
        "layers": [
            {
                "layerDefinition": {
                    "geometryType": "esriGeometryPoint",
                    "objectIdField": "FID",
                    "fields": [{"name": "Label"}, {"name": "Notes"}],
                },
                "featureSet": embedded,
            }
        ]
    }
    assert run() == 0
