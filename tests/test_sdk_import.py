"""Exercise the installed .NET SDK through the Python client's process boundary."""

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from honua_migrate.services import sdk_import
from honua_migrate.services.geoservices_rest import (
    API_PREFIX,
    AppImportClient,
    GeoServicesMigrationError,
)

source = "https://city.example/rest/services/Parks/FeatureServer"
request = {
    "serviceUrl": source,
    "layerId": 0,
    "tableName": "parks",
    "serviceName": "city-parks",
    "autoPublish": True,
    "outputFields": ["OBJECTID", "Park_Name"],
    "credentials": {"mode": "token", "accessTokenSecretReference": "env:PARKS_TOKEN"},
}


@pytest.fixture
def endpoint():
    if not shutil.which("honua-migrate-import"):
        pytest.skip("publish the .NET helper to run SDK integration tests")
    calls, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.headers.get("Transfer-Encoding") == "chunked":
                while size := int(self.rfile.readline(), 16):
                    body += self.rfile.read(size)
                    self.rfile.readline()
                self.rfile.readline()
            calls.append(
                (
                    self.command,
                    self.path,
                    self.headers["X-API-Key"],
                    json.loads(body) if body else None,
                )
            )
            code, payload = replies.pop(0)
            self.send_response(code)
            if code == 307:
                self.send_header("Location", "/redirect-destination")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        do_GET = do_POST = respond

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield (
                AppImportClient(
                    f"http://127.0.0.1:{server.server_port}/proxy", "test-key"
                ),
                calls,
                replies,
            )
        finally:
            server.shutdown()
            thread.join()


def test_sdk_start_and_reconnect(endpoint):
    client, calls, replies = endpoint
    job = {
        "jobId": "existing",
        "message": "queued",
        "statusUrl": "/status",
        "cancelUrl": "/cancel",
    }
    progress = {
        "jobId": "existing",
        "sourceLayerId": 0,
        "sourceServiceUrl": source,
        "tableName": "parks",
        "serviceName": "city-parks",
        "publishedLayerId": 75,
        "status": 8,
        "fidelityVerdict": "full-fidelity",
    }
    replies.extend([(202, job), (503, {}), (200, progress)])
    receipt = client.start(request)
    result = client.wait_for_terminal(
        receipt["jobId"], poll_interval_seconds=0.1, max_wait_seconds=10
    )
    assert result["fidelityVerified"] is True
    assert result["status"]["publishedLayerId"] == 75
    assert [(method, path, key) for method, path, key, _ in calls] == [
        ("POST", f"/proxy{API_PREFIX}/start", "test-key"),
        ("GET", f"/proxy{API_PREFIX}/jobs/existing", "test-key"),
        ("GET", f"/proxy{API_PREFIX}/jobs/existing", "test-key"),
    ]
    body = calls[0][3]
    for name, value in request.items():
        if name != "credentials":
            assert body[name] == value
    assert body["credentials"]["accessTokenSecretReference"] == "env:PARKS_TOKEN"


def test_sdk_omits_unconfigured_api_key(endpoint):
    client, calls, replies = endpoint
    client.api_key = ""
    replies.append(
        (
            202,
            {
                "jobId": "local-job",
                "message": "queued",
                "statusUrl": "/status",
                "cancelUrl": "/cancel",
            },
        )
    )
    assert client.start(request)["jobId"] == "local-job"
    assert calls[0][2] is None


@pytest.mark.parametrize("status", [307, 503])
def test_sdk_start_error_does_not_replay_or_echo_the_body(endpoint, status):
    client, calls, replies = endpoint
    replies.append((status, {"message": "sensitive server detail"}))
    with pytest.raises(GeoServicesMigrationError) as error:
        client.start(request)
    assert str(status) in str(error.value)
    assert "sensitive" not in str(error.value)
    assert len(calls) == 1


def test_missing_helper_gives_setup_instruction(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(sdk_import.SdkImportError, match="honua-migrate-import on PATH"):
        sdk_import.executable()
