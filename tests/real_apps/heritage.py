"""Materialize the pinned Portland tree-chart example in a disposable directory."""

import json
import re

import requests

REVISION = "af5e9a233255603aab925e3f87be3b4908050a0e"
SOURCE = (
    "https://www.portlandmaps.com/arcgis/rest/services/Public/Parks_Misc/MapServer/21"
)


def prepare(root):
    def fetch(path):
        response = requests.get(
            f"https://raw.githubusercontent.com/Esri/esri-leaflet-doc/{REVISION}/{path}",
            timeout=30,
        )
        response.raise_for_status()
        return response.text

    page = fetch("src/pages/examples/dynamic-chart.hbs")
    template = fetch("src/layouts/example.hbs").split("```xml\n")[1].split("\n```")[0]
    versions = json.loads(fetch("data/siteData.json"))
    _, metadata, body = page.split("---\n", 2)
    title = re.search(r"^title: (.+)$", metadata, re.M)[1]
    html = template.replace(
        "{{#each this.pages}}{{#if isCurrentPage}}{{{trim page}}}{{/if}}{{/each}}", body
    ).replace("{{page.data.title}}", title)
    html = re.sub(r"{{#if\b.*?{{/if}}", "", html, flags=re.S)
    html = re.sub(r"{{siteData\.(\w+)}}", lambda m: versions[m[1]], html)
    if "{{" in html or SOURCE + "/" not in html:
        raise ValueError("Upstream example template did not render")
    root.mkdir()
    (root / "index.html").write_text(html)
