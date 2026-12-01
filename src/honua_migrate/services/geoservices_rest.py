"""Safe CLI client for Honua's GeoServices REST import API.

The source service is only ever discovered by the server.  This module
does not issue requests to it directly, which keeps planning read-only and
centralises SSRF protection in the Honua server endpoint.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Self
from urllib.parse import urlsplit, urlunsplit

import requests
import typer

from honua_migrate.assessment.redaction import sanitize_handoff_url
from honua_migrate.contract_validation import assert_artifact_safe, validate_contract
from honua_migrate.contracts import EXIT_PARTIAL, MigrationError, MigrationPlan
from honua_migrate.services import sdk_import
from honua_migrate.services.target_readiness import TargetReadinessError, preflight_target

ARTIFACT_VERSION = "honua.arcgis-service-migration/v1"
API_PREFIX = "/api/v1/admin/import/geoservices"
RETRYABLE_STATUS_CODES = {429, 502, 503, 504}
# GeoServices import enum, not the unrelated file-import status enum.
# Honua.Core/Features/Migration/Abstractions/GeoservicesImportProgress.cs, 2026.1.
STATUS_CONTRACT = "honua.geoservices-import-status/2026.1"
JOB_STATUSES = (
    "queued", "discovering", "retrieving-features", "creating-table",
    "inserting-features", "publishing", "copying-attachments", "validating",
    "completed", "needs-review", "failed", "cancelled",
)
TERMINAL_JOB_STATUSES = {"completed", "needs-review", "failed", "cancelled"}
STATUS_NAMES = {name.replace("-", ""): name for name in JOB_STATUSES}
STATUS_NAMES.update({"canceled": "cancelled", "processing": "processing"})
RESUME_INCOMPLETE_EXIT = 10


def normalize_job_status(value: object) -> str:
    """Accept current numeric and named wire forms, never guess unknown states."""
    if type(value) is int:
        return JOB_STATUSES[value] if 0 <= value < len(JOB_STATUSES) else "unknown"
    if isinstance(value, str):
        return STATUS_NAMES.get(value.strip().lower().replace("-", "").replace("_", ""), "unknown")
    return "unknown"


geoservices_app = typer.Typer(
    help="Discover, plan, and import GeoServices REST FeatureServer or MapServer services.",
    no_args_is_help=True,
)


class GeoServicesMigrationError(MigrationError):
    """An actionable, secret-safe error returned by the migration client."""


class _PollingDeadlineExpired(GeoServicesMigrationError):
    """Internal control flow: emit the last safe status as a timeout receipt."""


class PartialApplyError(GeoServicesMigrationError):
    """At least one import was queued. The receipt is already on stdout."""

    def __init__(self, message: str) -> None:
        super().__init__(message, exit_code=EXIT_PARTIAL)


_SERVER_TABLE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,62}$")


def _allow_insecure_http_option() -> Any:
    """Opt in to sending the Honua API key over non-loopback HTTP."""

    return typer.Option(
        False,
        "--allow-insecure-http",
        help="Send the Honua API key to a non-loopback http:// URL.",
    )


def _api_key_option() -> Any:
    """The Honua API key comes from HONUA_API_KEY; a command-line value would land in shell history."""

    return typer.Option(
        None,
        "--api-key",
        envvar="HONUA_API_KEY",
        hidden=True,
        callback=_api_key_from_environment_only,
    )


def _api_key_from_environment_only(ctx: typer.Context, param: typer.CallbackParam, value: str | None) -> str | None:
    # Typer ships its own click, so compare the source by name rather than by enum identity.
    source = ctx.get_parameter_source(param.name) if param.name else None
    if getattr(source, "name", None) == "COMMANDLINE":
        raise typer.BadParameter("Set the Honua API key in HONUA_API_KEY instead of passing it on the command line.")
    return value


def _loopback_host(hostname: str) -> bool:
    host = hostname.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _safe_url(
    value: str,
    *,
    allow_relative: bool = False,
    protect_transport: bool = False,
    allow_insecure_http: bool = False,
) -> str:
    lower_value = value.lower()
    if (
        not value
        or any(char.isspace() or char == "\\" for char in value)
        or any(encoded in lower_value for encoded in ("%00", "%0a", "%0d"))
    ):
        raise GeoServicesMigrationError("URLs must not be blank or contain whitespace controls.")
    parsed = urlsplit(value)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise GeoServicesMigrationError("URLs must not contain credentials, query strings, or fragments.")
    if allow_relative:
        if (
            parsed.scheme
            or parsed.netloc
            or not parsed.path.startswith("/")
            or ".." in parsed.path.split("/")
        ):
            raise GeoServicesMigrationError("Server paths must be absolute paths.")
    else:
        try:
            port = parsed.port
        except ValueError as exc:
            raise GeoServicesMigrationError("URL port is invalid.") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or port == 0:
            raise GeoServicesMigrationError(
                "HONUA_URL and service URLs must be absolute HTTP(S) URLs."
            )
        if protect_transport and parsed.scheme != "https":
            if not (_loopback_host(parsed.hostname) or allow_insecure_http):
                raise GeoServicesMigrationError(
                    "Honua URL must use HTTPS. HTTP is allowed for loopback, "
                    "or pass --allow-insecure-http."
                )
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _get_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise GeoServicesMigrationError(f"{name} must be set or supplied explicitly.")
    return value


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _redact(item)
            for key, item in value.items()
            if re.search(
                r"password|secret|token|authorization|credential|api[_-]?key|x-api-key",
                str(key),
                flags=re.IGNORECASE,
            )
            is None
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str) and value.lower().startswith(("http://", "https://")):
        return sanitize_handoff_url(value)
    return value


def _validate_shared_contract(name: str, data: Mapping[str, Any]) -> None:
    try:
        validate_contract(name, data)
    except MigrationError as exc:
        raise GeoServicesMigrationError(str(exc)) from exc


def _plan_id(request: Mapping[str, Any]) -> str:
    """Return the foundation-compatible identity for a canonical plan payload."""
    try:
        canonical = json.dumps(
            request,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise GeoServicesMigrationError("Plan request is not canonical JSON.") from exc
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def _validate_secret_reference(reference: str | None) -> str | None:
    if reference is None:
        return None
    environment_reference = re.fullmatch(r"env:[A-Za-z_][A-Za-z0-9_]*", reference)
    provider_reference = re.fullmatch(
        r"(?!env:)[A-Za-z][A-Za-z0-9_.-]*:[A-Za-z0-9][A-Za-z0-9_./@+:-]*",
        reference,
        flags=re.IGNORECASE,
    )
    if environment_reference is None and provider_reference is None:
        raise GeoServicesMigrationError(
            "Credential must be a provider secret reference such as env:VARIABLE_NAME."
        )
    return reference


def _write_json(path: Path, data: Mapping[str, Any], *, force: bool = False) -> None:
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(_redact(data), indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

        if force:
            os.replace(temporary, path)
            temporary = None
        else:
            # Creating the hard link is atomic and fails if the destination exists.
            os.link(temporary, path)
            temporary.unlink()
            temporary = None
    except FileExistsError as exc:
        raise GeoServicesMigrationError(
            "Refusing to overwrite an existing artifact; use --force."
        ) from exc
    except OSError as exc:
        raise GeoServicesMigrationError("Could not write the requested artifact.") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _preflight_output(path: Path | None, *, force: bool) -> None:
    if path is not None and path.exists() and not force:
        raise GeoServicesMigrationError(
            "Refusing to overwrite an existing artifact; use --force."
        )


def _read_artifact(path: Path) -> tuple[str, dict[str, Any], dict[str, Any]]:
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GeoServicesMigrationError("Could not read the requested plan artifact.") from exc
    if not isinstance(artifact, dict):
        raise GeoServicesMigrationError("Plan artifact is not a supported GeoServices REST migration plan.")
    stored_id = artifact.get("id")
    if not isinstance(stored_id, str) or not stored_id.startswith("arcgis-plan-"):
        raise GeoServicesMigrationError("Plan artifact has no supported immutable plan ID.")
    _validate_shared_contract("plan", artifact)
    actions = artifact.get("actions")
    action = actions[0] if isinstance(actions, list) and len(actions) >= 1 else None
    request = action.get("request") if isinstance(action, dict) else None
    if (
        artifact.get("service") != "arcgis"
        or artifact.get("safety_mode") != "plan"
        or not isinstance(actions, list)
        or not isinstance(action, dict)
        or action.get("kind") != "arcgis-service-import"
        or not isinstance(request, dict)
    ):
        raise GeoServicesMigrationError("Plan artifact has no valid request.")
    contract = MigrationPlan(
        id=stored_id,
        service="arcgis",
        actions=tuple(actions),
    )
    if not contract.verify(artifact):
        raise GeoServicesMigrationError("Plan artifact was modified after it was reviewed.")
    return stored_id, request, artifact


def _import_payloads(artifact: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Import requests with relationship evidence removed so it is not sent to Honua."""

    actions = artifact.get("actions")
    if not isinstance(actions, list) or len(actions) < 1:
        raise GeoServicesMigrationError("Plan artifact has no valid request.")
    payloads: list[dict[str, Any]] = []
    for action in actions:
        if not isinstance(action, dict) or action.get("kind") != "arcgis-service-import":
            raise GeoServicesMigrationError("Plan artifact has no valid request.")
        request = action.get("request")
        if not isinstance(request, dict):
            raise GeoServicesMigrationError("Plan artifact has no valid request.")
        payloads.append({key: value for key, value in request.items() if key != "relationships"})
    return payloads


def _table_name_from_layer(name: str, layer_id: int) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return (cleaned[:48] or f"layer_{layer_id}")


def _derived_table_name(name: str, layer_id: int) -> str:
    """Table name the server will accept for a related layer.

    ImportValidationHelpers requires a letter first, then [A-Za-z0-9_], at most
    63 characters. A layer title such as "2019 Inspections" would otherwise
    queue the origin and then fail the related start.
    """

    cleaned = _table_name_from_layer(name, layer_id)
    if cleaned[:1].isdigit():
        cleaned = f"t_{cleaned}"
    cleaned = cleaned[:63]
    if _SERVER_TABLE_NAME.fullmatch(cleaned) is None:
        raise GeoServicesMigrationError(
            f"Related layer {layer_id} has no table name the server will accept."
        )
    return cleaned


def _relationship_records(origin_layer_id: int, layer_document: Mapping[str, Any]) -> list[dict[str, Any]]:
    relationships = layer_document.get("relationships")
    if not isinstance(relationships, list):
        return []
    records: list[dict[str, Any]] = []
    for item in relationships:
        if not isinstance(item, Mapping):
            continue
        related = item.get("relatedTableId")
        if isinstance(related, bool) or not isinstance(related, int):
            continue
        records.append(
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "originLayerId": origin_layer_id,
                "destinationLayerId": related,
                "keyField": item.get("keyField"),
                "cardinality": item.get("cardinality"),
                "role": item.get("role"),
            }
        )
    return records


def expand_service_plan(origin: Mapping[str, Any], catalog: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One import action for the origin and each related layer, with relationship evidence on the origin."""

    layer_id = origin["layerId"]
    if isinstance(layer_id, bool) or not isinstance(layer_id, int):
        raise GeoServicesMigrationError("Relationship catalog requires an integer origin layer id.")
    service = catalog.get("service") if isinstance(catalog.get("service"), Mapping) else {}
    named_layers: dict[int, str] = {}
    for collection_name in ("layers", "tables"):
        collection = service.get(collection_name) if isinstance(service, Mapping) else None
        if not isinstance(collection, list):
            continue
        for item in collection:
            if not isinstance(item, Mapping) or isinstance(item.get("id"), bool) or not isinstance(item.get("id"), int):
                continue
            layer_name = item.get("name")
            named_layers[item["id"]] = layer_name if isinstance(layer_name, str) and layer_name else f"layer_{item['id']}"
    layers_value = catalog.get("layers")
    layer_documents = layers_value if isinstance(layers_value, Mapping) else {}
    origin_document = layer_documents.get(str(layer_id), {})
    if not isinstance(origin_document, Mapping):
        origin_document = {}
    relationships = _relationship_records(layer_id, origin_document)
    origin_request = dict(origin)
    origin_request["relationships"] = relationships
    origin_table = origin_request.get("tableName")
    if not isinstance(origin_table, str) or _SERVER_TABLE_NAME.fullmatch(origin_table) is None:
        raise GeoServicesMigrationError(
            "Origin table name must start with a letter and contain only letters, digits, and underscores."
        )
    table_names = {origin_table}
    actions = [{"kind": "arcgis-service-import", "request": origin_request}]
    seen = {layer_id}
    service_name = origin.get("serviceName")
    for record in relationships:
        related_id = record["destinationLayerId"]
        if related_id in seen:
            continue
        seen.add(related_id)
        table_name = _derived_table_name(
            named_layers.get(related_id, f"layer_{related_id}"), related_id
        )
        if table_name in table_names:
            raise GeoServicesMigrationError(
                "Plan actions must use distinct table names."
            )
        table_names.add(table_name)
        request: dict[str, Any] = {
            "serviceUrl": origin["serviceUrl"],
            "layerId": related_id,
            "tableName": table_name,
            "targetSrid": origin["targetSrid"],
            "overwriteExisting": origin["overwriteExisting"],
            "maxRetries": origin["maxRetries"],
            "requestTimeoutSeconds": origin["requestTimeoutSeconds"],
            "autoPublish": origin["autoPublish"],
        }
        if "targetSchema" in origin:
            request["targetSchema"] = origin["targetSchema"]
        if isinstance(service_name, str) and service_name:
            request["serviceName"] = f"{service_name}-rel-{related_id}"
        actions.append({"kind": "arcgis-service-import", "request": request})
    return actions


@dataclass
class GeoServicesClient:
    """Target operations for GeoServices discovery, import and job management."""

    base_url: str
    api_key: str
    timeout_seconds: float = 30
    retries: int = 2
    allow_insecure_http: bool = False
    session: requests.Session | Any = field(default_factory=requests.Session)
    sleeper: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        self.base_url = _safe_url(
            self.base_url,
            protect_transport=True,
            allow_insecure_http=self.allow_insecure_http,
        )

    @classmethod
    def from_options(
        cls,
        honua_url: str | None,
        api_key: str | None,
        timeout_seconds: float,
        retries: int,
        *,
        allow_insecure_http: bool = False,
    ) -> Self:
        return cls(
            _safe_url(
                honua_url or _get_env("HONUA_URL"),
                protect_transport=True,
                allow_insecure_http=allow_insecure_http,
            ),
            api_key or _get_env("HONUA_API_KEY"),
            timeout_seconds,
            retries,
            allow_insecure_http,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
        retry: bool = False,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        safe_path = _safe_url(path, allow_relative=True)
        # Retrying a POST could duplicate an import or repeat a cancellation.
        attempts = self.retries + 1 if retry and method.upper() == "GET" else 1
        response: Any = None
        for attempt in range(attempts):
            remaining = None if deadline is None else deadline - self.clock()
            if remaining is not None and remaining <= 0:
                raise _PollingDeadlineExpired("Import polling deadline expired.")
            timeout = self.timeout_seconds if remaining is None else requests.adapters.TimeoutSauce(
                total=min(self.timeout_seconds, remaining)
            )
            try:
                response = self.session.request(
                    method,
                    f"{self.base_url}{safe_path}",
                    headers={"X-API-Key": self.api_key, "Accept": "application/json"},
                    json=payload,
                    # HTTPAdapter explicitly accepts TimeoutSauce; requests'
                    # Session annotation omits this runtime-supported form.
                    timeout=timeout,  # type: ignore[arg-type]
                    # A redirect would replay X-API-Key to whatever host answered.
                    allow_redirects=False,
                )
                if response.is_redirect or response.status_code in {301, 302, 303, 307, 308}:
                    raise GeoServicesMigrationError(
                        "Refusing to follow a redirect with the Honua API key."
                    )
            except requests.RequestException as exc:
                if deadline is not None and self.clock() >= deadline:
                    raise _PollingDeadlineExpired("Import polling deadline expired.") from exc
                if attempt + 1 == attempts:
                    raise GeoServicesMigrationError("Honua request failed; check HONUA_URL and network access.") from exc
                self._sleep_with_deadline(0.25 * (2**attempt), deadline)
                continue
            if response.status_code not in RETRYABLE_STATUS_CODES or attempt + 1 == attempts:
                break
            self._sleep_with_deadline(0.25 * (2**attempt), deadline)
        if response is None:
            raise GeoServicesMigrationError("Honua request failed.")
        try:
            body = response.json() if response.content else {}
        except ValueError as exc:
            raise GeoServicesMigrationError("Honua returned an invalid JSON response.") from exc
        if not response.ok:
            # Server errors may repeat request values.  Never reflect them into CLI output.
            raise GeoServicesMigrationError(f"Honua request failed (HTTP {response.status_code}).")
        return body if isinstance(body, dict) else {"result": body}

    def _sleep_with_deadline(self, seconds: float, deadline: float | None) -> None:
        if deadline is not None:
            seconds = min(seconds, max(0, deadline - self.clock()))
        if seconds > 0:
            self.sleeper(seconds)

    def discover(self, request: Mapping[str, Any]) -> dict[str, Any]:
        return self.request("POST", f"{API_PREFIX}/discover", payload=request)

    def start(self, request: Mapping[str, Any]) -> dict[str, Any]:
        # Deliberately not retried: replaying a start could enqueue a duplicate import.
        try:
            return sdk_import.invoke("start", self.base_url, self.api_key, request, self.timeout_seconds)
        except sdk_import.SdkImportError as exc:
            raise GeoServicesMigrationError(str(exc)) from exc

    def status(self, job_id: str, *, deadline: float | None = None) -> dict[str, Any]:
        return self.request("GET", f"{API_PREFIX}/jobs/{_job_id(job_id)}", retry=True, deadline=deadline)

    def list(self) -> dict[str, Any]:
        return self.request("GET", f"{API_PREFIX}/jobs", retry=True)

    def cancel(self, job_id: str) -> dict[str, Any]:
        return self.request("POST", f"{API_PREFIX}/jobs/{_job_id(job_id)}/cancel")

    def wait_for_terminal(
        self,
        job_id: str,
        *,
        poll_interval_seconds: float,
        max_wait_seconds: float,
    ) -> dict[str, Any]:
        """GET-poll an existing job without creating or mutating server state."""
        validated_job_id = _job_id(job_id)
        if (not math.isfinite(poll_interval_seconds) or not math.isfinite(max_wait_seconds)
                or poll_interval_seconds <= 0 or max_wait_seconds < 0):
            raise GeoServicesMigrationError("Poll interval must be finite and positive; max wait finite and non-negative.")
        started = self.clock()
        # Zero preserves the documented one-status-request mode, bounded by --timeout-seconds.
        deadline = started + max_wait_seconds if max_wait_seconds > 0 else None
        latest: dict[str, Any] = {}
        poll_count = 0
        normalized = "unknown"
        outcome = "timed-out"
        terminal = False
        while True:
            if deadline is not None and self.clock() >= deadline:
                break
            poll_count += 1
            try:
                latest = self.status(validated_job_id, deadline=deadline)
            except _PollingDeadlineExpired:
                break
            normalized = normalize_job_status(latest.get("status"))
            terminal = normalized in TERMINAL_JOB_STATUSES
            if deadline is not None and self.clock() > deadline:
                break
            if terminal:
                outcome = normalized
                # A contradictory/incomplete fidelity verdict must not become success.
                if normalized == "completed" and latest.get("fidelityVerdict") not in (None, "full-fidelity"):
                    outcome = "needs-review"
                break
            if normalized == "unknown":
                outcome = "unknown-status"
                break
            if max_wait_seconds == 0:
                break
            self._sleep_with_deadline(poll_interval_seconds, deadline)
        return {
            "jobId": validated_job_id,
            "statusContract": STATUS_CONTRACT,
            "normalizedStatus": normalized,
            "outcome": outcome,
            "terminal": terminal,
            "timedOut": outcome == "timed-out",
            "successful": outcome == "completed",
            "fidelityVerified": outcome == "completed" and latest.get("fidelityVerdict") == "full-fidelity",
            "elapsedSeconds": max(0, self.clock() - started),
            "pollCount": poll_count,
            "status": latest,
        }


class AppImportClient(GeoServicesClient):
    """Use the same typed SDK for the app's import job and published binding."""

    def status(self, job_id: str, *, deadline: float | None = None) -> dict[str, Any]:
        payload = {"jobId": _job_id(job_id)}
        for attempt in range(self.retries + 1):
            timeout = self.timeout_seconds
            if deadline is not None:
                timeout = min(timeout, deadline - self.clock())
                if timeout <= 0:
                    raise _PollingDeadlineExpired("Import polling deadline expired.")
            try:
                return sdk_import.invoke("status", self.base_url, self.api_key, payload, timeout)
            except sdk_import.SdkImportError as exc:
                if deadline is not None and self.clock() >= deadline:
                    raise _PollingDeadlineExpired("Import polling deadline expired.") from exc
                if not exc.retryable or attempt == self.retries:
                    raise GeoServicesMigrationError(str(exc)) from exc
                self._sleep_with_deadline(0.25 * (2**attempt), deadline)
        raise GeoServicesMigrationError("Invalid retry count for SDK status request.")


def _job_id(job_id: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", job_id) is None:
        raise GeoServicesMigrationError("Job ID may contain only letters, numbers, hyphens, and underscores.")
    return job_id


def _request(service_url: str, timeout_seconds: int, token_secret_ref: str | None) -> dict[str, Any]:
    request: dict[str, Any] = {"serviceUrl": _safe_url(service_url), "timeoutSeconds": timeout_seconds}
    if token_secret_ref:
        request["credentials"] = {
            "mode": "token",
            "accessTokenSecretReference": _validate_secret_reference(token_secret_ref),
        }
    return request


def _emit(data: Mapping[str, Any], output: Path | None, *, force: bool = False) -> None:
    safe_data = _redact(data)
    try:
        assert_artifact_safe(safe_data)
    except MigrationError as exc:
        raise GeoServicesMigrationError(str(exc)) from exc
    # Echo before the file write so a queued job id survives an unwritable --output.
    typer.echo(json.dumps(safe_data, sort_keys=True))
    if output:
        _write_json(output, safe_data, force=force)


@geoservices_app.command("discover")
def discover_command(
    service_url: str = typer.Argument(..., help="GeoServices REST FeatureServer or MapServer root URL."),
    output: Path | None = typer.Option(None, "--output", help="Write a versioned discovery artifact."),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: int = typer.Option(30, min=1, max=600),
    retries: int = typer.Option(2, min=0, max=5),
    token_secret_ref: str | None = typer.Option(None, help="Server-side source token secret reference."),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    """Read-only discovery; source credentials are never placed in the artifact."""
    try:
        _preflight_output(output, force=force)
        request = _request(service_url, timeout_seconds, token_secret_ref)
        client = GeoServicesClient.from_options(
            honua_url, api_key, timeout_seconds, retries, allow_insecure_http=allow_insecure_http
        )
        artifact = {"artifactVersion": ARTIFACT_VERSION, "kind": "discovery", "request": request, "discovery": client.discover(request)}
        _emit(artifact, output, force=force)
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


@geoservices_app.command("plan")
def plan_command(
    service_url: str = typer.Argument(...),
    layer_id: int = typer.Option(..., "--layer-id"),
    table_name: str = typer.Option(..., "--table-name"),
    output: Path = typer.Option(..., "--output", help="Path for the versioned plan artifact."),
    force: bool = typer.Option(False, "--force", help="Replace an existing plan artifact."),
    target_schema: str | None = typer.Option(None),
    target_srid: int = typer.Option(4326, min=1),
    overwrite_existing: bool = typer.Option(False),
    batch_size: int | None = typer.Option(None, min=1),
    max_retries: int = typer.Option(3, min=0, max=20),
    request_timeout_seconds: int = typer.Option(120, min=1, max=3600),
    auto_publish: bool = typer.Option(True, "--auto-publish/--no-auto-publish"),
    service_name: str | None = typer.Option(None),
    where_clause: str | None = typer.Option(None),
    output_fields: list[str] | None = typer.Option(None, help="Repeat for each source field."),
    relationships_file: Path | None = typer.Option(
        None,
        "--relationships-file",
        help="Local service/layer JSON. Adds related import actions and relationship evidence. Does not contact the source.",
    ),
) -> None:
    """Create a local, machine-readable apply plan without mutating either system."""
    try:
        request: dict[str, Any] = {"serviceUrl": _safe_url(service_url)}
        request.update({"layerId": layer_id, "tableName": table_name, "targetSrid": target_srid, "overwriteExisting": overwrite_existing, "maxRetries": max_retries, "requestTimeoutSeconds": request_timeout_seconds, "autoPublish": auto_publish})
        for key, value in {"targetSchema": target_schema, "batchSize": batch_size, "serviceName": service_name, "whereClause": where_clause, "outputFields": output_fields}.items():
            if value is not None:
                request[key] = value
        actions: tuple[dict[str, Any], ...]
        identity: Mapping[str, Any]
        if relationships_file is None:
            actions = ({"kind": "arcgis-service-import", "request": request},)
            identity = request
        else:
            try:
                catalog = json.loads(relationships_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise GeoServicesMigrationError("Could not read the relationships file.") from exc
            if not isinstance(catalog, dict):
                raise GeoServicesMigrationError("Relationships file must be a JSON object.")
            expanded = expand_service_plan(request, catalog)
            actions = tuple(expanded)
            identity = {"actions": [action["request"] for action in expanded]}
        artifact = MigrationPlan(
            id=f"arcgis-plan-{_plan_id(identity).removeprefix('sha256:')}",
            service="arcgis",
            actions=actions,
        ).to_dict()
        _validate_shared_contract("plan", artifact)
        _emit(artifact, output, force=force)
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _started_job_ids(started: list[dict[str, Any]]) -> list[str]:
    job_ids: list[str] = []
    for response in started:
        job_id = response.get("jobId") if isinstance(response, dict) else None
        if isinstance(job_id, str) and job_id:
            job_ids.append(job_id)
    return job_ids


def _apply_artifact(
    plan_id: str,
    readiness: Mapping[str, Any],
    started: list[dict[str, Any]],
    *,
    failed_index: int | None = None,
) -> dict[str, Any]:
    artifact: dict[str, Any] = {
        "artifactVersion": ARTIFACT_VERSION,
        "kind": "apply",
        "planId": plan_id,
        "preflight": readiness,
        "response": started[0] if len(started) == 1 else started,
    }
    if failed_index is not None:
        artifact["partial"] = True
        artifact["failedActionIndex"] = failed_index
        artifact["startedJobIds"] = _started_job_ids(started)
    return artifact


def _apply(
    plan: Path,
    output: Path | None,
    yes: bool,
    honua_url: str | None,
    api_key: str | None,
    timeout_seconds: float,
    retries: int,
    token_secret_ref: str | None,
    force: bool,
    *,
    allow_insecure_http: bool = False,
) -> None:
    if not yes:
        raise typer.BadParameter("Apply mutates the Honua target. Re-run with --yes.")
    _preflight_output(output, force=force)
    plan_id, _request, plan_artifact = _read_artifact(plan)
    validated_secret_reference = _validate_secret_reference(token_secret_ref)
    payloads = _import_payloads(plan_artifact)
    if validated_secret_reference:
        credential = {
            "mode": "token",
            "accessTokenSecretReference": validated_secret_reference,
        }
        payloads = [{**payload, "credentials": credential} for payload in payloads]
    client = _target_client(
        honua_url, api_key, timeout_seconds, retries, allow_insecure_http=allow_insecure_http
    )
    readiness = preflight_target(client)
    if not readiness["ready"]:
        _emit(readiness, output, force=force)
        raise TargetReadinessError(
            readiness["reason"]["message"],
            exit_code=int(readiness["exitCode"]),
        )
    started: list[dict[str, Any]] = []
    failed_index: int | None = None
    failure: BaseException | None = None
    for index, payload in enumerate(payloads):
        try:
            response = client.start(payload)
        except GeoServicesMigrationError as exc:
            failed_index = index
            failure = exc
            break
        if not isinstance(response, dict):
            failed_index = index
            failure = GeoServicesMigrationError("Honua returned an invalid JSON response.")
            break
        started.append(response)
    if failed_index is None:
        try:
            _emit(_apply_artifact(plan_id, readiness, started), output, force=force)
        except GeoServicesMigrationError as exc:
            if started:
                raise PartialApplyError(
                    "Apply queued the import but could not write the receipt file. "
                    "The job IDs were printed above."
                ) from exc
            raise
        return
    if not started:
        assert failure is not None
        raise failure
    try:
        _emit(
            _apply_artifact(plan_id, readiness, started, failed_index=failed_index),
            output,
            force=force,
        )
    except GeoServicesMigrationError:
        # The receipt was echoed before the file write.
        pass
    raise PartialApplyError(
        "Apply queued some imports and then failed. The receipt lists the started job IDs."
    ) from failure


def _target_client(
    honua_url: str | None,
    api_key: str | None,
    timeout_seconds: float,
    retries: int,
    *,
    allow_insecure_http: bool = False,
) -> GeoServicesClient:
    return GeoServicesClient(
        _safe_url(
            honua_url or _get_env("HONUA_URL"),
            protect_transport=True,
            allow_insecure_http=allow_insecure_http,
        ),
        api_key or "",
        timeout_seconds,
        retries,
        allow_insecure_http,
    )


@geoservices_app.command("apply")
def apply_command(
    plan: Path = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", help="Acknowledge target mutation."),
    output: Path | None = typer.Option(None, "--output"),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: float = typer.Option(30, min=1), retries: int = typer.Option(2, min=0, max=5),
    token_secret_ref: str | None = typer.Option(
        None, help="Server-side source token secret reference; never stored in the plan."
    ),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    """Queue an import from a previously reviewed plan."""
    try:
        _apply(
            plan,
            output,
            yes,
            honua_url,
            api_key,
            timeout_seconds,
            retries,
            token_secret_ref,
            force,
            allow_insecure_http=allow_insecure_http,
        )
    except TargetReadinessError:
        raise
    except PartialApplyError as exc:
        raise typer.Exit(exc.exit_code) from exc
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


@geoservices_app.command("preflight")
def preflight_command(
    output: Path | None = typer.Option(None, "--output", help="Write readiness evidence."),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: float = typer.Option(30, min=1),
    retries: int = typer.Option(2, min=0, max=5),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    """Check target readiness. Read-only: does not queue or upload an import."""

    try:
        _preflight_output(output, force=force)
        client = _target_client(
            honua_url, api_key, timeout_seconds, retries, allow_insecure_http=allow_insecure_http
        )
        report = preflight_target(client)
        _emit(report, output, force=force)
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if not report["ready"]:
        raise TargetReadinessError(
            report["reason"]["message"],
            exit_code=int(report["exitCode"]),
        )


def _job_command(
    action: str,
    job_id: str | None,
    output: Path | None,
    honua_url: str | None,
    api_key: str | None,
    timeout_seconds: float,
    retries: int,
    force: bool,
    *,
    allow_insecure_http: bool = False,
) -> None:
    _preflight_output(output, force=force)
    validated_job_id = None if action == "list" else _job_id(job_id or "")
    client = GeoServicesClient.from_options(
        honua_url,
        api_key,
        timeout_seconds,
        retries,
        allow_insecure_http=allow_insecure_http,
    )
    response = (
        client.list()
        if action == "list"
        else getattr(client, action)(validated_job_id)
    )
    _emit(
        {"artifactVersion": ARTIFACT_VERSION, "kind": action, "response": response},
        output,
        force=force,
    )


@geoservices_app.command("status")
def status_command(
    job_id: str = typer.Argument(...),
    output: Path | None = typer.Option(None, "--output"),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: float = typer.Option(30, min=1),
    retries: int = typer.Option(2, min=0, max=5),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    try:
        _job_command(
            "status",
            job_id,
            output,
            honua_url,
            api_key,
            timeout_seconds,
            retries,
            force,
            allow_insecure_http=allow_insecure_http,
        )
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


@geoservices_app.command("list")
def list_command(
    output: Path | None = typer.Option(None, "--output"),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: float = typer.Option(30, min=1),
    retries: int = typer.Option(2, min=0, max=5),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    try:
        _job_command(
            "list",
            None,
            output,
            honua_url,
            api_key,
            timeout_seconds,
            retries,
            force,
            allow_insecure_http=allow_insecure_http,
        )
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


@geoservices_app.command("resume")
def resume_command(
    job_id: str = typer.Argument(..., help="Existing GeoServices REST import job ID."),
    output: Path | None = typer.Option(None, "--output"),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: float = typer.Option(30, min=1),
    retries: int = typer.Option(2, min=0, max=5),
    poll_interval_seconds: float = typer.Option(2, "--poll-interval", min=0.1, max=300),
    max_wait_seconds: float = typer.Option(300, "--max-wait", min=0, max=86400),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    """Wait for an existing job using bounded GET-only polling; never requeue it."""
    try:
        validated_job_id = _job_id(job_id)
        client = GeoServicesClient.from_options(
            honua_url,
            api_key,
            timeout_seconds,
            retries,
            allow_insecure_http=allow_insecure_http,
        )
        response = client.wait_for_terminal(
            validated_job_id,
            poll_interval_seconds=poll_interval_seconds,
            max_wait_seconds=max_wait_seconds,
        )
        _emit(
            {
                "artifactVersion": ARTIFACT_VERSION,
                "kind": "resume",
                "response": response,
            },
            output,
            force=force,
        )
        if not response["successful"]:
            raise typer.Exit(RESUME_INCOMPLETE_EXIT)
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


@geoservices_app.command("cancel")
def cancel_command(
    job_id: str = typer.Argument(...),
    yes: bool = typer.Option(False, "--yes", help="Acknowledge cancellation."),
    output: Path | None = typer.Option(None, "--output"),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
    honua_url: str | None = typer.Option(None, envvar="HONUA_URL"),
    api_key: str | None = _api_key_option(),
    timeout_seconds: float = typer.Option(30, min=1),
    retries: int = typer.Option(2, min=0, max=5),
    allow_insecure_http: bool = _allow_insecure_http_option(),
) -> None:
    try:
        if not yes:
            raise GeoServicesMigrationError("Cancel mutates target job state. Re-run with --yes.")
        _job_command(
            "cancel",
            job_id,
            output,
            honua_url,
            api_key,
            timeout_seconds,
            retries,
            force,
            allow_insecure_http=allow_insecure_http,
        )
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc


# --- Existing-app handoff ---------------------------------------------------
#
# A bounded incremental import (discover -> plan -> apply -> verify) hands off
# to a retained JavaScript application that keeps running against the imported
# layers. This artifact is the reviewable, credential-free record of that
# handoff: it exports the target endpoint and the source-to-target
# service/layer ID mapping, and it separates import completion, reconciliation,
# and retained-app validation into distinct outcomes so a feature-count match
# is never read as proof of a working application.

HANDOFF_KIND = "arcgis-existing-app-handoff"
HANDOFF_RUNTIME = "existing-esri-js-retained"
OUTCOME_VALUES = ("success", "partial", "failed", "unknown")
MODE_VALUES = ("read-only-coexistence", "writable-cutover")
SOURCE_CHANGE_VALUES = ("endpoint", "ids", "auth", "none")
RECOVERY_ACTIONS = (
    "none",
    "monitoring-reconnect",
    "transfer-retry",
    "endpoint-switchback",
    "data-restoration",
)
DIVERGENCE_HANDLING_VALUES = ("preserved", "reconciled", "discarded-with-consent")


def _load_handoff_manifest(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GeoServicesMigrationError("Could not read the handoff manifest.") from exc
    if not isinstance(payload, list) or not payload:
        raise GeoServicesMigrationError(
            "Handoff manifest must be a non-empty JSON array of layer entries."
        )
    return payload


def _plan_action_requests(artifact: Mapping[str, Any]) -> list[dict[str, Any]]:
    actions = artifact.get("actions")
    if not isinstance(actions, list) or not actions:
        raise GeoServicesMigrationError("Plan artifact has no valid request.")
    requests: list[dict[str, Any]] = []
    for action in actions:
        if not isinstance(action, dict) or action.get("kind") != "arcgis-service-import":
            raise GeoServicesMigrationError("Plan artifact has no valid request.")
        request = action.get("request")
        if not isinstance(request, dict):
            raise GeoServicesMigrationError("Plan artifact has no valid request.")
        requests.append(request)
    return requests


def _handoff_job_ids(apply_path: str, expected_plan_id: str) -> list[str]:
    try:
        artifact = json.loads(Path(apply_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GeoServicesMigrationError(
            "Could not read a handoff manifest 'apply' artifact."
        ) from exc
    if not isinstance(artifact, dict) or artifact.get("kind") != "apply":
        raise GeoServicesMigrationError(
            "A handoff manifest 'apply' artifact is not a supported apply artifact."
        )
    if artifact.get("planId") != expected_plan_id:
        raise GeoServicesMigrationError(
            "A handoff manifest 'apply' artifact does not match its plan."
        )
    response = artifact.get("response")
    items = response if isinstance(response, list) else [response]
    job_ids: list[str] = []
    for item in items:
        job_id = item.get("jobId") if isinstance(item, dict) else None
        if not isinstance(job_id, str) or not job_id:
            raise GeoServicesMigrationError("Apply artifact is missing a job ID.")
        job_ids.append(job_id)
    if not job_ids:
        raise GeoServicesMigrationError("Apply artifact is missing a job ID.")
    return job_ids


def _handoff_scope(
    manifest: list[dict[str, Any]], target_service_url: str
) -> tuple[list[dict[str, Any]], list[str], list[str], list[str], list[str], list[int]]:
    """Resolve one dependency-closure scope and ID mapping from a manifest.

    Every entry names a reviewed plan artifact (source scope) plus an
    operator-verified target layer ID; the source is never re-queried here.
    """
    id_mapping: list[dict[str, Any]] = []
    plan_ids: list[str] = []
    plan_digests: list[str] = []
    job_ids: list[str] = []
    service_urls: list[str] = []
    layer_ids: list[int] = []
    for index, entry in enumerate(manifest):
        if not isinstance(entry, dict):
            raise GeoServicesMigrationError(f"Handoff manifest entry {index} must be an object.")
        plan_value = entry.get("plan")
        target_layer_id = entry.get("targetLayerId")
        if not isinstance(plan_value, str) or not plan_value:
            raise GeoServicesMigrationError(f"Handoff manifest entry {index} is missing 'plan'.")
        has_single_target = isinstance(target_layer_id, int) and not isinstance(target_layer_id, bool)
        has_target_list = isinstance(entry.get("targetLayerIds"), list)
        if not has_single_target and not has_target_list:
            raise GeoServicesMigrationError(
                f"Handoff manifest entry {index} needs a verified integer 'targetLayerId'."
            )
        plan_id, _request, plan_artifact = _read_artifact(Path(plan_value))
        requests = _plan_action_requests(plan_artifact)
        target_layer_ids = entry.get("targetLayerIds")
        if len(requests) == 1 and has_single_target:
            target_ids = [target_layer_id]
        elif isinstance(target_layer_ids, list) and len(target_layer_ids) == len(requests):
            target_ids = target_layer_ids
        else:
            raise GeoServicesMigrationError(
                f"Handoff manifest entry {index} needs 'targetLayerIds' for every "
                "action in a multi-layer plan."
            )
        if any(isinstance(item, bool) or not isinstance(item, int) for item in target_ids):
            raise GeoServicesMigrationError(
                f"Handoff manifest entry {index} needs an integer target layer id per action."
            )

        manifest_job_id = entry.get("jobId")
        apply_value = entry.get("apply")
        manifest_job_ids: list[str] = []
        if apply_value is not None:
            if manifest_job_id is not None or entry.get("jobIds") is not None:
                raise GeoServicesMigrationError(
                    f"Handoff manifest entry {index} must not set both 'jobId' and 'apply'."
                )
            if not isinstance(apply_value, str) or not apply_value:
                raise GeoServicesMigrationError(
                    f"Handoff manifest entry {index} has an invalid 'apply' path."
                )
            manifest_job_ids = _handoff_job_ids(apply_value, plan_id)
        elif isinstance(entry.get("jobIds"), list):
            if manifest_job_id is not None:
                raise GeoServicesMigrationError(
                    f"Handoff manifest entry {index} must not set both 'jobId' and 'jobIds'."
                )
            manifest_job_ids = entry["jobIds"]
        elif manifest_job_id is not None:
            if not isinstance(manifest_job_id, str):
                raise GeoServicesMigrationError(f"Handoff manifest entry {index} has an invalid 'jobId'.")
            manifest_job_ids = [manifest_job_id]
        if manifest_job_ids and len(manifest_job_ids) != len(requests):
            raise GeoServicesMigrationError(
                f"Handoff manifest entry {index} needs one job ID for every plan action."
            )
        if any(not isinstance(job_id, str) or not job_id for job_id in manifest_job_ids):
            raise GeoServicesMigrationError(f"Handoff manifest entry {index} has an invalid job ID.")

        for offset, request in enumerate(requests):
            source_service_url = request["serviceUrl"]
            source_layer_id = request["layerId"]
            mapping_entry: dict[str, Any] = {
                "sourceServiceUrl": source_service_url,
                "sourceLayerId": source_layer_id,
                "tableName": request["tableName"],
                "targetServiceUrl": target_service_url,
                "targetLayerId": target_ids[offset],
            }
            if manifest_job_ids:
                mapping_entry["jobId"] = manifest_job_ids[offset]
                if manifest_job_ids[offset] not in job_ids:
                    job_ids.append(manifest_job_ids[offset])
            id_mapping.append(mapping_entry)
            if source_service_url not in service_urls:
                service_urls.append(source_service_url)
            if source_layer_id not in layer_ids:
                layer_ids.append(source_layer_id)
        if plan_id not in plan_ids:
            plan_ids.append(plan_id)
        if plan_artifact["plan_digest"] not in plan_digests:
            plan_digests.append(plan_artifact["plan_digest"])
    return id_mapping, plan_ids, plan_digests, job_ids, service_urls, layer_ids


def _handoff_mode_fields(
    mode: str,
    *,
    source_still_serving: bool,
    baseline_evidence: str | None,
    route_back_method: str | None,
    write_authority: str | None,
    quiescence_window: str | None,
    divergence_limit: str | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if mode == "read-only-coexistence":
        if write_authority or quiescence_window or divergence_limit:
            raise GeoServicesMigrationError(
                "--write-authority, --quiescence-window, and --divergence-limit only "
                "apply to --mode writable-cutover."
            )
        if not source_still_serving or not baseline_evidence or not route_back_method:
            raise GeoServicesMigrationError(
                "--mode read-only-coexistence requires proving the source still serves "
                "the baseline: pass --source-still-serving, --baseline-evidence, and "
                "--route-back-method."
            )
        return (
            {
                "sourceStillServing": True,
                "evidence": baseline_evidence,
                "routeBackOperatorControlled": True,
                "routeBackMethod": route_back_method,
            },
            None,
        )
    if baseline_evidence or route_back_method:
        raise GeoServicesMigrationError(
            "--baseline-evidence and --route-back-method only apply to "
            "--mode read-only-coexistence."
        )
    if (
        write_authority not in {"source", "target"}
        or not quiescence_window
        or not divergence_limit
    ):
        raise GeoServicesMigrationError(
            "--mode writable-cutover requires declaring --write-authority "
            "(source or target), --quiescence-window, and --divergence-limit."
        )
    return (
        None,
        {
            "writeAuthority": write_authority,
            "quiescenceWindow": quiescence_window,
            "divergenceLimit": divergence_limit,
        },
    )


def _handoff_source_changes(values: list[str] | None) -> list[str]:
    unique: list[str] = []
    for value in values or []:
        if value not in SOURCE_CHANGE_VALUES:
            raise GeoServicesMigrationError(
                "--source-change must be one of: endpoint, ids, auth, none."
            )
        if value not in unique:
            unique.append(value)
    if not unique:
        raise GeoServicesMigrationError("--source-change must be supplied at least once.")
    if "none" in unique and len(unique) > 1:
        raise GeoServicesMigrationError(
            "--source-change none must not be combined with endpoint, ids, or auth; "
            "this handoff is never a zero-change, complete Honua SDK conversion."
        )
    return unique


def _handoff_status(
    recovery_action: str,
    customer_message: str,
    diagnostics_links: list[str] | None,
    divergence_handling: str | None,
) -> dict[str, Any]:
    if recovery_action not in RECOVERY_ACTIONS:
        raise GeoServicesMigrationError(
            "--recovery-action must be one of: none, monitoring-reconnect, "
            "transfer-retry, endpoint-switchback, data-restoration."
        )
    if not customer_message:
        raise GeoServicesMigrationError("--customer-message is required.")
    status: dict[str, Any] = {
        "recoveryAction": recovery_action,
        "customerMessage": customer_message,
    }
    links = [_safe_url(link) for link in diagnostics_links or []]
    if links:
        status["diagnosticsLinks"] = links
    if recovery_action == "endpoint-switchback":
        if divergence_handling not in DIVERGENCE_HANDLING_VALUES:
            raise GeoServicesMigrationError(
                "--recovery-action endpoint-switchback requires --divergence-handling "
                "(preserved, reconciled, or discarded-with-consent) so target-only "
                "writes are never silently discarded on switchback."
            )
        status["divergenceHandling"] = divergence_handling
    elif divergence_handling is not None:
        raise GeoServicesMigrationError(
            "--divergence-handling only applies to --recovery-action endpoint-switchback."
        )
    return status


def _handoff_outcome(import_outcome: str, reconciliation_outcome: str, retained_app_outcome: str) -> str:
    outcomes = (import_outcome, reconciliation_outcome, retained_app_outcome)
    if any(value not in OUTCOME_VALUES for value in outcomes):
        raise GeoServicesMigrationError(
            "--import-outcome, --reconciliation-outcome, and --retained-app-outcome must "
            "each be one of: success, partial, failed, unknown."
        )
    if any(value == "failed" for value in outcomes):
        return "failed"
    if any(value in {"partial", "unknown"} for value in outcomes):
        return "partial"
    return "success"


def _handoff_effort(
    consent: bool, elapsed_seconds: float | None, manual_interventions: int | None
) -> dict[str, Any] | None:
    if elapsed_seconds is None and manual_interventions is None:
        if consent:
            raise GeoServicesMigrationError(
                "--effort-consent requires --elapsed-seconds and/or --manual-interventions."
            )
        return None
    if not consent:
        raise GeoServicesMigrationError(
            "Recording elapsed effort or manual interventions requires --effort-consent."
        )
    effort: dict[str, Any] = {"consent": True}
    if elapsed_seconds is not None:
        if elapsed_seconds < 0:
            raise GeoServicesMigrationError("--elapsed-seconds must not be negative.")
        effort["elapsedSeconds"] = elapsed_seconds
    if manual_interventions is not None:
        effort["manualInterventions"] = manual_interventions
    return effort


@geoservices_app.command("handoff")
def handoff_command(
    manifest: Path = typer.Argument(
        ..., help="JSON array of {plan, apply|jobId, targetLayerId} layer entries."
    ),
    target_service_url: str = typer.Option(..., "--target-service-url"),
    mode: str = typer.Option(
        ..., "--mode", help="read-only-coexistence or writable-cutover."
    ),
    client_version: str = typer.Option(
        ..., "--client-version", help="Pinned client version of the retained app."
    ),
    exercised_rendering: bool = typer.Option(
        ..., "--exercised-rendering/--not-exercised-rendering"
    ),
    exercised_query: bool = typer.Option(..., "--exercised-query/--not-exercised-query"),
    exercised_popup: bool = typer.Option(..., "--exercised-popup/--not-exercised-popup"),
    exercised_auth: bool = typer.Option(..., "--exercised-auth/--not-exercised-auth"),
    source_change: list[str] | None = typer.Option(
        None, "--source-change", help="Repeatable: endpoint, ids, auth, or none."
    ),
    import_outcome: str = typer.Option(..., "--import-outcome"),
    reconciliation_outcome: str = typer.Option(..., "--reconciliation-outcome"),
    retained_app_outcome: str = typer.Option(..., "--retained-app-outcome"),
    recovery_action: str = typer.Option("none", "--recovery-action"),
    customer_message: str = typer.Option(..., "--customer-message"),
    diagnostics_link: list[str] | None = typer.Option(None, "--diagnostics-link"),
    divergence_handling: str | None = typer.Option(None, "--divergence-handling"),
    source_still_serving: bool = typer.Option(
        False, "--source-still-serving/--source-not-serving"
    ),
    baseline_evidence: str | None = typer.Option(None, "--baseline-evidence"),
    route_back_method: str | None = typer.Option(None, "--route-back-method"),
    write_authority: str | None = typer.Option(None, "--write-authority"),
    quiescence_window: str | None = typer.Option(None, "--quiescence-window"),
    divergence_limit: str | None = typer.Option(None, "--divergence-limit"),
    elapsed_seconds: float | None = typer.Option(None, "--elapsed-seconds"),
    manual_interventions: int | None = typer.Option(
        None, "--manual-interventions", min=0
    ),
    effort_consent: bool = typer.Option(False, "--effort-consent"),
    output: Path = typer.Option(..., "--output"),
    force: bool = typer.Option(False, "--force", help="Replace an existing output artifact."),
) -> None:
    """Document a verified existing-app handoff: target endpoint and ID mapping."""
    try:
        _preflight_output(output, force=force)
        if mode not in MODE_VALUES:
            raise GeoServicesMigrationError(
                "--mode must be read-only-coexistence or writable-cutover."
            )
        safe_target_service_url = _safe_url(target_service_url)
        manifest_entries = _load_handoff_manifest(manifest)
        (
            id_mapping,
            plan_ids,
            plan_digests,
            job_ids,
            service_urls,
            layer_ids,
        ) = _handoff_scope(manifest_entries, safe_target_service_url)
        baseline, cutover = _handoff_mode_fields(
            mode,
            source_still_serving=source_still_serving,
            baseline_evidence=baseline_evidence,
            route_back_method=route_back_method,
            write_authority=write_authority,
            quiescence_window=quiescence_window,
            divergence_limit=divergence_limit,
        )
        status = _handoff_status(
            recovery_action, customer_message, diagnostics_link, divergence_handling
        )
        outcome = _handoff_outcome(import_outcome, reconciliation_outcome, retained_app_outcome)
        artifact: dict[str, Any] = {
            "contract_version": "v1",
            "kind": HANDOFF_KIND,
            "planIds": sorted(plan_ids),
            "planDigests": sorted(plan_digests),
            "jobIds": sorted(job_ids),
            "mode": mode,
            "runtime": HANDOFF_RUNTIME,
            "clientVersion": client_version,
            "exercised": {
                "rendering": exercised_rendering,
                "queryFilterPaging": exercised_query,
                "popupSelection": exercised_popup,
                "authError": exercised_auth,
            },
            "sourceChanges": _handoff_source_changes(source_change),
            "scope": {
                "serviceUrls": sorted(service_urls),
                "layerIds": sorted(layer_ids),
            },
            "targetServiceUrl": safe_target_service_url,
            "idMapping": id_mapping,
            "importOutcome": import_outcome,
            "reconciliationOutcome": reconciliation_outcome,
            "retainedAppOutcome": retained_app_outcome,
            "outcome": outcome,
            "status": status,
        }
        if baseline is not None:
            artifact["baseline"] = baseline
        if cutover is not None:
            artifact["cutover"] = cutover
        effort = _handoff_effort(effort_consent, elapsed_seconds, manual_interventions)
        if effort is not None:
            artifact["effort"] = effort
        _validate_shared_contract("handoff", artifact)
        _emit(artifact, output, force=force)
    except GeoServicesMigrationError as exc:
        raise typer.BadParameter(str(exc)) from exc
