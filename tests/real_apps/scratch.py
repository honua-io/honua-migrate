"""Lifetime of source data, converted builds and throwaway Honua deployments."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import uuid

from honua_migrate.timing import timed


class QualificationBlocked(ValueError):
    """A known prerequisite or fidelity gap prevents qualification."""


def harness_revision(root):
    """Record only the checkout commit and tracked-change flag, including on failure."""
    try:
        label = subprocess.check_output(
            [
                "git",
                "-C",
                root,
                "describe",
                "--always",
                "--abbrev=64",
                "--dirty",
                "--match",
                "",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(r"([0-9a-f]{40}|[0-9a-f]{64})(-dirty)?", label)
    if match is None:
        return None
    return {"commit": match[1], "trackedChanges": bool(match[2])}


@contextmanager
def private_logs():
    # Children inherit the real file descriptors, including npm and Docker logs.
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        saved = [os.dup(fd) for fd in (1, 2)]
        try:
            for fd in (1, 2):
                os.dup2(sink.fileno(), fd)
            yield
        finally:
            for fd, old in zip((1, 2), saved, strict=True):
                os.dup2(old, fd)
                os.close(old)


def qualify(args, execute):
    times = {}
    report = dict(
        sample=args.sample,
        mode=args.mode,
        harnessRevision=harness_revision(Path(__file__).resolve().parent),
        stage="source",
        status="failed",
        timingsSeconds=times,
        model=dict(
            invocations=0,
            completedTurns=0,
            inputTokens=0,
            cachedInputTokens=0,
            outputTokens=0,
        ),
    )
    if hasattr(args, "delivery"):
        report["delivery"] = args.delivery
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False, mode=0o700)

    def interrupt(signum, frame):
        raise SystemExit(128 + signum)

    started = time.monotonic()
    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        with scratch_directory(times) as directory:
            out = Path(directory)
            home, tmp = out / "home", out / "tmp"
            home.mkdir()
            tmp.mkdir()
            env = {
                "HOME": str(home),
                "TMPDIR": str(tmp),
                "XDG_CACHE_HOME": str(home / ".cache"),
                "npm_config_cache": str(home / ".npm"),
                "PLAYWRIGHT_BROWSERS_PATH": os.environ.get(
                    "PLAYWRIGHT_BROWSERS_PATH",
                    str(Path.home() / ".cache/ms-playwright"),
                ),
                "DOCKER_CONFIG": os.environ.get(
                    "DOCKER_CONFIG", str(Path.home() / ".docker")
                ),
            }
            with (
                patch.dict(os.environ, env),
                patch.object(tempfile, "tempdir", str(tmp)),
                private_logs(),
            ):
                code = execute(args, out, report) or 0
    except (KeyboardInterrupt, SystemExit) as error:
        code = error.code if isinstance(error, SystemExit) else 130
        report.update(status="interrupted", exitCode=code)
    except QualificationBlocked as error:
        report.update(status="blocked", reason=str(error))
        code = 10
    except Exception as error:
        report.update(status="failed", errorType=type(error).__name__)
        code = 1
    finally:
        signal.signal(signal.SIGTERM, previous)
    report["elapsedSeconds"] = round(time.monotonic() - started, 3)
    summary = json.dumps(report, indent=2) + "\n"
    if args.output:
        (args.output / "result.json").write_text(summary)
    sys.stdout.write(summary)
    return code


@contextmanager
def scratch_directory(times):
    directory = tempfile.TemporaryDirectory(prefix="honua-real-app-")
    try:
        yield directory.name
    finally:
        with timed(times, "scratchCleanup"):
            directory.cleanup()


@contextmanager
def disposable_server(source, port, browser_port, times=None):
    if times is None:
        times = {}
    project = "realapp-" + uuid.uuid4().hex
    target = f"http://127.0.0.1:{port}"
    secret = secrets.token_urlsafe(32)
    env = dict(
        COMPOSE_PROJECT_NAME=project,
        HONUA_BIND_ADDRESS="127.0.0.1",
        HONUA_HTTP_PORT=str(port),
        HONUA_GRPC_PORT=str(port + 1),
        POSTGRES_PORT=str(port + 2),
        REDIS_PORT=str(port + 3),
        HONUA_PUBLIC_BASE_URL=target,
        HONUA_DEV_GRANT_EDITION="Enterprise",
        HONUA_DEV_CORS_ORIGIN=f"http://127.0.0.1:{browser_port}",
        HONUA_STORAGE_PROVIDER="Local",
        HONUA_REDIS_URL="redis:6379",
        HONUA_API_KEY=secret,
        HONUA_ADMIN_PASSWORD=secret,
        POSTGRES_PASSWORD=secrets.token_urlsafe(32),
        MINIO_ROOT_PASSWORD=secrets.token_urlsafe(32),
    )
    compose = [
        "docker",
        "compose",
        "-p",
        project,
        "-f",
        source.resolve(),
        "-f",
        Path(__file__).with_name("compose.yml"),
    ]
    with patch.dict(os.environ, env):
        try:
            with timed(times, "deployment"):
                subprocess.run(
                    [*compose, "up", "--no-build", "-d", "honua"], check=True
                )
                subprocess.run(
                    [
                        "curl",
                        "--noproxy",
                        "*",
                        "-fsS",
                        "--retry-all-errors",
                        "--retry",
                        "60",
                        "--retry-delay",
                        "2",
                        "--max-time",
                        "4",
                        "--retry-max-time",
                        "150",
                        target + "/healthz/ready",
                    ],
                    check=True,
                )
            # Compose can resolve the same mutable tag to different images on each run.
            # Inspect the running service so comparisons can use the actual image ID.
            image_id = None
            try:
                container = subprocess.check_output(
                    [*compose, "ps", "-q", "honua"], text=True, timeout=5
                ).strip()
                if re.fullmatch(r"[0-9a-f]{12,64}", container):
                    image = subprocess.check_output(
                        ["docker", "inspect", "--format", "{{.Image}}", container],
                        text=True,
                        timeout=5,
                    ).strip()
                    if re.fullmatch(r"sha256:[0-9a-f]{64}", image):
                        image_id = image
            except (OSError, subprocess.SubprocessError):
                pass
            yield image_id
        finally:
            with timed(times, "deploymentCleanup"):
                subprocess.run(
                    [*compose, "down", "--volumes", "--remove-orphans"], check=True
                )
