"""Content-free browser diagnostics for disposable qualification runs."""

from collections import Counter
import json
import re


def record_browser_failure(evidence, report):
    """Keep only categorical diagnostics once the scratch checkout is removed."""
    if not evidence.is_file():
        return
    detail = json.loads(evidence.read_text())
    location = detail.get("failure", {}).get("location", "")
    if re.fullmatch(r"real-app-(?:browser|evidence|scenarios)\.mjs:\d+", location):
        report["browserFailureLocation"] = location
    report["blockedEndpointCount"] = len(detail["blocked"])
    report["browserErrors"] = len(detail["errors"])
    categories = (
        "transport",
        "queryEvidence",
        "application",
        "targetQuery",
        "behaviorMismatch",
    )
    report["browserErrorCounts"] = dict(
        Counter(error if error in categories else "other" for error in detail["errors"])
    )
    if isinstance(detail.get("polygonDiagnostics"), dict):
        keys = (
            "decodedReads",
            "decodedRows",
            "decodedPolygons",
            "maps",
            "polygons",
            "drawn",
            "visible",
            "identified",
        )
        report["polygonDiagnostics"] = {
            k: v
            for k, v in detail["polygonDiagnostics"].items()
            if k in keys and type(v) is int and v >= 0
        }
