"""Run an explicitly selected npm browser scenario in a fresh, patched checkout."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import typer

from .app_plan import SKIP
from .contracts import EXIT_INPUT_ERROR, MigrationError
from .timing import timed


def validate_script(script: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:._-]*", script) or script in {
        "build",
        "install",
        "prepare",
    }:
        raise typer.BadParameter("Name a dedicated npm browser test script.")


def copy_checkout(source: Path, dest: Path) -> None:
    def excluded(directory: str, names: list[str]) -> list[str]:
        return [
            name
            for name in names
            if name.startswith(".")
            or name in SKIP
            or not ((entry := Path(directory) / name).is_file() or entry.is_dir())
            or entry.is_symlink()
        ]

    try:
        shutil.copytree(source, dest, ignore=excluded)
    except OSError as exc:
        raise MigrationError(
            "Could not create a fresh verification checkout.",
            exit_code=EXIT_INPUT_ERROR,
        ) from exc


def verification_env(root: Path, request: dict[str, Any]) -> dict[str, str]:
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "LANG", "TMPDIR", "CI", "PLAYWRIGHT_BROWSERS_PATH")
        if k in os.environ
    }
    env.update(
        GIT_CEILING_DIRECTORIES=str(root.parent.resolve()),
        HONUA_MIGRATION_TARGET=request["target"],
        HONUA_MIGRATION_MODE=request["mode"],
        HONUA_MIGRATION_BINDINGS=json.dumps(request["bindings"]),
        HONUA_MIGRATION_COG_ASSETS=json.dumps(request.get("cogAssets", [])),
    )
    if "evidencePath" in request:
        env["HONUA_MIGRATION_EVIDENCE"] = str(request["evidencePath"])
    return env


def verify_checkout(
    root: Path,
    patch: Path | None,
    script: str | Path,
    request: dict[str, Any],
    seconds: dict[str, float],
    *,
    installed: bool = False,
) -> tuple[dict[str, str], list[str]]:
    stages = dict.fromkeys(("patch", "install", "build", "browser"), "pending")
    env = verification_env(root, request)
    install_flags = ["--prefer-offline", "--ignore-scripts", "--no-audit", "--no-fund"]
    stage = "patch"
    try:

        def run(step: str, *argv: str) -> None:
            with timed(seconds, step):
                subprocess.run(
                    argv,
                    cwd=root,
                    env=env,
                    check=True,
                    timeout=600,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

        if patch is not None and patch.stat().st_size:
            run(
                "patch", "git", "apply", "--no-index", "--recount", str(patch.resolve())
            )
        stages[stage] = "passed"
        stage = "install"
        manifest = json.loads((root / "package.json").read_text())
        if not isinstance(manifest, dict):
            raise ValueError("Invalid npm manifest.")
        if (
            any(
                (root / f).exists()
                for f in ("pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb")
            )
            or str(manifest.get("packageManager", "npm")).split("@")[0] != "npm"
            or manifest.get("workspaces")
        ):
            raise ValueError("Verification currently supports standalone npm apps.")
        scripts = manifest.get("scripts", {})
        if not installed:
            run(
                "resolveDependencies",
                "npm",
                "install",
                "--package-lock-only",
                *install_flags,
            )
            run("installDependencies", "npm", "ci", *install_flags)
        stages[stage] = "passed"
        for stage, name in (("build", "build"), ("browser", script)):
            if isinstance(name, Path):
                run(stage, "node", str(name))
            elif (
                not isinstance(scripts, dict)
                or not isinstance(scripts.get(name), str)
                or not scripts[name].strip()
            ):
                raise ValueError(f"Missing npm script {name}.")
            else:
                run(stage, "npm", "--ignore-scripts", "run", name)
            stages[stage] = "passed"
        return stages, []
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        stages[stage] = "failed"
        detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        if isinstance(exc, subprocess.CalledProcessError):
            detail = f"exit {exc.returncode}"
        return stages, [
            f"{stage} verification failed ({detail}). Inspect the generated checkout."
        ]


def browser_observation(
    path: Path, *, target: bool, request: dict | None = None
) -> tuple[str, dict[str, int]]:
    """Read the app-specific browser probe's bounded evidence envelope."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("Browser proof did not write a bounded observation.")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("Invalid browser observation.")
    digest = value.get("behaviorDigest")
    queries = value.get("verifiedQueries")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Browser proof did not report a behavior digest.")
    request = request or {}
    assets = request.get("cogAssets", []) if target else []
    requires_query = target and (not assets or bool(request.get("bindings")))
    if type(queries) is not int or queries < int(requires_query):
        raise ValueError("Browser proof did not verify the target data response.")
    reads = {"verifiedQueries": queries}
    if assets:
        ranges = value.get("verifiedAssetRanges")
        if (
            not isinstance(ranges, dict)
            or set(ranges) != set(assets)
            or any(type(n) is not int or n < 2 for n in ranges.values())
        ):
            raise ValueError(
                "Browser proof did not verify range reads for each planned COG."
            )
        reads["verifiedRangeOffsets"] = sum(ranges.values())
    return digest, reads


def compare_observations(
    baseline: str | None, path: Path, request: dict | None = None
) -> tuple[dict[str, Any], list[str]]:
    if baseline is None:
        return {"status": "partial"}, ["Source browser evidence is missing."]
    try:
        observed, reads = browser_observation(path, target=True, request=request)
    except (OSError, ValueError):
        return {"status": "partial"}, ["Target browser evidence is missing or invalid."]
    if observed != baseline:
        return {"status": "partial", **reads}, [
            "Browser interaction differs from the source."
        ]
    return {"status": "passed", **reads}, []
