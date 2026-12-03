"""Discover the layers referenced by an ArcGIS app and plan their import."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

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
from .published_metadata import AUTHORABLE, SERVICE_AUTHORABLE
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
        r"/(?:maps|apps)/([0-9a-fA-F]{32})(?:/(?:about|explore))?/?", parts.path
    )
    return item[1].lower() if item else None


def _portal_input(app: str, portal: str | None) -> tuple[str, list[str]]:
    if item := hub_item_id(app):
        return portal or "https://www.arcgis.com", [item]
    if ITEM.fullmatch(app):
        return portal or "https://www.arcgis.com", [app.lower()]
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
    return portal or origin, [item.lower() for item in ids] + layers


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


def create_plan(
    app: str,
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
    fingerprint = None
    if not app.startswith(("https://", "http://")) and Path(app).is_dir():
        if source is not None:
            raise typer.BadParameter("Use one source directory.")
        source = Path(app)
    elif SERVICE.fullmatch(app.rstrip("/")):
        services.add(_safe_url(app))
    else:
        portal, initial_items = _portal_input(app, portal)
        items.update(initial_items)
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
    while items - visited:
        if len(visited) >= 512:
            raise typer.BadParameter("Portal graph exceeds 512 items.")
        item = min(items - visited)
        visited.add(item)
        try:
            metadata = client.get_json(f"content/items/{item}")
            item_type = metadata.get("type", "")
            if item_type in {
                "Feature Service",
                "Map Service",
                "Image Service",
                "Vector Tile Service",
            }:
                _document_refs({"url": metadata.get("url")}, items, services, holds)
            else:
                data = client.get_json(f"content/items/{item}/data")
                _document_refs(data, items, services, holds)
        except PortalError as exc:
            raise MigrationError(
                f"Unable to resolve Portal item {item}.", exit_code=EXIT_REMOTE_ERROR
            ) from exc

    # A root URL refers to the service catalog. Import each spatial leaf once.
    catalog_layers: dict[str, dict[str, Any]] = {}
    for root in sorted(services.copy()):
        if not re.search(r"/(?:MapServer|FeatureServer)$", root, re.I):
            continue
        services.remove(root)
        root = _safe_url(root)
        try:
            catalog = client.get_json(_safe_url(root))
        except PortalError as exc:
            raise MigrationError(
                "Unable to read the source service catalog.",
                exit_code=EXIT_REMOTE_ERROR,
            ) from exc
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
        if catalog.get("tables"):
            holds.add(f"Review standalone tables and relationships in {root}.")
    if visited:
        holds.add(
            "Rebind the referenced Portal items and check web map behavior in the migrated app."
        )
    actions: list[dict[str, Any]] = []
    formats: list[dict[str, Any]] = []
    for url in sorted(services):
        url = _safe_url(url)
        match = re.fullmatch(r"(.+/(?:FeatureServer|MapServer))/(\d+)", url, re.I)
        if match:
            service, layer = match.groups()
            entry = catalog_layers.get(url)
            geometry = (entry or {}).get("geometryType")
            srid = published_srid(entry) if entry else None
            if srid is None:
                try:
                    metadata = client.get_json(url)
                except PortalError:
                    if entry is None:
                        holds.add(f"Unable to verify the source layer at {url}.")
                        continue
                else:
                    if entry is None and (
                        metadata.get("type") != "Feature Layer"
                        or not metadata.get("geometryType")
                    ):
                        holds.add(f"Inspect non-feature or group layer {url}.")
                        continue
                    geometry = metadata.get("geometryType") or geometry
                    srid = published_srid(metadata)
            if srid is None:
                holds.add(
                    f"Review the coordinate system at {url}. "
                    "The import will use the target default."
                )
            actions.append(layer_action(target, service, int(layer), srid))
            formats.append(
                vector_delivery(client, url, geometry, mode, profile_delivery)
            )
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
        holds.add("No static service references found. Inspect runtime requests.")
    inventory = {
        "id": "app-inventory",
        "kind": "app-inventory",
        "write": False,
        "idempotent": True,
        "target": target,
        "mode": mode,
        "sourceDigest": fingerprint,
        "portal": client.portal_url,
        "items": sorted(visited),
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


def local_checkout(app: str, source: Path | None) -> Path | None:
    if source:
        return source
    if app.startswith(("https://", "http://")):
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
