"""Read a classic Map Tour's literal configuration and preview an ordered stop export."""

from __future__ import annotations

import html
import json
import math
import re
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from string import Template

import typer

from .app_plan import ITEM
from .runs.orchestration import write_new_artifact


class _Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inline = False
        self.scripts = []
        self.inert = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"template", "noscript"}:
            self.inert += 1
        elif tag == "script":
            attr = dict(attrs)
            mime = (attr.get("type") or "").strip().lower()
            self.inline = (
                not self.inert
                and "src" not in attr
                and "nomodule" not in attr
                and mime
                in (
                    "",
                    "text/javascript",
                    "application/javascript",
                    "text/ecmascript",
                    "application/ecmascript",
                    "module",
                )
            )
            self.module = mime == "module"

    def handle_endtag(self, tag):
        if tag in {"template", "noscript"}:
            self.inert = max(0, self.inert - 1)
        elif tag == "script":
            self.inline = False

    def handle_data(self, data):
        if self.inline:
            self.scripts.append((self.module, data))


# Keep quoted strings as single tokens so a loader mentioned in prose or a comment
# cannot identify a template. Only the actual options object is parsed as literals.
_JS_TOKEN = re.compile(
    r"""//[^\r\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|[\w$]+|\S""",
    re.S,
)


def tour_options(page: str) -> dict | None:
    """Accept the classic template's literal options block without running page code."""
    parser = _Scripts()
    try:
        parser.feed(page)
        parser.close()
    except (AssertionError, ValueError):
        return None
    blocks = []
    loader = False
    for module, script in parser.scripts:
        tokens = [
            t for t in _JS_TOKEN.findall(script) if not t.startswith(("//", "/*"))
        ]
        if not module:
            depth = 0
            for i, token in enumerate(tokens):
                if (
                    token == "loadJS"
                    and not depth
                    and (i == 0 or tokens[i - 1] == ";")
                    and tokens[i + 1 : i + 4]
                    in (
                        ["(", "'app/maptour-config.js'", ")"],
                        ["(", '"app/maptour-config.js"', ")"],
                    )
                    and (len(tokens) == i + 4 or tokens[i + 4] == ";")
                ):
                    loader = True
                if token in ("{", "(", "["):
                    depth += 1
                elif token in ("}", ")", "]"):
                    depth -= 1
        match = re.fullmatch(
            r"(?:var )?configOptions = \{ (.*?) \} ?;?", " ".join(tokens), re.S
        )
        if match and not module:
            blocks.append(match[1])
        elif re.search(r"\bconfigOptions\b", script):
            return None
    if not loader or len(blocks) != 1:
        return None
    # Use the JSON decoder for each literal. Unknown expressions, duplicate
    # fields and nested settings must go through source review.
    decoder = json.JSONDecoder()
    options: dict = {}
    rest = blocks[0].strip()
    while rest:
        key = re.match(r"([A-Za-z_]\w*)\s*:\s*", rest)
        if not key or key[1] in options:
            return None
        try:
            value, end = decoder.raw_decode(rest[key.end() :])
        except ValueError:
            return None
        options[key[1]] = value
        rest = rest[key.end() + end :].lstrip()
        if rest and not rest.startswith(","):
            return None
        rest = rest[1:].strip()
    for item_key in ("appid", "webmap"):
        item = options.get(item_key, "")
        if not isinstance(item, str) or (item and not ITEM.fullmatch(item)):
            return None
    return options if options.get("appid") or options.get("webmap") else None


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, text):
        self.parts.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "div", "li"}:
            self.parts.append(" ")


def _text(value):
    if not isinstance(value, str):
        raise ValueError
    parser = _PlainText()
    try:
        parser.feed(value)
        parser.close()
    except AssertionError as exc:
        raise ValueError("Malformed caption markup.") from exc
    return "".join(parser.parts).strip()


def _stops(points, intro, name_field, caption_field, *, embedded=False):
    wkid = points["spatialReference"]["wkid"]
    mercator_ids = (3857, 102100, 102113)
    projected = embedded and wkid in mercator_ids
    if (
        points["geometryType"] != "esriGeometryPoint"
        or (wkid != 4326 and not projected)
        or points.get("exceededTransferLimit")
    ):
        raise ValueError
    oid = points["objectIdFieldName"]
    seen = set()
    stops = []
    for i, feature in enumerate(points["features"]):
        attrs = feature["attributes"]
        ident = attrs[oid]
        if type(ident) is not int or ident in seen:
            raise ValueError
        seen.add(ident)
        title = _text(attrs[name_field])
        if not title:
            raise ValueError
        coordinates = ""
        if not (i == 0 and intro):
            geom = feature["geometry"]
            x, y = geom["x"], geom["y"]
            local_wkid = geom.get("spatialReference", {"wkid": wkid}).get("wkid")
            if not all(type(n) in (float, int) for n in (x, y)):
                raise ValueError
            if projected:
                if local_wkid not in mercator_ids or not all(
                    -20037509 <= n <= 20037509 for n in (x, y)
                ):
                    raise ValueError
                x = math.degrees(x / 6378137)
                y = math.degrees(math.atan(math.sinh(y / 6378137)))
            elif local_wkid != 4326:
                raise ValueError
            if not (-180 <= x <= 180 and -90 <= y <= 90):
                raise ValueError
            coordinates = ", ".join(
                str(int(n)) if n == int(n) else str(n) for n in (y, x)
            )
        caption = attrs[caption_field]
        stops.append(
            [str(ident), title, _text("" if caption is None else caption), coordinates]
        )
    if len(stops) <= int(intro):
        raise ValueError
    return stops


def _boundary_polygons(path):
    if path is None:
        return []
    boundaries = []
    for feature in json.loads(path.read_bytes())["features"]:
        geometry = feature["geometry"]
        if geometry["type"] == "Polygon":
            polygons = [geometry["coordinates"]]
        elif geometry["type"] == "MultiPolygon":
            polygons = geometry["coordinates"]
        else:
            raise ValueError
        for polygon in polygons:
            for ring in polygon:
                if len(ring) < 4 or ring[0] != ring[-1]:
                    raise ValueError
                for x, y, *_ in ring:
                    if not (-180 <= x <= 180 and -90 <= y <= 90):
                        raise ValueError
            boundaries.append(polygon)
    return boundaries


def _map_drawing(stops, polygons):
    positions = []
    for index, (_, title, _, location) in enumerate(stops):
        if location:
            y, x = map(float, location.split(", "))
            positions.append((index, title, x, y))
    coords = [(x, y) for _, _, x, y in positions]
    coords.extend(
        (p[0], p[1]) for polygon in polygons for ring in polygon for p in ring
    )
    west, east = min(p[0] for p in coords), max(p[0] for p in coords)
    south, north = min(p[1] for p in coords), max(p[1] for p in coords)
    lon_scale = max(0.01, math.cos(math.radians((north + south) / 2)))
    scale = min(
        850 / max(0.01, (east - west) * lon_scale), 440 / max(0.01, north - south)
    )

    def project(x, y):
        return 480 + (x - (west + east) / 2) * lon_scale * scale, 260 - (
            y - (north + south) / 2
        ) * scale

    shapes = []
    for polygon in polygons:
        paths = []
        for ring in polygon:
            points = " ".join("%.2f,%.2f" % project(p[0], p[1]) for p in ring)
            paths.append(f"M{points}Z")
        shapes.append(f'<path d="{" ".join(paths)}" fill-rule="evenodd"/>')
    markers = []
    for number, (index, title, x, y) in enumerate(positions, start=1):
        cx, cy = project(x, y)
        label = html.escape(title)
        markers.append(
            f'<g class="stop" data-index="{index}" data-x="{cx:.2f}" data-y="{cy:.2f}" transform="translate({cx:.2f} {cy:.2f})">'
            f'<title>{label}</title><circle r="11"/><text y="4">{number}</text></g>'
        )
    return "".join(shapes), "".join(markers)


def tour_preview_command(
    page: Path = typer.Argument(..., exists=True, dir_okay=False),
    web_map: Path = typer.Option(..., "--web-map", exists=True, dir_okay=False),
    web_map_id: str = typer.Option(..., "--web-map-id"),
    layer_id: str = typer.Option(
        ..., "--layer-id", help="Web Map layer ID for the stop export."
    ),
    name_field: str = typer.Option(
        "Name", "--name-field", help="Published stop title field."
    ),
    caption_field: str = typer.Option(
        "description", "--caption-field", help="Published stop caption field."
    ),
    points: Path = typer.Option(
        ...,
        "--points",
        exists=True,
        dir_okay=False,
        help="Ordered, complete WGS84 EsriJSON point export.",
    ),
    synthetic_stops: bool = typer.Option(
        False,
        "--synthetic-stops",
        help="Label this rehearsal as using synthetic stop records.",
    ),
    boundaries: Path | None = typer.Option(
        None,
        "--boundaries",
        exists=True,
        dir_okay=False,
        help="Local WGS84 GeoJSON polygon boundaries for the offline map.",
    ),
    attribution: str = typer.Option(
        "", "--attribution", help="Visible source credit for the map and stops."
    ),
    output: Path = typer.Option(..., "--output"),
) -> None:
    """Build a standalone offline map and navigation preview for a classic Esri Map Tour."""
    try:
        options = tour_options(page.read_text(encoding="utf-8-sig"))
        if (
            not options
            or options.get("appid")
            or options["webmap"].lower() != web_map_id.lower()
        ):
            raise ValueError
        intro = options["firstRecordAsIntro"]
        if (
            type(intro) is not bool
            or not isinstance(options.get("title"), str)
            or not options["title"].strip()
        ):
            raise ValueError
        document = json.loads(web_map.read_bytes())
        layers = [
            layer for layer in document["operationalLayers"] if layer["id"] == layer_id
        ]
        if len(layers) != 1:
            raise ValueError
        layer = layers[0]
        if layer.get("layerType") != "ArcGISFeatureLayer" or options.get(
            "sourceLayerTitle"
        ) not in ("", None, layer.get("title")):
            raise ValueError
        source = layer
        geometries = [
            layer.get("geometryType"),
            layer.get("layerDefinition", {}).get("geometryType"),
        ]
        if "featureCollection" in layer:
            children = layer["featureCollection"]["layers"]
            if len(children) != 1:
                raise ValueError
            source = children[0]
            geometries.extend(
                [
                    source.get("featureSet", {}).get("geometryType"),
                    source["layerDefinition"]["geometryType"],
                ]
            )
        if any(kind is not None and kind != "esriGeometryPoint" for kind in geometries):
            raise ValueError
        declared = source.get("layerDefinition", {}).get("fields")
        fields = (
            {f["name"] for f in declared}
            if declared is not None
            else {f["fieldName"] for f in source["popupInfo"]["fieldInfos"]}
        )
        if name_field == caption_field or not {name_field, caption_field} <= fields:
            raise ValueError
        export = json.loads(points.read_bytes())
        stops = _stops(export, intro, name_field, caption_field)
        if "featureCollection" in layer and not synthetic_stops:
            definition = source["layerDefinition"]
            feature_set = source["featureSet"]
            embedded = {
                "geometryType": definition["geometryType"],
                "spatialReference": definition.get("extent", {}).get(
                    "spatialReference"
                ),
                **feature_set,
                "objectIdFieldName": definition["objectIdField"],
            }
            expected = _stops(embedded, intro, name_field, caption_field, embedded=True)
            if export["objectIdFieldName"] != embedded["objectIdFieldName"] or len(
                stops
            ) != len(expected):
                raise ValueError
            for actual, original in zip(stops, expected):
                if actual[:3] != original[:3] or bool(actual[3]) != bool(original[3]):
                    raise ValueError
                if actual[3] and any(
                    abs(float(a) - float(b)) > 1e-9
                    for a, b in zip(actual[3].split(","), original[3].split(","))
                ):
                    raise ValueError
        shapes, markers = _map_drawing(stops, _boundary_polygons(boundaries))
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        UnicodeError,
    ) as exc:
        raise typer.BadParameter(
            "Supply a literal web-map tour, its matching Web Map and a complete ordered "
            "WGS84 stop export with unique object IDs and matching title and caption fields."
        ) from exc
    title = html.escape(options["title"])
    provenance = (
        "Synthetic stop rehearsal"
        if synthetic_stops
        else "Operator-supplied stop export"
    )
    records = json.dumps(stops, ensure_ascii=True).replace("<", r"\u003c")
    template = (
        files("honua_migrate").joinpath("map_tour.html").read_text(encoding="utf-8")
    )
    page_body = Template(template).substitute(
        title=title,
        provenance=provenance,
        records=records,
        shapes=shapes,
        markers=markers,
        attribution=html.escape(attribution),
    )
    write_new_artifact(output, page_body)
    typer.echo(f"Navigation preview created with {len(stops)} records.")
