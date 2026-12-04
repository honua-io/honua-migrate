"""Read point styles and string categories from Web Map renderer metadata."""

import math


def rgba(value):
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(type(channel) is int and 0 <= channel <= 255 for channel in value)
    )


def _dimension(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _point_style(symbol, holds, index=0):
    if symbol["type"] == "esriPMS" and holds is not None:
        # Labels and category membership are retained even when the artwork needs review.
        colors = ([42, 106, 148, 255], [169, 77, 30, 255], [99, 79, 143, 255], [45, 114, 84, 255])
        width = symbol.get("width", 9)
        size = width if _dimension(width) and width > 0 else 9
        holds.add("Review the point symbol. The viewer uses a circle in place of publisher artwork.")
        return {"size": size, "fill": colors[index % len(colors)], "stroke": [16, 46, 66, 255], "width": 1}
    outline = symbol["outline"]
    if (symbol["type"] != "esriSMS" or symbol.get("style") != "esriSMSCircle"
            or outline.get("type") != "esriSLS" or outline.get("style") != "esriSLSSolid"
            or any(symbol.get(k) for k in ("xoffset", "yoffset"))
            or not all(rgba(c) for c in (symbol["color"], outline["color"]))
            or not all(_dimension(v) for v in (symbol["size"], outline["width"]))):
        raise ValueError
    return {"size": symbol["size"], "fill": symbol["color"], "stroke": outline["color"], "width": outline["width"]}


def point_renderer(renderer, fields, holds):
    if renderer.get("visualVariables") or renderer.get("rotationExpression"):
        raise ValueError
    if renderer["type"] == "simple":
        return _point_style(renderer["symbol"], holds)
    if (renderer["type"] != "uniqueValue"
            or any(renderer.get(k) for k in ("field2", "field3", "valueExpression", "drawInClassOrder", "backgroundFillSymbol"))
            or not fields or fields.get(renderer.get("field1"), {}).get("type") != "esriFieldTypeString"
            or set(renderer) - {"type", "field1", "field2", "field3", "fieldDelimiter", "uniqueValueGroups",
                                "uniqueValueInfos", "defaultSymbol", "defaultLabel", "legendOptions", "authoringInfo",
                                "rotationExpression", "rotationType", "visualVariables", "drawInClassOrder",
                                "valueExpression", "backgroundFillSymbol"}):
        raise ValueError
    options = renderer.get("legendOptions") or {}
    if set(options) - {"title"} or not isinstance(options.get("title", ""), str):
        raise ValueError
    categories = {"field": renderer["field1"], "title": options.get("title", ""), "groups": []}
    if "uniqueValueGroups" in renderer:
        groups = renderer["uniqueValueGroups"]
    else:
        groups = [{"classes": [{**info, "values": [[info["value"]]]} for info in renderer["uniqueValueInfos"]]}]
    if not isinstance(groups, list):
        raise ValueError
    assigned = set()
    index = 0
    for group in groups:
        heading = group.get("heading", "")
        if (set(group) - {"heading", "classes"} or not isinstance(heading, str)
                or not isinstance(group["classes"], list) or not group["classes"]):
            raise ValueError
        classes = []
        for entry in group["classes"]:
            rows = entry["values"]
            if (not isinstance(rows, list) or not rows or entry.get("alternateSymbols")
                    or set(entry) - {"label", "description", "symbol", "value", "values", "alternateSymbols"}
                    or not all(isinstance(row, list) and len(row) == 1 and isinstance(row[0], str) for row in rows)):
                raise ValueError
            values = [row[0] for row in rows]
            label = entry.get("label", ", ".join(values))
            if not isinstance(label, str) or len(set(values)) != len(values) or assigned.intersection(values):
                raise ValueError
            classes.append({"label": label, "values": values, "style": _point_style(entry["symbol"], holds, index)})
            assigned.update(values)
            index += 1
        categories["groups"].append({"heading": heading, "classes": classes})
    if renderer.get("defaultSymbol") is not None:
        label = renderer.get("defaultLabel", "Other")
        if not isinstance(label, str):
            raise ValueError
        categories["default"] = {"label": label, "style": _point_style(renderer["defaultSymbol"], holds, index)}
    return {"categories": categories}
