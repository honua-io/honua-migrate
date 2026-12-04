"""Materialize supported Portal viewers from their public map and layer metadata."""

import html
import json
import math
import re
from urllib.parse import parse_qs, unquote, urlsplit

from .contracts import MigrationError
from .published_metadata import read_json
from .services.geoservices_rest import _safe_url
from .viewer_popup import popup_content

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


def point_label(layer, drawing, fields):
    """Read one above-center plain string label. Other authored behavior needs review."""
    enabled = layer.get("showLabels")
    classes = drawing.get("labelingInfo")
    if "showLabels" in layer and type(enabled) is not bool:
        raise ValueError
    if enabled is False or not classes:
        return {}
    if enabled is not True or not fields or len(classes) != 1:
        raise ValueError
    label = classes[0]
    if (set(label) - {"labelExpression", "labelExpressionInfo", "labelPlacement", "minScale",
                      "maxScale", "repeatLabel", "symbol"}
            or label.get("labelPlacement") != "esriServerPointLabelPlacementAboveCenter"):
        raise ValueError
    if "labelExpressionInfo" in label:
        expression = label["labelExpressionInfo"]["expression"]
        match = re.fullmatch(r"""\$feature(?:\.([A-Za-z_]\w*)|\["([A-Za-z_]\w*)"\]|\['([A-Za-z_]\w*)'\])""", expression)
    else:
        match = re.fullmatch(r"\[([A-Za-z_]\w*)\]", label["labelExpression"])
    if not match:
        raise ValueError
    field = next(name for name in match.groups() if name)
    if fields.get(field, {}).get("type") != "esriFieldTypeString":
        raise ValueError
    symbol = label["symbol"]
    font = symbol["font"]
    if (symbol.get("type") != "esriTS"
            or set(symbol) - {"type", "font", "color", "haloColor", "haloSize", "angle",
                              "xoffset", "yoffset", "verticalAlignment", "horizontalAlignment",
                              "rotated", "kerning", "text"}
            or any(symbol.get(k) for k in ("angle", "rotated", "text"))
            or symbol.get("verticalAlignment", "baseline") != "baseline"
            or symbol.get("horizontalAlignment", "center") != "center"
            or symbol.get("kerning", True) is not True
            or set(font) - {"family", "size", "weight", "style", "decoration"}
            or font.get("style", "normal") != "normal" or font.get("decoration", "none") != "none"
            or font.get("weight", "normal") not in ("normal", "bold")
            or not re.fullmatch(r"[A-Za-z][ A-Za-z0-9-]{0,63}", font["family"])):
        raise ValueError
    scales = [label.get("minScale", 0), label.get("maxScale", 0)]
    halo_size = symbol.get("haloSize", 0)
    halo = symbol.get("haloColor", [0, 0, 0, 0])
    offsets = [symbol.get("xoffset", 0), symbol.get("yoffset", 0)]
    if (not all(type(v) in (int, float) and math.isfinite(v) for v in [*scales, *offsets, halo_size, font["size"]])
            or min(*scales, halo_size) < 0 or font["size"] <= 0 or (scales[0] and scales[1] > scales[0])
            or not rgba(symbol["color"]) or not rgba(halo)):
        raise ValueError
    return {"label": {"field": field, "family": font["family"], "size": font["size"],
                      "weight": font.get("weight", "normal"), "color": symbol["color"],
                      "haloSize": halo_size, "haloColor": halo, "offset": offsets,
                      "minScale": scales[0], "maxScale": scales[1]}}


def overlay(layer, field_schema=None):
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
    if (
        popup.get("mediaInfos")
        or popup.get("expressionInfos")
        or popup.get("showAttachments")
        or layer.get("disablePopup")
        or not all(isinstance(v, str) and v for v in (layer["title"], popup["title"]))
        or not isinstance(definition.get("definitionExpression", ""), str)
    ):
        raise ValueError
    return {
        "title": layer["title"],
        "source": source,
        "where": definition.get("definitionExpression") or "1=1",
        "visible": layer.get("visibility", True),
        "popup": popup["title"],
        **popup_content(popup, field_schema or {}),
        **point_label(layer, drawing, field_schema),
        "size": symbol["size"],
        "fill": symbol["color"],
        "stroke": outline["color"],
        "width": outline["width"],
    }


def _embed_view(query, data, meta):
    if "extent" in query:
        extent = list(map(float, query["extent"][0].split(",")))
    elif "viewpoint" in data.get("initialState", {}):
        viewpoint = data["initialState"]["viewpoint"]
        if viewpoint.get("rotation", 0) != 0 or "camera" in viewpoint:
            raise ValueError
        geometry = viewpoint["targetGeometry"]
        reference = geometry.get("spatialReference") or data["spatialReference"]
        wkid = reference.get("latestWkid") or reference.get("wkid")
        extent = _geographic_extent([geometry[k] for k in ("xmin", "ymin", "xmax", "ymax")], wkid)
        scale = viewpoint.get("scale", 0)
        if type(scale) not in (int, float) or not math.isfinite(scale) or scale < 0:
            raise ValueError
        if scale:
            map_reference = data.get("spatialReference", reference)
            mercator = (3857, 102100, 102113, 900913)
            if wkid not in mercator or (map_reference.get("latestWkid") or map_reference.get("wkid")) not in mercator:
                raise ValueError
            # A web map applies its scale after centering the target geometry.
            # The generated viewer supports the standard Web Mercator zooms 0–22.
            if not 591657527.591555 / 2**22 <= scale <= 591657527.591555:
                raise ValueError
            return {"extent": extent, "openingScale": scale}
        return {"extent": extent}
    else:
        (west, south), (east, north) = meta["extent"]
        extent = [west, south, east, north]
    west, south, east, north = extent
    if not (
        all(math.isfinite(v) for v in extent)
        and -180 <= west < east <= 180
        and -90 < south < north < 90
    ):
        raise ValueError
    return {"extent": extent}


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
        view = _embed_view(query, data, meta)
        basemap = viewer_basemap_layers(data)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        # Keep the import plan available for unsupported viewers.
        return False
    config = {
        "title": meta["title"],
        "layers": layers,
        **view,
        "credit": meta.get("accessInformation") or "",
        "zoom": query.get("zoom", ["true"])[0].lower() == "true",
        "home": query.get("home", ["false"])[0].lower() == "true",
        "scroll": query.get("disable_scroll", ["false"])[0].lower() != "true",
        "legend": query.get("legend", ["false"])[0].lower() == "true",
    }
    if basemap is None:
        config["unsupportedBasemap"] = True
    elif basemap:
        config["basemapLayers"] = basemap
    write_viewer(root, url, config)
    return True


def _geographic_extent(values, wkid):
    if len(values) != 4 or any(
        type(v) not in (int, float) or not math.isfinite(v) for v in values
    ):
        raise ValueError
    west, south, east, north = values
    if wkid in (3857, 102100, 102113, 900913):
        if max(map(abs, values)) > 20037508.35:
            raise ValueError
        west, east = [math.degrees(v / 6378137) for v in (west, east)]
        south, north = [
            math.degrees(math.atan(math.sinh(v / 6378137))) for v in (south, north)
        ]
    elif wkid != 4326:
        raise ValueError
    if not (-180 <= west < east <= 180 and -85.05113 <= south < north <= 85.05113):
        raise ValueError
    return [west, south, east, north]


def _layer_extent(leaf):
    extent = leaf["extent"]
    sr = extent.get("spatialReference") or leaf["spatialReference"]
    return _geographic_extent(
        [extent[k] for k in ("xmin", "ymin", "xmax", "ymax")],
        sr.get("latestWkid") or sr.get("wkid"),
    )


def _viewer_extent(item, bounds, holds):
    item_extent = item.get("extent")
    if item_extent:
        try:
            (west, south), (east, north) = item_extent
            wkid = item.get("spatialReference")
            if isinstance(wkid, dict):
                wkid = wkid.get("latestWkid") or wkid.get("wkid")
            if isinstance(wkid, str) and re.fullmatch(r"[0-9]{1,8}", wkid):
                wkid = int(wkid)
            for candidate in (4326, wkid):
                try:
                    return _geographic_extent([west, south, east, north], candidate)
                except ValueError:
                    continue
        except (TypeError, ValueError):
            pass
    holds.add(
        "Review the initial view. The published layer extent replaces an unusable Portal item extent."
    )
    return bounds


def viewer_basemap_layers(document):
    """Keep only basemaps the native viewer can render completely, in publisher order."""
    basemap = document.get("baseMap", {})
    if not isinstance(basemap, dict) or set(basemap) - {"baseMapLayers", "title"}:
        return None
    entries = basemap.get("baseMapLayers", [])
    if not isinstance(entries, list):
        return None
    layers = []
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        vector = entry.get("layerType") == "VectorTileLayer"
        if not vector and entry.get("layerType") != "ArcGISTiledMapServiceLayer":
            return None
        behavior = {"minScale", "maxScale", "opacity", "visibility", "isReference"}
        endpoints = {"url": "/vectortileserver" if vector else "/mapserver"}
        if vector:
            endpoints["styleUrl"] = ".json"
        if set(entry) - behavior - endpoints.keys() - {"id", "itemId", "layerType", "title"}:
            return None
        layer = {}
        for key, suffix in endpoints.items():
            if vector and key == "url" and key not in entry:
                continue  # The style may declare its own VectorTileServer.
            if not isinstance(entry.get(key), str):
                return None
            try:
                url = _safe_url(entry[key], protect_transport=True)
            except (MigrationError, ValueError):
                return None
            if not url.startswith("https://") or not url.lower().endswith(suffix) or ";" in unquote(urlsplit(url).path):
                return None
            layer[key] = url
        for key in ("minScale", "maxScale", "opacity"):
            number = entry.get(key, 0)
            if type(number) not in (int, float) or not math.isfinite(number) or number < 0:
                return None
        if entry.get("opacity", 1) > 1 or any(
            type(entry.get(key, False)) is not bool for key in ("visibility", "isReference")
        ):
            return None
        layers.append({**layer, **{key: entry[key] for key in behavior if key in entry}})
    return layers


def materialize_layer_viewer(url, source, item, data, leaf, root):
    """Return review holds for a supported single-layer Map Viewer, or leave the checkout empty."""
    holds = set()
    try:
        if (
            leaf["type"] != "Feature Layer"
            or leaf["geometryType"] != "esriGeometryPoint"
        ):
            return None
        saved_map = item.get("type") == "Web Map"
        basemap = viewer_basemap_layers(data) if saved_map else []
        if saved_map:
            if (
                set(data) - {"operationalLayers", "initialState", "spatialReference", "version", "authoringApp", "authoringAppVersion", "baseMap"}
                or set(data.get("initialState", {})) - {"viewpoint"}
                or basemap is None
                or len(data["operationalLayers"]) != 1
            ):
                return None
            layer = data["operationalLayers"][0]
            if (
                set(layer) - {"id", "layerType", "url", "title", "layerDefinition", "popupInfo", "visibility", "minScale", "maxScale", "opacity", "showLabels"}
                or layer["layerType"] != "ArcGISFeatureLayer"
                or layer["url"].rstrip("/") != source
                or layer.get("opacity", 1) != 1
            ):
                return None
        else:
            if set(data) != {"layers"} or len(data["layers"]) != 1:
                return None
            layer = data["layers"][0]
            if set(layer) - {"id", "layerDefinition", "popupInfo", "title"} or layer[
                "id"
            ] != int(source.rsplit("/", 1)[1]):
                return None
        definition = layer.get("layerDefinition", {})
        if set(definition) - {
            "drawingInfo",
            "defaultVisibility",
            "definitionExpression",
            "minScale",
            "maxScale",
        }:
            return None
        drawing = definition.get("drawingInfo", leaf.get("drawingInfo"))
        renderer = drawing["renderer"]
        if (
            drawing.get("transparency")
            or leaf.get("timeInfo")
            or renderer["type"] != "simple"
            or renderer.get("visualVariables")
            or renderer.get("rotationExpression")
        ):
            return None
        if renderer["symbol"]["type"] == "esriPMS":
            # The source may only license the data. Never embed publisher artwork.
            drawing = {
                **drawing,
                "renderer": {
                    "type": "simple",
                    "symbol": {
                        "type": "esriSMS",
                        "style": "esriSMSCircle",
                        "size": 9,
                        "color": [42, 106, 148, 255],
                        "outline": {
                            "type": "esriSLS",
                            "style": "esriSLSSolid",
                            "width": 1,
                            "color": [16, 46, 66, 255],
                        },
                    },
                }
            }
            holds.add(
                "Review the point symbol. The viewer uses a circle in place of publisher artwork."
            )
        fields = {field["name"]: field for field in leaf["fields"]}
        popup = dict(layer["popupInfo"])
        if popup.get("showAttachments") and leaf.get("hasAttachments") is not False:
            return None
        popup.pop("showAttachments", None)
        description_field = None
        if popup.get("description") and not popup.get("popupElements"):
            match = re.fullmatch(r"\{([A-Za-z_][\w]*)\}", popup["description"])
            if (
                not match
                or fields.get(match[1], {}).get("type") != "esriFieldTypeString"
            ):
                return None
            description_field = match[1]
            popup.update(description="", fieldInfos=[])
        if any(
            fields.get(k, {}).get("type") != "esriFieldTypeString"
            for k in re.findall(r"\{([^{}]+)\}", popup["title"])
        ):
            return None
        predicates = [
            v
            for v in (
                leaf.get("definitionExpression"),
                definition.get("definitionExpression"),
            )
            if v
        ]
        spec = overlay(
            {
                "layerType": "ArcGISFeatureLayer",
                "url": source,
                "title": layer.get("title") or leaf["name"],
                "popupInfo": popup,
                **({"showLabels": layer["showLabels"]} if "showLabels" in layer else {}),
                "visibility": layer.get(
                    "visibility", definition.get("defaultVisibility", leaf.get("defaultVisibility", True))
                ),
                "layerDefinition": {
                    "drawingInfo": drawing,
                    "definitionExpression": " AND ".join(f"({v})" for v in predicates),
                },
            },
            fields,
        )
        # Raw gRPC values do not express subtype domains or the viewer's date formatting.
        referenced = {k for k, _ in spec["fields"]} | set(re.findall(r"\{([^{}]+)\}", popup["title"]))
        if "label" in spec:
            referenced.add(spec["label"]["field"])
            holds.add("Check label placement where nearby point labels overlap in the source map.")
        if description_field:
            referenced.add(description_field)
        subtype_domains = {k for subtype in leaf.get("types") or [] for k in subtype.get("domains") or {}}
        if any(
            k not in fields or fields[k].get("domain") or k in subtype_domains
            or k == leaf.get("typeIdField")
            or fields[k]["type"] in {"esriFieldTypeDate", "esriFieldTypeDateOnly", "esriFieldTypeTimeOnly", "esriFieldTypeTimestampOffset"}
            for k in referenced
        ):
            return None
        if description_field:
            spec["descriptionField"] = description_field
        for key in ("minScale", "maxScale"):
            scale = layer.get(key, definition.get(key, leaf.get(key, 0)))
            if type(scale) not in (int, float) or not math.isfinite(scale) or scale < 0:
                return None
            spec[key] = scale
        if spec["minScale"] or spec["maxScale"]:
            minimum = max(0, math.ceil(math.log2(591657527.591555 / spec["minScale"]))) if spec["minScale"] else 0
            maximum = min(22, math.floor(math.log2(591657527.591555 / spec["maxScale"]))) if spec["maxScale"] else 22
            if minimum > maximum:
                return None
        if not isinstance(item.get("title"), str) or not item["title"]:
            return None
        bounds = _layer_extent(leaf)
        spec["extent"] = bounds
        config = {
            "title": item["title"],
            "layers": [spec],
            **({"basemapLayers": basemap} if basemap else {}),
            **(_embed_view({}, data, item) if saved_map else {"extent": _viewer_extent(item, bounds, holds)}),
            "credit": item.get("accessInformation") or leaf.get("copyrightText") or "",
            "zoom": True,
            "home": True,
            "scroll": True,
            "legend": True,
        }
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return None
    write_viewer_manifest(root)
    write_viewer(root, url, config)
    return holds


def write_viewer_manifest(root):
    (root / "package.json").write_text(
        json.dumps(
            {
                "private": True,
                "type": "module",
                "scripts": {"build": "vite build --target esnext"},
                "devDependencies": {"vite": "7.2.0"},
            }
        )
    )


def write_viewer(root, url, config):
    payload = json.dumps(config, sort_keys=True, allow_nan=False).replace(
        "<", r"\u003c"
    )
    (root / "index.html").write_text(
        '<!doctype html><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>'
        + html.escape(config["title"])
        + "</title><style>html,body,iframe{margin:0;width:100%;height:100%;border:0;display:block}</style>"
        '<iframe title="Source map" src="'
        + html.escape(url, quote=True)
        + '"></iframe>\n'
        '<script type="application/json" id="honua-embed-map">'
        + payload
        + "</script>\n"
    )
