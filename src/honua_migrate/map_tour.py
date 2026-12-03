"""Read a classic Map Tour's literal configuration and preview an ordered stop export."""

from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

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


def _stops(points, intro, name_field, caption_field):
    if (
        points["geometryType"] != "esriGeometryPoint"
        or points["spatialReference"].get("wkid") != 4326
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
            if (
                geom.get("spatialReference", {"wkid": 4326}).get("wkid") != 4326
                or not all(type(n) in (float, int) for n in (x, y))
                or not (-180 <= x <= 180 and -90 <= y <= 90)
            ):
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
    output: Path = typer.Option(..., "--output"),
) -> None:
    """Build a local, text-only navigation preview for a classic Esri Map Tour."""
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
            if export["objectIdFieldName"] != embedded[
                "objectIdFieldName"
            ] or stops != _stops(embedded, intro, name_field, caption_field):
                raise ValueError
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
    page_body = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<main><h1>{title}</h1><p>{provenance}</p><label>Tour stops <select id="stops"></select></label>
<article aria-live="polite"><h2></h2><p id="description"></p><p id="location"></p></article>
<button id="previous">Previous</button> <button id="next">Next</button></main>
<script type="application/json" id="records">{records}</script>
<script>
const rows = JSON.parse(document.getElementById("records").textContent);
const select = document.getElementById("stops");
const previous = document.getElementById("previous");
const next = document.getElementById("next");
for (const [id, name] of rows) select.add(new Option(name, id));
function show(index) {{
  const [,name,description,location] = rows[index];
  select.selectedIndex = index;
  document.querySelector("h2").textContent = name;
  document.getElementById("description").textContent = description;
  document.getElementById("location").textContent = location || "Introduction";
  previous.disabled = index === 0;
  next.disabled = index === rows.length - 1;
}}
select.onchange = () => show(select.selectedIndex);
previous.onclick = () => show(select.selectedIndex - 1);
next.onclick = () => show(select.selectedIndex + 1);
show(0);
</script></html>"""
    write_new_artifact(output, page_body)
    typer.echo(f"Navigation preview created with {len(stops)} records.")
