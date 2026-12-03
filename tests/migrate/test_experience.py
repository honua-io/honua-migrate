"""Offline CLI tests with synthetic Experience Builder declarations."""

import json

from honua_migrate.cli import main


def test_experience_counts_map_declarations_and_direct_bindings(tmp_path, capsys):
    item = "a" * 32
    base = {"type": "WEB_MAP", "itemId": item, "portalUrl": "https://one.example"}
    config = {
        "exbVersion": "1.17.0",
        "pages": {"one": {}},
        "dataSources": {
            "m": base,
            "alias": {**base, "portalUrl": "https://ONE.EXAMPLE:443"},
            "another": {**base, "portalUrl": "https://two.example/enterprise/"},
            "runtime": {**base, "isOutputFromWidget": True},
            "private": {**base, "portalUrl": "https://one.example?token=sentinel"},
            "parameters": {**base, "portalUrl": "https://one.example/gis;token=sentinel"},
            "encoded": {**base, "portalUrl": "https://one.example/gis%3Btoken=sentinel"},
            "mismatch": {**base, "id": "another"},
            "layer": {"type": "FEATURE_LAYER", "label": "sentinel"},
        },
        "widgets": {
            "nav": {"uri": "widgets/arcgis/navigation/"},
            "map": {
                "uri": "widgets/arcgis/arcgis-map/",
                "useDataSources": [
                    *({"dataSourceId": k} for k in ("m", "alias", "runtime", "missing", "mismatch")),
                    {"dataSourceId": "m", "mainDataSourceId": "another"},
                ],
            },
            "other-map": {"uri": "widgets/arcgis/arcgis-map"},
        },
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    assert main(["plan", "experience", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "pageCount": 1,
        "widgetCount": 3,
        "mapWidgetCount": 2,
        "mapItems": [
            {"portal": "https://one.example", "itemId": item, "directMapWidgets": 1},
            {
                "portal": "https://two.example/enterprise",
                "itemId": item,
                "directMapWidgets": 0,
            },
        ],
        "widgetOutputSourceCount": 1,
        "otherSourceCount": 1,
        "unresolvedWebMapCount": 4,
        "unresolvedMapBindingCount": 5,
    }


def test_experience_rejects_unrecognizable_config(tmp_path, capsys):
    path = tmp_path / "config.json"
    for content in (
        "[]",
        "{}",
        "broken",
        '{"exbVersion":"1","widgets":[],"pages":{},"dataSources":{}}',
    ):
        path.write_text(content)
        assert main(["plan", "experience", str(path)]) != 0
        assert not capsys.readouterr().out
