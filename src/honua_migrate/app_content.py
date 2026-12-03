"""Convert a local GIS dataset to a distribution format and export agent guidance."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from importlib.resources import files
from pathlib import Path

import typer

from .contracts import EXIT_INPUT_ERROR, EXIT_UNAVAILABLE, MigrationError
from .runs.orchestration import write_new_artifact


def skill_export_command(
    name: str, output: Path | None = typer.Option(None, "--output")
) -> None:
    """Read the bundled migrate skill, optionally saving it as a new SKILL.md."""
    if name != "migrate":
        raise typer.BadParameter("Available skill: migrate.")
    body = (
        files("honua_migrate")
        .joinpath("skills", "migrate", "SKILL.md")
        .read_text(encoding="utf-8")
    )
    if output is None:
        typer.echo(body, nl=False)
    else:
        write_new_artifact(output, body)


def _gdal(command: str, *arguments: str) -> str:
    executable = shutil.which(command)
    if executable is None:
        raise MigrationError(
            f"Install GDAL with {command} and the requested format driver.",
            exit_code=EXIT_UNAVAILABLE,
        )
    result = subprocess.run([executable, *arguments], capture_output=True, text=True)
    if result.returncode:
        raise MigrationError(
            f"{command} failed. Check the input, selected layer, and installed format drivers.",
            exit_code=EXIT_INPUT_ERROR,
        )
    return result.stdout


def content_convert_command(
    source: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    output: Path = typer.Option(..., "--output"),
    format_name: str = typer.Option(..., "--format", help="cog, pmtiles or geoparquet"),
    layer: str | None = typer.Option(
        None, "--layer", help="Name of a vector layer to export."
    ),
    max_zoom: int | None = typer.Option(
        None, "--max-zoom", min=0, max=22, help="Maximum PMTiles zoom level."
    ),
) -> None:
    """Create and verify a single local snapshot using GDAL."""
    convert_dataset(source, output, format_name, layer, max_zoom)
    typer.echo(json.dumps({"format": format_name, "output": str(output)}))


def convert_dataset(
    source: Path,
    output: Path,
    format_name: str,
    layer: str | None = None,
    max_zoom: int | None = None,
    *,
    input_schema: Path | None = None,
) -> None:
    formats = {
        "cog": ("COG", ".tif"),
        "geoparquet": ("Parquet", ".parquet"),
        "pmtiles": ("PMTiles", ".pmtiles"),
    }
    if format_name not in formats:
        raise typer.BadParameter("Choose cog, pmtiles, or geoparquet.")
    if (
        layer is not None
        and (format_name == "cog" or not layer or layer.startswith("-"))
    ) or (max_zoom is not None and format_name != "pmtiles"):
        raise typer.BadParameter(
            "Use --layer for vector formats and --max-zoom for PMTiles."
        )
    if output.exists() or output.is_symlink():
        raise typer.BadParameter("Choose a new output path.")
    driver, suffix = formats[format_name]
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as temp:
            dest = Path(temp) / ("snapshot" + suffix)
            if format_name == "cog":
                _gdal(
                    "gdal_translate",
                    "-q",
                    "-of",
                    driver,
                    str(source.resolve()),
                    str(dest),
                )
                info = json.loads(_gdal("gdalinfo", "-json", str(dest)))
                valid = (
                    info.get("metadata", {}).get("IMAGE_STRUCTURE", {}).get("LAYOUT")
                    == "COG"
                    and bool(info.get("bands"))
                    and bool(info.get("coordinateSystem") or info.get("gcps"))
                )
            else:
                # Parquet stores one layer. Refuse ambiguity before the driver can silently choose one.
                input_options = (
                    [
                        "-oo",
                        "DATE_AS_STRING=YES",
                        "-oo",
                        f"OGR_SCHEMA={input_schema.resolve()}",
                    ]
                    if input_schema is not None
                    else []
                )
                info = json.loads(
                    _gdal(
                        "ogrinfo",
                        "-ro",
                        "-json",
                        "-so",
                        "-al",
                        *input_options,
                        str(source.resolve()),
                    )
                )
                names = [
                    item["name"]
                    for item in info["layers"]
                    if item.get("geometryFields")
                ]
                if layer is None and len(names) == 1:
                    layer = names[0]
                if layer is None or layer not in names or layer.startswith("-"):
                    raise typer.BadParameter(
                        "Select one spatial source layer with --layer."
                    )
                if input_schema is not None:
                    # Some GDAL versions ignore unsupported open options with a warning.
                    expected = json.loads(input_schema.read_text())["layers"][0][
                        "fields"
                    ]
                    fields = next(
                        item["fields"]
                        for item in info["layers"]
                        if item["name"] == layer
                    )
                    types = {field["name"]: field["type"] for field in fields}
                    if any(types.get(f["name"]) != f["type"] for f in expected):
                        raise MigrationError(
                            "GDAL could not apply the published field types.",
                            exit_code=EXIT_INPUT_ERROR,
                        )
                options = (
                    ["-dsco", f"MAXZOOM={max_zoom}"] if max_zoom is not None else []
                )
                _gdal(
                    "ogr2ogr",
                    "-f",
                    driver,
                    *options,
                    *input_options,
                    *(["-preserve_fid"] if input_schema is not None else []),
                    str(dest),
                    str(source.resolve()),
                    layer,
                )
                info = json.loads(
                    _gdal("ogrinfo", "-ro", "-json", "-al", "-so", str(dest))
                )
                valid = info.get("driverShortName") == driver and any(
                    item.get("geometryFields") for item in info.get("layers", [])
                )
            if not valid:
                raise MigrationError(
                    "GDAL could not verify the requested spatial format.",
                    exit_code=EXIT_INPUT_ERROR,
                )
            os.link(dest, output)
    except (OSError, ValueError, KeyError) as exc:
        raise MigrationError(
            "Could not validate or install the converted dataset.",
            exit_code=EXIT_INPUT_ERROR,
        ) from exc
