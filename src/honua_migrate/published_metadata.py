"""Read the public description of a published layer independently of its data transport."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from functools import cache
import json
import os
import re
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree
from xml.parsers import expat

import requests

from .contracts import EXIT_INPUT_ERROR, EXIT_REMOTE_ERROR, MigrationError
from .services.geoservices_rest import GeoServicesClient, _safe_url

SERVICE_KEYS = """
serviceDescription description mapName copyrightText documentInfo units spatialReference
itemInfo authoredMetadata initialExtent fullExtent minScale maxScale timeInfo datumTransformations
""".split()
LAYER_KEYS = """
name description copyrightText type geometryType extent spatialReference sourceSpatialReference
objectIdField globalIdField typeIdField subtypeField displayField fields fieldAliases
subtypes types templates relationships timeInfo drawingInfo labelingInfo popupInfo attributeRules
subtypeFieldName defaultSubtypeCode typeIdFieldName defaultSubtypeValue geometryField editingInfo
defaultVisibility minScale maxScale definitionExpression hasZ hasM hasAttachments
displayExpression htmlPopupType orderBy itemInfo authoredMetadata
""".split()


def read_body(
    url: str,
    *,
    params=None,
    headers=None,
    limit: int = 8 << 20,
    minimum_revision: int | None = None,
    optional: bool = False,
) -> bytes | None:
    try:
        with requests.Session() as session:
            # No ambient .netrc credentials on requests to a publisher or download host.
            session.trust_env = False
            with session.get(
                url,
                params=params,
                headers=headers,
                timeout=(8, 30),
                allow_redirects=False,
                stream=True,
            ) as response:
                if optional and response.status_code in (400, 404, 405, 410, 501):
                    return None
                if response.status_code != 200:
                    raise ValueError
                if minimum_revision is not None:
                    modified = response.headers.get("Last-Modified")
                    # HTTP dates have one-second precision. A file with unknown or older
                    # provenance cannot stand in for a versioned published layer.
                    if (
                        not modified
                        or int(parsedate_to_datetime(modified).timestamp())
                        < minimum_revision // 1000
                    ):
                        raise ValueError
                body = bytearray()
                for chunk in response.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > limit:
                        raise ValueError
                return bytes(body)
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise MigrationError(
            "Could not read a complete published resource.", exit_code=EXIT_REMOTE_ERROR
        ) from exc


def read_json(url: str, **kwargs) -> dict:
    body = read_body(url, **kwargs)
    try:
        doc = json.loads(body or b"")
        if not isinstance(doc, dict) or "error" in doc:
            raise ValueError
        return doc
    except (ValueError, RecursionError) as exc:
        raise MigrationError(
            "Invalid published JSON resource.", exit_code=EXIT_REMOTE_ERROR
        ) from exc


ITEM_KEYS = """
title name summary snippet description tags accessInformation licenseInfo credits
culture extent type typeKeywords spatialReference minScale maxScale
""".split()

# GeoServices iteminfo also publishes these spellings, distinct from portal item JSON.
GEOSERVICES_ITEM_KEYS = (
    *ITEM_KEYS,
    "Summary",
    "typekeywords",
    "spatialreference",
    "accessinformation",
    "licenseinfo",
)


def authored(prefix: str, metadata_flag, headers) -> dict:
    result: dict[str, Any] = {}
    for kind in ("iteminfo", "metadata"):
        required = kind == "metadata" and metadata_flag is True
        if kind == "metadata" and metadata_flag is False:
            continue
        body = read_body(
            prefix + "/" + kind,
            headers=headers,
            params={"f": "json"} if kind == "iteminfo" else None,
            optional=not required,
        )
        # Hosted feature layers can return an empty 200 for an optional record.
        if body is None or (not required and body == b""):
            continue
        try:
            # Some servers answer unknown routes with their HTML directory or a REST error.
            start = body.lstrip().lower()
            if not required and (start.startswith((b"<!doctype html", b"<html"))):
                continue
            if kind == "iteminfo" or start.startswith(b"{"):
                item = json.loads(body)
                if (
                    isinstance(item, dict)
                    and not required
                    and item.get("error", {}).get("code") in (400, 404, 405, 410, 501)
                ):
                    continue
                if kind != "iteminfo" or not isinstance(item, dict) or "error" in item:
                    raise ValueError
                card = {k: item[k] for k in GEOSERVICES_ITEM_KEYS if k in item}
                if card:
                    result["itemInfo"] = card
            else:
                parser = expat.ParserCreate(namespace_separator="|")
                roots: list[str] = []
                encoding: list[str | None] = []

                def record_root(name, attrs):
                    if not roots:
                        roots.append(name.rsplit("|", 1)[-1].lower())

                def reject_doctype(*args):
                    raise ValueError

                parser.StartElementHandler = record_root
                parser.StartDoctypeDeclHandler = reject_doctype
                parser.XmlDeclHandler = lambda version, enc, standalone: (
                    encoding.append(enc)
                )
                parser.Parse(body, True)
                if roots not in (["metadata"], ["md_metadata"], ["mi_metadata"]):
                    raise ValueError
                codec = (
                    "utf-16"
                    if body.startswith((b"\xff\xfe", b"\xfe\xff"))
                    else (next(iter(encoding), None) or "utf-8-sig")
                )
                result["authoredMetadata"] = body.removeprefix(b"\xef\xbb\xbf").decode(
                    codec
                )
        except (
            ValueError,
            AttributeError,
            LookupError,
            RecursionError,
            expat.ExpatError,
        ) as exc:
            raise MigrationError(
                "Invalid published item information or metadata document.",
                exit_code=EXIT_REMOTE_ERROR,
            ) from exc
    return result


def _published_service(url: str, headers=None) -> dict:
    service = read_json(url, params={"f": "json"}, headers=headers)
    service.pop("itemInfo", None)
    service.pop("authoredMetadata", None)
    if not any(k in service for k in SERVICE_KEYS):
        raise MigrationError(
            "Published service or layer metadata is incomplete.",
            exit_code=EXIT_REMOTE_ERROR,
        )
    service.update(authored(url + "/info", service.get("hasMetadata"), headers))
    return service


def published_layer(
    url: str, headers=None, *, service_reader: Callable[[str], dict] | None = None
) -> tuple[dict, dict]:
    match = re.fullmatch(
        r"(.+/(?:FeatureServer|MapServer))/(\d+)", _safe_url(url), re.I
    )
    if not match:
        raise MigrationError(
            "Supply a published feature or map service layer URL.",
            exit_code=EXIT_INPUT_ERROR,
        )
    service = (
        service_reader(match[1])
        if service_reader
        else _published_service(match[1], headers)
    )
    layer = read_json(url, params={"f": "json"}, headers=headers)
    layer.pop("itemInfo", None)
    layer.pop("authoredMetadata", None)
    if (
        type(layer.get("id")) is not int
        or layer["id"] != int(match[2])
        or not layer.get("name")
        or not isinstance(layer.get("fields"), list)
        or not layer["fields"]
        or any(
            not isinstance(f, dict) or not isinstance(f.get("name"), str)
            for f in layer["fields"]
        )
    ):
        raise MigrationError(
            "Published service or layer metadata is incomplete.",
            exit_code=EXIT_REMOTE_ERROR,
        )
    layer.update(authored(url, layer.get("hasMetadata"), headers))
    return service, layer


def description(service: dict, layer: dict) -> dict:
    return {
        "service": {k: service[k] for k in SERVICE_KEYS if k in service},
        "layer": {k: layer[k] for k in LAYER_KEYS if k in layer},
    }


def _layer_membership(service: dict, layer: dict) -> str | None:
    """Resolve the direct endpoint's local ID in its own public service directory."""
    membership = None
    for collection in ("layers", "tables"):
        members = service.get(collection, [])
        if not isinstance(members, list):
            return None
        for member in members:
            if not isinstance(member, dict) or type(member.get("id")) is not int:
                return None
            if member["id"] != layer["id"]:
                continue
            expected_kind = "Table" if collection == "tables" else "Feature Layer"
            if (
                membership is not None
                or member.get("type") not in (None, expected_kind)
                or layer.get("type") not in (None, expected_kind)
                or member.get("subLayerIds") not in (None, [])
            ):
                return None
            membership = collection
    if layer.get("geometryType") and membership != "layers":
        return None
    return membership


def _publication_description(service: dict, layer: dict) -> dict:
    result = description(service, layer)
    result["service"]["layerMembership"] = _layer_membership(service, layer)
    return result


def _preserved(source: Any, target: Any) -> bool:
    if isinstance(source, dict) and isinstance(target, dict):
        return all(
            _preserved(value, target[key])
            if key in target
            else value in (None, "", [], {})
            for key, value in source.items()
        )
    if isinstance(source, list) and isinstance(target, list):
        return len(source) == len(target) and all(
            _preserved(a, b) for a, b in zip(source, target)
        )
    return (
        type(source) is type(target)
        and source == target
        or (
            type(source) in (float, int)
            and type(target) in (float, int)
            and source == target
        )
    )


# Only these public schema property names may appear in a content-free receipt.
_FIELD_PROPERTIES = frozenset(
    "alias type sqlType length nullable editable required domain defaultValue "
    "precision scale modelName description valueType".split()
)


def field_differences(source: list, target: list) -> dict[str, Any]:
    """Pair exact names first, then unique case-insensitive matches for diagnosis."""

    def group(fields):
        groups = defaultdict(list)
        invalid = 0
        for field in fields:
            if isinstance(field, dict) and isinstance(field.get("name"), str):
                groups[field["name"].casefold()].append(field)
            else:
                invalid += 1
        return groups, invalid

    sources, invalid_source = group(source)
    targets, invalid_target = group(target)
    counts: Counter[str] = Counter()
    properties: Counter[str] = Counter()
    for name in sources.keys() | targets.keys():
        left = sources.get(name, [])
        right = targets.get(name, [])
        source_names = Counter(field["name"] for field in left)
        target_names = Counter(field["name"] for field in right)
        exact = {n for n in source_names if source_names[n] == target_names[n] == 1}
        exact_targets = {f["name"]: f for f in right if f["name"] in exact}
        pairs = [(f, exact_targets[f["name"]]) for f in left if f["name"] in exact]
        left = [f for f in left if f["name"] not in exact]
        right = [f for f in right if f["name"] not in exact]
        if len(left) == len(right) == 1:
            pairs.append((left[0], right[0]))
            counts["nameCase"] += 1
        elif left and right:
            counts["ambiguousSource"] += len(left)
            counts["ambiguousTarget"] += len(right)
        else:
            counts["missingFromTarget"] += len(left)
            counts["targetOnly"] += len(right)
        for original, published in pairs:
            for key, value in original.items():
                if key != "name" and not _preserved({key: value}, published):
                    properties[key if key in _FIELD_PROPERTIES else "other"] += 1
    counts.update(invalidSource=invalid_source, invalidTarget=invalid_target)
    return {
        **{key: counts[key] for key in sorted(counts) if counts[key]},
        "properties": dict(sorted(properties.items())),
    }


_DIMENSION_FLAGS = frozenset({"hasZ", "hasM"})

_SPATIAL_PATHS = {
    "service.spatialReference",
    "service.fullExtent",
    "service.initialExtent",
    "layer.spatialReference",
    "layer.sourceSpatialReference",
    "layer.extent",
}
_REFERENCE_KEYS = frozenset(
    "wkid latestWkid vcsWkid latestVcsWkid wkt wkt2 xyTolerance zTolerance "
    "mTolerance falseX falseY xyUnits falseZ zUnits falseM mUnits".split()
)
_EXTENT_KEYS = frozenset(
    "xmin ymin xmax ymax zmin zmax mmin mmax spatialReference".split()
)


def _spatial_differences(source: dict, target: dict, gaps: list[str]) -> dict:
    """Describe spatial gaps without retaining coordinates or CRS definitions."""
    result = {}
    for path in sorted(_SPATIAL_PATHS.intersection(gaps)):
        scope, key = path.split(".")
        left, right = source[scope][key], target[scope].get(key)
        if key not in target[scope]:
            result[path] = {"missing": {"value": 1}}
            continue
        if not isinstance(left, dict) or not isinstance(right, dict):
            result[path] = {"different": {"value": 1}}
            continue

        counts: dict[str, Counter[str]] = defaultdict(Counter)
        detail: dict = {}

        def compare_fields(original, published, allowed, prefix=""):
            if path == "service.spatialReference":
                for name in published.keys() - original.keys():
                    counts["unexpected"][name if name in allowed else "other"] += 1
            for name, value in original.items():
                if (
                    name in published or path != "service.spatialReference"
                ) and _preserved({name: value}, published):
                    continue
                label = prefix + (name if name in allowed else "other")
                actual = published.get(name)
                if (
                    name == "spatialReference"
                    and name in allowed
                    and isinstance(value, dict)
                    and isinstance(actual, dict)
                ):
                    compare_fields(value, actual, _REFERENCE_KEYS, label + ".")
                else:
                    counts["different" if name in published else "missing"][label] += 1
                    if name == "wkid" and name in allowed:
                        latest = original.get("latestWkid")
                        if all(
                            type(code) is int and code > 0
                            for code in (value, latest, actual)
                        ):
                            detail["targetWkidMatchesSourceLatest"] = actual == latest

        allowed = _REFERENCE_KEYS if key.endswith("Reference") else _EXTENT_KEYS
        compare_fields(left, right, allowed)
        detail.update(
            {
                kind: dict(sorted(fields.items()))
                for kind, fields in sorted(counts.items())
            }
        )
        result[path] = detail
    return result


def metadata_gaps(source: dict, target: dict) -> list[str]:
    gaps = []
    for scope, properties in source.items():
        keys = set(properties)
        if scope == "layer":
            keys.update(_DIMENSION_FLAGS.intersection(target[scope]))
        for key in keys:
            # Importing creates a new edit history. The sidecar records the publisher's revision.
            if scope == "layer" and key == "editingInfo":
                continue
            value, actual = properties.get(key), target[scope].get(key)
            if scope == "service" and key == "layerMembership":
                same = value is not None and value == actual
            elif key == "itemInfo":
                same = (
                    key in target[scope]
                    and value == actual
                    and _preserved(value, actual)
                )
            elif (
                scope == "service"
                and key == "spatialReference"
                and isinstance(value, dict)
            ):
                same = (
                    isinstance(actual, dict)
                    and value.keys() == actual.keys()
                    and _preserved(value, actual)
                )
            elif scope == "layer" and key in _DIMENSION_FLAGS:
                # Declarations can be omitted on both sides or published as the same boolean.
                same = isinstance(value, bool) and actual is value
            elif (
                key == "fields" and isinstance(value, list) and isinstance(actual, list)
            ):
                same = not any(field_differences(value, actual).values())
            elif scope == "layer" and key == "displayField" and value == "":
                same = actual == ""
            elif (
                key == "authoredMetadata"
                and isinstance(value, str)
                and isinstance(actual, str)
                and actual != value
            ):
                # XML declarations, attribute order and empty-element spelling may vary.
                try:
                    same = ElementTree.canonicalize(value) == ElementTree.canonicalize(
                        actual
                    )
                except (ElementTree.ParseError, ValueError):
                    same = False
            else:
                same = (
                    _preserved(value, actual)
                    if key in target[scope]
                    else value in (None, "", [], {})
                )
            if not same:
                gaps.append(f"{scope}.{key}")
    return sorted(gaps)


STYLE_PROPERTIES = ("drawingInfo", "popupInfo", "fields", "copyrightText")
DISPLAY_PROPERTIES = ("displayField", "minScale", "maxScale", "defaultVisibility")
AUTHORABLE = (*STYLE_PROPERTIES, *DISPLAY_PROPERTIES)
SERVICE_AUTHORABLE = (
    "serviceDescription",
    "itemInfo",
    "initialExtent",
    "fullExtent",
    "spatialReference",
)


def field_updates(client, path, fields):
    result = client.request("GET", path)
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("fields"), list):
        return []
    current = {
        f["name"]: f
        for f in data["fields"]
        if isinstance(f, dict) and isinstance(f.get("name"), str)
    }
    folded = {name.casefold(): saved for name, saved in current.items()}
    target_counts = Counter(name.casefold() for name in current)
    source_counts = Counter(field["name"].casefold() for field in fields)
    updates = []
    for field in fields:
        saved = current.get(field["name"])
        if saved is None:
            name = field["name"].casefold()
            if target_counts[name] != 1 or source_counts[name] != 1:
                continue
            saved = folded[name]
        values = {key: field.get(key, saved.get(key)) for key in ("alias", "domain")}
        domain = values["domain"]
        if domain is not None and (
            not isinstance(domain, dict) or domain.get("type") != "codedValue"
        ):
            # Honua accepts coded-value domains. Other domain types stay in the
            # publisher record and are reported on readback without blocking aliases.
            values["domain"] = saved.get("domain")
        if any(value != saved.get(key) for key, value in values.items()):
            updates.append({"name": saved["name"], **values})
    return updates


def read_discovery(client, path):
    try:
        data = client.request("GET", path).get("data")
    except MigrationError:
        return {}
    return data if isinstance(data, dict) else {}


def publication_storage_id(
    discovery, service, layer_id, *, dedicated, single_public_layer
):
    """Resolve a service-local index and optionally verify the full scope of a write."""
    impacts = discovery.get("affectedPublications")
    if not isinstance(impacts, list) or not impacts:
        return None
    storage_ids: set[int] = set()
    found = False
    for row in impacts:
        if not isinstance(row, dict) or row.get("serviceName") != service:
            return None
        if "isFeatureServerLayer" not in row and "layerIndex" not in row:
            # Old discovery responses collapse protocol identifiers and numeric indices.
            if (
                len(impacts) != 1
                or not single_public_layer
                or row.get("identifier") != str(layer_id)
            ):
                return None
            matches = True
        else:
            feature = row.get("isFeatureServerLayer")
            index = row.get("layerIndex")
            if type(feature) is not bool or "layerIndex" not in row:
                return None
            if index is not None and (type(index) is not int or index < 0):
                return None
            matches = feature and index == layer_id
            if dedicated and not matches and (feature or index not in (None, layer_id)):
                return None
        if not matches and not dedicated:
            continue
        found |= matches
        storage = row.get("previewStorageLayerId")
        if type(storage) is not int or storage < 0:
            return None
        storage_ids.add(storage)
    if found and len(storage_ids) == 1:
        return next(iter(storage_ids))
    return None


def accepts_service_reference(target_wkid, reference) -> bool:
    """Only send a source spelling that describes the target's coordinate system."""

    def wkid(value):
        if type(value) is not int or not 0 < value <= 2**31 - 1:
            return None
        return 3857 if value in {102100, 102113, 900913, 3785} else value

    target = wkid(target_wkid)
    if target is None or reference is None:
        return target is not None and reference is None
    return (
        isinstance(reference, dict)
        and reference.keys() <= {"wkid", "latestWkid"}
        and wkid(reference.get("wkid")) == target
        and ("latestWkid" not in reference or wkid(reference["latestWkid"]) == target)
    )


def apply_service_metadata(client, path, discovery, changes) -> bool:
    declarations = {
        key: changes[name]
        for name, key in (
            ("initialExtent", "geoServicesInitialExtent"),
            ("fullExtent", "geoServicesFullExtent"),
        )
        if discovery.get("supportsGeoServicesExtents") is True
        and name in changes
        and (changes[name] is None or isinstance(changes[name], dict))
    }
    if "spatialReference" in changes and accepts_service_reference(
        discovery.get("geoServicesSpatialReferenceWkid"), changes["spatialReference"]
    ):
        declarations["geoServicesSpatialReference"] = changes["spatialReference"]
    write_card = discovery.get("supportsGeoServicesItemInfo") is True and isinstance(
        changes.get("itemInfo"), dict
    )
    write_description = isinstance(changes.get("serviceDescription"), str)
    description = (
        changes["serviceDescription"]
        if write_description
        else discovery.get("description")
    )
    if (
        not (declarations or write_description or write_card)
        or (description is not None and not isinstance(description, str))
        or not isinstance(discovery.get("etag"), str)
        or not discovery["etag"]
        or not isinstance(discovery.get("keywords"), list)
        or not all(isinstance(word, str) for word in discovery["keywords"])
        or not (discovery.get("title") is None or isinstance(discovery["title"], str))
    ):
        return False
    payload = {
        "etag": discovery["etag"],
        "title": discovery.get("title"),
        "keywords": discovery["keywords"],
        "description": description,
    }
    if declarations or write_description:
        try:
            result = client.request("PUT", path, payload={**payload, **declarations})
        except MigrationError:
            # The original ETag also prevents a follow-up card write after a conflict
            # or a lost success response. Do not replay the rejected description.
            payload["description"] = discovery.get("description")
            if payload["description"] is not None and not isinstance(
                payload["description"], str
            ):
                return True
        else:
            if not write_card:
                return True
            # Use the ETag of our own write. A fresh GET could adopt an unrelated edit.
            saved = result.get("data")
            if (
                not isinstance(saved, dict)
                or not isinstance(saved.get("etag"), str)
                or not saved["etag"]
            ):
                return True
            payload["etag"] = saved["etag"]
    if write_card:
        try:
            client.request(
                "PUT",
                path,
                payload={**payload, "geoServicesItemInfo": changes["itemInfo"]},
            )
        except MigrationError:
            pass  # A rejected publisher card leaves independent updates intact.
    return True


def apply_layer_metadata(client, service_path, layer_id, storage, layer, gaps) -> bool:
    if storage is None:
        return False
    attempted = False

    def put(path, payload):
        nonlocal attempted
        attempted = True
        try:
            client.request("PUT", path, payload=payload)
        except MigrationError:
            pass  # A lost response can follow a committed write. Verify it publicly.

    if "layer.copyrightText" in gaps and isinstance(layer.get("copyrightText"), str):
        put(
            f"{service_path}/layers/{layer_id}/metadata",
            {"attribution": layer["copyrightText"]},
        )
    prefix = f"/api/v1/admin/metadata/layers/{storage}"
    display = {
        key: layer[key]
        for key in DISPLAY_PROPERTIES
        if f"layer.{key}" in gaps and layer.get(key) is not None
    }
    if display.get("displayField") == "":
        display["suppressDisplayField"] = True
    if display:
        put(prefix + "/display", display)
    for name in STYLE_PROPERTIES:
        if name == "copyrightText" or f"layer.{name}" not in gaps:
            continue
        if name == "fields":
            path = prefix + "/fields"
            try:
                updates = field_updates(client, path, layer["fields"])
            except MigrationError:
                continue
            if updates:
                put(path, {"fields": updates})
        elif isinstance(layer[name], dict) and layer[name]:
            endpoint = "drawing-info" if name == "drawingInfo" else "popup-info"
            put(f"{prefix}/{endpoint}", layer[name])
    return attempted


def public_service_path(target: str, service: str, layer_id: int) -> str:
    """Resolve the logical import identity to the server's canonical public REST name."""
    base = _safe_url(target, protect_transport=True)
    key = os.environ.get("HONUA_API_KEY")
    headers = {"X-API-Key": key} if key else None
    page = 1
    seen = 0
    while True:
        try:
            catalog = read_json(
                f"{base}/api/v1/admin/services",
                params={"q": service, "page": page, "pageSize": 100},
                headers=headers,
            )
        except MigrationError:
            if page != 1:
                raise
            # Older targets only publish a root route. Confirm its layer before binding.
            root = read_json(
                f"{base}/rest/services/{quote(service, safe='')}/FeatureServer/{layer_id}",
                params={"f": "json"},
                headers=headers,
            )
            if (
                type(root.get("id")) is int
                and root["id"] == layer_id
                and isinstance(root.get("fields"), list)
            ):
                return service
            break
        data = catalog.get("data")
        if not isinstance(data, dict) or not isinstance(
            items := data.get("items"), list
        ):
            break
        matches = [
            item
            for item in items
            if isinstance(item, dict) and item.get("serviceName") == service
        ]
        if matches:
            if len(matches) != 1:
                break
            item = matches[0]
            name, folder = item.get("publicName", service), item.get("folderName")
            if not isinstance(name, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,64}", name
            ):
                break
            if folder is None and not item.get("folderId"):
                return name
            if isinstance(folder, str) and re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_-]{0,63}", folder
            ):
                return f"{folder}/{name}"
            break
        seen += len(items)
        if (
            not items
            or type(data.get("total")) is not int
            or seen >= data["total"]
            or data.get("page") != page
        ):
            break
        page += 1
    raise MigrationError(
        "Could not resolve the published service path.", exit_code=EXIT_REMOTE_ERROR
    )


def review_publications(
    bindings: dict,
    target: str,
    *,
    apply: bool = False,
    properties=AUTHORABLE,
    service_properties=(),
) -> tuple[dict, list[str]]:
    layers = {}
    gaps = set()
    key = os.environ.get("HONUA_API_KEY")
    service_counts = Counter(binding["serviceId"] for binding in bindings.values())
    read_source_service = cache(_published_service)
    for url, binding in bindings.items():
        entry: dict[str, Any] = {"binding": binding}
        layers[url] = entry
        try:
            source = _publication_description(
                *published_layer(url, service_reader=read_source_service)
            )
            entry.update(source)
            service_id = quote(binding["serviceId"], safe="")
            public_path = (
                quote(binding["servicePath"], safe="/")
                if "servicePath" in binding
                else service_id
            )
            dest = f"{_safe_url(target, protect_transport=True)}/rest/services/{public_path}/FeatureServer/{binding['layerId']}"
            target_service, target_layer = published_layer(
                dest, {"X-API-Key": key} if key else None
            )
            published = _publication_description(target_service, target_layer)
            gaps_before = metadata_gaps(source, published)
            layer_writes = [
                f"layer.{name}" for name in properties if f"layer.{name}" in gaps_before
            ]
            service_writes = {
                name: source["service"][name]
                for name in service_properties
                if name in SERVICE_AUTHORABLE
                and name in source["service"]
                and f"service.{name}" in gaps_before
                and service_counts[binding["serviceId"]] == 1
                and (
                    name == "serviceDescription" or source["service"]["layerMembership"]
                )
            }
            if (
                apply
                and key
                and published["service"]["layerMembership"]
                and (layer_writes or service_writes)
            ):
                single_public_layer = (
                    sum(
                        len(target_service.get(kind, []))
                        for kind in ("layers", "tables")
                    )
                    == 1
                )
                client = GeoServicesClient(target, key, retries=0)
                with client.session:
                    client.session.trust_env = False
                    service_path = f"/api/v1/admin/services/{service_id}"
                    discovery_path = service_path + "/discovery"
                    discovery = read_discovery(client, discovery_path)
                    service, layer_id = binding["serviceId"], binding["layerId"]
                    service_write_attempted = False
                    if (
                        service_writes
                        and single_public_layer
                        and publication_storage_id(
                            discovery,
                            service,
                            layer_id,
                            dedicated=True,
                            single_public_layer=single_public_layer,
                        )
                        is not None
                    ):
                        service_write_attempted = apply_service_metadata(
                            client, discovery_path, discovery, service_writes
                        )
                    storage = None
                    if layer_writes:
                        storage = publication_storage_id(
                            discovery,
                            service,
                            layer_id,
                            dedicated=False,
                            single_public_layer=single_public_layer,
                        )
                    if storage is not None:
                        # Siblings on other datasets do not share this resource's settings.
                        resource = read_discovery(
                            client, f"/api/v1/admin/metadata/layers/{storage}/discovery"
                        )
                        if (
                            publication_storage_id(
                                resource,
                                service,
                                layer_id,
                                dedicated=True,
                                single_public_layer=single_public_layer,
                            )
                            != storage
                        ):
                            storage = None
                    layer_write_attempted = apply_layer_metadata(
                        client,
                        service_path,
                        binding["layerId"],
                        storage,
                        source["layer"],
                        layer_writes,
                    )
                if service_write_attempted or layer_write_attempted:
                    published = _publication_description(
                        *published_layer(dest, {"X-API-Key": key})
                    )
            entry["gaps"] = metadata_gaps(source, published)
            if (
                "layer.fields" in entry["gaps"]
                and isinstance(source["layer"].get("fields"), list)
                and isinstance(published["layer"].get("fields"), list)
            ):
                entry["fieldDifferences"] = field_differences(
                    source["layer"]["fields"], published["layer"]["fields"]
                )
            if entry["gaps"]:
                spatial = _spatial_differences(source, published, entry["gaps"])
                if spatial:
                    entry["spatialDifferences"] = spatial
                entry["targetValues"] = {
                    path: published[scope].get(name)
                    for path in entry["gaps"]
                    for scope, name in [path.split(".", 1)]
                }
        except MigrationError:
            entry["gaps"] = [
                "target.unavailable" if "layer" in entry else "source.unavailable"
            ]
        gaps.update(entry["gaps"])
    return layers, sorted(gaps)
