"""Exercise the one-command npm app migration on a disposable Honua deployment."""

import argparse
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import time
from urllib.parse import quote

import requests

from honua_migrate.contracts import MigrationError
from honua_migrate.published_metadata import public_service_path
from honua_migrate.app_run import checked_import
from honua_migrate.timing import timed
from honua_migrate.runs.orchestration import completed_checkpoints
from honua_migrate.services.geoservices_rest import GeoServicesClient

import heritage
from repair import record_browser_failure

from run import (
    HERE,
    JS,
    engine_env,
    enable_test_reads,
    prepare,
)

from scratch import QualificationBlocked, disposable_server, qualify

SOURCE = "https://maps.lacity.org/lahub/rest/services/Boundaries/MapServer/7"
TOWNS_SOURCE = "https://services1.arcgis.com/5rblLCKLgS4Td60j/arcgis/rest/services/CTtowns/FeatureServer/0"
TOWNS_REV = "204773d909674eacf10e9489d24120003ef67516"
CREDIT = (
    '<a href="https://geohub.lacity.org/datasets/lahub::city-boundary/about">City Boundary</a>, '
    "City of Los Angeles Bureau of Engineering, "
    '<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>.'
)


def make_source(args, root):
    if args.sample in ("city-count", "city-filter"):
        root.mkdir()
        shutil.copy(HERE / "locks/city-count.json", root / "package-lock.json")
        controls = ""
        if args.mode == "honua-native":
            code = f'import {{executeForCount}} from "@arcgis/core/rest/query.js";\nconst count = await executeForCount("{SOURCE}", {{where:"1=1"}});'
        else:
            code = f'import FeatureLayer from "@arcgis/core/layers/FeatureLayer.js";\nconst layer = new FeatureLayer({{url:"{SOURCE}"}});\nconst count = await layer.queryFeatureCount({{where:"1=1"}});'
        if args.sample == "city-filter":
            controls = (
                '<label>Filter <select><option value="1=1">All</option>'
                '<option value="1=0">None</option></select></label>'
            )
            (root / "filter.js").write_text(
                'import {executeForCount} from "@arcgis/core/rest/query.js";\n'
                f'export function filteredCount(where) {{return executeForCount("{SOURCE}", {{where}});}}\n'
            )
            code += '\nimport {filteredCount} from "./filter.js";\n'
            code += """document.querySelector("select").onchange = async (event) => {
  document.querySelector("output").textContent = String(await filteredCount(event.target.value));
};"""
        (root / "index.html").write_text(
            f"<!doctype html><title>City boundary count</title>{controls}<output></output><p>{CREDIT}</p>"
            '<script type="module" src="/main.js"></script>'
        )
        (root / "main.js").write_text(
            code + '\ndocument.querySelector("output").textContent = String(count);\n'
        )
        package = dict(
            name="boundary-count",
            private=True,
            type="module",
            dependencies={},
            devDependencies={"vite": "7.2.0"},
            scripts={"build": "vite build --target esnext"},
        )
    elif args.sample == "heritage-chart":
        heritage.prepare(root)
        package = dict(
            name=args.sample,
            private=True,
            type="module",
            dependencies={},
            devDependencies={"vite": "7.2.0"},
            scripts={"build": "vite build --target esnext"},
        )
    else:
        prepare("finder", root, args.git_mirror)
        package = json.loads((root / "package.json").read_text())
        del package["dependencies"]["@arcgis/map-components"]
        app = root / "src/App.tsx"
        app.write_text(
            app.read_text()
            .replace("4c6e7383e9174110b35fcbcdaaf2f744", "")
            .replace('heading="Venues"', 'heading="City boundaries"')
        )
        main = root / "src/main.tsx"
        main.write_text(
            "".join(
                line
                for line in main.read_text().splitlines(keepends=True)
                if "@arcgis/map-components" not in line
            )
        )
        (root / "src/components/Map.tsx").write_text(
            (HERE / "boundary-data.tsx")
            .read_text()
            .replace("CITY_LAYER_URL", SOURCE)
            .replace("CITY_LAYER_CREDIT", CREDIT)
        )
        shutil.copy(HERE / "locks/finder.json", root / "package-lock.json")
    if args.sample not in ("heritage-chart", "towns-pan"):
        package["dependencies"]["@arcgis/core"] = "4.34.8"
    browser = JS / "upstream/scripts/boundary-browser.mjs"
    package["scripts"]["proof"] = (
        "node "
        + shlex.quote(str(browser))
        + " "
        + args.sample
        + " "
        + str(args.browser_port)
        + " "
        + shlex.quote(str(root.parent / "failed-browser.json"))
    )
    (root / "package.json").write_text(json.dumps(package, indent=2) + "\n")
    return package


def read_held_layer(target, service, layer_id):
    """Keep only public layer readability and status codes from the scratch server."""
    result = {"readable": False}
    try:
        path = public_service_path(target, service, layer_id)
    except MigrationError:
        return result
    url = f"{target}/rest/services/{quote(path, safe='/')}/FeatureServer/{layer_id}"
    with requests.Session() as session:
        session.trust_env = False
        try:
            response = session.get(
                url,
                params={"f": "json"},
                headers={"X-API-Key": os.environ["HONUA_API_KEY"]},
                timeout=5,
                allow_redirects=False,
            )
            result["httpStatus"] = response.status_code
            body = response.json()
            if isinstance(body, dict):
                error = body.get("error")
                if isinstance(error, dict) and type(error.get("code")) is int:
                    result["geoservicesErrorCode"] = error["code"]
                result["readable"] = (
                    response.status_code == 200
                    and "error" not in body
                    and type(body.get("id")) is int
                    and body["id"] == layer_id
                    and isinstance(body.get("fields"), list)
                )
        except (ValueError, requests.RequestException):
            pass
    return result


def record_import_failure(target, plan, run_path, report):
    if not run_path.is_file():
        return
    outcome = json.loads(run_path.read_text()).get("outcome")
    report["importState"] = outcome
    if outcome != "succeeded":
        return
    jobs = completed_checkpoints(plan, run_path)
    job_ids = [check["job_id"] for check in jobs.values() if check.get("job_id")]
    if len(job_ids) != 1:
        return
    status = GeoServicesClient.from_options(target, None, 30, 2).status(job_ids[0])
    diagnostic = report["importDiagnostic"] = {
        key: status[key]
        for key in (
            "status",
            "fidelityVerdict",
            "featuresProcessed",
            "failedFeatures",
            "dataCommitted",
        )
        if key in status
    }
    action = next(
        a for a in plan["actions"] if jobs[a["id"]].get("job_id") == job_ids[0]
    )
    request = checked_import(action)
    layer_id = status.get("publishedLayerId")
    if (
        target == action["target"]
        and status.get("jobId") == job_ids[0]
        and status.get("serviceName") == request["serviceName"]
        and type(layer_id) is int
        and layer_id >= 0
    ):
        diagnostic["publishedLayer"] = read_held_layer(
            target, request["serviceName"], layer_id
        )
    differences = diagnostic["differences"] = [
        {"code": diff["code"], "severity": diff["severity"]}
        for diff in (status.get("fidelityDifferences") or [])
        if re.fullmatch(r"fidelity[.][a-z.-]+", str(diff.get("code")))
        and diff.get("severity") in ("blocking", "unverified")
    ]
    artifact = status.get("reconciliationArtifact") or {}
    catalog = (
        status.get("catalogReconciliationReport")
        or artifact.get("catalogReconciliation")
        or {}
    )
    diagnostic["catalogFindings"] = sorted(
        {
            finding["code"]
            for resource in catalog.get("resources", [])
            for finding in resource.get("findings", [])
            if finding.get("severity") == "fail"
            and re.fullmatch(r"catalog[.][a-z.-]+", str(finding.get("code")))
        }
    )
    diagnostic["missingFieldCount"] = len(
        {
            finding["subject"]
            for resource in catalog.get("resources", [])
            for finding in resource.get("findings", [])
            if finding.get("code") == "catalog.field.missing"
            and re.fullmatch(
                r"[A-Za-z_][A-Za-z_0-9]{0,63}", str(finding.get("subject") or "")
            )
        }
    )
    layers = artifact.get("layers") or []
    diagnostic["probes"] = [
        {
            name: layer[name]["classification"]
            for name in ("count", "geometry", "content", "extent")
            if name in layer
        }
        for layer in layers
    ]
    if len(layers) != 1:
        return
    extent = layers[0].get("extent") or {}
    diagnostic["extent"] = {
        key: extent[key]
        for key in ("advertisedExtentStale", "maxDimensionDelta")
        if key in extent
    }
    diagnostic["extentSrids"] = {
        key: value.get("srid")
        for key in ("source", "queriedSource", "target", "comparisonTarget")
        if isinstance(value := extent.get(key), dict)
    }
    if extent.get("classification") == "fail" and any(
        diff == {"code": "fidelity.data-reconciliation.failed", "severity": "blocking"}
        for diff in differences
    ):
        raise QualificationBlocked(
            "Published import held on the extent reconciliation probe"
        )


def run(args, out, report):
    times = report["timingsSeconds"]
    root = out / "original"
    with timed(times, "source"):
        if args.sample == "towns-pan":
            source = f"https://raw.githubusercontent.com/JackDougherty/leaflet-esri/{TOWNS_REV}/towns.html"
            probe = out / "towns-probe.mjs"
            probe.write_text(
                f"process.argv.splice(2, 0, 'towns-pan', '{args.browser_port}', {json.dumps(str(out / 'failed-browser.json'))});\n"
                f"await import({json.dumps((JS / 'upstream/scripts/boundary-browser.mjs').as_uri())});\n"
            )
            browser_args = ["--browser-probe", str(probe)]
        else:
            make_source(args, root)
            source = str(root)
            browser_args = ["--browser-script", "proof"]
    target = f"http://127.0.0.1:{args.port}"
    report["stage"] = "discovery"
    cli = ["honua-migrate", "app", source, "--mode", args.mode, "--target", target]
    # Validate the exact import set before allowing any copy into Honua.
    with timed(times, "discovery"):
        subprocess.run([*cli, "--output", out / "discovery"], check=True)
    plan = json.loads((out / "discovery/plan.json").read_text())
    imports = [a for a in plan["actions"] if a["kind"] != "app-inventory"]
    expected_source = {
        "heritage-chart": heritage.SOURCE,
        "towns-pan": TOWNS_SOURCE,
    }.get(args.sample, SOURCE)
    if [a["source"] for a in imports] != [expected_source]:
        raise ValueError(
            "Fixture discovery must import only the licensed fixture layer"
        )
    migration = out / "migration"
    report["stage"] = "deployment"
    with disposable_server(args.compose, args.port, args.browser_port, times) as image:
        report["serverImageId"] = image
        report["stage"] = "migration"
        with (
            timed(times, "migration"),
            subprocess.Popen(
                [
                    *cli,
                    "--output",
                    migration,
                    "--reviewed-plan",
                    out / "discovery/plan.json",
                    "--yes",
                    "--max-wait",
                    "180",
                    *browser_args,
                    "--compare-browser",
                    *(
                        ["--repair-model", args.repair_model]
                        if args.repair_model
                        else []
                    ),
                ],
                env={**engine_env(out), "CODEX_HOME": str(args.auth_home)},
            ) as proc,
        ):
            try:
                deadline = time.monotonic() + 240
                while (
                    not (migration / "app.patch").is_file()
                    and proc.poll() is None
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.25)
                if not (migration / "app.patch").is_file():
                    report["importExit"] = proc.poll()
                    timing_file = migration / "app-timings.json"
                    if timing_file.is_file():
                        report["conversionTimingsSeconds"] = json.loads(
                            timing_file.read_text()
                        )
                    record_import_failure(target, plan, migration / "run.json", report)
                    raise ValueError("CLI did not produce a bound patch")
                publications = json.loads(
                    (migration / "app-published-metadata.json").read_text()
                )
                if set(publications["layers"]) != {expected_source}:
                    raise ValueError(
                        "Published bindings differ from the reviewed layer set"
                    )
                bindings = {
                    url: layer["binding"]
                    for url, layer in publications["layers"].items()
                }
                enable_test_reads(target, bindings)
                code = proc.wait(timeout=1800)
                if code not in (0, 10):
                    raise RuntimeError(f"Migration CLI exited with {code}")
                receipt = json.loads((migration / "app-verification.json").read_text())
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
                metrics_path = migration / "app-metrics.json"
                if metrics_path.is_file():
                    metrics = json.loads(metrics_path.read_text())
                    report.update(
                        model=metrics["model"],
                        conversionTimingsSeconds=metrics["timingsSeconds"],
                    )
        report.update(
            cliExit=code,
            stages=receipt["stages"],
            model=receipt["model"],
            conversionTimingsSeconds=receipt["timingsSeconds"],
            holdCount=len(receipt["holds"]),
            metadataGaps=receipt["metadataGaps"],
        )
        (layer,) = publications["layers"].values()
        report["metadataDifferenceKinds"] = {
            path: "absent-or-null" if actual is None else "value"
            for path, actual in layer.get("targetValues", {}).items()
        }
        if bool(code) != bool(receipt["holds"]):
            raise ValueError("Migration exit disagrees with holds")
        checkout = migration / "app-checkout"
        stages = receipt["stages"]
        if stages["browser"] == "failed":
            record_browser_failure(out / "failed-browser.json", report)
        if receipt["comparison"]["status"] != "passed":
            report.update(
                stage="complete",
                interactionStatus="partial",
                status="partial",
                verifiedQueries=receipt["comparison"].get("verifiedQueries", 0),
            )
            return 10
        browser = json.loads((checkout / "browser-result.json").read_text())
        if (
            any(
                stages.get(s) != "passed"
                for s in ("patch", "install", "build", "browser")
            )
            or browser["status"] != "passed"
            or browser["verifiedQueries"] <= 0
            or browser["verifiedQueries"] != receipt["comparison"]["verifiedQueries"]
        ):
            raise ValueError(
                "Migration outcome disagrees with browser or stage evidence"
            )
        if args.sample == "heritage-chart":
            report["matchedChartPoints"] = len(browser["chartObservation"]["initial"])
        if args.sample in ("heritage-chart", "towns-pan"):
            report["geographicPolygonQueries"] = browser["geographicPolygonQueries"]
        report.update(
            stage="complete",
            interactionStatus="passed",
            status="partial" if code else "passed",
            verifiedQueries=browser["verifiedQueries"],
            completedUnaryAborts=browser.get("completedUnaryAborts", 0),
        )
        return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "sample",
        choices=[
            "city-count",
            "city-filter",
            "finder-boundary",
            "heritage-chart",
            "towns-pan",
        ],
    )
    parser.add_argument(
        "--mode", required=True, choices=["honua-native", "honua-compat"]
    )
    parser.add_argument(
        "--output", type=Path, help="New directory for the summary only"
    )
    parser.add_argument("--compose", type=Path, required=True)
    parser.add_argument("--git-mirror", type=Path)
    parser.add_argument(
        "--port", type=int, default=18480, help="First of four Docker host ports"
    )
    parser.add_argument("--browser-port", type=int, default=4173)
    parser.add_argument(
        "--repair-model",
        help="One metered repair of unresolved app code",
    )
    args = parser.parse_args()
    if (
        args.sample in ("city-filter", "heritage-chart", "towns-pan")
        and args.mode != "honua-native"
    ):
        parser.error("This interaction currently qualifies native gRPC-Web")
    if args.repair_model and args.sample not in (
        "city-filter",
        "heritage-chart",
        "towns-pan",
    ):
        parser.error("--repair-model requires a native interaction scenario")
    args.auth_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    raise SystemExit(qualify(args, run))
