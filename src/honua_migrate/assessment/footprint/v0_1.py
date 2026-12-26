"""Emitter for the published AssessmentFootprint.json contract (v0.2).

v0.2 is additive over v0.1: it populates the optional top-level
``dependencyEdges`` array (webmap -> service -> layer) the v0.1 schema reserved
but left empty, so batch orchestration can order migrations. The artifact shape
is otherwise unchanged and validates against both v0.1 readers (edges ignored)
and the v0.2 schema.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import math
from typing import Any
from urllib.parse import urlparse, urlsplit, urlunsplit

from honua_migrate.assessment.diagnostics import Diagnostic
from honua_migrate.assessment.footprint.binding import BindingPlan
from honua_migrate.assessment.footprint.licensing import (
    licensing_facet_to_dict,
    portal_licensing_to_dict,
    server_licensing_to_dict,
)
from honua_migrate.assessment.portal.classification import CATEGORY_UNKNOWN
from honua_migrate.assessment.portal.models import (
    FederatedServer,
    FederationInfo,
    ItemRecord,
    PortalScanResult,
)
from honua_migrate.assessment.server._safe import credential_free_url
from honua_migrate.assessment.server.models import (
    LayerDetail,
    LayerRecord,
    LockInDetail,
    ScanDiagnostic,
    ServerScanResult,
    ServiceRecord,
)

SCHEMA_VERSION = "v0.2"
PRODUCER_NAME = "honua-esri-assess"

#: Dependency-edge relation tags emitted at v0.2.
RELATION_WEBMAP_SERVICE = "webmap-references-service"
RELATION_SERVICE_LAYER = "service-contains-layer"

#: Cross-repo handoff target for geoprocessing migration. GPServer/GP task
#: migration is owned by honua-sdk-python's ArcPy scanner/translator/runner;
#: this repo only records a read-only pointer at it, never the translation.
GP_HANDOFF_TARGET = "honua-sdk-python:arcpy"
GP_HANDOFF_NOTE = (
    "Geoprocessing migration is handled by honua-sdk-python's ArcPy "
    "scanner/translator/runner; this footprint only records a pointer."
)

__all__ = [
    "SCHEMA_VERSION",
    "PRODUCER_NAME",
    "RELATION_WEBMAP_SERVICE",
    "RELATION_SERVICE_LAYER",
    "GP_HANDOFF_TARGET",
    "GP_HANDOFF_NOTE",
    "licensing_facet_to_dict",
    "portal_licensing_to_dict",
    "server_licensing_to_dict",
    "to_footprint_v0_1",
]

DIAGNOSTIC_CODE_MAP = {
    "portal.users.skipped": "partial-coverage",
    "portal.users.forbidden": "missing-permission",
    "portal.users.rate-limited": "rate-limited",
    "portal.users.failed": "partial-coverage",
    "portal.groups.forbidden": "missing-permission",
    "portal.groups.rate-limited": "rate-limited",
    "portal.groups.failed": "partial-coverage",
    "portal.items.forbidden": "missing-permission",
    "portal.items.rate-limited": "rate-limited",
    "portal.items.failed": "partial-coverage",
    "portal.item-probe.forbidden": "missing-permission",
    "portal.item-probe.rate-limited": "rate-limited",
    "portal.item-probe.failed": "unresolved-reference",
    "portal.org-id.missing": "partial-coverage",
    "portal.federation.forbidden": "missing-permission",
    "portal.federation.rate-limited": "rate-limited",
    "portal.federation.failed": "partial-coverage",
}

SERVER_DIAGNOSTIC_CODE_MAP = {
    "server.auth": "missing-permission",
    "server.forbidden": "missing-permission",
    "server.info.partial": "partial-coverage",
    "server.folder.connection": "partial-coverage",
    "server.folder.forbidden": "missing-permission",
    "server.folder.error": "partial-coverage",
    "server.folder.nested": "partial-coverage",
    "server.folder.rate-limited": "rate-limited",
    "server.not-found": "partial-coverage",
    "server.rate-limited": "rate-limited",
    "server.service.deep-failed": "partial-coverage",
    "server.service.malformed": "unsupported-item-type",
    "server.service.missing-permission": "missing-permission",
    "server.service.rate-limited": "rate-limited",
    "server.service.unknown-type": "unsupported-item-type",
}


def to_footprint_v0_1(
    result: PortalScanResult | ServerScanResult,
    *,
    tool_version: str,
    generated_at: datetime | None = None,
    captured_at: datetime | None = None,
    target_url: str | None = None,
    binding_plan: BindingPlan | None = None,
) -> dict[str, Any]:
    """Return a JSON-serializable AssessmentFootprint.json v0.1 object.

    ``binding_plan`` is an additive v0.2 server-only facet: when supplied (the
    admin usage pull ran and reached the Admin-API), the usage-ranked service
    ordering and per-dataset binding-mode recommendations are emitted under
    ``server.bindingPlan``. It is ignored for portal scans.
    """

    if isinstance(result, PortalScanResult):
        return _portal_to_footprint(
            result,
            tool_version=tool_version,
            generated_at=generated_at,
        )
    if isinstance(result, ServerScanResult):
        return _server_to_footprint(
            result,
            tool_version=tool_version,
            generated_at=generated_at,
            captured_at=captured_at,
            target_url=target_url,
            binding_plan=binding_plan,
        )
    raise TypeError(f"unsupported v0.1 footprint source: {type(result).__name__}")


def _portal_to_footprint(
    result: PortalScanResult,
    *,
    tool_version: str,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    emitted_at = _utc(generated_at or datetime.now(timezone.utc))
    captured_at = _utc(result.captured_at)
    item_counts = Counter(item.item_type or "Unknown" for item in result.items)
    content_type_counts = Counter(
        item.content_category or CATEGORY_UNKNOWN for item in result.items
    )
    sharing_summary = Counter(_sharing_value(item.access) for item in result.items)

    footprint: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _format_rfc3339(emitted_at),
        "tool": {"name": PRODUCER_NAME, "version": tool_version},
        "source": {
            "kind": "arcgis-online",
            "locator": _portal_locator(result.org.portal_url, result.org.id),
            "capturedAt": _format_rfc3339(captured_at),
        },
        "portal": {
            "orgId": result.org.id or "unknown",
            "orgUrl": result.org.portal_url,
            "itemCounts": dict(sorted(item_counts.items())),
            "contentTypeCounts": dict(sorted(content_type_counts.items())),
            "sharingSummary": {
                "private": sharing_summary.get("private", 0),
                "org": sharing_summary.get("org", 0),
                "public": sharing_summary.get("public", 0),
                "shared": sharing_summary.get("shared", 0),
            },
        },
        "inventory": [_portal_item_to_dict(item) for item in result.items],
        "counts": {
            "items": {
                "portal-item": len(result.items),
                "server-service": 0,
                "filegdb-feature-class": 0,
            },
            "layers": 0,
            "featureClasses": 0,
        },
        "diagnostics": [
            _portal_diagnostic_to_dict(diagnostic)
            for diagnostic in result.diagnostics
        ],
    }
    # Additive v0.2 federation facet: portal + federated server URLs, their
    # assigned hosting/federated roles, and any advanced server roles
    # (GeoEvent / GeoAnalytics / Notebook / Knowledge) advertised read-only.
    # Emitted only when the documented federation surface was reachable and
    # returned servers, so unfederated/AGOL orgs and v0.1 readers are unchanged.
    federation = _portal_federation_to_dict(result.federation)
    if federation is not None:
        footprint["portal"]["federation"] = federation
    edges = _portal_dependency_edges(result.items)
    if edges:
        footprint["dependencyEdges"] = edges
    return footprint


def _server_to_footprint(
    result: ServerScanResult,
    *,
    tool_version: str,
    generated_at: datetime | None = None,
    captured_at: datetime | None = None,
    target_url: str | None = None,
    binding_plan: BindingPlan | None = None,
) -> dict[str, Any]:
    generated_stamp = _utc(generated_at or datetime.now(timezone.utc))
    captured_stamp = _utc(captured_at or generated_stamp)
    service_counts = Counter(service.service_type for service in result.services)
    omitted = _services_omitted_from_inventory(result.diagnostics)
    retained_services = [
        service
        for service in result.services
        if _service_identity(service) not in omitted
    ]
    inventory = [_server_service_to_dict(service) for service in retained_services]
    diagnostics = [
        _server_diagnostic_to_dict(diagnostic)
        for diagnostic in result.diagnostics
    ]

    server: dict[str, Any] = {
        "folders": [folder.name for folder in result.folders],
        "serviceCounts": {
            service_type: service_counts[service_type]
            for service_type in sorted(service_counts)
        },
    }
    version = result.info.current_version or result.info.full_version
    if version:
        server["version"] = version
    # Additive v0.2 planning facet: usage-ranked migration ordering plus
    # per-dataset binding-mode recommendations, populated only when the
    # read-only Admin-API usage pull ran and reached the endpoints. Omitted
    # otherwise so plain scans and v0.1 readers are unchanged.
    if binding_plan is not None and (
        binding_plan.usage_ranked_services or binding_plan.dataset_bindings
    ):
        server["bindingPlan"] = binding_plan.to_dict()

    footprint: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _format_rfc3339(generated_stamp),
        "tool": {"name": PRODUCER_NAME, "version": tool_version},
        "source": {
            "kind": "arcgis-server",
            "locator": _server_locator(result.info.url or target_url or ""),
            "capturedAt": _format_rfc3339(captured_stamp),
        },
        "server": server,
        "inventory": inventory,
        "counts": {
            "items": {
                "portal-item": 0,
                "server-service": len(inventory),
                "filegdb-feature-class": 0,
            },
            "layers": sum(item["layerCount"] for item in inventory),
            "featureClasses": 0,
        },
        "diagnostics": diagnostics,
    }
    edges = _server_dependency_edges(retained_services)
    if edges:
        footprint["dependencyEdges"] = edges
    return footprint


def _portal_item_to_dict(item: ItemRecord) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": "portal-item",
        "id": item.id,
        "type": item.item_type or "Unknown",
        "contentCategory": item.content_category or CATEGORY_UNKNOWN,
        "owner": item.owner or "unknown",
        "title": item.title or item.id,
        "sharing": _sharing_value(item.access),
        "modified": item.modified or "1970-01-01T00:00:00Z",
        "dependencies": [],
    }
    extent = _extent_from_item(item)
    if extent:
        payload["extent"] = extent
    return payload


def _portal_diagnostic_to_dict(diagnostic: Diagnostic) -> dict[str, Any]:
    code = DIAGNOSTIC_CODE_MAP.get(diagnostic.code, "partial-coverage")
    payload: dict[str, Any] = {
        "code": code,
        "severity": _severity(diagnostic.severity),
        "message": diagnostic.message,
        "scope": _diagnostic_scope(diagnostic),
    }
    if code == "missing-permission":
        payload["hint"] = (
            "Re-run with an ArcGIS Online token that can read the missing "
            "organization resources."
        )
    return payload


_ROOT_FOLDER_SENTINEL = "_root"


def _service_identity(service: ServiceRecord) -> tuple[str, str, str]:
    return (service.folder or _ROOT_FOLDER_SENTINEL, service.name, service.service_type)


def _services_omitted_from_inventory(
    diagnostics: tuple[ScanDiagnostic, ...],
) -> set[tuple[str, str, str]]:
    terminal_codes = {
        "server.auth",
        "server.forbidden",
        "server.rate-limited",
        "server.service.missing-permission",
        "server.service.rate-limited",
    }
    omitted: set[tuple[str, str, str]] = set()
    prefix = "services/"
    for diag in diagnostics:
        if diag.code not in terminal_codes or not diag.field:
            continue
        if not diag.field.startswith(prefix):
            continue
        parts = diag.field[len(prefix) :].split("/")
        if len(parts) >= 3:
            folder, name, service_type = parts[0], parts[1], parts[2]
            omitted.add((folder or _ROOT_FOLDER_SENTINEL, name, service_type))
    return omitted


def _server_service_to_dict(service: ServiceRecord) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": "server-service",
        "serviceUrl": credential_free_url(service.url),
        "serviceType": service.service_type,
        "folder": service.folder or "",
        "layerCount": len(service.layers),
    }
    # Additive v0.2 fields: the coarse migration bucket for the raw service type
    # (so non-feature/map services are classified, never silently dropped) plus
    # any advertised OGC interfaces. Unknown service types surface as
    # ``serviceKind: "other"``. Empty capability lists are omitted to keep
    # artifacts for plain feature/map services unchanged.
    payload["serviceKind"] = service.kind
    if service.capabilities:
        payload["capabilities"] = sorted(set(service.capabilities))
    if service.ogc_capabilities:
        payload["ogcCapabilities"] = list(service.ogc_capabilities)
    # Additive v0.2 per-layer schema/behavior detail. Emitted only when the
    # layer-detail probe actually resolved a layer body, so plain deep probes
    # (and v0.1 readers) are unchanged.
    layer_details = [
        _server_layer_detail_to_dict(layer)
        for layer in (*service.layers, *service.tables)
        if layer.detail is not None
    ]
    if layer_details:
        payload["layers"] = layer_details
    # Additive v0.2 cross-repo handoff for geoprocessing services. GPServer
    # migration is owned by honua-sdk-python's ArcPy pipeline, so the footprint
    # records only a pointer (service URL + any known task names + a note).
    # Emitted for GP services exclusively; v0.1/v0.2 readers ignore the field.
    handoff = _gp_migration_handoff(service)
    if handoff is not None:
        payload["migrationHandoff"] = handoff
    # Additive v0.2 hard lock-in enumeration. Utility Network / Parcel Fabric /
    # LRS are surfaced with their observed extent (counts) so the verdict can
    # report detail, not just presence. Omitted when the service carries none,
    # so plain feature/map services and v0.1 readers are unchanged.
    lock_ins = [_lock_in_to_dict(lock_in) for lock_in in service.lock_ins]
    if lock_ins:
        payload["lockIns"] = lock_ins
    return payload


def _lock_in_to_dict(lock_in: LockInDetail) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": lock_in.kind}
    if lock_in.feature_class_count is not None:
        payload["featureClassCount"] = lock_in.feature_class_count
    if lock_in.domain_network_count is not None:
        payload["domainNetworkCount"] = lock_in.domain_network_count
    if lock_in.rule_count is not None:
        payload["ruleCount"] = lock_in.rule_count
    if lock_in.network_count is not None:
        payload["networkCount"] = lock_in.network_count
    return payload


def _gp_migration_handoff(service: ServiceRecord) -> dict[str, Any] | None:
    """Return a cross-repo migration-handoff pointer for a GPServer service.

    Returns ``None`` for any non-geoprocessing service so the additive field is
    present only where it applies. The pointer is fully read-only: it captures
    the credential-free service URL, the geoprocessing task names already read
    from the service body (if a deep probe ran), and a note that the ArcPy
    translation lives in honua-sdk-python. No task is crawled or translated.
    """

    if service.kind != "geoprocessingService":
        return None
    handoff: dict[str, Any] = {
        "target": GP_HANDOFF_TARGET,
        "serviceUrl": credential_free_url(service.url),
        "note": GP_HANDOFF_NOTE,
    }
    if service.gp_tasks:
        handoff["taskNames"] = list(service.gp_tasks)
    return handoff


def _server_layer_detail_to_dict(layer: LayerRecord) -> dict[str, Any]:
    detail = layer.detail or LayerDetail()
    payload: dict[str, Any] = {"id": layer.id, "name": layer.name}
    if detail.fields:
        payload["fields"] = [_field_detail_to_dict(field) for field in detail.fields]
    if detail.relationships:
        payload["relationships"] = [
            _relationship_to_dict(rel) for rel in detail.relationships
        ]
    if detail.subtype_count:
        payload["subtypeCount"] = detail.subtype_count
    if detail.has_attachments is not None:
        payload["hasAttachments"] = detail.has_attachments
    editor_tracking = _editor_tracking_to_dict(detail)
    if editor_tracking is not None:
        payload["editorTracking"] = editor_tracking
    if detail.renderer_type:
        payload["rendererType"] = detail.renderer_type
    if detail.has_labels is not None:
        payload["hasLabels"] = detail.has_labels
    if detail.has_popups is not None:
        payload["hasPopups"] = detail.has_popups
    if detail.definition_query:
        payload["definitionQuery"] = detail.definition_query
    sr = _spatial_reference_to_dict(detail.spatial_reference)
    if sr is not None:
        payload["sr"] = sr
    versioning = _versioning_to_dict(detail)
    if versioning is not None:
        payload["versioning"] = versioning
    attribute_rules = _attribute_rules_to_dict(detail)
    if attribute_rules is not None:
        payload["attributeRules"] = attribute_rules
    return payload


def _field_detail_to_dict(field: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": field.name}
    if field.type:
        payload["type"] = field.type
    if field.alias:
        payload["alias"] = field.alias
    if field.nullable is not None:
        payload["nullable"] = field.nullable
    if field.domain_type:
        payload["domainType"] = field.domain_type
    if field.domain_name:
        payload["domainName"] = field.domain_name
    if field.editor_tracking:
        payload["editorTracking"] = True
    return payload


def _relationship_to_dict(rel: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if rel.id is not None:
        payload["id"] = rel.id
    if rel.name:
        payload["name"] = rel.name
    if rel.related_table_id is not None:
        payload["relatedTableId"] = rel.related_table_id
    if rel.cardinality:
        payload["cardinality"] = rel.cardinality
    if rel.role:
        payload["role"] = rel.role
    return payload


def _editor_tracking_to_dict(detail: LayerDetail) -> dict[str, Any] | None:
    tracking = detail.editor_tracking
    if tracking is None:
        return None
    payload: dict[str, Any] = {"enabled": tracking.enabled}
    if tracking.creator_field:
        payload["creatorField"] = tracking.creator_field
    if tracking.creation_date_field:
        payload["creationDateField"] = tracking.creation_date_field
    if tracking.editor_field:
        payload["editorField"] = tracking.editor_field
    if tracking.edit_date_field:
        payload["editDateField"] = tracking.edit_date_field
    return payload


def _versioning_to_dict(detail: LayerDetail) -> dict[str, Any] | None:
    versioning = detail.versioning
    if versioning is None:
        return None
    payload: dict[str, Any] = {}
    if versioning.mode:
        payload["mode"] = versioning.mode
    if versioning.archived is not None:
        payload["archived"] = versioning.archived
    return payload or None


def _attribute_rules_to_dict(detail: LayerDetail) -> dict[str, Any] | None:
    rules = detail.attribute_rules
    if rules is None:
        return None
    payload: dict[str, Any] = {}
    if rules.present is not None:
        payload["present"] = rules.present
    if rules.count is not None:
        payload["count"] = rules.count
    return payload or None


def _spatial_reference_to_dict(sr: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(sr, dict):
        return None
    out: dict[str, Any] = {}
    wkid = sr.get("wkid")
    if isinstance(wkid, int) and not isinstance(wkid, bool):
        out["wkid"] = wkid
    latest = sr.get("latestWkid")
    if isinstance(latest, int) and not isinstance(latest, bool):
        out["latestWkid"] = latest
    wkt = sr.get("wkt")
    if isinstance(wkt, str) and wkt:
        out["wkt"] = wkt
    return out or None


def _portal_federation_to_dict(
    federation: FederationInfo | None,
) -> dict[str, Any] | None:
    """Render the federation topology block for the portal facet.

    Returns ``None`` when no federation was discovered so the additive block is
    omitted. Server URLs are run through ``credential_free_url`` again here as a
    defense-in-depth measure even though the scanner already redacts them.
    """

    if federation is None or not federation.servers:
        return None
    servers = [_federated_server_to_dict(server) for server in federation.servers]
    servers.sort(key=lambda entry: entry["url"])
    advanced_roles = sorted(
        {role for server in federation.servers for role in server.advanced_roles}
    )
    payload: dict[str, Any] = {"servers": servers}
    if advanced_roles:
        payload["advancedRoles"] = advanced_roles
    return payload


def _federated_server_to_dict(server: FederatedServer) -> dict[str, Any]:
    payload: dict[str, Any] = {"url": credential_free_url(server.url)}
    role = _federation_role(server)
    if role is not None:
        payload["role"] = role
    if server.functions:
        payload["functions"] = list(server.functions)
    if server.advanced_roles:
        payload["advancedRoles"] = list(server.advanced_roles)
    return payload


def _federation_role(server: FederatedServer) -> str | None:
    """Coarse hosting/federated role for a federated server.

    Prefers the explicit ``isHosted`` flag, then falls back to the
    ``serverRole`` token (e.g. ``HOSTING_SERVER`` / ``FEDERATED_SERVER``).
    """

    if server.is_hosted is True:
        return "hosting"
    role = (server.server_role or "").strip().upper()
    if "HOSTING" in role:
        return "hosting"
    if "FEDERATED" in role:
        return "federated"
    if server.is_hosted is False:
        return "federated"
    return None


def _portal_dependency_edges(items: list[ItemRecord]) -> list[dict[str, str]]:
    """Derive webmap -> service dependency edges from scanned portal items.

    Only edges whose target resolves to another scanned portal item id are
    emitted, so every node referenced by an edge is present in the artifact and
    the graph stays prospect-safe and consumable for ordering.
    """

    known_ids = {item.id for item in items if item.id}
    edges: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if (item.item_type or "") != "Web Map" or not item.id:
            continue
        for dependency in item.dependencies:
            target = str(dependency)
            if not target or target == item.id or target not in known_ids:
                continue
            key = (item.id, target)
            if key in seen:
                continue
            seen.add(key)
            edges.append(
                {
                    "from": item.id,
                    "to": target,
                    "relation": RELATION_WEBMAP_SERVICE,
                }
            )
    edges.sort(key=lambda edge: (edge["from"], edge["to"]))
    return edges


def _server_dependency_edges(
    services: list[ServiceRecord],
) -> list[dict[str, str]]:
    """Derive service -> layer dependency edges from retained server services."""

    edges: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for service in services:
        service_url = credential_free_url(service.url)
        if not service_url:
            continue
        for layer in service.layers:
            layer_id = getattr(layer, "id", None)
            if layer_id is None:
                continue
            target = f"{service_url}#{layer_id}"
            key = (service_url, target)
            if key in seen:
                continue
            seen.add(key)
            edges.append(
                {
                    "from": service_url,
                    "to": target,
                    "relation": RELATION_SERVICE_LAYER,
                }
            )
    edges.sort(key=lambda edge: (edge["from"], edge["to"]))
    return edges


def _server_diagnostic_to_dict(diagnostic: ScanDiagnostic) -> dict[str, Any]:
    return {
        "code": SERVER_DIAGNOSTIC_CODE_MAP.get(diagnostic.code, "partial-coverage"),
        "severity": _severity(diagnostic.severity),
        "message": diagnostic.message,
        "scope": diagnostic.field or "arcgis-server",
    }


def _server_locator(value: str) -> str:
    safe = credential_free_url(value)
    parts = urlsplit(safe)
    if not parts.scheme or not parts.netloc:
        return safe
    path = parts.path.rstrip("/")
    lowered = path.lower()
    if lowered.endswith("/rest/services"):
        canonical_path = path
    elif lowered.endswith("/rest"):
        canonical_path = f"{path}/services"
    elif lowered.endswith("/arcgis") or lowered == "":
        canonical_path = f"{path or '/arcgis'}/rest/services"
    else:
        canonical_path = path
    return urlunsplit((parts.scheme, parts.netloc, canonical_path, "", ""))


def _portal_locator(portal_url: str, org_id: str | None) -> str:
    host = urlparse(portal_url).netloc
    return f"{host}/{org_id or 'unknown'}"


def _sharing_value(access: str | None) -> str:
    if access in {"private", "org", "public", "shared"}:
        return access
    return "private"


def _severity(value: str) -> str:
    if value == "warning":
        return "warn"
    if value in {"info", "warn", "error"}:
        return value
    return "warn"


def _diagnostic_scope(diagnostic: Diagnostic) -> str:
    item_id = diagnostic.context.get("itemId") if diagnostic.context else None
    if item_id:
        return str(item_id)
    return "arcgis-online"


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _extent_from_item(item: ItemRecord) -> dict[str, Any] | None:
    extent = getattr(item, "extent", None)
    if not isinstance(extent, list):
        return None
    bbox: list[float] | None = None
    if len(extent) == 4 and all(_is_finite_number(value) for value in extent):
        bbox = [float(value) for value in extent]
    elif (
        len(extent) == 2
        and all(isinstance(pair, list) and len(pair) == 2 for pair in extent)
        and all(_is_finite_number(value) for pair in extent for value in pair)
    ):
        bbox = [
            float(extent[0][0]),
            float(extent[0][1]),
            float(extent[1][0]),
            float(extent[1][1]),
        ]
    if bbox is None:
        return None
    return {"bbox": bbox, "crs": {"wkid": 4326}}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _format_rfc3339(value: datetime) -> str:
    value = _utc(value).replace(microsecond=0)
    return value.isoformat().replace("+00:00", "Z")
