"""Build a read-only vector distribution with the publisher's service metadata."""

from collections import deque
import json
import math
import os
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import typer

from .app_content import _gdal, convert_dataset
from .contracts import EXIT_INPUT_ERROR, MigrationError
from .published_metadata import description, published_layer, read_json
from .services.geoservices_rest import _safe_url

MAX_BYTES = 64 << 20
MAX_FEATURES = 50_000
WEB_MERCATOR_MAX_LATITUDE = math.degrees(math.atan(math.sinh(math.pi)))
GEOMETRIES = {
    "esriGeometryPoint": {"Point"},
    "esriGeometryMultipoint": {"MultiPoint"},
    "esriGeometryPolyline": {"LineString", "MultiLineString"},
    "esriGeometryPolygon": {"Polygon", "MultiPolygon"},
}


def invalid(message):
    return MigrationError(message, exit_code=EXIT_INPUT_ERROR)


def advertised_download(url, layer):
    links = layer.get("links")
    for link in links if isinstance(links, list) else []:
        if (
            isinstance(link, dict)
            and link.get("rel") == "alternate"
            and link.get("type") == "application/geo+json"
            and isinstance(link.get("href"), str)
        ):
            try:
                candidate = urljoin(url + "/", link["href"])
                if urlsplit(candidate)[:2] == urlsplit(url)[:2]:
                    return _safe_url(candidate, protect_transport=True)
            except (MigrationError, ValueError):
                continue
    return None


def wgs84(document):
    if "crs" not in document:
        return True
    crs = document["crs"]
    if not isinstance(crs, dict) or crs.get("type") != "name":
        return False
    properties = crs.get("properties")
    return isinstance(properties, dict) and properties.get("name") in (
        "EPSG:4326",
        "urn:ogc:def:crs:EPSG::4326",
        "urn:ogc:def:crs:OGC:1.3:CRS84",
        "OGC:CRS84",
    )


def last_edit(layer):
    edits = layer.get("editingInfo")
    revision = edits.get("lastEditDate") if isinstance(edits, dict) else None
    return revision if type(revision) is int and revision >= 0 else None


def valid_geometry(shape, coordinates):
    if not isinstance(coordinates, list) or not coordinates:
        return False
    if shape == "Point":
        return (
            len(coordinates) == 2
            and all(type(n) in (int, float) and -180 <= n <= 180 for n in coordinates)
            and abs(coordinates[1]) <= 90
        )
    parts = {
        "MultiPoint": "Point",
        "LineString": "Point",
        "MultiLineString": "LineString",
        "Polygon": "LineString",
        "MultiPolygon": "Polygon",
    }
    if shape == "LineString" and len(coordinates) < 2:
        return False
    if shape == "Polygon" and not all(
        isinstance(ring, list) and len(ring) >= 4 and ring[0] == ring[-1]
        for ring in coordinates
    ):
        return False
    return all(valid_geometry(parts[shape], child) for child in coordinates)


def within_tile_latitudes(coordinates):
    if isinstance(coordinates[0], list):
        return all(within_tile_latitudes(child) for child in coordinates)
    return abs(coordinates[1]) <= WEB_MERCATOR_MAX_LATITUDE


def valid_attribute(value, column):
    if value is None:
        return column.get("nullable") is not False
    kind = column.get("type")
    if kind in (
        "esriFieldTypeSmallInteger",
        "esriFieldTypeInteger",
        "esriFieldTypeBigInteger",
        "esriFieldTypeOID",
    ):
        return type(value) is int
    if kind in ("esriFieldTypeSingle", "esriFieldTypeDouble"):
        return type(value) is int or (type(value) is float and math.isfinite(value))
    if kind in ("esriFieldTypeString", "esriFieldTypeGUID", "esriFieldTypeGlobalID"):
        return isinstance(value, str)
    return type(value) in (int, float, str, bool)


def transfer_limited(document):
    flags = [
        scope["exceededTransferLimit"]
        for scope in (document, document.get("properties"))
        if isinstance(scope, dict) and "exceededTransferLimit" in scope
    ]
    if any(type(flag) is not bool or flag != flags[0] for flag in flags):
        raise invalid("Invalid or conflicting GeoJSON transfer-limit flags.")
    return any(flags)


def feature_rows(document, expected, oid, fields, shapes, *, service_page=False):
    rows = document.get("features")
    limited = transfer_limited(document)
    if (
        document.get("type") != "FeatureCollection"
        or not wgs84(document)
        or not isinstance(rows, list)
        or (limited and not service_page)
        or (not limited and len(rows) != len(expected))
    ):
        raise invalid(
            "GeoJSON does not cover the requested layer and coordinate system."
        )
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "Feature":
            raise invalid("Invalid GeoJSON feature.")
        props, geom = row.get("properties"), row.get("geometry")
        if (
            not isinstance(props, dict)
            or props.keys() != fields.keys()
            or "geometry" not in row
        ):
            raise invalid("Feature properties differ from the published schema.")
        if not all(
            valid_attribute(props[name], column) for name, column in fields.items()
        ):
            raise invalid("Feature values differ from the published schema.")
        if geom is not None and (
            not isinstance(geom, dict)
            or not isinstance(geom.get("type"), str)
            or geom["type"] not in shapes
            or not valid_geometry(geom["type"], geom.get("coordinates"))
        ):
            raise invalid("Feature geometry differs from the published geometry type.")
        key = props.get(oid)
        if type(key) is not int or key in seen or key not in expected:
            raise invalid("Feature IDs differ from the published layer.")
        seen.add(key)
    return rows


def collect(url, layer, download):
    columns = layer["fields"]
    if any(
        not isinstance(f, dict) or not isinstance(f.get("name"), str) for f in columns
    ):
        raise invalid("Invalid published field schema.")
    fields = {f["name"]: f for f in columns if f.get("type") != "esriFieldTypeGeometry"}
    geometry_type = layer.get("geometryType")
    shapes = GEOMETRIES.get(geometry_type) if isinstance(geometry_type, str) else None
    if not shapes or layer.get("hasM") or layer.get("hasZ") or layer.get("hasCurves"):
        raise invalid("Snapshot requires a supported two-dimensional feature layer.")
    query = url + "/query"
    inventory = read_json(
        query, params={"f": "json", "where": "1=1", "returnIdsOnly": "true"}
    )
    ids = inventory.get("objectIds")
    oid = layer.get("objectIdField") or next(
        (f["name"] for f in columns if f.get("type") == "esriFieldTypeOID"), None
    )
    if (
        not isinstance(oid, str)
        or oid not in fields
        or inventory.get("objectIdFieldName", oid) != oid
        or inventory.get("exceededTransferLimit", False) is not False
        or not isinstance(ids, list)
        or not 0 < len(ids) <= MAX_FEATURES
        or any(type(i) is not int for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise invalid(
            "Snapshot requires a nonempty, bounded inventory of unique published object IDs."
        )
    count = read_json(
        query, params={"f": "json", "where": "1=1", "returnCountOnly": "true"}
    ).get("count")
    if type(count) is not int or count != len(ids):
        raise invalid("Published feature count differs from the object ID inventory.")
    exported = {}
    if download:
        try:
            doc = read_json(
                download, limit=MAX_BYTES, minimum_revision=last_edit(layer)
            )
            rows = feature_rows(doc, set(ids), oid, fields, shapes)
            exported = {row["properties"][oid]: row for row in rows}
        except MigrationError:
            pass  # The service remains authoritative when the export is incomplete.
    rows = []
    remaining = MAX_BYTES
    batch = layer.get("maxRecordCount")
    size = min(100, batch) if type(batch) is int and batch > 0 else 100
    pending = deque(ids)
    while pending:
        page = [pending.popleft() for _ in range(min(size, len(pending)))]
        doc = read_json(
            query,
            limit=remaining,
            params={
                "f": "geojson",
                "objectIds": ",".join(map(str, page)),
                "outFields": "*",
                "returnGeometry": "true",
                "outSR": "4326",
            },
        )
        features = feature_rows(doc, set(page), oid, fields, shapes, service_page=True)
        if len(features) < len(page):
            if len(page) == 1:
                raise invalid(
                    "The published service could not return a requested feature."
                )
            returned = {feature["properties"][oid] for feature in features}
            pending.extendleft(key for key in reversed(page) if key not in returned)
            size = len(features) or len(page) // 2
        remaining -= len(json.dumps(features, ensure_ascii=False).encode())
        if remaining < 0:
            raise invalid("Snapshot exceeds the supported size.")
        rows.extend(features)
    # IDs, field types and HTTP dates alone cannot attest to the export's contents.
    if exported and all(
        exported[row["properties"][oid]]["properties"] == row["properties"]
        and exported[row["properties"][oid]]["geometry"] == row["geometry"]
        for row in rows
    ):
        return [exported[row["properties"][oid]] for row in rows], "download"
    return rows, "service"


def verify_asset_ids(asset, oid, ids, pmtiles):
    info = json.loads(_gdal("ogrinfo", "-ro", "-json", "-al", "-so", str(asset)))
    if len(info.get("layers", [])) != 1:
        raise invalid("Cannot identify the converted layer.")
    name = info["layers"][0]["name"]
    zoom = info.get("metadata", {}).get("", {}).get("maxzoom")
    if pmtiles and (zoom is None or not str(zoom).isdigit()):
        raise invalid("Cannot verify the maximum tile zoom.")
    options = ["-oo", f"ZOOM_LEVEL={zoom}"] if pmtiles else []
    field = '"' + oid.replace('"', '""') + '"'
    table = '"' + name.replace('"', '""') + '"'
    # Each tile can contain a piece of the same feature. Parquet has one row per ID.
    projection = f"CAST({field} AS TEXT) AS snapshot_oid, typeof({field}) AS oid_type"
    if pmtiles:
        projection = f'DISTINCT {projection}, CAST("mvt_id" AS TEXT) AS tile_oid'
    query = f"SELECT {projection} FROM {table}"
    data = json.loads(
        _gdal(
            "ogrinfo",
            "-ro",
            "-json",
            "-nomd",
            "-noextent",
            "-nocount",
            "-features",
            "-geom",
            "NO",
            *options,
            "-dialect",
            "SQLITE",
            "-sql",
            query,
            str(asset),
        )
    )
    layers = data.get("layers", [])
    features = layers[0].get("features", []) if len(layers) == 1 else []
    found = set()
    for feature in features:
        properties = feature["properties"]
        key = properties["snapshot_oid"]
        if properties["oid_type"] == "integer" and (
            not pmtiles or properties.get("tile_oid") == key
        ):
            found.add(key)
    if len(features) != len(ids) or found != {str(i) for i in ids}:
        raise invalid("Converted feature IDs differ from the published inventory.")


OGR_TYPES = {
    "esriFieldTypeOID": "Integer64",
    "esriFieldTypeBigInteger": "Integer64",
    "esriFieldTypeSmallInteger": "Integer",
    "esriFieldTypeInteger": "Integer",
    "esriFieldTypeDouble": "Real",
    "esriFieldTypeSingle": "Real",
    "esriFieldTypeString": "String",
    "esriFieldTypeGlobalID": "String",
    "esriFieldTypeGUID": "String",
}


def content_snapshot_command(
    layer_url: str = typer.Argument(
        ..., help="Published FeatureServer or MapServer layer URL."
    ),
    output: Path = typer.Option(
        ..., "--output", help="New directory for the asset and metadata.json."
    ),
    format_name: str = typer.Option(..., "--format", help="geoparquet or pmtiles"),
    download_url: str | None = typer.Option(
        None, "--download-url", help="Publisher's GeoJSON download for this layer."
    ),
) -> None:
    """Create a vector snapshot and preserve its published metadata alongside it."""
    suffix = {"geoparquet": ".parquet", "pmtiles": ".pmtiles"}.get(format_name)
    if not suffix or output.exists() or output.is_symlink():
        raise typer.BadParameter(
            "Select geoparquet or pmtiles and a new output directory."
        )
    url = _safe_url(layer_url)
    if download_url:
        download_url = _safe_url(download_url, protect_transport=True)
    service, layer = published_layer(url)
    rows, transport = collect(
        url, layer, download_url or advertised_download(url, layer)
    )
    if format_name == "pmtiles":
        for row in rows:
            geometry = row["geometry"]
            if geometry is None:
                raise invalid(
                    "PMTiles cannot represent null geometry. Select GeoParquet to preserve every row."
                )
            if not within_tile_latitudes(geometry["coordinates"]):
                raise invalid(
                    "Geometry exceeds the Web Mercator latitude limit. Select GeoParquet to preserve polar coordinates."
                )
    revision = last_edit(layer)
    if revision is not None:
        current = read_json(url, params={"f": "json"})
        if last_edit(current) != revision:
            raise invalid(
                "The published layer changed during collection. Retry the snapshot."
            )
    metadata = {"source": url, "dataSource": transport, **description(service, layer)}
    # Stage both files before claiming the output name. Never replace an existing directory.
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as directory:
            tmp = Path(directory)
            geojson = tmp / "features.geojson"
            columns = layer["fields"]
            oid = layer.get("objectIdField") or next(
                f["name"] for f in columns if f.get("type") == "esriFieldTypeOID"
            )
            ids = {row["properties"][oid] for row in rows}
            rows = [
                {
                    "type": "Feature",
                    "id": row["properties"][oid],
                    "properties": row["properties"],
                    "geometry": row["geometry"],
                }
                for row in rows
            ]
            schema = tmp / "schema.json"
            schema.write_text(
                json.dumps(
                    {
                        "layers": [
                            {
                                "name": "features",
                                "fields": [
                                    {"name": f["name"], "type": OGR_TYPES[f["type"]]}
                                    for f in columns
                                    if f.get("type") in OGR_TYPES
                                ],
                            }
                        ]
                    }
                )
            )
            geojson.write_text(
                json.dumps({"type": "FeatureCollection", "features": rows})
            )
            asset = tmp / ("features" + suffix)
            convert_dataset(geojson, asset, format_name, input_schema=schema)
            verify_asset_ids(asset, oid, ids, format_name == "pmtiles")
            sidecar = tmp / "metadata.json"
            sidecar.write_text(
                json.dumps(metadata, indent=2, ensure_ascii=False) + "\n"
            )
            output.mkdir(mode=0o700)
            installed = []
            try:
                for path in (asset, sidecar):
                    dest = output / path.name
                    os.link(path, dest)
                    installed.append(dest)
            except BaseException:
                for dest in installed:
                    dest.unlink()
                output.rmdir()
                raise
    except OSError as exc:
        raise invalid("Could not install the snapshot in a new directory.") from exc
    typer.echo(
        json.dumps(
            {
                "output": str(output),
                "format": format_name,
                "dataSource": transport,
                "features": len(rows),
            }
        )
    )
