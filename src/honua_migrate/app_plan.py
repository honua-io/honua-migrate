"""Discover the layers referenced by an ArcGIS app and plan their import."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

import typer

from .assessment.diagnostics import PortalError
from .assessment.portal.client import PortalClient
from .contract_validation import validate_contract
from .contracts import (
    EXIT_INPUT_ERROR,
    EXIT_REMOTE_ERROR,
    MigrationError,
    MigrationPlan,
    plan_digest,
)
from .embedded_map import materialize_layer_viewer, viewer_basemap_layers
from .published_metadata import (
    AUTHORABLE,
    ITEM_KEYS,
    LAYER_KEYS,
    SERVICE_AUTHORABLE,
    SERVICE_KEYS,
)
from .runs.orchestration import write_new_artifact
from .services.geoservices_rest import _safe_url

ITEM = re.compile(r"[a-fA-F0-9]{32}")
ITEM_LITERAL = re.compile(
    r"""\b(?:item-?id|(?:map|layer|scene)ItemId|webmap|webMapId|webscene)["']?\s*[:=]\s*["']([0-9a-f]{32})["']""",
    re.I,
)
PORTAL_ITEM = re.compile(
    r"""\bportalItem["']?\s*:\s*\{\s*["']?id["']?\s*:\s*["']([0-9a-f]{32})["']""",
    re.I,
)
# Theme-switched web maps in the Esri dashboard layout use two literal item IDs.
ITEM_CHOICE = re.compile(
    r"""\b(?:mapItemId|webMapId|sceneItemId)\s*=\s*[^;?\n]{1,160}\?\s*["']([0-9a-f]{32})["']\s*:\s*["']([0-9a-f]{32})["']""",
    re.I,
)
SERVICE = re.compile(
    r"""https?://[^\s"'`<>?#{}]+?/(?:FeatureServer|MapServer|ImageServer|VectorTileServer)(?:/\d+)?(?=/?(?:["'`\s<>,)]|$))""",
    re.I,
)
VECTOR_SERVICE = re.compile(r"(.+/(?:FeatureServer|MapServer))(?:/(\d+))?", re.I)
# Declarative HTTP data sources can name the query endpoint as their URL and
# supply the predicate and output fields separately. Only accept a literal
# layer URL here. An operation with inline parameters needs separate review.
QUERY_SOURCE = re.compile(
    r"""(?<![\w$.'"-])(?:url|"url"|'url')\s*:\s*(["'])(https?://[^\s"'<>?#{}`]+?/(?:FeatureServer|MapServer)/\d+)/query/?\1""",
    re.I,
)
SOURCE_SUFFIXES = {
    ".css",
    ".scss",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".html",
    ".json",
    ".vue",
    ".svelte",
}
SKIP = {"node_modules", "dist", "build", "coverage", "vendor", "__pycache__"}
LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json"}


def source_files(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        raise typer.BadParameter("App source must be a directory.")

    def read_error(error: OSError) -> None:
        raise MigrationError(
            "Could not read the app source tree.", exit_code=EXIT_INPUT_ERROR
        ) from error

    for directory, dirs, files in os.walk(root, onerror=read_error):
        dirs[:] = [
            d
            for d in dirs
            if d not in SKIP
            and not d.startswith(".")
            and not (Path(directory) / d).is_symlink()
        ]
        for name in files:
            path = Path(directory) / name
            if (
                path.suffix.lower() not in SOURCE_SUFFIXES
                or name.startswith(".")
                or path.is_symlink()
                or not path.is_file()
            ):
                continue
            yield path


def source_inventory(root: Path) -> tuple[str, set[str], set[str]]:
    hashes: dict[str, str] = {}
    items: set[str] = set()
    services: set[str] = set()
    for path in source_files(root):
        try:
            data = path.read_bytes()
            hashes[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
            if path.name in LOCKFILES:
                continue
            source = data.decode("utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise MigrationError(
                "Could not read app source as UTF-8.", exit_code=EXIT_INPUT_ERROR
            ) from exc
        items.update(match.lower() for match in ITEM_LITERAL.findall(source))
        items.update(match.lower() for match in PORTAL_ITEM.findall(source))
        for choices in ITEM_CHOICE.findall(source):
            items.update(value.lower() for value in choices)
        services.update(SERVICE.findall(source))
        services.update(match[2] for match in QUERY_SOURCE.finditer(source))
    if not hashes:
        raise typer.BadParameter("App directory contains no supported source files.")
    return plan_digest(hashes), items, services


def raster_inventory(root: Path | None, paths: list[str]) -> dict[str, str]:
    """Bind explicitly selected public GeoTIFF assets to the reviewed app plan."""
    assets = {}
    for name in sorted(set(paths)):
        path = Path(name)
        if (
            root is None
            or not path.parts
            or path.parts[0] != "public"
            or path.as_posix() != name
            or any(part.startswith(".") or part in SKIP for part in path.parts)
            or path.suffix.lower() not in {".tif", ".tiff"}
        ):
            raise typer.BadParameter(
                "Choose a checkout-relative GeoTIFF under public/."
            )
        path = root / path
        if not path.is_file() or path.resolve() != root.resolve() / name:
            raise typer.BadParameter(
                "The selected public GeoTIFF must be a regular checkout file."
            )
        sidecars = {path.name + ext for ext in (".ovr", ".aux.xml", ".msk")}
        sidecars.update(
            path.stem + ext for ext in (".tfw", ".tifw", ".tiffw", ".wld", ".prj")
        )
        sidecars = {s.casefold() for s in sidecars}
        if any(p.name.casefold() in sidecars for p in path.parent.iterdir()):
            raise typer.BadParameter(
                "Choose a self-contained GeoTIFF without external sidecars."
            )
        try:
            with path.open("rb") as stream:
                assets[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError as exc:
            raise MigrationError(
                "Could not read the selected GeoTIFF.", exit_code=EXIT_INPUT_ERROR
            ) from exc
    return assets


def map_viewer_layers(app: str) -> list[str]:
    parts = urlsplit(app)
    if not re.search(r"/apps/mapviewer/(?:index\.html)?$", parts.path, re.I):
        return []
    values = parse_qs(parts.query, keep_blank_values=True).get("layers", [])
    ids = [item.strip() for value in values for item in value.split(",")]
    if any(not ITEM.fullmatch(item) for item in ids):
        raise typer.BadParameter("Map Viewer layers must list Portal item IDs.")
    return [item.lower() for item in ids]


def hub_item_id(app: str) -> str | None:
    parts = urlsplit(app)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        return None
    item = re.fullmatch(
        r"/(?:maps|apps|datasets)/([0-9a-fA-F]{32})(?:/(?:about|explore))?/?",
        parts.path,
    )
    return item[1].lower() if item else None


def _portal_input(app: str, portal: str | None) -> tuple[str, list[str], list[str]]:
    if item := hub_item_id(app):
        return portal or "https://www.arcgis.com", [item], []
    if ITEM.fullmatch(app):
        return portal or "https://www.arcgis.com", [app.lower()], []
    parts = urlsplit(app)
    query = parse_qs(parts.query)
    ids = [
        value
        for key in ("id", "appid", "webmap", "webscene")
        for value in query.get(key, [])
    ]
    item_path = re.search(
        r"/sharing/rest/content/items/([0-9a-fA-F]{32})(?:/data)?/?$", parts.path
    )
    if item_path:
        ids.append(item_path[1])
    layers = map_viewer_layers(app)
    if (
        (not ids and not layers)
        or len(ids) > 1
        or any(not ITEM.fullmatch(item) for item in ids)
        or parts.username
        or parts.password
    ):
        raise typer.BadParameter(
            "Supply a local app directory, Portal item ID, or app URL with an item ID."
        )
    prefix = re.split(
        r"/(?:home|apps|sharing|mapviewer|sceneviewer)(?:/|$)", parts.path, maxsplit=1
    )[0]
    if prefix == parts.path:
        prefix = ""
    origin = _safe_url(
        urlunsplit((parts.scheme, parts.netloc, prefix, "", "")), protect_transport=True
    )
    return portal or origin, [item.lower() for item in ids], layers


def _document_refs(
    value: Any, items: set[str], services: set[str], holds: set[str]
) -> None:
    if isinstance(value, list):
        for element in value:
            _document_refs(element, items, services, holds)
    elif isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in {"basemap", "basemaplayers", "ground", "elevationlayers"}:
                if child:
                    holds.add(
                        "Review the basemap or elevation provider, licensing, and style."
                    )
                continue
            if isinstance(child, str):
                if key.lower() in {
                    "itemid",
                    "webmap",
                    "webmapid",
                    "webscene",
                } and ITEM.fullmatch(child):
                    items.add(child.lower())
                if key.lower() == "url" and child.startswith(("https://", "http://")):
                    match = SERVICE.fullmatch(child.rstrip("/"))
                    if match:
                        services.add(match[0])
                    else:
                        holds.add(
                            "External resource or parameterized service URL needs review."
                        )
            else:
                _document_refs(child, items, services, holds)
        if value.get("featureCollection"):
            holds.add("Embedded feature collection needs extraction.")
        if value.get("layerType") and not any(
            value.get(key) for key in ("url", "itemId", "layers", "featureCollection")
        ):
            holds.add("Layer without a static URL or Portal item needs review.")


def portal_app_refs(
    document: dict[str, Any], items: set[str], services: set[str], holds: set[str]
) -> list[dict[str, Any]] | None:
    """Preserve published Map Series order while resolving each child map once."""
    values = document.get("values")
    template = values.get("template") if isinstance(values, dict) else None
    if (
        not isinstance(values, dict)
        or not isinstance(template, dict)
        or template.get("name") != "Map Series"
    ):
        _document_refs(document, items, services, holds)
        return None
    story = values.get("story")
    _document_refs(
        {k: v for k, v in document.items() if k != "values"}, items, services, holds
    )
    _document_refs(
        {k: v for k, v in values.items() if k != "story"}, items, services, holds
    )
    if (
        not isinstance(story, dict)
        or story.get("storage") != "WEBAPP"
        or not isinstance(story.get("entries"), list)
    ):
        holds.add("Review the Map Series storage before resolving its entries.")
        return []
    _document_refs(
        {k: v for k, v in story.items() if k != "entries"}, items, services, holds
    )
    entries = []
    for index, entry in enumerate(story["entries"]):
        if not isinstance(entry, dict) or entry.get("status") != "PUBLISHED":
            holds.add("Review unpublished or conditional Map Series entries.")
            continue
        media = entry.get("media")
        if not isinstance(media, dict):
            media = {}
        kind = media.get("type")
        view: dict[str, Any] = {"entry": index, "mediaType": "unresolved"}
        if kind == "webmap" and isinstance(media.get("webmap"), dict):
            item = media["webmap"].get("id")
            if isinstance(item, str) and ITEM.fullmatch(item):
                view.update(mediaType="webmap", itemId=item.lower())
                items.add(item.lower())
        elif kind in ("image", "video", "webpage") and isinstance(
            media.get(kind), dict
        ):
            view["mediaType"] = kind
        if view["mediaType"] == "unresolved":
            holds.add("Review unresolved Map Series media before converting the view.")
        else:
            # Other media slots may still contain settings for a previous selection.
            _document_refs(media[kind], items, services, holds)
        entries.append(view)
    holds.add("Verify Map Series navigation and each view’s extent, layers and media.")
    return entries


def basemap_dependencies(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Describe Web Map draw order without contacting tile or style providers."""
    basemap = document.get("baseMap")
    layers = basemap.get("baseMapLayers") if isinstance(basemap, dict) else None
    result = []
    for layer in layers if isinstance(layers, list) else []:
        entry: dict[str, Any] = {}
        if isinstance(layer, dict):
            if isinstance(kind := layer.get("layerType"), str):
                entry["layerType"] = kind
            if isinstance(item := layer.get("itemId"), str) and ITEM.fullmatch(item):
                entry["itemId"] = item.lower()
            for key in ("visibility", "isReference"):
                if isinstance(value := layer.get(key), bool):
                    entry[key] = value
            for key in ("minScale", "maxScale", "opacity"):
                value = layer.get(key)
                if (
                    (type(value) is int or type(value) is float)
                    and 0 <= value < float("inf")
                ):
                    if key != "opacity" or value <= 1:
                        entry[key] = value
            for key in ("url", "styleUrl", "templateUrl"):
                if isinstance(url := layer.get(key), str):
                    try:
                        safe = _safe_url(url, protect_transport=True)
                        if ";" not in unquote(urlsplit(safe).path):
                            entry[key] = safe
                    except (MigrationError, ValueError):
                        pass
        result.append(entry)
    return result


def is_portable_srid(value: object) -> bool:
    # Exclude vendor and user-assigned WKIDs from the EPSG code range.
    return type(value) is int and 2000 <= value <= 32766


def published_srid(layer: dict[str, Any]) -> int | None:
    extent = layer.get("extent")
    for reference in (
        layer.get("spatialReference"),
        extent.get("spatialReference") if isinstance(extent, dict) else None,
    ):
        if isinstance(reference, dict):
            for key in ("latestWkid", "wkid"):
                code = reference.get(key)
                if type(code) is not int:
                    continue
                if code in (102100, 102113, 900913):
                    return 3857
                if is_portable_srid(code):
                    return code
    return None


def layer_action(
    target: str, service: str, layer: int, target_srid: int | None = None
) -> dict[str, Any]:
    url = f"{service}/{layer}"
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    table = f"app_{key}"
    return {
        "id": f"import-{key}",
        "kind": "submit-layer",
        "target": target,
        "source": url,
        "write": True,
        "idempotent": False,
        "request": {
            "serviceUrl": service,
            "layerId": layer,
            **({"targetSrid": target_srid} if target_srid is not None else {}),
            "tableName": table,
            "autoPublish": True,
            "serviceName": table,
            "overwriteExisting": False,
        },
    }


def vector_delivery(
    client: PortalClient, url: str, geometry: str | None, mode: str, profile: bool
) -> dict[str, Any]:
    count = None
    if profile:
        try:
            result = client.get_json(
                url + "/query", {"where": "1=1", "returnCountOnly": "true"}
            )
        except PortalError:
            pass
        else:
            value = result.get("count")
            if type(value) is int and value >= 0:
                count = value
    # A point has one coordinate. Multi-vertex geometry needs earlier inspection.
    limit = 50_000 if geometry == "esriGeometryPoint" else 10_000
    service = "gRPC" if mode == "honua-native" else "GeoServices REST"
    small = count is not None and count <= limit
    return {
        "source": url,
        "geometryType": geometry,
        "featureCount": count,
        "interactiveFeatureCountGuide": limit,
        "candidates": [service, "PMTiles", "GeoParquet"],
        "byWorkload": {
            "interactiveQuery": service,
            "readOnlyMap": "review"
            if count is None
            else (service if small else "PMTiles"),
            "analyticalScan": "GeoParquet",
        },
        "condition": (
            "Confirm encoded bytes and vertex complexity before choosing a read-only map format. "
            "Keep dynamic queries and edits on a service. Use DuckDB for analytical GeoParquet scans. "
            "Preserve published IDs and metadata."
        ),
    }


@dataclass(frozen=True)
class MapViewerDeployment:
    url: str
    checkout: Path


@dataclass(frozen=True)
class PortalDeployment:
    item: str
    page_digest: str


def create_plan(
    app: str | PortalDeployment | MapViewerDeployment,
    target: str,
    mode: str,
    source: Path | None,
    portal: str | None,
    cog_assets: list[str] | None = None,
    profile_delivery: bool = False,
) -> dict[str, Any]:
    target = _safe_url(target, protect_transport=True)
    if mode == "honua":
        mode = "honua-compat"
    if mode not in {"honua-native", "honua-compat"}:
        raise typer.BadParameter("Mode must be honua-native, honua-compat, or honua.")
    items: set[str] = set()
    services: set[str] = set()
    holds: set[str] = set()
    viewer_layers: list[str] = []
    viewer_root = None
    fingerprint = None
    viewer = app if isinstance(app, MapViewerDeployment) else None
    viewer_item = None
    viewer_leaf = None
    if isinstance(app, MapViewerDeployment):
        app = app.url
    deployment = app if isinstance(app, PortalDeployment) else None
    if isinstance(app, PortalDeployment):
        app = app.item
        holds.add(
            "Review the deployed Map Tour configuration and verify stop navigation."
        )
    if not app.startswith(("https://", "http://")) and Path(app).is_dir():
        if source is not None:
            raise typer.BadParameter("Use one source directory.")
        source = Path(app)
    elif SERVICE.fullmatch(app.rstrip("/")):
        services.add(_safe_url(app))
    else:
        portal, initial_items, viewer_layers = _portal_input(app, portal)
        if viewer and portal.rstrip("/").lower() != f"https://{urlsplit(app).hostname}":
            viewer = None
        if initial_items and (viewer_layers or viewer):
            viewer_root = initial_items[0]
        items.update(initial_items)
        items.update(viewer_layers)
    if source:
        fingerprint, source_items, source_services = source_inventory(source)
        services.update(source_services)
        items.update(source_items)
    else:
        holds.add("Supply the app source checkout to generate JavaScript edits.")
    rasters = raster_inventory(source, cog_assets or [])
    client = PortalClient(
        _safe_url(portal or "https://www.arcgis.com", protect_transport=True)
    )
    visited: set[str] = set()
    portal_documents = {}
    service_documents = {}
    basemaps = {}
    series = {}
    while items - visited:
        if len(visited) >= 512:
            raise typer.BadParameter("Portal graph exceeds 512 items.")
        item = min(items - visited)
        visited.add(item)
        try:
            metadata = client.get_json(f"content/items/{item}")
            item_type = metadata.get("type", "")
            document = {
                "item": {
                    k: metadata[k]
                    for k in (*ITEM_KEYS, "url", "access")
                    if k in metadata
                }
            }
            if item_type in {
                "Feature Service",
                "Map Service",
                "Image Service",
                "Vector Tile Service",
            }:
                _document_refs({"url": metadata.get("url")}, items, services, holds)
                if item in viewer_layers and item_type in {"Feature Service", "Map Service"}:
                    data = client.get_json(f"content/items/{item}/data", allow_empty=True)
                    document["data"] = data
                    if viewer and item_type == "Feature Service":
                        viewer_item = (metadata, data)
                        viewer_leaf = str(metadata.get("url", "")).rstrip("/")
                    if data:
                        holds.add(
                            "Verify the Map Viewer layer item settings, including "
                            "filters, symbology and popups, in the migrated app."
                        )
            else:
                data = client.get_json(f"content/items/{item}/data")
                document["data"] = data
                if item_type == "Web Map" and (layers := basemap_dependencies(data)):
                    basemaps[item] = layers
                if viewer and item == viewer_root and item_type == "Web Map":
                    operational = data.get("operationalLayers")
                    if viewer_basemap_layers(data) is None:
                        holds.add("Preserve the saved map's basemap and attribution before generating its viewer.")
                    elif isinstance(operational, list) and len(operational) == 1 and isinstance(operational[0], dict):
                        layer = operational[0]
                        layer_url = layer.get("url")
                        if layer.get("layerType") == "ArcGISFeatureLayer" and isinstance(layer_url, str):
                            viewer_item = (metadata, data)
                            viewer_leaf = layer_url.rstrip("/")
                if (
                    item_type == "Web Mapping Application"
                    and not data
                    and metadata.get("url")
                ):
                    holds.add(
                        f"Portal application {item} registers a deployment URL only. "
                        "Inspect its deployment or supply the source checkout."
                    )
                if item_type == "Web Mapping Application":
                    entries = portal_app_refs(data, items, services, holds)
                    if entries is not None:
                        series[item] = entries
                else:
                    _document_refs(data, items, services, holds)
            portal_documents[item] = plan_digest(document)
        except PortalError as exc:
            raise MigrationError(
                f"Unable to resolve Portal item {item}.", exit_code=EXIT_REMOTE_ERROR
            ) from exc

    # Direct layer links also depend on service-level metadata. Only an explicit
    # reference to the catalog brings its other layers into the migration.
    catalog_layers: dict[str, dict[str, Any]] = {}
    services = {_safe_url(url) for url in services}
    roots: dict[str, set[int]] = {}
    for url in services:
        if match := VECTOR_SERVICE.fullmatch(url):
            selected_ids = roots.setdefault(match[1], set())
            if match[2] is not None:
                selected_ids.add(int(match[2]))
    for root, selected_ids in sorted(roots.items()):
        expand = root in services
        try:
            catalog = client.get_json(root)
        except PortalError as exc:
            if expand:
                raise MigrationError(
                    "Unable to read the source service catalog.",
                    exit_code=EXIT_REMOTE_ERROR,
                ) from exc
            catalog = {}
        if not any(k in catalog for k in SERVICE_KEYS):
            holds.add(f"Unable to verify the source service metadata at {root}.")
            if not expand:
                continue
        reviewed = {
            k: catalog[k] for k in (*SERVICE_KEYS, "capabilities", "maxRecordCount")
            if k in catalog
        }
        for collection in ("layers", "tables"):
            members = catalog.get(collection, [])
            if not expand and isinstance(members, list):
                # An invalid ID makes membership ambiguous even for a selected layer.
                reviewed[collection] = [
                    member for member in members
                    if not isinstance(member, dict) or type(member.get("id")) is not int
                    or member["id"] in selected_ids
                ]
            elif collection in catalog:
                reviewed[collection] = members
        service_documents[root] = plan_digest(reviewed)
        if not expand:
            continue
        services.remove(root)
        holds.add(f"Review app references to the original service root {root}.")
        for entry in catalog.get("layers", []):
            if (
                not isinstance(entry, dict)
                or type(entry.get("id")) is not int
                or entry["id"] < 0
            ):
                holds.add("Service catalog contains a layer without a stable identity.")
                continue
            if (
                entry.get("subLayerIds")
                or entry.get("type") not in (None, "Feature Layer")
                or not entry.get("geometryType")
            ):
                holds.add(f"Inspect non-feature or group layer {root}/{entry['id']}.")
                continue
            leaf = f"{root}/{entry['id']}"
            services.add(leaf)
            catalog_layers[leaf] = entry
            if viewer_leaf == root and len(catalog["layers"]) == 1 and not catalog.get("tables"):
                viewer_leaf = leaf
        if catalog.get("tables"):
            holds.add(f"Review standalone tables and relationships in {root}.")
    if visited:
        holds.add(
            "Rebind the referenced Portal items and check web map behavior in the migrated app."
        )
    actions: list[dict[str, Any]] = []
    formats: list[dict[str, Any]] = []
    for url in sorted(services):
        match = VECTOR_SERVICE.fullmatch(url)
        if match and match[2] is not None:
            service, layer_id = match.groups()
            entry = catalog_layers.get(url)
            try:
                metadata = client.get_json(url)
            except PortalError:
                holds.add(f"Unable to verify the source layer at {url}.")
                continue
            service_documents[url] = plan_digest(
                {
                    k: metadata[k]
                    for k in (
                        *LAYER_KEYS,
                        "id",
                        "capabilities",
                        "maxRecordCount",
                        "advancedQueryCapabilities",
                    )
                    if k in metadata
                }
            )
            geometry = metadata.get("geometryType") or (entry or {}).get("geometryType")
            layer_type = metadata.get("type", "Feature Layer" if entry else None)
            if layer_type != "Feature Layer" or not geometry:
                holds.add(f"Inspect non-feature or group layer {url}.")
                continue
            srid = published_srid(metadata) or published_srid(entry or {})
            if srid is None:
                holds.add(
                    f"Review the coordinate system at {url}. "
                    "The import will use the target default."
                )
            layer_viewer = (
                (viewer, *viewer_item) if viewer and viewer_item and url == viewer_leaf else None
            )
            delivery = vector_delivery(
                client, url, geometry, mode, profile_delivery or layer_viewer is not None
            )
            formats.append(delivery)
            if layer_viewer and delivery["byWorkload"]["readOnlyMap"] == "gRPC":
                deployment_view, item_info, item_data = layer_viewer
                viewer_holds = materialize_layer_viewer(
                    deployment_view.url, url, item_info, item_data, metadata,
                    deployment_view.checkout,
                )
                if viewer_holds is not None:
                    fingerprint = source_inventory(deployment_view.checkout)[0]
                    holds.discard("Supply the app source checkout to generate JavaScript edits.")
                    holds.update(viewer_holds)
            actions.append(layer_action(target, service, int(layer_id), srid))
            if layer_viewer and delivery["byWorkload"]["readOnlyMap"] != "gRPC":
                holds.add("Review the display format before generating a single-layer viewer. The point inventory must be small enough for an interactive feature layer.")
        else:
            if re.search(r"/ImageServer(?:/\d+)?$", url, re.I):
                formats.append(
                    {
                        "source": url,
                        "candidates": ["COG"],
                        "byWorkload": {"readOnlyRaster": "COG"},
                        "condition": "Check raster export rights, source resolution, bands, and processing functions.",
                    }
                )
            holds.add(f"Review service coverage for {url}")
    if not services:
        holds.add("No static operational services found. Inspect runtime requests.")
    inventory = {
        "id": "app-inventory",
        "kind": "app-inventory",
        "write": False,
        "idempotent": True,
        "target": target,
        "mode": mode,
        "sourceDigest": fingerprint,
        **({"deploymentPageDigest": deployment.page_digest} if deployment else {}),
        "portal": client.portal_url,
        "items": sorted(visited),
        **({"mapViewerRootItem": viewer_root} if viewer_root else {}),
        **({"mapViewerLayerItems": viewer_layers} if viewer_layers else {}),
        **({"portalDocumentDigests": portal_documents} if portal_documents else {}),
        **({"serviceMetadataDigests": service_documents} if service_documents else {}),
        **({"basemapLayers": basemaps} if basemaps else {}),
        **({"mapSeriesEntries": series} if series else {}),
        "holds": sorted(holds),
        "formatCandidates": formats,
        **({"cogAssets": rasters} if rasters else {}),
        "publishLayerMetadata": list(AUTHORABLE),
        "publishServiceMetadata": list(SERVICE_AUTHORABLE),
    }
    identity = plan_digest({"inventory": inventory, "imports": actions}).split(":")[1][
        :20
    ]
    plan = MigrationPlan(f"app-{identity}", "app", (inventory, *actions)).to_dict()
    validate_contract("plan", plan)
    return plan


def local_checkout(app: str | PortalDeployment | MapViewerDeployment, source: Path | None) -> Path | None:
    if source:
        return source
    if isinstance(app, MapViewerDeployment):
        return app.checkout if (app.checkout / "index.html").is_file() else None
    if isinstance(app, PortalDeployment) or app.startswith(("https://", "http://")):
        return None
    candidate = Path(app)
    return candidate if candidate.is_dir() else None


def plan_create_command(
    app: str,
    target: str = typer.Option(..., "--target"),
    output: Path = typer.Option(..., "--output"),
    source: Path | None = typer.Option(None, "--source"),
    portal: str | None = typer.Option(None, "--portal"),
    mode: str = typer.Option("honua-native", "--mode"),
    profile_delivery: Annotated[
        bool,
        typer.Option(
            "--profile-delivery",
            help="Request a feature count per vector layer to guide format selection.",
        ),
    ] = False,
    cog_asset: Annotated[
        list[str] | None,
        typer.Option(
            "--cog-asset",
            help="Convert this public GeoTIFF in the output checkout. Repeat for multiple files.",
        ),
    ] = None,
) -> None:
    """Plan the service imports and code handoff for a checkout or Portal app."""
    from .app_source import resolved_app

    with resolved_app(app, source, native=mode == "honua-native") as (app, source):
        checkout = local_checkout(app, source)
        if checkout and output.resolve().is_relative_to(checkout.resolve()):
            raise typer.BadParameter(
                "Store plan and run artifacts outside the source checkout."
            )
        plan = create_plan(
            app, target, mode, source, portal, cog_asset, profile_delivery
        )
        write_new_artifact(output, json.dumps(plan, indent=2) + "\n")
        typer.echo(plan["plan_digest"])
