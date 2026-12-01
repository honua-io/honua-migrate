"""Compare pinned inputs to Esri's public samples. Never changes a pin."""

import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
DEMOS = (
    HERE.parents[1] / "packages/javascript/upstream/test/fixtures/esri-current-samples"
)


def fetch(url):
    with urlopen(
        Request(url, headers={"User-Agent": "honua-migrate-fixture-check"}), timeout=45
    ) as response:
        return response.read().decode()


class SamplePage(HTMLParser):
    """Esri publishes the complete HTML example alongside shorter code snippets."""

    def __init__(self):
        super().__init__()
        self.examples = []
        self.lines = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "pre" and attrs.get("data-language") == "html":
            self.lines = []
        elif (
            self.lines is not None
            and tag == "div"
            and "ec-line" in attrs.get("class", "").split()
        ):
            self.lines.append("")

    def handle_data(self, data):
        if self.lines:
            self.lines[-1] += data

    def handle_endtag(self, tag):
        if tag == "pre" and self.lines is not None:
            page = "\n".join(self.lines).strip()
            if page.lower().startswith("<!doctype html>"):
                self.examples.append(page)
            self.lines = None


def published_sample(url):
    page = SamplePage()
    page.feed(fetch(url))
    page.close()
    if len(page.examples) != 1:
        raise ValueError("Expected one complete HTML example")
    return page.examples[0]


def code_digest(page):
    # The source fixture has template variables for the page title and CDN.
    page = re.sub(r"<title>.*?</title>", "<title/>", page, count=1, flags=re.S)
    page = re.sub(r"https://js\.arcgis\.com/[\d.]+/", "%CDN%", page)
    lines = [
        s.rstrip()
        for s in page.splitlines()
        if s.strip() and not re.fullmatch(r"\s*//\s*@@(?:Start|End)\(.*", s)
    ]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def layout_trees(ref="HEAD"):
    url = (
        f"https://api.github.com/repos/Esri/jsapi-resources/git/trees/{ref}?recursive=1"
    )
    tree = json.loads(fetch(url))
    if tree["truncated"]:
        raise ValueError("Incomplete Git tree")
    return {r["path"]: r["sha"] for r in tree["tree"] if r["type"] == "tree"}


def main():
    manifest = json.loads((HERE / "samples.json").read_text())
    drift = False
    errors = False
    try:
        pinned = layout_trees(manifest["revision"])
        latest = layout_trees()
        for name, spec in manifest["samples"].items():
            if "layout" in spec:
                layout = "layouts/" + spec["layout"]
                changed = pinned[layout] != latest.get(layout)
                if layout not in latest:
                    print(name, "layout missing on default branch")
                else:
                    print(name, "layout changed" if changed else "layout matches")
                drift |= changed
    except (OSError, ValueError, KeyError) as exc:
        print("Cannot check layout trees:", type(exc).__name__, file=sys.stderr)
        errors = True
    for name, spec in manifest["samples"].items():
        if "layout" in spec:
            continue
        try:
            published = published_sample(
                spec.get(
                    "sourcePage",
                    f"https://developers.arcgis.com/javascript/latest/sample-code/{name}/",
                )
            )
            urls = re.findall(
                r'<script\b[^>]*\bsrc="(https://js\.arcgis\.com/[\d.]+/)"', published
            )
            if len(urls) != 1:
                raise ValueError("Expected one versioned SDK script")
            if "pageSha256" in spec:
                changed = (
                    hashlib.sha256(published.encode()).hexdigest() != spec["pageSha256"]
                )
            else:
                fixture = DEMOS / name / "index.html"
                if hashlib.sha256(fixture.read_bytes()).hexdigest() != spec["sha256"]:
                    raise ValueError("Local fixture digest differs from manifest")
                changed = code_digest(published) != code_digest(fixture.read_text())
            print(name, "source changed" if changed else "source matches", urls[0])
            drift |= changed or urls[0] != spec.get("sdk", manifest["demoCdn"])
        except (OSError, ValueError) as exc:
            print(name, "cannot compare:", str(exc), file=sys.stderr)
            errors = True
    return 2 if errors else int(drift)


if __name__ == "__main__":
    sys.exit(main())
