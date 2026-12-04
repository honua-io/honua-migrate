"""Submit reviewed layer imports and hand verified published identities to the JS codemod."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Annotated, Any

import typer

from .app_content import convert_dataset
from .app_plan import (
    MapViewerDeployment,
    create_plan,
    is_portable_srid,
    layer_action,
    local_checkout,
    raster_inventory,
    source_files,
    source_inventory,
)
from .app_source import resolved_app
from .app_repair import model_metrics, repair_and_replay
from .app_verify import (
    browser_observation,
    compare_observations,
    copy_checkout,
    validate_script,
    verify_checkout,
)
from .contracts import (
    EXIT_INPUT_ERROR,
    EXIT_PARTIAL,
    EXIT_UNAVAILABLE,
    EXIT_VALIDATION_ERROR,
    MigrationError,
)
from .published_metadata import (
    AUTHORABLE,
    SERVICE_AUTHORABLE,
    public_service_path,
    review_publications,
)
from .runs.cli import apply_run_command
from .runs.orchestration import (
    ExecutionReceipt,
    completed_checkpoints,
    load_plan,
    write_new_artifact,
)
from .services import sdk_import
from .services.geoservices_rest import AppImportClient, _safe_url
from .services.target_readiness import preflight_target
from .timing import timed


def checked_import(action: Mapping[str, Any]) -> dict[str, Any]:
    source = action.get("source")
    target = action.get("target")
    match = (
        re.fullmatch(r"(.+/(?:FeatureServer|MapServer))/(\d+)", source, re.I)
        if isinstance(source, str)
        else None
    )
    if not match or not isinstance(target, str):
        raise MigrationError(
            "Invalid app import action.", exit_code=EXIT_VALIDATION_ERROR
        )
    request = action.get("request")
    srid = request.get("targetSrid") if isinstance(request, dict) else None
    if srid is not None and not is_portable_srid(srid):
        raise MigrationError(
            "Invalid target SRID in app import.", exit_code=EXIT_VALIDATION_ERROR
        )
    expected = layer_action(
        _safe_url(target, protect_transport=True),
        _safe_url(match[1]),
        int(match[2]),
        srid,
    )
    if (
        action != expected
        or action.get("write") is not True
        or action.get("idempotent") is not False
    ):
        raise MigrationError(
            "App import differs from its reviewed source layer.",
            exit_code=EXIT_VALIDATION_ERROR,
        )
    return expected["request"]


class AppExecutor:
    def __init__(self) -> None:
        self.clients: dict[str, AppImportClient] = {}

    def inspect(self, action: Mapping[str, Any]) -> ExecutionReceipt | None:
        return None

    def execute(self, action: Mapping[str, Any]) -> ExecutionReceipt:
        if action.get("kind") == "app-inventory":
            return ExecutionReceipt()
        request = checked_import(action)
        target = action["target"]
        if target not in self.clients:
            client = AppImportClient.from_options(target, None, 30, 2)
            readiness = preflight_target(client)
            if not readiness["ready"]:
                raise MigrationError(
                    readiness["reason"]["message"], exit_code=readiness["exitCode"]
                )
            self.clients[target] = client
        job = self.clients[target].start(request).get("jobId")
        if not isinstance(job, str) or not job:
            raise MigrationError(
                "Import returned no job ID. Inspect the target before retrying.",
                exit_code=EXIT_PARTIAL,
            )
        return ExecutionReceipt(job_id=job)


def verified_bindings(
    plan: dict[str, Any], run: Path, max_wait: float
) -> dict[str, Any]:
    checkpoints = completed_checkpoints(plan, run)
    inventory = plan["actions"][0]
    bindings: dict[str, Any] = {}
    for action in plan["actions"][1:]:
        request = checked_import(action)
        job = checkpoints[action["id"]].get("job_id")
        if not job or action["target"] != inventory["target"]:
            raise MigrationError(
                "Import checkpoint has no matching target job.",
                exit_code=EXIT_VALIDATION_ERROR,
            )
        client = AppImportClient.from_options(action["target"], None, 30, 2)
        poll = client.wait_for_terminal(
            job, poll_interval_seconds=2, max_wait_seconds=max_wait
        )
        status = poll["status"]
        layer = status.get("publishedLayerId")
        if (
            poll["fidelityVerified"] is not True
            or status.get("jobId") != job
            or status.get("sourceServiceUrl") != request["serviceUrl"]
            or type(status.get("sourceLayerId")) is not int
            or status["sourceLayerId"] != request["layerId"]
            or status.get("tableName") != request["tableName"]
            or status.get("serviceName") != request["serviceName"]
            or type(layer) is not int
            or layer < 0
        ):
            raise MigrationError(
                f"Import {job} lacks a verified published binding ({poll['outcome']}).",
                exit_code=EXIT_PARTIAL,
            )
        try:
            path = public_service_path(action["target"], status["serviceName"], layer)
        except MigrationError as exc:
            raise MigrationError(
                f"Import {job} has no verified public service path.",
                exit_code=EXIT_PARTIAL,
            ) from exc
        bindings[action["source"]] = {
            **({"servicePath": path} if path != status["serviceName"] else {}),
            "serviceId": status["serviceName"],
            "layerId": layer,
        }
    return bindings


def code_migrate_command(
    plan_path: Path,
    run: Path,
    source: Path = typer.Option(..., "--source"),
    output: Path = typer.Option(..., "--output", help="New git-compatible patch."),
    max_wait: float = typer.Option(
        0, "--max-wait", min=0, help="Seconds per job. Zero checks once."
    ),
    browser_script: str | None = typer.Option(
        None,
        "--browser-script",
        help="Build a fresh checkout and run this trusted npm browser test.",
    ),
    apply_published_metadata: Annotated[
        bool,
        typer.Option(
            "--apply-published-metadata",
            help="Apply the published layer settings listed in the app plan.",
        ),
    ] = False,
) -> None:
    """Generate a source patch using the published layers from an app import run."""
    migrate_checkout(
        plan_path,
        run,
        source,
        output,
        max_wait,
        browser_script,
        apply_published_metadata,
        {},
    )


def migrate_checkout(
    plan_path: Path,
    run: Path,
    source: Path,
    output: Path,
    max_wait: float,
    browser_script: str | Path | None,
    apply_published_metadata: bool,
    seconds: dict[str, float],
    compare_browser: bool = False,
    repair_model: str | None = None,
    metrics: dict | None = None,
    materialize: bool = False,
) -> None:
    if metrics is None:
        metrics = {"model": model_metrics(), "timingsSeconds": seconds}
    plan = load_plan(plan_path)
    if (
        plan["service"] != "app"
        or not plan["actions"]
        or plan["actions"][0].get("kind") != "app-inventory"
    ):
        raise typer.BadParameter("Supply an app migration plan.")
    inventory = plan["actions"][0]
    rasters = inventory.get("cogAssets", {})
    if not isinstance(rasters, dict) or any(
        not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
        for digest in rasters.values()
    ):
        raise typer.BadParameter("Invalid GeoTIFF inventory in the app plan.")
    materialize = materialize or bool(rasters)
    settings = inventory.get("publishLayerMetadata")
    service_settings = inventory.get("publishServiceMetadata", [])
    if apply_published_metadata and (
        not isinstance(settings, list)
        or not settings
        or any(name not in AUTHORABLE for name in settings)
        or not isinstance(service_settings, list)
        or any(name not in SERVICE_AUTHORABLE for name in service_settings)
    ):
        raise typer.BadParameter(
            "Recreate the app plan to include valid published metadata settings."
        )
    if (
        output.exists()
        or output.is_symlink()
        or output.resolve().is_relative_to(source.resolve())
    ):
        raise typer.BadParameter("Choose a new patch path outside the app checkout.")
    if not inventory.get("sourceDigest"):
        raise typer.BadParameter(
            "Recreate the plan with --source to bind the checkout."
        )
    engine = shutil.which("honua-js-migrate")
    if engine is None:
        raise MigrationError(
            "Install @honua/honua-migrate and put honua-js-migrate on PATH.",
            exit_code=EXIT_UNAVAILABLE,
        )
    checkout = output.parent / (output.stem + "-checkout")
    receipt = output.parent / (output.stem + "-verification.json")
    metadata_path = output.parent / (output.stem + "-published-metadata.json")
    if metadata_path.exists() or metadata_path.is_symlink():
        raise typer.BadParameter("Choose a fresh patch name for published metadata.")
    if isinstance(browser_script, str):
        validate_script(browser_script)
    if browser_script is not None or materialize:
        if any(path.exists() or path.is_symlink() for path in (checkout, receipt)):
            raise typer.BadParameter("Choose a fresh patch name for verification.")
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp) / "app"
        stage.mkdir()
        for file in source_files(source):
            dest = stage / file.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, dest)
        if source_inventory(stage)[0] != inventory["sourceDigest"]:
            raise MigrationError(
                "App source changed since planning.", exit_code=EXIT_INPUT_ERROR
            )
        with timed(seconds, "verifyImports"):
            bindings = verified_bindings(plan, run, max_wait)
        request = {
            "root": str(stage),
            "target": inventory["target"],
            "mode": inventory["mode"],
            "bindings": bindings,
        }
        if (
            compare_browser
            and inventory["mode"] == "honua-native"
            and len(inventory.get("mapViewerLayerItems", [])) == 1
        ):
            request["observeLayerViewer"] = True
        with timed(seconds, "codemod"):
            process = subprocess.run(
                [engine, "app-preview"],
                input=json.dumps(request),
                capture_output=True,
                text=True,
            )
        if process.returncode:
            raise MigrationError(
                "JavaScript preview failed. Check the installed migration package version.",
                exit_code=EXIT_UNAVAILABLE,
            )
        try:
            result = json.loads(process.stdout)
            patch, holds = result["patch"], result["holds"]
            checks, notes = result.get("checks", []), result.get("notes", [])
            if (
                not isinstance(patch, str)
                or not isinstance(holds, list)
                or not isinstance(checks, list)
                or not isinstance(notes, list)
                or not all(isinstance(h, str) for h in holds + notes + checks)
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise MigrationError(
                "Invalid JavaScript preview response.", exit_code=EXIT_VALIDATION_ERROR
            ) from exc
        checks = list(dict.fromkeys(["install", "build", "browser", *checks]))
        if browser_script is not None or materialize:
            # Bind the actual files used by the build to the reviewed source, even
            # if the input checkout changed while the import was running.
            snapshot = Path(temp) / "checkout"
            copy_checkout(source, snapshot)
            if source_inventory(snapshot)[0] != inventory["sourceDigest"]:
                raise MigrationError(
                    "App source changed since planning.", exit_code=EXIT_INPUT_ERROR
                )
            if raster_inventory(snapshot, list(rasters)) != rasters:
                raise MigrationError(
                    "GeoTIFF source changed since planning.", exit_code=EXIT_INPUT_ERROR
                )
            if rasters:
                with tempfile.TemporaryDirectory(dir=checkout.parent) as folder:
                    staged = Path(folder) / "app"
                    copy_checkout(snapshot, staged)
                    with timed(seconds, "convertRasters"):
                        for name in rasters:
                            asset = staged / name
                            with tempfile.TemporaryDirectory(dir=folder) as workspace:
                                converted = Path(workspace) / "cloud.tif"
                                pristine = Path(workspace) / "source.tif"
                                os.link(asset, pristine)
                                convert_dataset(pristine, converted, "cog")
                                converted.replace(asset)
                    staged.rename(checkout)
                request["cogAssets"] = list(rasters)
                notes.append("Converted GeoTIFFs are included in the output checkout.")
            else:
                copy_checkout(snapshot, checkout)
        with timed(seconds, "publishedMetadata"):
            layers, metadata_gaps = review_publications(
                bindings,
                inventory["target"],
                apply=apply_published_metadata,
                properties=settings or (),
                service_properties=service_settings,
            )
        if bindings:
            write_new_artifact(
                metadata_path, json.dumps({"layers": layers}, indent=2) + "\n"
            )
        write_new_artifact(output, patch)
        holds = inventory["holds"] + holds
        if metadata_gaps:
            holds.append(
                "Published metadata needs review: " + ", ".join(metadata_gaps) + "."
            )
        if browser_script is not None:
            baseline_digest = None
            evidence = Path(temp) / "target-evidence.json"
            comparison: dict[str, Any] = {}
            if compare_browser:
                baseline_path = Path(temp) / "source-evidence.json"
                baseline_times: dict[str, float] = {}
                _, baseline_failures = verify_checkout(
                    snapshot,
                    None,
                    browser_script,
                    {
                        "target": "",
                        "mode": "baseline",
                        "bindings": {},
                        "evidencePath": str(baseline_path),
                        "cogAssets": list(rasters),
                    },
                    baseline_times,
                )
                seconds.update(
                    {
                        f"baseline{k[0].upper()}{k[1:]}": v
                        for k, v in baseline_times.items()
                    }
                )
                if not baseline_failures:
                    try:
                        baseline_digest, _ = browser_observation(
                            baseline_path, target=False
                        )
                    except (OSError, ValueError):
                        baseline_failures.append("Invalid source browser evidence.")
                holds.extend("Baseline: " + failure for failure in baseline_failures)
                request["evidencePath"] = str(evidence)
            stages, failures = verify_checkout(
                checkout, output, browser_script, request, seconds
            )
            if compare_browser:
                comparison, mismatch = compare_observations(
                    baseline_digest, evidence, request
                )
                if failures:
                    comparison["status"] = "partial"
                if (
                    repair_model
                    and baseline_digest
                    and bindings
                    and stages["build"] == "passed"
                    and (mismatch or failures)
                ):
                    replay, hold = repair_and_replay(
                        stage,
                        checkout,
                        output,
                        browser_script,
                        request,
                        baseline_digest,
                        evidence,
                        repair_model,
                        metrics,
                    )
                    if replay:
                        stages, comparison = replay
                        mismatch, failures = [], []
                    elif hold:
                        holds.append(hold)
                holds.extend(mismatch)
            holds.extend(failures)
            holds.extend(f"Unverified stage: {c}." for c in checks if c not in stages)
            write_new_artifact(
                receipt,
                json.dumps(
                    {
                        "checkout": str(checkout),
                        "script": str(browser_script),
                        "stages": stages,
                        **({"comparison": comparison} if compare_browser else {}),
                        "timingsSeconds": seconds,
                        "model": metrics["model"],
                        "bindings": bindings,
                        "metadataGaps": metadata_gaps,
                        "holds": sorted(set(holds)),
                        "notes": notes,
                    },
                    indent=2,
                )
                + "\n",
            )
        else:
            if materialize and patch:
                with timed(seconds, "patch"):
                    applied = subprocess.run(
                        [
                            "git",
                            "apply",
                            "--no-index",
                            "--recount",
                            str(output.resolve()),
                        ],
                        cwd=checkout,
                        capture_output=True,
                    )
                if applied.returncode:
                    raise MigrationError(
                        "Could not apply the generated patch to the output checkout.",
                        exit_code=EXIT_PARTIAL,
                    )
            holds.extend(f"Pending {stage} verification." for stage in checks)
        holds = sorted(set(holds))
        typer.echo(
            json.dumps(
                {
                    "patch": str(output),
                    **({"checkout": str(checkout)} if materialize else {}),
                    "verifiedLayers": len(bindings),
                    "metadataGaps": metadata_gaps,
                    **({"publishedMetadata": str(metadata_path)} if bindings else {}),
                    "holds": holds,
                    "notes": notes,
                    **(
                        {"verification": str(receipt)}
                        if browser_script is not None
                        else {}
                    ),
                }
            )
        )
        if holds:
            raise typer.Exit(EXIT_PARTIAL)


def app_command(
    app: str,
    target: str = typer.Option(..., "--target"),
    output: Path = typer.Option(
        ..., "--output", help="New workspace outside the app checkout."
    ),
    source: Path | None = typer.Option(
        None, "--source", help="Source checkout for a deployed or Portal app."
    ),
    portal: str | None = typer.Option(None, "--portal"),
    mode: str = typer.Option("honua-native", "--mode"),
    yes: bool = typer.Option(
        False, "--yes", help="Submit planned imports and generate a patch."
    ),
    max_wait: float = typer.Option(
        300, "--max-wait", min=0, help="Seconds per import job."
    ),
    browser_script: str | None = typer.Option(
        None,
        "--browser-script",
        help="Build a fresh checkout and run this trusted npm browser test.",
    ),
    browser_probe: Annotated[
        Path | None,
        typer.Option(
            "--browser-probe",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="Run this trusted external Node browser probe in each built checkout.",
        ),
    ] = None,
    compare_browser: Annotated[
        bool,
        typer.Option(
            "--compare-browser",
            help="Compare source and migrated browser observations and require verified target reads.",
        ),
    ] = False,
    repair_model: Annotated[
        str | None,
        typer.Option(
            "--repair-model",
            help="Allow one metered model edit followed by browser replay.",
        ),
    ] = None,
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
    reviewed_plan: Annotated[
        Path | None,
        typer.Option(
            "--reviewed-plan",
            help="Require discovery to match this approved plan before applying.",
        ),
    ] = None,
) -> None:
    """Discover an app, plan its imports, and optionally migrate it to Honua."""
    seconds: dict[str, float] = {}
    metrics = {"model": model_metrics(), "timingsSeconds": seconds}
    with ExitStack() as sinks, ExitStack() as inputs:
        sinks.callback(write_metrics, None, metrics)
        if browser_probe is not None and browser_script is not None:
            raise typer.BadParameter(
                "Choose one of --browser-probe or --browser-script."
            )
        with timed(seconds, "source"):
            resolved, checkout_source = inputs.enter_context(
                resolved_app(app, source, native=mode == "honua-native")
            )
        run_app(
            resolved,
            target,
            output,
            checkout_source,
            portal,
            mode,
            yes,
            max_wait,
            browser_probe.resolve() if browser_probe else browser_script,
            compare_browser,
            repair_model,
            reviewed_plan,
            cog_asset,
            profile_delivery,
            metrics,
            sinks,
        )


def write_metrics(output: Path | None, metrics: dict) -> None:
    if output is None:
        typer.echo(json.dumps({"appMetrics": metrics}), err=True)
        return
    write_new_artifact(
        output / "app-metrics.json", json.dumps(metrics, indent=2) + "\n"
    )
    write_new_artifact(
        output / "app-timings.json",
        json.dumps(metrics["timingsSeconds"], indent=2) + "\n",
    )


def run_app(
    app,
    target,
    output,
    source,
    portal,
    mode,
    yes,
    max_wait,
    browser_script,
    compare_browser,
    repair_model,
    reviewed_plan,
    cog_asset,
    profile_delivery,
    metrics,
    sinks,
):
    checkout = local_checkout(app, source)
    if repair_model and (not compare_browser or mode != "honua-native"):
        raise typer.BadParameter(
            "--repair-model requires --compare-browser and --mode honua-native."
        )
    if compare_browser and browser_script is None:
        raise typer.BadParameter(
            "--compare-browser requires a trusted --browser-script or --browser-probe."
        )
    if browser_script is not None:
        if isinstance(browser_script, str):
            validate_script(browser_script)
        if not yes or (checkout is None and not isinstance(app, MapViewerDeployment)):
            raise typer.BadParameter(
                "Browser verification requires --yes and a source checkout or standalone app URL."
            )
    if checkout and output.resolve().is_relative_to(checkout.resolve()):
        raise typer.BadParameter("Choose a workspace outside the app checkout.")
    if output.exists() or output.is_symlink():
        raise typer.BadParameter(
            "Choose a new workspace. Resume an existing run with apply resume."
        )
    seconds = metrics["timingsSeconds"]
    with timed(seconds, "discovery"):
        plan = create_plan(
            app, target, mode, source, portal, cog_asset, profile_delivery
        )
    if isinstance(app, MapViewerDeployment):
        checkout = local_checkout(app, source)
        if browser_script is not None and checkout is None:
            raise typer.BadParameter("Browser verification requires a supported viewer or source checkout.")
    if (
        reviewed_plan is not None
        and load_plan(reviewed_plan)["plan_digest"] != plan["plan_digest"]
    ):
        raise MigrationError(
            "Discovery differs from the reviewed plan.", exit_code=EXIT_VALIDATION_ERROR
        )
    try:
        output.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise MigrationError(
            "Could not create a new workspace.", exit_code=EXIT_INPUT_ERROR
        ) from exc
    sinks.pop_all()
    sinks.callback(write_metrics, output, metrics)
    plan_file, run_file = output / "plan.json", output / "run.json"
    write_new_artifact(plan_file, json.dumps(plan, indent=2) + "\n")
    typer.echo(
        json.dumps(
            {
                "plan": str(plan_file),
                "imports": len(plan["actions"]) - 1,
                "holds": plan["actions"][0]["holds"],
            }
        )
    )
    if yes:
        if checkout and not shutil.which("honua-js-migrate"):
            raise MigrationError(
                "Install the matching JavaScript CLI before applying the plan.",
                exit_code=EXIT_UNAVAILABLE,
            )
        if len(plan["actions"]) > 1:
            sdk_import.executable()
        with timed(seconds, "submitImports"):
            apply_run_command(plan_file, run_file, None, True, None)
        if checkout is None:
            with timed(seconds, "verifyImports"):
                bindings = verified_bindings(plan, run_file, max_wait)
            if bindings:
                with timed(seconds, "publishedMetadata"):
                    inventory = plan["actions"][0]
                    layers, gaps = review_publications(
                        bindings,
                        target,
                        apply=True,
                        properties=inventory["publishLayerMetadata"],
                        service_properties=inventory["publishServiceMetadata"],
                    )
                write_new_artifact(
                    output / "app-published-metadata.json",
                    json.dumps({"layers": layers}, indent=2) + "\n",
                )
                typer.echo(json.dumps({"metadataGaps": gaps}))
            raise typer.Exit(EXIT_PARTIAL)
        migrate_checkout(
            plan_file,
            run_file,
            checkout,
            output / "app.patch",
            max_wait,
            browser_script,
            apply_published_metadata=True,
            seconds=seconds,
            compare_browser=compare_browser,
            repair_model=repair_model,
            metrics=metrics,
            materialize=True,
        )
