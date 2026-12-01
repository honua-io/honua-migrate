"""Invoke the Honua .NET Admin SDK with secrets confined to standard input."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Mapping
from typing import Any, Literal

from honua_migrate.contracts import MigrationError


class SdkImportError(MigrationError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def executable() -> str:
    path = shutil.which("honua-migrate-import")
    if path is None:
        raise SdkImportError(
            "Install the .NET import helper honua-migrate-import on PATH. "
            "See the GeoServices import setup in the honua-migrate README."
        )
    return path


def invoke(
    operation: Literal["start", "status"],
    target: str,
    api_key: str,
    payload: Mapping[str, Any],
    timeout: float,
) -> dict[str, Any]:
    try:
        result = subprocess.run(
            [executable(), operation],
            input=json.dumps({"target": target, "apiKey": api_key, "payload": payload}),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise SdkImportError("Honua SDK request timed out.", retryable=True) from None
    except OSError:
        raise SdkImportError("Unable to launch the Honua .NET import helper.") from None
    try:
        reply = json.loads(result.stdout)
    except ValueError:
        reply = None
    if isinstance(reply, dict):
        if result.returncode == 0:
            return reply
        status = reply.get("httpStatus")
        if type(status) is int and 100 <= status <= 599:
            raise SdkImportError(
                f"Honua request failed (HTTP {status}).",
                retryable=status in {429, 502, 503, 504},
            )
        if reply.get("transportError") is True:
            raise SdkImportError("Honua SDK request failed.", retryable=True)
    raise SdkImportError("The .NET import helper could not complete the SDK operation.")
