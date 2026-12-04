"""Resolve a deployed single-page app or a GitHub checkout for the CLI."""

from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urljoin, urlsplit

import typer

from .app_plan import (
    ITEM,
    SERVICE,
    SKIP,
    MapViewerDeployment,
    PortalDeployment,
    hub_item_id,
    map_viewer_layers,
)
from .embedded_map import embed_item, materialize_embed, write_viewer_manifest
from .map_tour import tour_options
from .published_metadata import read_body
from .services.geoservices_rest import _safe_url


class PageAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.html = False
        self.relative = False
        self.frames = []

    def handle_starttag(self, tag, attrs):
        self.html |= tag == "html"
        if tag == "iframe" and (frame := dict(attrs).get("src")):
            self.frames.append(frame)
        for key, value in attrs:
            if key == "src" or (key == "href" and tag in {"link", "base"}):
                if value and not urlsplit(value).scheme and not value.startswith("//"):
                    self.relative = True


def github_checkout(url, dest):
    parts = urlsplit(url).path.strip("/").split("/")
    if len(parts) < 2 or not all(
        re.fullmatch(r"[\w.-]+", p) and p not in {".", ".."} for p in parts
    ):
        raise typer.BadParameter("Supply a GitHub repository URL or a pinned tree URL.")
    owner, repo = parts[:2]
    ref, subdir = "HEAD", []
    if len(parts) > 2:
        if len(parts) < 4 or parts[2] != "tree":
            raise typer.BadParameter("For a GitHub subdirectory use a tree URL.")
        ref, subdir = parts[3], parts[4:]
    archive = read_body(
        f"https://codeload.github.com/{owner}/{repo.removesuffix('.git')}/zip/{ref}",
        limit=32 << 20,
    )
    if archive is None:
        raise typer.BadParameter("GitHub source archive was empty.")
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = bundle.infolist()
            if (
                len(members) > 20000
                or sum(entry.file_size for entry in members) > 128 << 20
            ):
                raise ValueError
            for entry in members:
                path = PurePosixPath(entry.filename)
                if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
                    raise ValueError
                parts = list(path.parts[1:])
                if parts[: len(subdir)] != subdir:
                    continue
                selected = parts[len(subdir) :]
                if not selected or any(
                    p.startswith(".") or p in SKIP for p in selected
                ):
                    continue
                if entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16):
                    continue
                file = dest.joinpath(*selected)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(bundle.read(entry))
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise typer.BadParameter(
            "Could not materialize a bounded GitHub source archive."
        ) from exc


@contextmanager
def resolved_app(app: str, source: Path | None, *, native: bool = True):
    parts = urlsplit(app) if app.startswith(("https://", "http://")) else None
    if parts is None:
        yield app, source
        return
    direct = embed_item(app) if source is None else None
    if source is None and native and re.fullmatch(
        r"https://(?:www\.arcgis\.com|[a-z0-9-]+\.maps\.arcgis\.com)"
        r"/apps/mapviewer/(?:index\.html)?\?(?:layers|webmap)=[0-9a-f]{32}", app, re.I
    ) and parts.query.startswith(("layers=", "webmap=")):
        with TemporaryDirectory(prefix="honua-map-viewer-") as temporary:
            yield MapViewerDeployment(app, Path(temporary)), None
        return
    if not direct and (
        SERVICE.fullmatch(app.rstrip("/"))
        or hub_item_id(app)
        or map_viewer_layers(app)
        or (
            any(
                ITEM.fullmatch(value)
                for key in ("id", "appid", "webmap", "webscene")
                for value in parse_qs(parts.query).get(key, [])
            )
            or re.search(
                r"/sharing/rest/content/items/[0-9a-fA-F]{32}(?:/data)?/?$", parts.path
            )
        )
    ):
        yield app, source
        return
    if source is not None:
        yield str(source), None
        return
    url = _safe_url(
        parts._replace(query="", fragment="").geturl(), protect_transport=True
    )
    with TemporaryDirectory(prefix="honua-app-") as temporary:
        root = Path(temporary)
        frame = app if direct else None
        if parts.hostname == "github.com":
            github_checkout(url, root)
            yield str(root), None
            return
        if not frame:
            body = read_body(app.split("#", 1)[0], limit=2 << 20)
            if body is None:
                raise typer.BadParameter("App page was empty.")
            assets = PageAssets()
            try:
                page = body.decode("utf-8-sig")
                assets.feed(page)
                assets.close()
            except (AssertionError, ValueError) as exc:
                raise typer.BadParameter(
                    "Supply the UTF-8 app page or its source checkout."
                ) from exc
            if (
                not parts.query
                and not parts.fragment
                and (options := tour_options(page))
            ):
                # Item discovery only. The deployment has additional presentation settings.
                item = (options.get("appid") or options["webmap"]).lower()
                yield (
                    PortalDeployment(
                        item, "sha256:" + hashlib.sha256(body).hexdigest()
                    ),
                    None,
                )
                return
            frames = {
                urljoin(url, src)
                for src in assets.frames
                if embed_item(urljoin(url, src))
            }
            if len(frames) > 1:
                raise typer.BadParameter(
                    "Multiple embedded web maps found. Supply the intended Embed URL."
                )
            frame = next(iter(frames), None)
            if not frame and (not assets.html or assets.relative):
                raise typer.BadParameter(
                    "This page requires its source checkout. Pass it as --source, or supply a GitHub tree URL."
                )
            if not frame:
                (root / "index.html").write_bytes(body)
        if frame:
            item = embed_item(frame)
            if not native or not materialize_embed(frame, item, root):
                yield item, None
                return
        write_viewer_manifest(root)
        yield (item, root) if frame else (str(root), None)
