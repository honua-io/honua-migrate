"""Verify generated and published geospatial data with GDAL readers."""

import argparse
import json
import math
import shutil
from pathlib import Path
import subprocess
import tempfile


def command(*args):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE).stdout


def convert(source, target, fmt, *options):
    command(
        "honua-migrate",
        "content",
        "convert",
        source,
        "--output",
        target,
        "--format",
        fmt,
        *options,
    )


def raster(folder, browser, app_browser=False):
    pgm = folder / "grid.pgm"
    pixels = bytes((x // 32 + y // 32) for y in range(1024) for x in range(1024))
    pgm.write_bytes(b"P5\n1024 1024\n255\n" + pixels)
    source, target = folder / "grid.tif", folder / "cloud.tif"
    command(
        "gdal_translate",
        "-q",
        "-a_srs",
        "EPSG:4326",
        "-a_ullr",
        "-157",
        "22",
        "-156",
        "21",
        pgm,
        source,
    )
    if app_browser:
        paired_raster_app(folder, source)
    convert(source, target, "cog")
    a, b = (
        json.loads(command("gdalinfo", "-json", "-checksum", x))
        for x in (source, target)
    )
    assert b["metadata"]["IMAGE_STRUCTURE"]["LAYOUT"] == "COG"
    assert b["bands"][0]["overviews"] and b["bands"][0]["block"] == [512, 512]
    for key in ("size", "geoTransform", "coordinateSystem"):
        assert a[key] == b[key]
    assert a["bands"][0]["checksum"] == b["bands"][0]["checksum"]
    samples = [
        [x, y, pixels[1024 * y + x]] for x, y in [(0, 0), (512, 128), (1023, 1023)]
    ]
    if browser:
        print(
            command(
                "node",
                Path(__file__).parent / "readers/cog.mjs",
                target,
                json.dumps(samples),
            ).strip()
        )
    for x, y, expected in samples:
        assert (
            int(command("gdallocationinfo", "-valonly", target, str(x), str(y)))
            == expected
        )


def paired_raster_app(folder, raster_source):
    from run import engine_env

    app = folder / "input"
    public = app / "public"
    public.mkdir(parents=True)
    asset = public / "grid.tif"
    shutil.copyfile(raster_source, asset)
    readers = Path(__file__).resolve().parent / "readers"
    package = json.loads((readers / "package.json").read_text())
    (app / "package.json").write_text(
        json.dumps(
            {
                "private": True,
                "scripts": {"build": "node build.mjs"},
                "dependencies": {"geotiff": package["dependencies"]["geotiff"]},
            }
        )
    )
    (app / "build.mjs").write_text("""
import {cp, copyFile} from 'node:fs/promises';
await cp('public', 'dist', {recursive:true});
await copyFile('index.html', 'dist/index.html');
await copyFile('node_modules/geotiff/dist-browser/geotiff.js', 'dist/geotiff.js');
""")
    (
        app / "index.html"
    ).write_text("""<!doctype html><script src="/geotiff.js"></script>
<button>Northwest</button><button>Interior</button><button>Southeast</button><output></output>
<script>
const raster = GeoTIFF.fromUrl('/grid.tif', {blockSize:512}).then(file => file.getImage());
document.querySelectorAll('button').forEach((button, i) => {
  button.onclick = async () => {
    const [x,y] = [[0,0],[512,128],[1023,1023]][i];
    const [band] = await (await raster).readRasters({window:[x,y,x+1,y+1], samples:[0]});
    document.querySelector('output').textContent = String(band[0]);
  };
});
</script>""")
    output = folder / "migration"
    result = subprocess.run(
        [
            "honua-migrate",
            "app",
            app,
            "--target",
            "http://127.0.0.1:9999",
            "--output",
            output,
            "--cog-asset",
            "public/grid.tif",
            "--yes",
            "--compare-browser",
            "--browser-probe",
            readers / "cog.mjs",
        ],
        capture_output=True,
        text=True,
        env=None if shutil.which("honua-js-migrate") else engine_env(folder),
    )
    assert result.returncode in (0, 10), result.stderr
    receipt = json.loads((output / "app-verification.json").read_text())
    assert receipt["comparison"]["status"] == "passed", receipt["holds"]
    assert receipt["comparison"]["verifiedRangeOffsets"] >= 2
    assert receipt["model"]["invocations"] == 0
    assert receipt["timingsSeconds"]["convertRasters"] > 0
    converted = output / "app-checkout/public/grid.tif"
    info = json.loads(command("gdalinfo", "-json", converted))
    assert info["metadata"]["IMAGE_STRUCTURE"]["LAYOUT"] == "COG"
    assert asset.read_bytes() == raster_source.read_bytes()
    print(
        json.dumps(
            {
                "comparison": receipt["comparison"],
                "model": receipt["model"],
                "timingsSeconds": receipt["timingsSeconds"],
                "cliExit": result.returncode,
            }
        )
    )


def aggregate(path, layer):
    sql = f'SELECT COUNT(*) AS n, SUM(score) AS total FROM "{layer}" WHERE score >= 11'
    info = json.loads(
        command(
            "ogrinfo",
            "-ro",
            "-json",
            "-features",
            "-dialect",
            "SQLite",
            "-sql",
            sql,
            path,
        )
    )
    return info["layers"][0]["features"][0]["properties"]


def vectors(folder):
    locations = {"west": (-156.27, 20.51), "east": (12.31, 35.49)}
    source = folder / "places.geojson"
    source.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": coord},
                        "properties": {"label": name, "score": i + 10},
                    }
                    for i, (name, coord) in enumerate(locations.items())
                ],
            }
        )
    )
    for fmt, suffix, driver, tolerance in [
        ("pmtiles", ".pmtiles", "PMTiles", 0.002),
        ("geoparquet", ".parquet", "Parquet", 1e-10),
    ]:
        target = folder / ("converted" + suffix)
        convert(source, target, fmt, *(["--max-zoom", "6"] if fmt == "pmtiles" else []))
        info = json.loads(command("ogrinfo", "-ro", "-json", "-al", "-so", target))
        assert info["driverShortName"] == driver
        if fmt == "geoparquet":
            assert (
                aggregate(source, "places")
                == aggregate(target, info["layers"][0]["name"])
                == {"n": 1, "total": 11}
            )
        if fmt == "pmtiles":
            assert int(info["metadata"][""]["maxzoom"]) == 6
        data = json.loads(
            command(
                "ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:4326", "/vsistdout/", target
            )
        )
        features = sorted(data["features"], key=lambda f: f["properties"]["label"])
        assert [f["properties"]["label"] for f in features] == sorted(locations)
        for f in features:
            name = f["properties"]["label"]
            assert f["properties"]["score"] == list(locations).index(name) + 10
            geom = f["geometry"]
            assert geom["type"] in ("Point", "MultiPoint")
            xy = geom["coordinates"]
            if geom["type"] == "MultiPoint":
                assert len(xy) == 1
                xy = xy[0]
            assert math.dist(xy, locations[name]) < tolerance


def verify_catalog_points(target, url, fields):
    from honua_migrate.published_metadata import read_json
    from scratch import QualificationBlocked

    ids = read_json(
        url + "/query",
        params={
            "where": "1=1",
            "returnIdsOnly": "true",
            "f": "json",
        },
    )
    features = json.loads(
        command("ogr2ogr", "-f", "GeoJSON", "/vsistdout/", target / "features.parquet")
    )["features"]
    key = ids["objectIdFieldName"]
    records = {row["properties"][key]: row for row in features}
    if set(records) != set(ids["objectIds"]) or len(records) != len(features):
        raise QualificationBlocked("Snapshot IDs differ from the published layer.")
    for start in range(0, len(features), 100):
        batch = ids["objectIds"][start : start + 100]
        page = read_json(
            url + "/query",
            params={
                "f": "json",
                "objectIds": ",".join(map(str, batch)),
                "outFields": ",".join([key, *fields]),
                "outSR": "4326",
                "returnGeometry": "true",
            },
        )
        if {r["attributes"][key] for r in page["features"]} != set(batch):
            raise QualificationBlocked("Published catalog changed during verification.")
        for record in page["features"]:
            attrs = record["attributes"]
            row = records[attrs[key]]
            if any(row["properties"].get(name) != attrs[name] for name in fields):
                raise QualificationBlocked(
                    "Catalog values differ from the published layer."
                )
            point, geom = row.get("geometry"), record.get("geometry")
            if point is None and geom is None:
                continue
            if not (
                point
                and geom
                and point["type"] == "Point"
                and math.dist(point["coordinates"], [geom["x"], geom["y"]]) <= 1e-7
            ):
                raise QualificationBlocked(
                    "Catalog coordinates differ from the published layer."
                )


def published_snapshot(
    target, url, *, layer_record_required, download_url=None, point_fields=()
):
    import requests

    service = url.rsplit("/", 1)[0]
    receipt = json.loads(
        command(
            "honua-migrate",
            "content",
            "snapshot",
            url,
            *(["--download-url", download_url] if download_url else []),
            "--format",
            "geoparquet",
            "--output",
            target,
        )
    )
    saved = json.loads((target / "metadata.json").read_text())
    asset = json.loads(
        command("ogrinfo", "-ro", "-al", "-so", "-json", target / "features.parquet")
    )
    assert asset["driverShortName"] == "Parquet"
    count = requests.get(
        url + "/query",
        params={"where": "1=1", "returnCountOnly": "true", "f": "json"},
        timeout=30,
    )
    count.raise_for_status()
    assert (
        asset["layers"][0]["featureCount"]
        == receipt["features"]
        == count.json()["count"]
        > 0
    )
    for scope, base, prefix, checks in [
        (
            "service",
            service,
            service + "/info",
            ("serviceDescription", "copyrightText"),
        ),
        ("layer", url, url, ("name", "fields", "drawingInfo", "extent")),
    ]:
        published = requests.get(base, params={"f": "json"}, timeout=30)
        published.raise_for_status()
        properties = published.json()
        for key in checks:
            assert saved[scope][key] == properties[key]
        card = requests.get(prefix + "/iteminfo", params={"f": "json"}, timeout=30)
        card.raise_for_status()
        item = card.json()
        if "error" in item:
            assert scope == "layer" and item["error"]["code"] in (400, 404)
            assert "itemInfo" not in saved[scope]
        else:
            for key in ("title", "accessInformation", "licenseInfo"):
                if key in item:
                    assert saved[scope]["itemInfo"][key] == item[key]
        record = requests.get(prefix + "/metadata", timeout=30)
        record.raise_for_status()
        if record.content:
            assert saved[scope]["authoredMetadata"].encode(
                "utf-8"
            ) == record.content.removeprefix(b"\xef\xbb\xbf")
        else:
            assert scope == "layer" and not layer_record_required
            assert "authoredMetadata" not in saved[scope]
    if point_fields:
        verify_catalog_points(target, url, point_fields)
    assert saved["service"]["itemInfo"]["title"]
    print(
        f"{target.name}: published metadata passed readback (feature count {receipt['features']})."
    )
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Read COG pixels from HTTP ranges in Chromium",
    )
    parser.add_argument(
        "--published",
        action="store_true",
        help="Qualify GeoParquet snapshots of deployed municipal services",
    )
    parser.add_argument(
        "--app-browser",
        action="store_true",
        help="Convert a scratch raster app and compare its pixel picker in Chromium",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        if args.published:
            published_snapshot(
                Path(directory) / "los-angeles-city-boundary",
                "https://maps.lacity.org/lahub/rest/services/Boundaries/MapServer/7",
                layer_record_required=True,
            )
            published_snapshot(
                Path(directory) / "ottawa-wards",
                "https://services.arcgis.com/G6F8XLCl5KtAlZ2G/arcgis/rest/services/Wards_2022_2026/FeatureServer/0",
                layer_record_required=False,
            )
            published_snapshot(
                Path(directory) / "cambridge-gardens",
                "https://services1.arcgis.com/WnzC35krSYGuYov4/arcgis/rest/services/Community_Gardens/FeatureServer/0",
                layer_record_required=False,
                download_url="https://opendata.arcgis.com/datasets/56333c503f3c401a99716ab045f74a63_0.geojson",
                point_fields=("PARK", "LOCATION", "MapID"),
            )
        else:
            raster(Path(directory), args.browser, args.app_browser)
            vectors(Path(directory))
            print("COG, PMTiles and GeoParquet passed independent readback.")
