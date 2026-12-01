"""One opt-in model call for a reviewed, source-only browser repair."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .app_plan import source_files
from .timing import timed


def read_candidate(events, metrics):
    responses = []
    unexpected_action = False
    failed = False
    for raw in events.splitlines():
        try:
            event = json.loads(raw)
            kind = event["type"]
            if kind in ("item.started", "item.completed"):
                item = event["item"]
                if item["type"] == "agent_message":
                    if kind == "item.completed":
                        responses.append(item["text"])
                elif item["type"] != "reasoning":
                    unexpected_action = True
            elif kind == "turn.failed":
                failed = True
            elif kind == "turn.completed":
                usage = event["usage"]
                counts = [
                    usage[k]
                    for k in ("input_tokens", "cached_input_tokens", "output_tokens")
                ]
                if (
                    any(type(n) is not int or n < 0 for n in counts)
                    or counts[1] > counts[0]
                ):
                    raise ValueError("Invalid provider usage")
                metrics["completedTurns"] += 1
                for field, count in zip(
                    ("inputTokens", "cachedInputTokens", "outputTokens"),
                    counts,
                    strict=True,
                ):
                    metrics[field] = (metrics.get(field) or 0) + count
        except (ValueError, KeyError, TypeError):
            # A malformed event invalidates the edit. Later usage events still count.
            failed = True
    if failed:
        raise ValueError("Model provider did not complete the repair")
    if unexpected_action or metrics["completedTurns"] != 1 or len(responses) != 1:
        raise ValueError("Expected one metered response without tool use")
    source = json.loads(responses[0])["source"]
    if not isinstance(source, str) or not source.strip() or len(source) > 8192:
        raise ValueError("Invalid replacement module")
    return source


def repair_module(out, auth_home, model, report, payload):
    # Isolate model state and credentials from the import environment. Only the
    # selected app code, binding and skill instructions enter the prompt.
    work = out / "model"
    work.mkdir(mode=0o700)
    profile = work / "profile"
    profile.mkdir(mode=0o700)
    (profile / "auth.json").symlink_to(auth_home / "auth.json")
    schema = work / "schema.json"
    schema.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"source": {"type": "string"}},
                "required": ["source"],
                "additionalProperties": False,
            }
        )
    )
    skill = Path(__file__).parent / "skills/migrate/SKILL.md"
    _, heading, instructions = skill.read_text().partition(
        "\n## Repair an unresolved app interaction\n"
    )
    if not heading:
        raise ValueError("Migration skill is missing its repair instructions")
    prompt = json.dumps({**payload, "skill": instructions.split("\n## ", 1)[0].strip()})
    if len(prompt.encode()) > 16000:
        raise ValueError("Repair prompt exceeds the bounded source budget")
    env = {
        k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR", "HOME") if k in os.environ
    }
    env["CODEX_HOME"] = str(profile)
    metrics = report["model"] = {
        "model": model,
        "promptBytes": len(prompt.encode("utf-8")),
        "invocations": 1,
        "completedTurns": 0,
        "inputTokens": None,
        "cachedInputTokens": None,
        "outputTokens": None,
    }
    cmd = [
        "codex",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "--json",
        "-c",
        'model_reasoning_effort="low"',
        "-c",
        'web_search="disabled"',
        "--disable",
        "apps",
        "--disable",
        "plugins",
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
        "--disable",
        "multi_agent",
        "--model",
        model,
        "--output-schema",
        str(schema),
        "-",
    ]
    with timed(report["timingsSeconds"], "modelRepair"):
        try:
            result = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=work,
                env=env,
                timeout=180,
            )
        except subprocess.TimeoutExpired as exc:
            if exc.stdout:
                try:
                    read_candidate(exc.stdout, metrics)
                except (ValueError, KeyError, TypeError):
                    pass
            raise ValueError("Model CLI unavailable or timed out") from exc
        except OSError as exc:
            raise ValueError("Model CLI unavailable or timed out") from exc
    if result.returncode and not result.stdout.strip():
        raise ValueError("Model CLI exited before reporting usage")
    candidate = read_candidate(result.stdout, metrics)
    if result.returncode:
        raise ValueError("Model CLI exited unsuccessfully")
    return candidate


@dataclass
class RepairScope:
    relative: Path
    before: str
    source: str
    caller: str
    prefix: str
    suffix: str
    binding: dict

    def render(self, candidate: str) -> str:
        if re.search(r"</script", candidate, re.I):
            raise ValueError("Replacement contains a script boundary")
        return self.prefix + candidate.rstrip() + "\n" + self.suffix


INLINE_SCRIPT = re.compile(r"<script\s*>(.*?)</script\s*>", re.I | re.S)
ESRI_RUNTIME = re.compile(
    r"""<script\b[^>]*\bsrc=["']https://unpkg\.com/esri-leaflet@\d+(?:\.\d+){0,2}(?:/dist/esri-leaflet\.js)?["'][^>]*>\s*</script>""",
    re.I | re.S,
)


def repair_scope(stage: Path, checkout: Path, bindings: dict) -> RepairScope | None:
    scopes = []
    for original in source_files(stage):
        relative = original.relative_to(stage)
        if original.suffix.lower() not in (".html", ".js", ".mjs", ".ts"):
            continue
        if any(
            part in ("test", "tests", "scripts", "__tests__") for part in relative.parts
        ):
            continue
        path = checkout / relative
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 16000:
            continue
        before = path.read_text()
        if re.search(
            r"""(?:api[_-]?key|password|access[_-]?token)\s*[:=]|["']features["']\s*:\s*\[""",
            before,
            re.I,
        ):
            continue
        inline = path.suffix.lower() == ".html"
        pieces = (
            [(m.start(), m.end(), m[1]) for m in INLINE_SCRIPT.finditer(before)]
            if inline
            else [(0, len(before), before)]
        )
        for start, end, body in pieces:
            matched = [binding for url, binding in bindings.items() if url in body]
            markers = list(re.finditer(r"L\.esri\.|@arcgis/core/", body))
            if len(matched) != 1 or not markers:
                continue
            cut = re.search(r"(?m)^\s*//\s*STEP\s+\d+\b", body[markers[-1].end() :])
            split = markers[-1].end() + cut.start() if cut else len(body)
            source, caller = body[:split], body[split:]
            prefix = (
                ESRI_RUNTIME.sub("", before[:start]) + '<script type="module">\n'
                if inline
                else ""
            )
            suffix = caller
            if inline:
                # Classic scripts expose their top-level var and function declarations.
                declarations = re.findall(
                    r"(?m)^([ \t]*)(?:var|function)\s+([A-Za-z_$][\w$]*)", body
                )
                offset = min((len(ws) for ws, _ in declarations), default=0)
                globals_ = list(
                    dict.fromkeys(
                        name for ws, name in declarations if len(ws) == offset
                    )
                )
                expose = (
                    "\nObject.assign(window, {" + ", ".join(globals_) + "});\n"
                    if globals_
                    else ""
                )
                suffix = caller + expose + "</script>" + before[end:]
            scopes.append(
                RepairScope(
                    relative, before, source, caller, prefix, suffix, matched[0]
                )
            )
    return scopes[0] if len(scopes) == 1 else None


def persist_repair(patch: Path, stage: Path, relative: Path, after: str) -> None:
    name = relative.as_posix()
    if not re.fullmatch(r"[\w./-]+", name):
        raise ValueError("Unsupported patch filename")
    original = (stage / relative).read_text()
    header = f"diff --git a/{name} b/{name}\n"
    sections = re.split(r"(?m)(?=^diff --git )", patch.read_text())
    unified = difflib.unified_diff(
        original.splitlines(True), after.splitlines(True), f"a/{name}", f"b/{name}"
    )
    diff = "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for line in unified
    )
    if not diff:
        raise ValueError("Replacement produced no change")
    with TemporaryDirectory(dir=patch.parent) as tmp:
        candidate = Path(tmp) / "app.patch"
        candidate.write_text(
            "".join(s for s in sections if not s.startswith(header)) + header + diff
        )
        checked = subprocess.run(
            [
                "git",
                "apply",
                "--check",
                "--no-index",
                "--recount",
                str(candidate.resolve()),
            ],
            cwd=stage,
            capture_output=True,
        )
        if checked.returncode:
            raise ValueError("Repaired patch failed validation")
        candidate.replace(patch)


def model_metrics():
    return dict(
        invocations=0,
        completedTurns=0,
        inputTokens=0,
        cachedInputTokens=0,
        outputTokens=0,
    )


def repair_and_replay(
    stage, checkout, patch, script, request, baseline, evidence, model, report
):
    from .app_verify import compare_observations, verify_checkout

    scope = repair_scope(stage, checkout, request["bindings"])
    if scope is None:
        return (
            None,
            "No single bounded module with a verified binding was eligible for repair.",
        )
    tile_services = {
        "Topographic": "World_Topo_Map",
        "Gray": "Canvas/World_Light_Gray_Base",
        "GrayLabels": "Canvas/World_Light_Gray_Reference",
    }
    basemaps = {
        name: f"https://services.arcgisonline.com/ArcGIS/rest/services/{service}/MapServer/tile/{{z}}/{{y}}/{{x}}"
        for name, service in tile_services.items()
        if re.search(rf"""["']{name}["']""", scope.source)
    }
    payload = {
        "task": (
            "Replace source only. Import {HonuaClient} from '@honua/sdk/grpc-web'. "
            "new HonuaClient({baseUrl:target,transport:'grpc-web'}).featureLayer(serviceId,layerId)"
            ".queryFeatures({where:'1=1',outFields:['*'],outSr:4326,returnGeometry:true}) "
            "returns features with attributes and geometry (x/y or polygon rings). "
            "Lookup attributes case-insensitively and preserve caller-visible casing; use the source object ID for feature.id. "
            "Handle exceededTransferLimit. For basemap helpers use the corresponding tile URL and retain attribution. "
            "Use no tools or hardcoded observations."
        ),
        **({"basemaps": basemaps} if basemaps else {}),
        "source": scope.source,
        "caller": scope.caller,
        "target": request["target"],
        "binding": scope.binding,
    }
    try:
        with TemporaryDirectory() as tmp:
            auth = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
            code = repair_module(Path(tmp), auth, model, report, payload)
        after = scope.render(code)
        with TemporaryDirectory(dir=checkout.parent) as tmp:
            trial = Path(tmp) / "candidate"
            with timed(report["timingsSeconds"], "prepareReplay"):
                shutil.copytree(checkout, trial, symlinks=True)
                (trial / scope.relative).write_text(after)
            evidence.unlink(missing_ok=True)
            replay_times = {}
            stages, failures = verify_checkout(
                trial, None, script, request, replay_times, installed=True
            )
            report["timingsSeconds"].update(
                {f"replay{k.title()}": v for k, v in replay_times.items()}
            )
            comparison, gaps = compare_observations(baseline, evidence, request)
            if failures or gaps:
                return None, "Repair failed browser replay."
            prior = Path(tmp) / "previous"
            checkout.rename(prior)
            try:
                trial.rename(checkout)
                persist_repair(patch, stage, scope.relative, after)
            except BaseException:
                if checkout.exists():
                    checkout.rename(trial)
                prior.rename(checkout)
                raise
            return (stages, comparison), None
    except (OSError, ValueError, KeyError, TypeError):
        return None, "Bounded repair did not produce a verified patch."
