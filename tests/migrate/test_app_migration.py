"""Exercise app discovery, write acknowledgement, and target-to-code bindings."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from honua_migrate import app_plan, app_run, app_verify, published_metadata
from honua_migrate.cli import main
from honua_migrate.contracts import (
    EXIT_APPLY_REFUSED,
    EXIT_INPUT_ERROR,
    EXIT_PARTIAL,
    EXIT_UNAVAILABLE,
    EXIT_VALIDATION_ERROR,
)
from honua_migrate.viewer_popup import popup_content

ROOT = "https://source.example/rest/services/roads/FeatureServer"
TARGET = "https://honua.example"
JOB = "b28a7381-0ea9-4992-9784-667dc23f9b23"


@pytest.mark.parametrize("markup", [
    '<p style="display:none">Hidden label</p>',
    '<a href="mailto:info@example.test">Contact</a>',
    '<a href="https://guide.example.test/" onclick="openGuide()">Guide</a>',
    '<a>Missing link</a>',
    '<p><strong>Unbalanced</p>',
    '<strong>&#123;SITE_NAME&#125;</strong>',
    '<a href="https://guide.example.test/&#123;SITE_ID&#125;">Guide</a>',
])
def test_unsupported_popup_text_requires_review(markup):
    with pytest.raises(ValueError):
        popup_content({"popupElements": [{"type": "text", "text": markup}]}, {})


def test_portal_graph_and_catalog(tmp_path, monkeypatch):
    first, second = "a" * 32, "b" * 32
    (tmp_path / "index.html").write_text(f'<arcgis-map item-id="{first}"></arcgis-map>')
    (tmp_path / "app.js").write_text(
        f'const mapItemId = dark ? "{second}" : "{first}";'
    )
    data = {
        f"content/items/{first}": {"type": "Web Map"},
        f"content/items/{first}/data": {
            "baseMap": {"baseMapLayers": [{"url": ROOT + "/99"}]},
            "layers": [{"itemId": second}, {"url": ROOT + "/4"}],
        },
        f"content/items/{second}": {"type": "Web Map"},
        f"content/items/{second}/data": {"itemId": first, "url": ROOT},
        ROOT + "/4": {"extent": {"spatialReference": {"wkid": 2926}}},
        ROOT: {
            "spatialReference": {"wkid": 4326},
            "layers": [
                {"id": 4, "geometryType": "esriGeometryPoint"},
                {"id": 2, "type": "Raster Layer"},
            ],
        },
    }
    read = []

    def get_json(self, url):
        read.append(url)
        return data[url]

    monkeypatch.setattr(app_plan.PortalClient, "get_json", get_json)
    plan = app_plan.create_plan(str(tmp_path), TARGET, "honua", None, None)
    inventory, imported = plan["actions"]
    assert sorted(read) == sorted(data)
    assert any("basemap" in h for h in inventory["holds"])
    assert inventory["items"] == [first, second]
    assert inventory["mode"] == "honua-compat"
    assert any("non-feature" in h for h in inventory["holds"])
    assert imported["source"] == ROOT + "/4"
    assert imported["request"]["overwriteExisting"] is False
    assert imported["request"]["targetSrid"] == 2926


def test_unreadable_catalog_layer_is_held_without_scheduling_import(monkeypatch):
    leaf = ROOT + "/4"
    seen = []

    def get_json(self, url):
        seen.append(url)
        if url == ROOT:
            return {"layers": [{
                "id": 4,
                "geometryType": "esriGeometryPoint",
                "spatialReference": {"wkid": 4326},
            }]}
        assert url == leaf
        raise app_plan.PortalError("Layer unavailable")

    monkeypatch.setattr(app_plan.PortalClient, "get_json", get_json)
    plan = app_plan.create_plan(ROOT, TARGET, "honua", None, None)
    inventory, = plan["actions"]
    assert seen == [ROOT, leaf]
    assert any(leaf in hold and "verify" in hold for hold in inventory["holds"])


@pytest.mark.parametrize("change", ["extent", "removed", "moved_to_table", "sibling"])
def test_direct_layer_plan_rechecks_parent_once_without_visiting_siblings(
    tmp_path, monkeypatch, change
):
    source = tmp_path / "source"
    source.mkdir()
    leaves = [f"{ROOT}/4", f"{ROOT}/7"]
    (source / "app.js").write_text("const layers = " + json.dumps(leaves))
    catalog = {"initialExtent": {"xmin": 1}, "layers": [{"id": i} for i in (4, 7, 9)]}
    leaf = {"type": "Feature Layer", "geometryType": "esriGeometryPoint"}
    seen = []

    def read(self, path):
        seen.append(path)
        return {ROOT: catalog, **dict.fromkeys(leaves, leaf)}[path]

    monkeypatch.setattr(app_plan.PortalClient, "get_json", read)
    args = ["app", str(source), "--target", TARGET]
    review, rerun = tmp_path / "review", tmp_path / "rerun"
    assert main([*args, "--output", str(review)]) == 0
    if change == "extent":
        catalog["initialExtent"]["xmin"] = 2
    elif change == "removed":
        catalog["layers"].pop(0)
    elif change == "moved_to_table":
        catalog["tables"] = [catalog["layers"].pop(0)]
    else:
        catalog["layers"].pop()
    result = main([
        *args, "--output", str(rerun), "--reviewed-plan", str(review / "plan.json")
    ])
    assert result == (0 if change == "sibling" else EXIT_VALIDATION_ERROR)
    assert rerun.exists() == (change == "sibling")
    assert seen == [ROOT, *leaves] * 2


@pytest.mark.parametrize("catalog", [None, {}, {"layers": [{"id": 4}]}])
def test_direct_layer_can_be_planned_when_parent_is_unreadable(monkeypatch, catalog):
    def read(self, path):
        if path == ROOT:
            if catalog is None:
                raise app_plan.PortalError("Catalog unavailable")
            return catalog
        assert path == ROOT + "/4"
        return {"type": "Feature Layer", "geometryType": "esriGeometryPoint"}

    monkeypatch.setattr(app_plan.PortalClient, "get_json", read)
    inventory, action = app_plan.create_plan(ROOT + "/4", TARGET, "honua", None, None)["actions"]
    assert action["source"] == ROOT + "/4"
    assert set(inventory["serviceMetadataDigests"]) == {action["source"]}
    assert any("service metadata" in h and ROOT in h for h in inventory["holds"])


def test_map_viewer_layer_links_resolve_on_original_portal(tmp_path, monkeypatch):
    first, second, webmap, alternate = (letter * 32 for letter in "abcd")
    origin = "https://city.example/portal"
    viewer = f"{origin}/apps/mapviewer/index.html"
    url = f"{viewer}?layers={first},{second}&layers={first}&webmap={webmap}"
    map_layer = ROOT.replace("FeatureServer", "MapServer") + "/6"
    docs = {
        f"content/items/{webmap}": {"type": "Web Map"},
        f"content/items/{webmap}/data": {"itemId": alternate},
        f"content/items/{alternate}": {"type": "Web Map"},
        f"content/items/{alternate}/data": {"itemId": webmap},
        f"content/items/{first}": {"type": "Feature Service", "url": ROOT + "/4"},
        f"content/items/{first}/data": {
            "layers": [{"id": 4, "popupInfo": {"title": "Synthetic popup"}}]
        },
        f"content/items/{second}": {"type": "Map Service", "url": map_layer},
        f"content/items/{second}/data": {},
        ROOT: {"spatialReference": {"wkid": 4326}},
        map_layer.rsplit("/", 1)[0]: {"spatialReference": {"wkid": 3857}},
        ROOT + "/4": {
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "spatialReference": {"wkid": 4326},
        },
        map_layer: {
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "spatialReference": {"wkid": 3857},
        },
    }
    seen = []

    def get_json(self, path, **kwargs):
        assert self.portal_url.rstrip("/") == origin
        seen.append(path)
        return docs[path]

    monkeypatch.setattr(app_plan.PortalClient, "get_json", get_json)
    assert (
        main(["app", url, "--target", TARGET, "--output", str(tmp_path / "review")])
        == 0
    )
    review = tmp_path / "review" / "plan.json"
    inventory, *imports = json.loads(review.read_text())["actions"]
    assert inventory["items"] == [first, second, webmap, alternate]
    assert inventory["mapViewerRootItem"] == webmap
    assert sorted(seen) == sorted(docs)
    assert [action["source"] for action in imports] == [ROOT + "/4", map_layer]
    assert "Synthetic popup" not in review.read_text()
    run = tmp_path / "recheck"

    def recheck(candidate_url):
        return main(
            [
                "app", candidate_url, "--target", TARGET,
                "--output", str(run), "--reviewed-plan", str(review),
            ]
        )

    reordered = f"{viewer}?layers={second},{first}&layers={first}&webmap={webmap}"
    assert recheck(reordered) == EXIT_VALIDATION_ERROR
    assert not run.exists()
    assert recheck(url.replace(webmap, alternate)) == EXIT_VALIDATION_ERROR
    assert not run.exists()
    popup = docs[f"content/items/{first}/data"]["layers"][0]["popupInfo"]
    popup["title"] = "Changed popup"
    assert recheck(url) == EXIT_VALIDATION_ERROR
    assert not run.exists()
    popup["title"] = "Synthetic popup"
    map_settings = docs[f"content/items/{second}/data"]
    map_settings["layers"] = [
        {"id": 6, "layerDefinition": {"definitionExpression": "N > 0"}}
    ]
    assert recheck(url) == EXIT_VALIDATION_ERROR
    assert not run.exists()
    map_settings.clear()
    assert recheck(url) == 0


@pytest.mark.parametrize(
    "kind,suffix", [("maps", "/about"), ("apps", "/explore"), ("datasets", "/about"), ("maps", "")]
)
@pytest.mark.parametrize("override", [None, "https://city.example/portal"])
def test_hub_link_uses_item_api_without_fetching_host(
    tmp_path, monkeypatch, kind, suffix, override
):
    item = "c" * 32
    url = f"https://open-data.example/{kind}/{item}{suffix}"
    endpoints = []

    def get_json(self, path):
        assert self.portal_url.rstrip("/") == (override or "https://www.arcgis.com")
        endpoints.append(path)
        return {"type": "Web Map"} if path.endswith(item) else {}

    monkeypatch.setattr(app_plan.PortalClient, "get_json", get_json)
    args = ["app", url, "--target", TARGET, "--output", str(tmp_path / "review")]
    assert main(args + (["--portal", override] if override else [])) == 0
    assert endpoints == [f"content/items/{item}", f"content/items/{item}/data"]


@pytest.mark.parametrize("layers", ["", "bad", "a" * 32 + ",bad"])
def test_map_viewer_invalid_layer_is_not_omitted(tmp_path, layers):
    url = "https://city.example/apps/mapviewer/index.html?layers=" + layers
    assert (
        main(["app", url, "--target", TARGET, "--output", str(tmp_path / "review")])
        != 0
    )
    assert not (tmp_path / "review" / "plan.json").exists()


@pytest.mark.parametrize(
    ("reference", "srid"),
    [
        ({"wkid": 102100, "latestWkid": 3857}, 3857),
        ({"wkid": 102100}, 3857),
        ({"wkid": 2926}, 2926),
        ({"wkt": "LOCAL_CS[...]"}, None),
        ({"wkid": 102999}, None),
        ({"wkid": True}, None),
        ({}, None),
    ],
)
def test_direct_import_uses_reviewed_published_crs(monkeypatch, reference, srid):
    monkeypatch.setattr(
        app_plan.PortalClient,
        "get_json",
        lambda *_: {
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "sourceSpatialReference": {"wkid": 4269},
            "extent": {"spatialReference": reference},
        },
    )
    inventory, action = app_plan.create_plan(
        ROOT + "/0", TARGET, "honua-native", None, None
    )["actions"]
    request = app_run.checked_import(action)
    if srid is None:
        assert "targetSrid" not in request
        assert any("coordinate system" in hold for hold in inventory["holds"])
    else:
        assert request["targetSrid"] == srid


@pytest.mark.parametrize("invalid", [True, 2926.0, "2926", -1, 102999, None])
def test_import_rejects_malformed_reviewed_crs(invalid):
    action = app_plan.layer_action(TARGET, ROOT, 0)
    action["request"]["targetSrid"] = invalid
    with pytest.raises(app_run.MigrationError):
        app_run.checked_import(action)


@pytest.mark.parametrize(
    "profile,shape,count,mode,expected",
    [
        (False, "Point", 5, "honua-native", "review"),
        (True, "Point", 0, "honua-compat", "GeoServices REST"),
        (True, "Point", 50_000, "honua-native", "gRPC"),
        (True, "Polygon", 10_001, "honua-native", "PMTiles"),
        (True, "Point", True, "honua-native", "review"),
    ],
)
def test_delivery_plan_counts_only_when_requested(
    tmp_path, monkeypatch, profile, shape, count, mode, expected
):
    layer = ROOT + "/3"
    calls = []

    def get_json(self, path, params=None):
        calls.append((path, params))
        if path == ROOT:
            return {"spatialReference": {"wkid": 4326}}
        if path == layer:
            return {
                "type": "Feature Layer",
                "geometryType": "esriGeometry" + shape,
                "maxRecordCount": 100,
                "spatialReference": {"wkid": 4326},
            }
        assert path == layer + "/query"
        return {"count": count}

    monkeypatch.setattr(app_plan.PortalClient, "get_json", get_json)
    out = tmp_path / "plan.json"
    args = [
        "plan",
        "create",
        layer,
        "--target",
        TARGET,
        "--output",
        str(out),
        "--mode",
        mode,
    ]
    assert main(args + (["--profile-delivery"] if profile else [])) == 0
    (item,) = json.loads(out.read_text())["actions"][0]["formatCandidates"]
    assert item["byWorkload"]["readOnlyMap"] == expected
    assert item["byWorkload"]["analyticalScan"] == "GeoParquet"
    assert item["featureCount"] == (count if profile and type(count) is int else None)
    assert calls == [(ROOT, None), (layer, None)] + (
        [(layer + "/query", {"where": "1=1", "returnCountOnly": "true"})]
        if profile
        else []
    )


def test_webmap_constructor_with_portal_item(tmp_path):
    item = "c" * 32
    (tmp_path / "main.js").write_text(
        f'new WebMap({{ portalItem: {{ id: "{item}" }} }});'
    )
    _, items, services = app_plan.source_inventory(tmp_path)
    assert items == {item}
    assert not services


def test_source_inventory_normalizes_trailing_slashes_without_matching_operations(
    tmp_path,
):
    root = ROOT.replace("FeatureServer", "MapServer")
    urls = [root + "/21/", root + "/21", ROOT + "/", root + "/8/query"]
    (tmp_path / "index.html").write_text(
        "<script>const layers = " + json.dumps(urls) + ";</script>"
    )
    _, _, services = app_plan.source_inventory(tmp_path)
    assert services == {root + "/21", ROOT}


def test_discover_literal_layer_query_in_data_source_config(tmp_path):
    map_root = ROOT.replace("FeatureServer", "MapServer")
    (tmp_path / "sources.js").write_text(
        f"""export default [
          {{url: '{ROOT}/1/query', options: {{params: {{f: 'geojson'}}}}}},
          {{"url": "{ROOT}/2/query/"}},
          {{url: '{ROOT}/3/query?where=filtered'}},
          {{url: '{ROOT}/4/applyEdits'}},
          {{"api-url": '{ROOT}/5/query'}},
          {{"host.url": '{ROOT}/6/query'}},
          {{'url': '{map_root}/7/query'}},
          {{url: '{ROOT}/query'}},
        ];"""
    )
    _, _, services = app_plan.source_inventory(tmp_path)
    assert services == {ROOT + "/1", ROOT + "/2", map_root + "/7"}


def test_direct_table_is_reported_without_an_import(monkeypatch):
    monkeypatch.setattr(
        app_plan.PortalClient, "get_json", lambda *args: {"type": "Table"}
    )
    plan = app_plan.create_plan(ROOT + "/2", TARGET, "honua-native", None, None)
    (inventory,) = plan["actions"]
    assert any(
        "non-feature" in hold and ROOT + "/2" in hold for hold in inventory["holds"]
    )


@pytest.mark.parametrize("change", ["none", "source", "mode", "target", "digest"])
def test_public_app_requires_matching_reviewed_plan_before_apply(tmp_path, change):
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "app.js"
    entry.write_text("export const version = 1;")
    work = tmp_path / "discovery"
    assert main(["app", str(source), "--target", TARGET, "--output", str(work)]) == 0
    review = work / "plan.json"
    output = tmp_path / "run"
    if change == "source":
        entry.write_text("export const version = 2;")
    if change == "digest":
        plan = json.loads(review.read_text())
        plan["actions"][0]["holds"].append("tampered")
        review.write_text(json.dumps(plan))
    args = [
        "app",
        str(source),
        "--target",
        TARGET if change != "target" else "https://different.example",
        "--mode",
        "honua-compat" if change == "mode" else "honua-native",
        "--output",
        str(output),
        "--reviewed-plan",
        str(review),
    ]
    if change == "none":
        assert main(args) == 0
        assert json.loads((output / "plan.json").read_text()) == json.loads(
            review.read_text()
        )
    else:
        assert main([*args, "--yes"]) == EXIT_VALIDATION_ERROR
        assert not output.exists()


def test_missing_sdk_stops_before_submitting(tmp_path, monkeypatch, sdk_call):
    source, work = tmp_path / "source", tmp_path / "work"
    source.mkdir()
    (source / "app.js").write_text(f'const layer = "{ROOT}/7";\n')
    monkeypatch.setattr(
        app_plan.PortalClient,
        "get_json",
        lambda *_: {"type": "Feature Layer", "geometryType": "esriGeometryPoint"},
    )
    monkeypatch.setattr(
        app_run.shutil,
        "which",
        lambda name: "js-engine" if name == "honua-js-migrate" else None,
    )
    assert (
        main(["app", str(source), "--target", TARGET, "--output", str(work), "--yes"])
        == EXIT_UNAVAILABLE
    )
    assert (work / "plan.json").is_file()
    assert not (work / "run.json").exists()
    sdk_call.assert_not_called()


@pytest.mark.parametrize(
    ("wrong_identity", "lost_alias"), [(True, False), (False, False), (False, True)]
)
def test_reviewed_run_supplies_published_identity(
    tmp_path, monkeypatch, wrong_identity, lost_alias
):
    monkeypatch.setattr(
        app_plan.PortalClient,
        "get_json",
        lambda _, url: {"serviceDescription": "Roads", "layers": [{"id": 7}]}
        if url == ROOT else {
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "extent": {"spatialReference": {"wkid": 2926}},
        },
    )
    source, work = tmp_path / "source", tmp_path / "work"
    source.mkdir()
    entry = source / "app.js"
    entry.write_text(f'const layer = "{ROOT}/7";\n')
    assert main(["app", str(source), "--target", TARGET, "--output", str(work)]) == 0
    plan_path, run = work / "plan.json", work / "run.json"
    plan = json.loads(plan_path.read_text())
    request = plan["actions"][1]["request"]
    assert (
        main(["apply", "run", str(plan_path), "--output", str(run)])
        == EXIT_APPLY_REFUSED
    )
    assert not run.exists()
    submitted = []

    def start(payload):
        submitted.append(payload)
        return {"jobId": JOB}

    status = {
        "jobId": JOB,
        "sourceLayerId": 8 if wrong_identity else 7,
        "sourceServiceUrl": ROOT,
        "publishedLayerId": 96,
        "serviceName": request["serviceName"],
        "tableName": request["tableName"],
    }
    client = SimpleNamespace(
        start=start,
        wait_for_terminal=lambda *a, **kw: {
            "status": status,
            "fidelityVerified": True,
            "outcome": "completed",
        },
    )
    monkeypatch.setattr(app_run.AppImportClient, "from_options", lambda *a: client)
    monkeypatch.setattr(app_run, "preflight_target", lambda _: {"ready": True})
    assert main(["apply", "run", str(plan_path), "--output", str(run), "--yes"]) == 0
    assert submitted == [request]
    monkeypatch.setattr(app_run.shutil, "which", lambda _: "fake-engine")
    received = []

    def preview(cmd, **kwargs):
        received.append(json.loads(kwargs["input"]))
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"patch": "preview", "holds": []})
        )

    monkeypatch.setattr(app_run.subprocess, "run", preview)

    monkeypatch.setattr(
        published_metadata,
        "read_json",
        lambda *a, **kw: {
            "data": {
                "items": [
                    {
                        "serviceName": request["serviceName"],
                        "folderName": "Public",
                        "publicName": "roads",
                    }
                ]
            }
        },
    )

    def published(url, headers=None, *, service_reader=None):
        assert (
            url == ROOT + "/7"
            or url == TARGET + "/rest/services/Public/roads/FeatureServer/96"
        )
        alias = "Road" if url.startswith(ROOT) or not lost_alias else "name"
        local_id = 7 if url.startswith(ROOT) else 96
        return {"serviceDescription": "Roads", "layers": [{"id": local_id}]}, {
            "id": local_id,
            "fields": [{"name": "name", "alias": alias}],
        }

    monkeypatch.setattr(published_metadata, "published_layer", published)
    patch = work / "app.patch"
    args = [
        "code",
        "migrate",
        str(plan_path),
        str(run),
        "--source",
        str(source),
        "--output",
        str(patch),
    ]
    if wrong_identity:
        assert main(args) == EXIT_PARTIAL
        assert not received and not patch.exists()
        failed = tmp_path / "failed"
        assert (
            main(
                [
                    "app",
                    str(source),
                    "--target",
                    TARGET,
                    "--output",
                    str(failed),
                    "--yes",
                ]
            )
            == EXIT_PARTIAL
        )
        timings = json.loads((failed / "app-timings.json").read_text())
        assert set(timings) == {"source", "discovery", "submitImports", "verifyImports"}
        assert all(seconds >= 0 for seconds in timings.values())
    else:
        assert main(args) == EXIT_PARTIAL
        assert received[0]["bindings"] == {
            ROOT + "/7": {
                "layerId": 96,
                "serviceId": request["serviceName"],
                "servicePath": "Public/roads",
            }
        }
        assert patch.read_text() == "preview"

        def verify(checkout, patch_file, script, request, seconds):
            assert (checkout / "app.js").read_text() == entry.read_text()
            assert patch_file.read_text() == "preview" and script == "proof"
            return dict.fromkeys(("patch", "install", "build", "browser"), "passed"), []

        monkeypatch.setattr(app_run, "verify_checkout", verify)
        args[-1] = str(work / "verified.patch")
        assert main([*args, "--browser-script", "proof"]) == (
            EXIT_PARTIAL if lost_alias else 0
        )
        receipt = json.loads((work / "verified-verification.json").read_text())
        assert {"verifyImports", "codemod", "publishedMetadata"} <= receipt[
            "timingsSeconds"
        ].keys()
        assert receipt["bindings"] == received[0]["bindings"]
        assert bool(receipt["holds"]) == lost_alias
        assert receipt["metadataGaps"] == (["layer.fields"] if lost_alias else [])
        evidence = json.loads((work / "verified-published-metadata.json").read_text())
        assert evidence["layers"][ROOT + "/7"]["layer"]["fields"][0]["alias"] == "Road"
        entry.write_text("changed\n")
        args[-1] = str(work / "changed.patch")
        assert main(args) == EXIT_INPUT_ERROR
        assert len(received) == 2
    assert submitted == [request] * (2 if wrong_identity else 1)


@pytest.mark.parametrize("failure", [None, "ci", "build", "proof"])
def test_verification_runs_stages_in_order_and_stops_on_failure(
    tmp_path, monkeypatch, failure
):
    patch = tmp_path / "app.patch"
    patch.write_text("patch")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"build": "vite build", "proof": "node proof.js"}})
    )
    monkeypatch.setenv("HONUA_ADMIN_PASSWORD", "test-secret")
    calls = []

    def run(command, **options):
        assert options["cwd"] == tmp_path and options["check"]
        env = options["env"]
        assert env["HONUA_MIGRATION_TARGET"] == TARGET
        assert json.loads(env["HONUA_MIGRATION_BINDINGS"]) == {"source": 2}
        assert "HONUA_ADMIN_PASSWORD" not in env
        if command[0] == "git":
            name = "patch"
        else:
            assert "--ignore-scripts" in command
            name = command[-1] if "run" in command else command[1]
        calls.append(name)
        if name == failure:
            raise subprocess.CalledProcessError(3, command)

    monkeypatch.setattr(app_verify.subprocess, "run", run)
    seconds = {}
    stages, holds = app_verify.verify_checkout(
        tmp_path,
        patch,
        "proof",
        {"target": TARGET, "mode": "honua-native", "bindings": {"source": 2}},
        seconds,
    )
    commands = ["patch", "install", "ci", "build", "proof"]
    assert calls == (
        commands if failure is None else commands[: commands.index(failure) + 1]
    )
    expected = dict.fromkeys(stages, "passed")
    if failure:
        stage = {"ci": "install", "build": "build", "proof": "browser"}[failure]
        expected[stage] = "failed"
        for later in list(stages)[list(stages).index(stage) + 1 :]:
            expected[later] = "pending"
        assert holds and stage in holds[0] and "exit 3" in holds[0]
    else:
        assert holds == []
    assert stages == expected
    keys = {
        "patch": "patch",
        "install": "resolveDependencies",
        "ci": "installDependencies",
        "build": "build",
        "proof": "browser",
    }
    assert list(seconds) == [keys[call] for call in calls]
    assert all(value >= 0 for value in seconds.values())


def test_skill_and_content_outputs_are_no_clobber(tmp_path):
    output = tmp_path / "migrate.md"
    assert main(["skill", "export", "migrate", "--output", str(output)]) == 0
    body = output.read_text()
    assert "name: migrate" in body and "code migrate" in body
    assert (
        main(["skill", "export", "migrate", "--output", str(output)])
        == EXIT_INPUT_ERROR
    )
    assert (
        main(
            [
                "content",
                "convert",
                str(output),
                "--format",
                "cog",
                "--output",
                str(output),
            ]
        )
        == 2
    )
    assert output.read_text() == body


def test_remote_checkout_discovery_binds_files_across_extractions(
    tmp_path, monkeypatch
):
    from io import BytesIO
    from zipfile import ZipFile
    from honua_migrate import app_source

    def archive(contents):
        data = BytesIO()
        with ZipFile(data, "w") as bundle:
            bundle.writestr("repo-commit/apps/demo/main.js", contents)
            bundle.writestr("repo-commit/apps/other/main.js", "not selected")
        return data.getvalue()

    body = archive("export const version = 1;")
    url = "https://github.com/owner/repo/tree/commit/apps/demo"

    def fetch(url, *, limit):
        assert url == "https://codeload.github.com/owner/repo/zip/commit"
        return body

    monkeypatch.setattr(app_source, "read_body", fetch)
    outputs = [tmp_path / name for name in ("first", "second", "changed")]

    def discover(out, *args):
        return main(["app", url, "--target", TARGET, "--output", str(out), *args])

    assert discover(outputs[0]) == 0
    review = ["--reviewed-plan", str(outputs[0] / "plan.json")]
    assert discover(outputs[1], *review) == 0
    body = archive("export const version = 2;")
    assert discover(outputs[2], *review) == EXIT_VALIDATION_ERROR


def test_deployed_html_requires_checkout_for_local_assets(tmp_path, monkeypatch):
    from honua_migrate import app_source
    from pathlib import Path
    import typer

    url = "https://apps.example/view?id=parks"
    body = b'<html><script src="./map.js"></script></html>'
    monkeypatch.setattr(app_source, "read_body", lambda *args, **kwargs: body)
    with (
        pytest.raises(typer.BadParameter, match="source checkout"),
        app_source.resolved_app(url, None),
    ):
        pytest.fail("missing dependencies should have held the conversion")

    body = b'<html><script src="https://static.example/map.js"></script></html>'
    with app_source.resolved_app(url, None) as (name, _):
        checkout = Path(name)
        assert (checkout / "index.html").read_bytes() == body
        assert "build" in json.loads((checkout / "package.json").read_text())["scripts"]
    assert not checkout.exists()


def test_paired_probe_requires_matching_observations_and_verified_target_reads(
    tmp_path,
):
    evidence = tmp_path / "observation.json"
    baseline = "a" * 64

    def check(digest, reads):
        evidence.write_text(
            json.dumps({"behaviorDigest": digest, "verifiedQueries": reads})
        )
        return app_verify.compare_observations(baseline, evidence)

    assert app_verify.compare_observations(None, evidence)[1]
    assert app_verify.compare_observations(baseline, evidence)[1]
    for digest, reads in [
        (baseline, 0),
        (baseline, True),
        ("invalid", 2),
        ("b" * 64, 1),
    ]:
        assert check(digest, reads)[1]
    assert check(baseline, 2) == ({"status": "passed", "verifiedQueries": 2}, [])
    evidence.write_text(" " * 4097)
    assert app_verify.compare_observations(baseline, evidence)[1]


def test_external_probe_runs_in_app_without_modifying_its_manifest(
    tmp_path, monkeypatch
):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    package = '{"scripts":{"build":"vite build"}}'
    (checkout / "package.json").write_text(package)
    probe = tmp_path / "probe.mjs"
    calls = []

    def run(argv, *, cwd, **options):
        assert cwd == checkout
        calls.append(argv)

    monkeypatch.setattr(app_verify.subprocess, "run", run)
    stages, holds = app_verify.verify_checkout(
        checkout,
        None,
        probe,
        {"target": TARGET, "mode": "honua-native", "bindings": {}},
        {},
        installed=True,
    )
    assert calls[-1] == ("node", str(probe))
    assert stages["browser"] == "passed" and not holds
    assert (checkout / "package.json").read_text() == package


@pytest.mark.parametrize(
    ("ranges", "queries", "bound", "passes"),
    [
        ({}, 1, True, False),
        ({"public/grid.tif": 1}, 1, True, False),
        ({"public/grid.tif": True}, 1, True, False),
        ({"public/other.tif": 3}, 1, True, False),
        ({"public/grid.tif": 2, "extra": 3}, 1, True, False),
        ({"public/grid.tif": 3}, 0, True, False),
        ({"public/grid.tif": 3}, 0, False, True),
        ({"public/grid.tif": 3}, 1, True, True),
    ],
)
def test_reviewed_cog_evidence(tmp_path, ranges, queries, bound, passes):
    evidence = tmp_path / "observation.json"
    baseline = "a" * 64
    evidence.write_text(
        json.dumps(
            dict(
                behaviorDigest=baseline,
                verifiedQueries=queries,
                verifiedAssetRanges=ranges,
            )
        )
    )
    request = {
        "cogAssets": ["public/grid.tif"],
        "bindings": {"source": {}} if bound else {},
    }
    result, gaps = app_verify.compare_observations(baseline, evidence, request)
    assert (result["status"] == "passed") == passes
    if passes:
        assert not gaps and result["verifiedRangeOffsets"] == 3


def test_cog_inventory_binds_only_reviewed_self_contained_assets(tmp_path):
    import hashlib

    import typer

    public = tmp_path / "public"
    public.mkdir()
    asset = public / "grid.tif"
    asset.write_bytes(b"source")
    selected = ["public/grid.tif"]
    before = app_plan.raster_inventory(tmp_path, selected)
    assert before == {selected[0]: hashlib.sha256(b"source").hexdigest()}
    (public / "unrelated.tif").write_bytes(b"other")
    assert app_plan.raster_inventory(tmp_path, selected) == before
    asset.write_bytes(b"changed")
    assert app_plan.raster_inventory(tmp_path, selected) != before
    (public / "link.tif").symlink_to(asset)
    for name in (
        "public/link.tif",
        "public/../public/grid.tif",
        str(asset),
        "public/dist/grid.tif",
    ):
        with pytest.raises(typer.BadParameter):
            app_plan.raster_inventory(tmp_path, [name])
    (public / "grid.tif.aux.xml").touch()
    with pytest.raises(typer.BadParameter):
        app_plan.raster_inventory(tmp_path, selected)


@pytest.mark.parametrize("item_reference", [{"wkid": 3857}, "102100", 3857])
def test_single_layer_viewer_uses_published_bounds_and_does_not_copy_artwork(monkeypatch, item_reference):
    from honua_migrate import app_source

    item_id = "e" * 32
    url = "https://city.maps.arcgis.com/apps/mapviewer/index.html?layers=" + item_id
    leaf_url = ROOT + "/4"
    item = {"type": "Feature Service", "url": ROOT, "title": "Test layer",
            "extent": [[1000000, 2000000], [1001000, 2001000]], "spatialReference": item_reference}
    data = {"layers": [{"id": 4, "popupInfo": {"title": "{Name}", "description": "{Address}",
            "showAttachments": True, "fieldInfos": [{"fieldName": "Hidden", "format": {}}]}}]}
    leaf = {"name": "Sites", "type": "Feature Layer", "geometryType": "esriGeometryPoint",
            "extent": {"xmin": 0, "ymin": 0, "xmax": 111319.490793, "ymax": 111325.142866,
                       "spatialReference": {"wkid": 102100, "latestWkid": 3857}},
            "fields": [{"name": k, "type": "esriFieldTypeString"} for k in ("Name", "Address")],
            "minScale": 600000, "hasAttachments": False,
            "drawingInfo": {"renderer": {"type": "simple", "symbol": {
                "type": "esriPMS", "imageData": "vendor-artwork-sentinel"}}}}
    docs = {f"content/items/{item_id}": item, f"content/items/{item_id}/data": data,
            ROOT: {"layers": [{"id": 4, "geometryType": "esriGeometryPoint"}], "tables": []}, leaf_url: leaf, leaf_url + "/query": {"count": 14}}
    seen = []

    def read(self, path, *args, **kwargs):
        seen.append(path)
        return docs[path]

    monkeypatch.setattr(app_plan.PortalClient, "get_json", read)
    with app_source.resolved_app(url, None) as (app, source):
        plan = app_plan.create_plan(app, TARGET, "honua-native", source, None)
        inventory, binding = plan["actions"]
        assert sorted(seen) == sorted(docs)
        assert binding["source"] == leaf_url and inventory["sourceDigest"]
        assert not any("initial view" in h for h in inventory["holds"])
        assert any("circle" in h for h in inventory["holds"])
        checkout = app_plan.local_checkout(app, source)
        html = (checkout / "index.html").read_text()
        assert "vendor-artwork-sentinel" not in html
        config = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
        assert config["extent"] == pytest.approx([8.983153, 17.678914, 8.992136, 17.687473])
        overlay, = config["layers"]
        assert overlay["extent"] == pytest.approx([0, 0, 1, 1])
        assert overlay["minScale"] == 600000
        assert (overlay["popup"], overlay["descriptionField"], overlay["fields"]) == ("{Name}", "Address", [])
    assert not checkout.exists()
    item["extent"] = [[30, 30], [31, 31]]
    with app_source.resolved_app(url, None) as (app, source):
        accepted = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
        assert not any("initial view" in h for h in accepted["holds"])
        assert accepted["sourceDigest"] != inventory["sourceDigest"]
        html = (app_plan.local_checkout(app, source) / "index.html").read_text()
        config = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
        assert config["extent"] == [30, 30, 31, 31]
    item["extent"] = [[4, 4], [3, 3]]
    with app_source.resolved_app(url, None) as (app, source):
        held = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
        assert any("initial view" in h for h in held["holds"])
        html = (app_plan.local_checkout(app, source) / "index.html").read_text()
        config = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
        assert config["extent"] == pytest.approx([0, 0, 1, 1])
    docs[leaf_url + "/query"] = {"count": 1_000_000}
    with app_source.resolved_app(url, None) as (app, source):
        held = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
        assert held["formatCandidates"][0]["byWorkload"]["readOnlyMap"] == "PMTiles"
        assert app_plan.local_checkout(app, source) is None
    docs[leaf_url + "/query"] = {"count": 14}
    leaf["fields"][0]["domain"] = {"type": "codedValue", "codedValues": [{"code": "A", "name": "Open"}]}
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        assert app_plan.local_checkout(app, source) is None
    del leaf["fields"][0]["domain"]
    leaf["drawingInfo"]["renderer"]["type"] = "classBreaks"
    with app_source.resolved_app(url, None) as (app, source):
        held = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
        assert held["sourceDigest"] is None
        assert app_plan.local_checkout(app, source) is None


def test_saved_map_viewer_uses_authored_view_and_a_single_profiled_layer(monkeypatch):
    from honua_migrate import app_source

    item_id = "b" * 32
    url = "https://city.maps.arcgis.com/apps/mapviewer/index.html?webmap=" + item_id
    source_url = ROOT + "/4"
    extent = {"xmin": -15, "ymin": 31, "xmax": -14, "ymax": 32, "spatialReference": {"wkid": 4326}}
    layer = {
        "id": "reviewed_sites", "layerType": "ArcGISFeatureLayer", "title": "Survey sites",
        "url": source_url, "visibility": True, "minScale": 200000,
        "layerDefinition": {"definitionExpression": "category=2"},
        "popupInfo": {"title": "{name}", "fieldInfos": [{"fieldName": "name"}]},
    }
    data = {"operationalLayers": [layer], "initialState": {"viewpoint": {"targetGeometry": extent}}}
    leaf = {
        "name": "Points", "geometryType": "esriGeometryPoint", "type": "Feature Layer",
        "extent": extent, "minScale": 400000, "definitionExpression": "status=1",
        "fields": [{"name": "name", "alias": "Site name", "type": "esriFieldTypeString"}],
        "drawingInfo": {"renderer": {"type": "simple", "symbol": {
            "type": "esriSMS", "style": "esriSMSCircle", "size": 8, "color": [0, 23, 124, 255],
            "outline": {"type": "esriSLS", "style": "esriSLSSolid", "width": 2, "color": [0, 0, 0, 255]},
        }}},
    }
    docs = {
        f"content/items/{item_id}": {"type": "Web Map", "title": "Survey", "extent": [[0, 0], [1, 1]]},
        ROOT: {"spatialReference": extent["spatialReference"]},
        f"content/items/{item_id}/data": data, source_url: leaf, source_url + "/query": {"count": 3},
    }
    seen = []

    def read(self, path, *args, **kwargs):
        seen.append(path)
        return docs[path]

    monkeypatch.setattr(app_plan.PortalClient, "get_json", read)
    with app_source.resolved_app(url, None) as (app, source):
        inventory, binding = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"]
        checkout = app_plan.local_checkout(app, source)
        assert checkout and binding["source"] == source_url
        assert sorted(seen) == sorted(docs)
        assert inventory["mapViewerRootItem"] == item_id and inventory["sourceDigest"]
        html = (checkout / "index.html").read_text()
        cfg = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
        assert cfg["extent"] == [-15, 31, -14, 32]
        spec, = cfg["layers"]
        assert (spec["title"], spec["where"], spec["minScale"]) == ("Survey sites", "(status=1) AND (category=2)", 200000)
        assert spec["fields"] == [["name", "Site name"]] and spec["visible"]
    assert not checkout.exists()

    simple = leaf["drawingInfo"]["renderer"]
    picture = {"type": "esriPMS", "width": 15, "imageData": "synthetic-picture-must-stay-in-source"}
    classes = [{"label": "Active", "values": [["open"], ["staffed"]], "symbol": picture},
               {"label": "Closed", "values": [["closed"]], "symbol": simple["symbol"]}]
    categorized = {"type": "uniqueValue", "field1": "name", "uniqueValueInfos": [{"obsolete": True}],
                   "uniqueValueGroups": [{"heading": "Access", "classes": classes}]}
    leaf["drawingInfo"]["renderer"] = categorized
    with app_source.resolved_app(url, None) as (app, source):
        plan = app_plan.create_plan(app, TARGET, "honua-native", source, None)
        html = (app_plan.local_checkout(app, source) / "index.html").read_text()
        spec, = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])["layers"]
        cats = spec["categories"]
        assert cats["field"] == "name" and "default" not in cats
        group, = cats["groups"]
        assert group["heading"] == "Access"
        active, closed = group["classes"]
        assert (active["values"], active["style"]["size"]) == (["open", "staffed"], 15)
        assert closed["style"]["fill"] == simple["symbol"]["color"]
        assert "publisher artwork" in json.dumps(plan)
        assert picture["imageData"] not in html and picture["imageData"] not in json.dumps(plan)
    categorized["uniqueValueGroups"][0]["classes"][1]["values"] = [["staffed"]]
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        assert app_plan.local_checkout(app, source) is None
    del categorized["uniqueValueGroups"]
    categorized.update(uniqueValueInfos=[{"value": "closed", "symbol": simple["symbol"]}],
                       defaultLabel="Remaining", defaultSymbol=simple["symbol"])
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        html = (app_plan.local_checkout(app, source) / "index.html").read_text()
        spec, = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])["layers"]
        assert spec["categories"]["groups"][0]["classes"][0]["values"] == ["closed"]
        assert spec["categories"]["default"]["label"] == "Remaining"
    leaf["drawingInfo"]["renderer"] = simple

    layer["showLabels"] = True
    label = {
        "labelExpressionInfo": {"expression": '$feature["name"]'}, "labelExpression": "[old_name]",
        "labelPlacement": "esriServerPointLabelPlacementAboveCenter", "minScale": 110000,
        "symbol": {"type": "esriTS", "font": {"family": "Sans", "size": 11, "weight": "bold"},
                   "color": [20, 35, 120, 255], "haloColor": [255, 255, 255, 255], "haloSize": 1},
    }
    leaf["drawingInfo"]["labelingInfo"] = [label]
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        checkout = app_plan.local_checkout(app, source)
        html = (checkout / "index.html").read_text()
        spec, = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])["layers"]
        assert spec["label"]["field"] == "name" and spec["label"]["minScale"] == 110000
        assert spec["label"]["offset"] == [0, 0] and spec["label"]["haloSize"] == 1
    label["labelExpressionInfo"]["expression"] = 'Upper($feature.name)'
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        assert app_plan.local_checkout(app, source) is None
    layer["showLabels"] = False
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        checkout = app_plan.local_checkout(app, source)
        assert '"label":' not in (checkout / "index.html").read_text()
    del layer["showLabels"], leaf["drawingInfo"]["labelingInfo"]

    popup = layer["popupInfo"]
    popup["description"] = "Legacy text"
    popup["popupElements"] = [
        {"type": "fields", "title": "Station"},
        {"type": "text", "text": '<p style="text-align:center;"><a href="https://survey.example.test/guide/" target="_blank" rel="ugc nofollow"><strong>Guide</strong></a> &amp; notes</p>'},
        {"type": "fields", "fieldInfos": [{"fieldName": "name", "label": "Recorded as"}]},
        {"type": "text"},
    ]
    with app_source.resolved_app(url, None) as (app, source):
        app_plan.create_plan(app, TARGET, "honua-native", source, None)
        checkout = app_plan.local_checkout(app, source)
        html = (checkout / "index.html").read_text()
        spec, = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])["layers"]
        assert spec["popupSections"] == [
            {"type": "fields", "title": "Station", "fields": [["name", "Site name"]]},
            {"type": "text", "nodes": [{"tag": "p", "align": "center", "children": [
                {"tag": "a", "href": "https://survey.example.test/guide/", "target": "_blank", "rel": "ugc nofollow",
                 "children": [{"tag": "strong", "children": ["Guide"]}]}, " & notes",
            ]}]},
            {"type": "fields", "fields": [["name", "Recorded as"]]},
            {"type": "text", "nodes": ["Legacy text"]},
        ]
    del popup["description"], popup["popupElements"]

    # Cached raster basemaps stay in draw order and are never crawled during planning.
    base_url = "https://tiles.example.test/atlas/MapServer"
    terrain = {"layerType": "ArcGISTiledMapServiceLayer", "url": base_url, "minScale": 42000}
    labels = {**terrain, "url": base_url.replace("atlas", "labels"), "minScale": 0,
              "isReference": True, "opacity": 0.65}
    data["baseMap"] = {"baseMapLayers": [terrain, labels], "title": "Local survey"}
    seen.clear()
    with app_source.resolved_app(url, None) as (app, source):
        inventory = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
        checkout = app_plan.local_checkout(app, source)
        assert checkout and inventory["sourceDigest"]
        cfg = json.loads((checkout / "index.html").read_text().split('id="honua-embed-map">')[1].split("</script>")[0])
        assert [layer["url"] for layer in cfg["basemapLayers"]] == [terrain["url"], labels["url"]]
        assert cfg["basemapLayers"][0]["minScale"] == 42000
        assert cfg["basemapLayers"][1]["opacity"] == 0.65 and cfg["basemapLayers"][1]["isReference"]
        assert sorted(seen) == sorted(docs)

    for unsupported in [{"effect": "blur(15px)"}, {"opacity": 2}, {"url": base_url + "?token=local"}]:
        data["baseMap"]["baseMapLayers"] = [terrain, {**labels, **unsupported}]
        with app_source.resolved_app(url, None) as (app, source):
            inventory = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
            assert inventory["sourceDigest"] is None and app_plan.local_checkout(app, source) is None

    # A shared tile service can supply two styles with different draw order.
    vector = {
        "layerType": "VectorTileLayer",
        "url": "https://tiles.example.test/atlas/VectorTileServer",
        "styleUrl": "https://tiles.example.test/styles/background.json",
    }
    reference = {**vector, "styleUrl": "https://tiles.example.test/styles/labels.json", "isReference": True}
    del reference["url"]  # Resolved from the style by the generated viewer.
    data["baseMap"] = {"baseMapLayers": [vector, reference]}
    seen.clear()
    with app_source.resolved_app(url, None) as (app, source):
        inventory = app_plan.create_plan(app, TARGET, "honua-native", source, None)["actions"][0]
        checkout = app_plan.local_checkout(app, source)
        assert checkout and inventory["sourceDigest"]
        cfg = json.loads((checkout / "index.html").read_text().split('id="honua-embed-map">')[1].split("</script>")[0])
        assert cfg["basemapLayers"] == [{k: v for k, v in entry.items() if k != "layerType"} for entry in (vector, reference)]
        assert set(seen) <= docs.keys()

    for style in [None, vector["styleUrl"] + "?token=private", vector["styleUrl"].replace("styles/", "styles%3B/")]:
        data["baseMap"]["baseMapLayers"] = [vector, {**reference, "styleUrl": style}]
        with app_source.resolved_app(url, None) as (app, source):
            app_plan.create_plan(app, TARGET, "honua-native", source, None)
            assert app_plan.local_checkout(app, source) is None


def test_embed_reuses_binding_and_preserves_overlay_configuration(monkeypatch):
    from honua_migrate import app_source, embedded_map

    page = "https://city.example/parks"
    webmap = "https://city.maps.arcgis.com/apps/Embed/index.html?webmap=" + "a" * 32
    item = "https://city.maps.arcgis.com/sharing/rest/content/items/" + "a" * 32
    meta = {"type": "Web Map", "title": "City parks", "extent": [[-1, -1], [1, 1]]}
    symbol = {
        "type": "esriSMS",
        "style": "esriSMSCircle",
        "size": 6,
        "color": [12, 34, 56, 255],
        "outline": {
            "type": "esriSLS",
            "style": "esriSLSSolid",
            "width": 1,
            "color": [0, 0, 0, 255],
        },
    }

    def layer(title, where):
        return {
            "title": title,
            "layerType": "ArcGISFeatureLayer",
            "url": ROOT + "/0",
            "layerDefinition": {
                "definitionExpression": where,
                "drawingInfo": {"renderer": {"type": "simple", "symbol": symbol}},
            },
            "popupInfo": {
                "title": "{Name}",
                "fieldInfos": [
                    {"fieldName": "Address", "label": "Site"},
                    {"fieldName": "Internal", "visible": False},
                ],
            },
        }

    body = f'<html><iframe src="{webmap}"></iframe></html>'
    layers = [layer("Public", "kind=1"), layer("Private", "kind=2")]
    map_data = {"operationalLayers": layers}
    monkeypatch.setattr(app_source, "read_body", lambda *a, **kw: body.encode())
    monkeypatch.setattr(
        embedded_map,
        "read_json",
        lambda url, **kw: meta if url == item else map_data,
    )
    with app_source.resolved_app(page, None) as (name, checkout):
        assert name == item
        html = (checkout / "index.html").read_text()
        assert '<meta name="viewport" content="width=device-width,initial-scale=1">' in html
        cfg = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
        assert len({layer["source"] for layer in cfg["layers"]}) == 1
        assert [layer["where"] for layer in cfg["layers"]] == ["kind=1", "kind=2"]
        assert cfg["layers"][0]["fields"] == [["Address", "Site"]]
        assert cfg["extent"] == [-1, -1, 1, 1]
    assert not checkout.exists()
    tile_url = "https://tiles.example.org/arcgis/rest/services/Regional/MapServer"
    for entry, expected in (
        ({"layerType": "ArcGISTiledMapServiceLayer", "url": tile_url}, [{"url": tile_url}]),
        ({"layerType": "VectorTileLayer", "isReference": True}, None),
    ):
        map_data["baseMap"] = {"baseMapLayers": [entry]}
        with app_source.resolved_app(page, None) as (_, checkout):
            html = (checkout / "index.html").read_text()
            cfg = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
            assert cfg.get("basemapLayers") == expected
            assert cfg.get("unsupportedBasemap", False) is (expected is None)
            assert len(cfg["layers"]) == 2
    del map_data["baseMap"]
    viewpoint = {
        "rotation": 0,
        "scale": 10000,
        "targetGeometry": {
            "xmin": 1000000, "ymin": 2000000, "xmax": 1001000, "ymax": 2001000,
            "spatialReference": {"wkid": 102100, "latestWkid": 3857},
        },
    }
    map_data["initialState"] = {"viewpoint": viewpoint}
    for url, bounds in (
        (webmap, [8.983153, 17.678914, 8.992136, 17.687473]),
        (webmap + "&extent=3,5,4,6", [3, 5, 4, 6]),
    ):
        with app_source.resolved_app(url, None) as (_, checkout):
            html = (checkout / "index.html").read_text()
            config = json.loads(html.split('id="honua-embed-map">')[1].split("</script>")[0])
            assert config["extent"] == pytest.approx(bounds)
            assert config.get("openingScale") == (10000 if url == webmap else None)
    for invalid in ({"rotation": 25}, {"scale": -1}, {"scale": True}, {"scale": "10000"},
                    {"scale": float("nan")}, {"scale": 1}, {"targetGeometry": {"x": 1, "y": 2}}):
        map_data["initialState"]["viewpoint"] = {**viewpoint, **invalid}
        with app_source.resolved_app(webmap, None) as resolved:
            assert resolved == (item, None)
    del map_data["initialState"]
    for url, native in ((webmap, False), (webmap + "&token=private", True)):
        with app_source.resolved_app(url, None, native=native) as resolved:
            assert resolved == (item, None)
    symbol["style"] = "esriSMSSquare"
    with app_source.resolved_app(page, None) as resolved:
        assert resolved == (item, None)
    body += f'<iframe src="{webmap.replace("a" * 32, "b" * 32)}"></iframe>'
    import typer

    with (
        pytest.raises(typer.BadParameter, match="Multiple embedded"),
        app_source.resolved_app(page, None),
    ):
        pytest.fail("ambiguous page was converted")
