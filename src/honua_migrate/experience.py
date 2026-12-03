"""Inspect declared map dependencies in a locally cached Experience Builder AppConfig."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import typer

from .app_plan import ITEM
from .contracts import MigrationError
from .services.geoservices_rest import _safe_url


def _portal_root(portal: str) -> str:
    parsed = urlsplit(_safe_url(portal, protect_transport=True))
    if (
        not re.fullmatch(r"[\w.\-:\[\]]+", parsed.netloc, re.ASCII)
        or not re.fullmatch(r"(?:/[\w.~-]+)*/?", parsed.path, re.ASCII)
        or any(part in {".", ".."} for part in parsed.path.split("/"))
    ):
        raise ValueError("Expected a portal root with plain path segments.")
    host = parsed.hostname or ""
    authority = f"[{host}]" if ":" in host else host
    if parsed.port not in (None, 443 if parsed.scheme == "https" else 80):
        authority += f":{parsed.port}"
    return urlunsplit((parsed.scheme, authority, parsed.path.rstrip("/"), "", ""))


def experience_maps(config: dict[str, Any]) -> dict[str, Any]:
    """Count declarations, keeping the Portal namespace and direct widget bindings."""
    if not isinstance(config.get("exbVersion"), str) or not config["exbVersion"]:
        raise typer.BadParameter(
            "Expected an Experience Builder AppConfig with exbVersion."
        )
    for section in ("pages", "widgets", "dataSources"):
        entries = config.get(section)
        if not isinstance(entries, dict) or not all(
            isinstance(v, dict) for v in entries.values()
        ):
            raise typer.BadParameter(
                f"Expected a dictionary of {section} declarations."
            )

    sources: dict[str, tuple[str, str]] = {}
    maps: dict[tuple[str, str], int] = {}
    outputs = other_sources = unresolved_maps = 0
    for key, source in config["dataSources"].items():
        if source.get("isOutputFromWidget") is True:
            outputs += 1
            continue
        if source.get("type") != "WEB_MAP":
            other_sources += 1
            continue
        item, portal = source.get("itemId"), source.get("portalUrl")
        if (
            not isinstance(item, str)
            or not ITEM.fullmatch(item)
            or not isinstance(portal, str)
            or source.get("id", key) != key
        ):
            unresolved_maps += 1
            continue
        try:
            identity = (_portal_root(portal), item.lower())
        except (MigrationError, ValueError):
            unresolved_maps += 1
            continue
        maps.setdefault(identity, 0)
        sources[key] = identity

    widgets = unresolved_bindings = 0
    for widget in config["widgets"].values():
        if widget.get("uri") not in (
            "widgets/arcgis/arcgis-map/",
            "widgets/arcgis/arcgis-map",
        ):
            continue
        widgets += 1
        bindings = widget.get("useDataSources")
        if not isinstance(bindings, list) or not bindings:
            unresolved_bindings += 1
            continue
        direct = set()
        for binding in bindings:
            key = binding.get("dataSourceId") if isinstance(binding, dict) else None
            if (
                isinstance(key, str)
                and key in sources
                and binding.get("mainDataSourceId", key) == key
            ):
                direct.add(sources[key])
            else:
                unresolved_bindings += 1
        for identity in direct:
            maps[identity] += 1
    return {
        "pageCount": len(config["pages"]),
        "widgetCount": len(config["widgets"]),
        "mapWidgetCount": widgets,
        "mapItems": [
            {"portal": portal, "itemId": item, "directMapWidgets": count}
            for (portal, item), count in sorted(maps.items())
        ],
        "widgetOutputSourceCount": outputs,
        "otherSourceCount": other_sources,
        "unresolvedWebMapCount": unresolved_maps,
        "unresolvedMapBindingCount": unresolved_bindings,
    }


def experience_command(config: Path) -> None:
    """Inventory web maps and their direct map-widget bindings in a local config.json."""
    try:
        document = json.loads(config.read_bytes())
    except (OSError, ValueError, RecursionError) as exc:
        raise typer.BadParameter("Could not read a local JSON AppConfig.") from exc
    if not isinstance(document, dict):
        raise typer.BadParameter("Expected an Experience Builder AppConfig object.")
    typer.echo(json.dumps(experience_maps(document), indent=2))
