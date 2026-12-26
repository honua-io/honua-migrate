"""Adversarial audit regression tests for parsing, CRS, validation, and escaping."""

from __future__ import annotations

import json
import math
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from honua_migrate.assessment.diagnostics import (
    PortalAuthError,
    PortalForbiddenError,
    PortalNotFoundError,
)
from honua_migrate.assessment.entitlements.diagnostics import EntitlementsApiError
from honua_migrate.assessment.entitlements.http import HttpResponse
from honua_migrate.assessment.entitlements.portal import (
    _augment_user_total,
    _interpret_response as portal_interpret_response,
    _user_types_from_license_types,
    _user_types_from_subscription,
)
from honua_migrate.assessment.entitlements.server import (
    _interpret_response as server_interpret_response,
)
from honua_migrate.assessment.filegdb.scanner import _integer_or_none, _spatial_reference
from honua_migrate.assessment.footprint.v0_1 import _extent_from_item
from honua_migrate.assessment.portal.client import (
    PortalClient,
    _coerce_int,
    _parse_retry_after as portal_parse_retry_after,
    normalize_portal_url,
)
from honua_migrate.assessment.portal.models import ItemRecord
from honua_migrate.assessment.portal.scanner import _epoch_millis_to_iso, _optional_int
from honua_migrate.assessment.scanners.filegdb import scan as scan_filegdb_descriptor
from honua_migrate.assessment.server.client import (
    RetryPolicy,
    ServerClient,
    _parse_retry_after as server_parse_retry_after,
)
from honua_migrate.assessment.server.layer_detail import _parse_spatial_reference
from honua_migrate.assessment.server.scanner import ServerScanner, _parse_layers
from honua_migrate.code.python.script import _job_id as script_job_id
from honua_migrate.contract_validation import assert_artifact_safe
from honua_migrate.contracts import MigrationError, plan_digest
from honua_migrate.services import geoserver, geoservices_rest


def test_safe_url_rejects_empty_userinfo() -> None:
    with pytest.raises(geoservices_rest.GeoServicesMigrationError):
        geoservices_rest._safe_url("https://:@example.com/arcgis/rest/services")
    with pytest.raises(MigrationError):
        geoserver.validate_url("https://:@example.com/geoserver", label="GeoServer URL")


def test_geoserver_validate_url_rejects_controls_backslash_and_bad_port() -> None:
    for bad in (
        "https://example.com/geo\r\nheader",
        "https://example.com/geo\\path",
        "https://example.com/geo%00",
        "https://example.com:notaport/geoserver",
    ):
        with pytest.raises(MigrationError):
            geoserver.validate_url(bad, label="GeoServer URL")


def test_geoserver_redact_artifact_removes_credential_key_and_uppercase_url_query() -> None:
    redacted = geoserver.redact_artifact(
        {
            "credential": "super-secret",
            "url": "HTTPS://user:pass@example.com/geoserver?token=abc",
        }
    )
    assert "credential" not in redacted
    assert redacted["url"] == "https://example.com/geoserver" or "token=" not in redacted["url"]
    assert "user:pass" not in redacted["url"]


def test_geoserver_derive_run_outcome_ignores_bool_failed_resources() -> None:
    plan_payload = {"actions": [{"result": {"applyPlan": {"steps": []}}}]}
    terminal_job = {"status": "completed", "progress": {"failedResources": True}}
    assert geoserver._derive_run_outcome(terminal_job, plan_payload) == "succeeded"


def test_geoservices_client_rejects_negative_retries_and_nonfinite_timeout() -> None:
    with pytest.raises(geoservices_rest.GeoServicesMigrationError):
        geoservices_rest.GeoServicesClient("https://honua.example", "k", retries=-1)
    with pytest.raises(geoservices_rest.GeoServicesMigrationError):
        geoservices_rest.GeoServicesClient("https://honua.example", "k", timeout_seconds=math.nan)
    with pytest.raises(geoservices_rest.GeoServicesMigrationError):
        geoservices_rest.GeoServicesClient("https://honua.example", "k", timeout_seconds=0)


@pytest.mark.parametrize("bad_elapsed", [math.nan, math.inf, -math.inf, -1.0])
def test_handoff_effort_rejects_nonfinite_or_negative_elapsed_seconds(bad_elapsed: float) -> None:
    with pytest.raises(geoservices_rest.GeoServicesMigrationError):
        geoservices_rest._handoff_effort(True, bad_elapsed, None)


def test_assert_artifact_safe_catches_embedded_urls_and_malformed_ipv6() -> None:
    with pytest.raises(MigrationError):
        assert_artifact_safe({"note": "see https://alice:secret@example.com/data?token=xyz"})
    with pytest.raises(MigrationError):
        assert_artifact_safe({"note": "prefix https://example.com/data?foo=bar suffix"})
    # Malformed IPv6 URL must raise MigrationError rather than raw ValueError.
    with pytest.raises(MigrationError):
        assert_artifact_safe({"url": "http://[invalid"})


def test_plan_digest_rejects_nan_and_infinity() -> None:
    with pytest.raises(ValueError):
        plan_digest({"bad": math.nan})
    with pytest.raises(ValueError):
        plan_digest({"bad": math.inf})


def test_filegdb_descriptor_scanner_does_not_fabricate_4326_or_accept_bool_count(tmp_path: Path) -> None:
    descriptor = tmp_path / "inventory.json"
    descriptor.write_text(
        json.dumps(
            {
                "featureClasses": [
                    {"name": "Parcels", "geometryType": "polygon", "featureCount": True}
                ]
            }
        ),
        encoding="utf-8",
    )
    result = scan_filegdb_descriptor(descriptor)
    record = result["inventory"][0]
    assert record["sr"] == {"wkt": "UNKNOWN"}
    assert "featureCount" not in record


def test_filegdb_scanner_integer_or_none_and_whitespace_wkt() -> None:
    assert _integer_or_none(3857.9) is None
    assert _integer_or_none(math.inf) is None
    assert _integer_or_none(math.nan) is None
    assert _integer_or_none(True) is None
    assert _integer_or_none(3857) == 3857
    assert _spatial_reference({"wkt": "   "}) == {"wkt": "UNKNOWN"}


def test_server_layer_detail_rejects_bool_wkid() -> None:
    assert _parse_spatial_reference({"spatialReference": {"wkid": True, "latestWkid": False}}) == {}


def test_server_scanner_rejects_bool_layer_id_and_string_false_cache_flag() -> None:
    assert [
        layer.id for layer in _parse_layers([{"id": True, "name": "Bad"}, {"id": 0, "name": "Good"}])
    ] == [0]

    client = MagicMock()
    client.rest_root = "https://gis.example/arcgis/rest/services"
    client.credential.auth_mode = "anonymous"
    client.get_rest_info.return_value = {}
    client.get_services_root.return_value = {
        "folders": [],
        "services": [{"name": "Test", "type": "MapServer"}],
    }
    client.get_service.return_value = {"singleFusedMapCache": "false", "layers": []}
    result = ServerScanner(deep=True).scan(client)
    assert result.services[0].single_fused_map_cache is False


def test_retry_after_rejects_nan_and_infinity() -> None:
    assert server_parse_retry_after("nan") is None
    assert server_parse_retry_after("inf") is None
    assert portal_parse_retry_after("nan") is None
    assert portal_parse_retry_after("inf") is None


def test_server_client_ignores_bool_error_code() -> None:
    session = MagicMock()
    response = MagicMock(spec=requests.Response)
    response.status_code = 200
    response.headers = {}
    response.json.return_value = {"error": {"code": True, "message": "oops"}}
    session.get.return_value = response

    client = ServerClient(
        "https://gis.example",
        retry=RetryPolicy(max_attempts=1),
        session=session,
    )
    with pytest.raises(Exception) as exc_info:
        client.get_services_root()
    assert exc_info.value.source_error_code is None


def test_portal_normalize_url_does_not_truncate_sharing_restore() -> None:
    urls = normalize_portal_url("https://portal.example/sharing/restore")
    assert urls.portal_url == "https://portal.example/sharing/restore"
    assert urls.sharing_rest_url == "https://portal.example/sharing/restore/sharing/rest"


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, PortalAuthError),
        (403, PortalForbiddenError),
        (404, PortalNotFoundError),
    ],
)
def test_portal_client_maps_http_error_even_for_html_body(
    status_code: int, expected: type[Exception]
) -> None:
    session = MagicMock()
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.headers = {}
    response.json.side_effect = ValueError("not json")
    session.get.return_value = response

    client = PortalClient("https://portal.example", session=session)
    with pytest.raises(expected):
        client.get_json("portals/self")


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [
        (401, PortalAuthError),
        (403, PortalForbiddenError),
        (404, PortalNotFoundError),
    ],
)
def test_portal_client_maps_http_200_envelope_codes(
    error_code: int, expected: type[Exception]
) -> None:
    session = MagicMock()
    response = MagicMock(spec=requests.Response)
    response.status_code = 200
    response.headers = {}
    response.json.return_value = {"error": {"code": error_code, "message": "denied"}}
    session.get.return_value = response

    client = PortalClient("https://portal.example", session=session)
    with pytest.raises(expected):
        client.get_json("portals/self")


def test_portal_coerce_int_and_scanner_optional_int_and_timestamp() -> None:
    assert _coerce_int(True) is None
    assert _coerce_int(1.9) is None
    assert _optional_int(True) is None
    assert _optional_int(1.9) is None
    assert _optional_int(math.inf) is None
    assert _epoch_millis_to_iso(10**20) is None


def test_footprint_extent_rejects_bool_and_nonfinite_coords() -> None:
    for extent in (
        [True, 0, 10, 10],
        [math.nan, 0, 10, 10],
        [0, math.inf, 10, 10],
        [[0, 0], [10, math.nan]],
    ):
        item = ItemRecord(
            id="i1",
            title="Item",
            owner="owner",
            item_type="Web Map",
            type_bucket="webMap",
            content_category="map",
            access="public",
            url=None,
            created=None,
            modified=None,
            tags=[],
            type_keywords=[],
            layer_count=None,
            extent=extent,
            dependencies=[],
        )
        assert _extent_from_item(item) is None


def test_entitlements_non_numeric_error_code_and_bool_or_zero_counts() -> None:
    resp = HttpResponse(status_code=200, body={"error": {"code": "INVALID_TOKEN"}})
    with pytest.raises(EntitlementsApiError):
        server_interpret_response(
            resp, url="https://gis.example", scope="s", diagnostics=[], soft_auth_failure=False
        )
    with pytest.raises(EntitlementsApiError):
        portal_interpret_response(
            resp, url="https://portal.example", scope="s", diagnostics=[], soft_auth_failure=False
        )

    sub = list(
        _user_types_from_subscription(
            [{"id": "creator", "numberOfSeats": True, "assignedSeats": math.inf}]
        )
    )
    assert sub[0].total is None
    assert sub[0].assigned is None

    lic = list(
        _user_types_from_license_types(
            {"userLicenseTypes": [{"id": "viewer", "maxUsers": 0, "numberOfSeats": 10}]}
        )
    )
    assert lic[0].total == 0

    assert _augment_user_total([], {"total": True}) == []


def test_script_job_id_rejects_bool() -> None:
    assert script_job_id({"id": True}) is None
    assert script_job_id({"jobId": 42}) == "42"
