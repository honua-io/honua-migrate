"""Translate the supported, ordered Web Map popup elements into native viewer content."""

import re
from xml.etree import ElementTree

from .contracts import MigrationError
from .services.geoservices_rest import _safe_url


def _text_children(parent, depth=0):
    nodes = [parent.text] if parent.text else []
    for element in parent:
        tag = element.tag
        if tag not in {"p", "strong", "b", "em", "i", "br", "a"} or depth >= 24:
            raise ValueError
        attributes = dict(element.attrib)
        node = {"tag": tag}
        if tag == "a":
            href = attributes.pop("href", "")
            try:
                _safe_url(href)
            except MigrationError as error:
                raise ValueError from error
            node["href"] = href
            target = attributes.pop("target", "_self")
            relations = attributes.pop("rel", "").split()
            if target not in {"_blank", "_self"} or set(relations) - {
                "noopener",
                "noreferrer",
                "nofollow",
                "ugc",
            }:
                raise ValueError
            node.update(target=target, rel=" ".join(relations))
        if tag == "p" and "style" in attributes:
            align = re.fullmatch(
                r"\s*text-align\s*:\s*(left|right|center|justify)\s*;?\s*",
                attributes.pop("style"),
                re.I,
            )
            if not align:
                raise ValueError
            node["align"] = align[1].lower()
        if attributes or (tag == "br" and (len(element) or element.text)):
            raise ValueError
        node["children"] = _text_children(element, depth + 1)
        nodes.append(node)
        if element.tail:
            nodes.append(element.tail)
    return nodes


def _static_text(markup):
    # Accept balanced static fragments. Any other HTML or field expression needs review.
    if not isinstance(markup, str) or any(
        token in markup for token in ("<!", "<?", "{", "}")
    ):
        raise ValueError
    try:
        fragment = ElementTree.fromstring("<root>" + markup + "</root>")
    except ElementTree.ParseError as error:
        raise ValueError from error
    nodes = _text_children(fragment)
    # Encoded braces can also introduce a field expression after entity decoding.
    if any("{" in text or "}" in text for text in fragment.itertext()) or any(
        "{" in value or "}" in value
        for element in fragment.iter()
        for value in element.attrib.values()
    ):
        raise ValueError
    return nodes


def _visible_fields(infos, schema):
    if not isinstance(infos, list):
        raise ValueError
    fields = []
    for field in infos:
        if not field.get("visible", True):
            continue
        name = field["fieldName"]
        if not isinstance(name, str) or not name or field.get("format"):
            raise ValueError
        label = field.get("label") or schema.get(name, {}).get("alias") or name
        if not isinstance(label, str):
            raise ValueError
        fields.append([name, label])
    return fields


def popup_content(popup, schema):
    elements = popup.get("popupElements")
    if elements is None:
        elements = []
    if not isinstance(elements, list):
        raise ValueError
    if not elements:
        if popup.get("description"):
            raise ValueError
        return {"fields": _visible_fields(popup["fieldInfos"], schema)}
    sections = []
    fields = []
    for element in elements:
        if element["type"] == "fields" and not set(element) - {
            "type",
            "fieldInfos",
            "title",
            "description",
        }:
            section = {
                "type": "fields",
                "fields": _visible_fields(
                    element.get("fieldInfos", popup.get("fieldInfos")), schema
                ),
            }
            for key in ("title", "description"):
                if value := element.get(key):
                    if not isinstance(value, str) or re.search(r"[{}<>&]", value):
                        raise ValueError
                    section[key] = value
            fields.extend(section["fields"])
        elif element["type"] == "text" and not set(element) - {"type", "text"}:
            section = {
                "type": "text",
                "nodes": _static_text(
                    element.get("text", popup.get("description", ""))
                ),
            }
        else:
            raise ValueError
        sections.append(section)
    if len(sections) == 1 and set(sections[0]) == {"type", "fields"}:
        return {"fields": fields}
    return {"fields": fields, "popupSections": sections}
