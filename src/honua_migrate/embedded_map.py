"""Materialize a Portal Embed viewer from its public, declarative Web Map."""

import html
import json
import math
import re
from urllib.parse import parse_qs, urlsplit

from .published_metadata import read_json

_OPTIONS = set(
    "webmap extent home zoom previewImage scale search searchextent legend disable_scroll theme".split()
)


def embed_item(url):
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    ids = query.get("webmap", [])
    if (
        parts.scheme == "https"
        and re.fullmatch(
            r"(?:www\.arcgis\.com|[a-z0-9-]+\.maps\.arcgis\.com)", parts.netloc, re.I
        )
        and parts.path.lower() == "/apps/embed/index.html"
        and not parts.fragment
        and len(ids) == 1
        and re.fullmatch("[a-fA-F0-9]{32}", ids[0])
    ):
        return f"https://{parts.netloc}/sharing/rest/content/items/{ids[0].lower()}"
    return None


def rgba(value):
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(type(channel) is int and 0 <= channel <= 255 for channel in value)
    )


def overlay(layer):
    if not isinstance(layer, dict) or layer.get("layerType") != "ArcGISFeatureLayer":
        raise ValueError
    source = layer["url"].rstrip("/")
    if not re.fullmatch(r"https://[^\s?#@]+/FeatureServer/\d+", source, re.I):
        raise ValueError
    definition = layer.get("layerDefinition", {})
    drawing = definition["drawingInfo"]
    renderer = drawing["renderer"]
    symbol = renderer["symbol"]
    outline = symbol["outline"]
    if (
        renderer["type"] != "simple"
        or symbol.get("type") != "esriSMS"
        or symbol.get("style") != "esriSMSCircle"
        or outline.get("type") != "esriSLS"
        or outline.get("style") != "esriSLSSolid"
        or any(symbol.get(k) for k in ("xoffset", "yoffset"))
        or renderer.get("visualVariables")
        or any(
            layer.get(k)
            for k in ("featureEffect", "featureReduction", "minScale", "maxScale")
        )
        or layer.get("opacity", 1) != 1
        or type(layer.get("visibility", True)) is not bool
        or not all(rgba(c) for c in (symbol["color"], outline["color"]))
        or not all(
            type(v) in (int, float) and math.isfinite(v) and v >= 0
            for v in (symbol["size"], outline["width"])
        )
    ):
        raise ValueError
    popup = layer["popupInfo"]
    elements = popup.get("popupElements", [])
    if (
        popup.get("description")
        or popup.get("mediaInfos")
        or popup.get("expressionInfos")
        or popup.get("showAttachments")
        or layer.get("disablePopup")
        or (
            elements
            and (
                len(elements) != 1
                or elements[0].get("type") != "fields"
                or elements[0].get("title")
                or elements[0].get("description")
            )
        )
    ):
        raise ValueError
    fields = (elements[0] if elements else popup)["fieldInfos"]
    visible = [f for f in fields if f.get("visible", True)]
    if (
        not all(isinstance(v, str) and v for v in (layer["title"], popup["title"]))
        or not isinstance(definition.get("definitionExpression", ""), str)
        or any(f.get("format") or not isinstance(f["fieldName"], str) for f in visible)
    ):
        raise ValueError
    return {
        "title": layer["title"],
        "source": source,
        "where": definition.get("definitionExpression") or "1=1",
        "visible": layer.get("visibility", True),
        "popup": popup["title"],
        "fields": [[f["fieldName"], f.get("label") or f["fieldName"]] for f in visible],
        "size": symbol["size"],
        "fill": symbol["color"],
        "stroke": outline["color"],
        "width": outline["width"],
    }


def materialize_embed(url, item, root):
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    if (
        set(query) - _OPTIONS
        or any(len(values) != 1 for values in query.values())
        or any(
            query[k][0].lower() not in {"true", "false"}
            for k in query.keys() - {"webmap", "extent", "theme"}
        )
        or query.get("theme", ["light"])[0] not in {"light", "dark"}
    ):
        return False
    data = read_json(item + "/data", params={"f": "json"})
    meta = read_json(item, params={"f": "json"})
    try:
        if meta.get("type") != "Web Map" or not isinstance(meta.get("title"), str):
            return False
        layers = [overlay(layer) for layer in data["operationalLayers"]]
        if not layers or len({layer["title"] for layer in layers}) != len(layers):
            return False
        extent = (
            list(map(float, query["extent"][0].split(",")))
            if "extent" in query
            else [*meta["extent"][0], *meta["extent"][1]]
        )
        west, south, east, north = extent
        if not (
            all(math.isfinite(x) for x in extent)
            and -180 <= west < east <= 180
            and -90 < south < north < 90
        ):
            return False
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        # Keep the import plan available for unsupported viewers.
        return False
    config = {
        "title": meta["title"],
        "layers": layers,
        "extent": extent,
        "credit": meta.get("accessInformation") or "",
        "zoom": query.get("zoom", ["true"])[0].lower() == "true",
        "home": query.get("home", ["false"])[0].lower() == "true",
        "scroll": query.get("disable_scroll", ["false"])[0].lower() != "true",
        "legend": query.get("legend", ["false"])[0].lower() == "true",
    }
    payload = json.dumps(config, sort_keys=True, allow_nan=False).replace(
        "<", r"\u003c"
    )
    (root / "index.html").write_text(
        '<!doctype html><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>'
        + html.escape(meta["title"])
        + "</title><style>html,body,iframe{margin:0;width:100%;height:100%;border:0;display:block}</style>"
        '<iframe title="Source map" src="'
        + html.escape(url, quote=True)
        + '"></iframe>\n'
        '<script type="application/json" id="honua-embed-map">'
        + payload
        + "</script>\n"
    )
    return True
