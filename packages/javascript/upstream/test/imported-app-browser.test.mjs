// Harness controls only: the HTTP service below is deliberately synthetic.
// They prove false-success detection in a real browser, not live import fidelity.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, test } from "node:test";
import { chromium, devices } from "playwright-core";
import { checkPaintedMarker } from "../scripts/marker-paint.cjs";
import { checkGardenMarkers, checkPublishedMarkers, gardenMember, gardenPredicates } from "../scripts/municipal-browser.mjs";
import { baselineDigest, sha256, validateInputs, verifyImportedApp } from "../scripts/verify-imported-app.mjs";

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

test("garden qualification binds filters to the publisher and distinguishes identical labels by ID", () => {
  const url = "https://services.arcgis.com/ZOyb2t4B0UYuYNYH/arcgis/rest/services/P_Patch/FeatureServer/0";
  const published = { operationalLayers: ["P Patch", "P Patch - SHA Site"].map((title, i) => ({
    title, url, layerDefinition: { definitionExpression: "flag=" + i },
  })) };
  const layers = published.operationalLayers.map(s => ({title:s.title, source:s.url, where:s.layerDefinition.definitionExpression}));
  assert.deepEqual(gardenPredicates(published, {layers}), ["flag=0", "flag=1"]);
  assert.throws(() => gardenPredicates(published, {layers:layers.map((s,i) => ({...s,where:layers[1-i].where}))}));
  const members = [1, 2].map(id => [gardenMember({OBJECTID:id, NAME:"Shared"}, "OBJECTID")]);
  assert.deepEqual(members[0], [gardenMember({objectid:"1", name:"Shared"}, "OBJECTID")]);
  assert.notDeepEqual(members, [...members].reverse());
  assert.throws(() => gardenMember({NAME:"Shared"}, "OBJECTID"));
});

test("garden proof rejects displaced and unpainted unsampled features, including overlapping markers", async () => {
  const page = await browser.newPage({viewport:{width:512,height:512}, deviceScaleFactor:2});
  // A 180-degree-wide extent fits at zoom 2. Two distinct overlays share one point.
  const points = [{"1":[0,0], "2":[45,0]}, {"3":[0,0]}];
  const markup = [[1,"P Patch",256], [2,"P Patch",384], [3,"P Patch - SHA Site",256]]
    .map(([id, name, x]) => `<path data-overlay="${name}" data-object-id="${id}" d="M${x-5} 251h10v10h-10z"/>`).join("");
  try {
    await page.setContent('<style>*{margin:0}#map{width:512px;height:512px}</style><svg id="map">' + markup + '</svg>');
    let lastView;
    const verify = () => checkGardenMarkers(page, [-90,-45,90,45], points, button => button.click(), view => { lastView = view; });
    await verify();
    const unsampled = page.locator('[data-object-id="2"]');
    await unsampled.evaluate(el => el.setAttribute("transform","translate(100 0)"));
    await assert.rejects(verify, /projected publisher coordinates/);
    await unsampled.evaluate(el => el.removeAttribute("transform"));
    await page.evaluate(() => {
      const controls = document.createElement("aside");
      controls.id = "controls";
      controls.style.cssText = "position:absolute;left:370px;top:244px;width:30px;height:28px;background:white";
      document.body.append(controls);
    });
    await assert.rejects(verify, /visibly paint/);
    assert.equal(lastView.paint.failed, 1);
    assert.equal(lastView.paint.coverage.controls, 1);
    await page.locator("#controls").evaluate(node => node.remove());
    await verify();
    for (const id of [2,3]) {
      const marker = page.locator('[data-object-id="' + id + '"]');
      await marker.evaluate(el => el.style.opacity = "0");
      await assert.rejects(verify, /visibly paint/);
      await marker.evaluate(el => el.style.removeProperty("opacity"));
    }
    assert.equal(await page.locator("[data-proof-group]").count(), 0);
  } finally { await page.close(); }
});

for (const [profile, options] of [["desktop", {}], ["touch", devices["Pixel 7"]]]) {
  test("single-layer proof detects a displaced or unpainted second marker on " + profile, async () => {
    const page = await browser.newPage({...options, viewport:{width:320,height:320}});
    const pointCamera = {title:"Synthetic points", extent:{xmin:-90, ymin:-45, xmax:90, ymax:45, spatialReference:{wkid:4326}}};
    const pointRows = {"1":{xy:[0,0]}, "2":{xy:[45,0]}};
    try {
      await page.setContent(`<meta name="viewport" content="width=device-width,initial-scale=1">
        <style>*{margin:0}</style><svg id="map" width="320" height="320">
        <path data-overlay="Synthetic points" data-object-id="1" d="M155 155h10v10h-10z"/>
        <path data-overlay="Synthetic points" data-object-id="2" d="M219 155h10v10h-10z"/></svg>`);
      const second = page.locator('[data-object-id="2"]');
      const verify = () => checkPublishedMarkers(page, {pointCamera, pointRows}, button => options.hasTouch ? button.tap() : button.click());
      assert.equal(await verify(), 2);
      for (const dx of [70, 5000]) {
        await second.evaluate((el, x) => el.setAttribute("transform", "translate(" + x + ")"), dx);
        await assert.rejects(verify, /projected publisher coordinates/);
      }
      await second.evaluate(el => { el.removeAttribute("transform"); el.style.opacity = "0"; });
      await assert.rejects(verify, /visibly paint/);
      await second.evaluate(el => { el.style.opacity = "1"; el.dataset.objectId = "9"; });
      await assert.rejects(verify, /no corresponding marker/);
    } finally { await page.close(); }
  });
}

test("garden proof checks initial paint and waits for an animated zoom and restoration", async () => {
  const page = await browser.newPage({viewport:{width:512,height:512}});
  try {
    await page.setContent(`<style>*{margin:0}button{position:fixed;top:0;left:0}button+button{left:8em}</style>
      <svg id="map" width="512" height="512">
        <path data-overlay="P Patch" data-object-id="1" d="M-5 251h10v10h-10z"/>
        <path data-overlay="P Patch - SHA Site" data-object-id="2" d="M-5 251h10v10h-10z"/>
      </svg><button>Zoom out</button><button>Zoom in</button>`);
    await page.evaluate(() => {
      const map = document.querySelector("#map"), far = map.lastElementChild;
      const setZoom = initial => {
        map.classList.toggle("initial", initial);
        map.firstElementChild.setAttribute("transform", initial ? "translate(384)" : "translate(320)");
        far.setAttribute("transform", initial ? "translate(683)" : "translate(469)");
      };
      const [out, into] = document.querySelectorAll("button");
      const animate = initial => requestAnimationFrame(() => {
        map.classList.add("leaflet-zoom-anim");
        setTimeout(() => {
          setZoom(initial);
          map.classList.remove("leaflet-zoom-anim");
        }, 180);
      });
      out.onclick = () => animate(false);
      into.onclick = () => animate(true);
      setZoom(true);
    });
    const verify = () => checkGardenMarkers(page, [-90,-45,90,45], [{"1":[45,0]}, {"2":[150,0]}], button => button.click());
    await verify();
    assert(await page.locator("#map").evaluate(map => map.classList.contains("initial")));
    const hidden = await page.addStyleTag({content:'.initial [data-object-id="1"] {opacity:0}'});
    await assert.rejects(verify, /visibly paint/);
    await hidden.evaluate(node => node.remove());
    await page.evaluate(() => { document.querySelectorAll("button")[1].onclick = () => {}; });
    await assert.rejects(verify, /projected publisher coordinates/);
  } finally { await page.close(); }
});

test("a clickable transparent map layer fails visible-marker readback", async () => {
  const page = await browser.newPage();
  try {
    await page.setContent('<svg width="100" height="100"><path id="marker" d="M10 10h40v40H10Z" fill="blue" /></svg><output></output>');
    const marker = page.locator("#marker");
    await marker.evaluate(path => {
      path.addEventListener("click", () => { document.querySelector("output").textContent = "selected"; });
    });
    for (const viewport of [{ width: 1200, height: 800 }, { width: 390, height: 844 }]) {
      await page.setViewportSize(viewport);
      await checkPaintedMarker(page, marker);
      assert.equal(await marker.getAttribute("style"), null);
      const invisible = await page.addStyleTag({ content: "#marker { opacity: 0 }" });
      await page.locator("output").evaluate(output => { output.textContent = ""; });
      await marker.click();
      assert.equal(await page.locator("output").textContent(), "selected");
      await assert.rejects(checkPaintedMarker(page, marker), /must visibly paint/);
      const sibling = await marker.evaluateHandle(path => {
        const other = path.cloneNode();
        other.removeAttribute("id");
        path.before(other);
        return other;
      });
      await assert.rejects(checkPaintedMarker(page, marker), /must visibly paint/);
      await sibling.evaluate(path => path.remove());
      await sibling.dispose();
      await invisible.evaluate(style => style.remove());
    }
  } finally {
    await page.close();
  }
});
const row = (id, name) => ({ attributes: { OBJECTID: id, NAME: name }, geometry: { x: id, y: 20 } });
const features = [row(11, "Alpha"), row(12, "Beta")];
const payload = (rows) => ({ features: rows, spatialReference: { wkid: 4326 }, exceededTransferLimit: false });
const sha = "a".repeat(40);
const serverIdentity = { sourceSha: sha, image: `ghcr.io/honua-io/honua-server@sha256:${"b".repeat(64)}` };

function inputs(origin) {
  const receipt = { schema: "honua.dotnet-import-fidelity-receipt/v1", postgis: true, sdkSeamMocks: false,
    server: serverIdentity, provenance: { imports: [{ serviceCase: "esri_usa_cities", jobId: "owned-test-import",
      sourceCount: 2, postgisCount: 2, sourceSnapshotSha256: "c".repeat(64),
      targetServiceUrl: `${origin}/rest/services/imported-run-123/FeatureServer`, targetLayerId: 7 }] },
    cells: ["all_fields_diff", "core_query_parity", "geometry_parity"].map((name) => ({
      id: `esri_usa_cities/${name}`, verdict: "pass", executed: true, sourceBuilt: false, stale: false })) };
  const manifest = { schema: "honua.imported-app-browser-input/v1", appId: "harness-control-only",
    originalSourceSha: sha, importReceiptDigest: sha256(JSON.stringify(receipt)), server: serverIdentity,
    serviceCase: "esri_usa_cities", appUrl: `${origin}/`, timeoutMs: 1500,
    steps: [
      { id: "load", actions: [], assertions: [{ selector: "#rows", text: "Alpha,Beta" }],
        queries: [{ parameters: { where: "1=1" }, expected: payload(features) }] },
      { id: "filter", actions: [{ type: "click", selector: "#filter" }], assertions: [{ selector: "#rows", text: "Beta" }],
        queries: [{ parameters: { where: "OBJECTID=12" }, expected: payload([features[1]]) }] },
    ] };
  manifest.baselineDigest = baselineDigest(manifest);
  return { manifest, receipt };
}

async function exercise(mode) {
  const requests = [];
  const server = createServer((request, response) => {
    const url = new URL(request.url, "http://localhost");
    requests.push(url.pathname);
    if (url.pathname.endsWith("/query")) {
      if (url.searchParams.get("where") === "extra") {
        if (mode === "pending-query") return;
        if (mode === "failed-query") { response.destroy(); return; }
      }
      if (mode === "cross-step-query" && url.searchParams.get("where") === "OBJECTID=12") {
        setTimeout(() => response.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(payload([features[1]]))), 250);
        return;
      }
      let rows = url.searchParams.get("where") === "1=1" ? features : [features[1]];
      if (mode === "lost-attribute") rows = rows.map((item) => ({ ...item, attributes: { OBJECTID: item.attributes.OBJECTID } }));
      if (mode === "wrong-geometry") rows = rows.map((item) => ({ ...item, geometry: { x: 99, y: 99 } }));
      if (mode === "extra-record") rows = [...rows, row(13, "Undeclared")];
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end(JSON.stringify(mode === "error-envelope" ? { ...payload(rows), error: { code: 500 } } : payload(rows)));
      return;
    }
    if (url.pathname === "/") {
      response.writeHead(200, { "Content-Type": "text/html" });
      response.end(`<!doctype html><div id="rows"></div><button id="filter">Filter</button><script>
        async function load(where) {
          ${["pending-query", "failed-query"].includes(mode)
            ? "if(where === '1=1') fetch('/rest/services/imported-run-123/FeatureServer/7/query?where=extra').catch(() => {});" : ""}
          ${mode === "cross-step-query" ? "if(where === '1=1') fetch('/rest/services/imported-run-123/FeatureServer/7/query?where=OBJECTID%3D12').catch(() => {});" : ""}
          ${mode === "no-query" ? "" : `${mode === "cross-step-query" ? "if(where === '1=1')" : ""} await fetch('${mode === "backend-fallback" ? "https://undeclared.invalid/FeatureServer/0" : "/rest/services/imported-run-123/FeatureServer/7"}/query?where=' + encodeURIComponent(where)).then(r => r.json()).catch(() => {});`}
          // A lying UI is intentional: independently observed data must reject it.
          document.querySelector('#rows').textContent = ${mode === "wrong-ui" ? "'Incorrect'" : "where === '1=1' ? 'Alpha,Beta' : 'Beta'"};
        }
        document.querySelector('#filter').onclick = () => load('OBJECTID=12');
        ${mode === "arcgis-runtime" ? "const s=document.createElement('script');s.src='/@arcgis/core.js';document.head.append(s);" : ""}
        load('1=1');
      </script>`);
      return;
    }
    response.writeHead(404).end();
  });
  try {
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    const data = inputs(`http://127.0.0.1:${server.address().port}`);
    return { report: await verifyImportedApp({ ...data, browser }), requests };
  } finally {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
}

test("real browser proves app-issued exact imported-layer reads plus visible load/filter behavior", async () => {
  const { report, requests } = await exercise("positive");
  assert.equal(report.result, "pass");
  assert.equal(report.qualification, false);
  assert.deepEqual(report.steps.map(({ result }) => result), ["pass", "pass"]);
  assert.deepEqual(report.steps.map(({ queries }) => queries[0].rows), [2, 1]);
  assert.equal(requests.filter((value) => value.endsWith("/query")).length, 2);
  assert.equal(report.networkViolationCount, 0);
});

for (const mode of ["no-query", "lost-attribute", "wrong-geometry", "extra-record", "error-envelope", "wrong-ui", "backend-fallback", "arcgis-runtime",
  "pending-query", "failed-query", "cross-step-query"]) {
  test(`real browser refuses ${mode}, including a UI that pretends the query succeeded`, async () => {
    const { report } = await exercise(mode);
    assert.equal(report.result, "fail");
    assert.equal(report.steps[0].result, "fail");
    assert.equal(report.steps[1].result, "not-run");
    assert.equal(report.qualification, false);
    assert.equal(JSON.stringify(report).includes("undeclared.invalid"), false);
  });
}

for (const [name, change] of [
  ["different server", ({ receipt }) => { receipt.server = { ...serverIdentity, sourceSha: "d".repeat(40) }; }],
  ["ambiguous mapping", ({ receipt }) => { receipt.provenance.imports.push(receipt.provenance.imports[0]); }],
  ["unexecuted import", ({ receipt }) => { receipt.cells[0].executed = false; }],
  ["lost imported rows", ({ receipt }) => { receipt.provenance.imports[0].postgisCount = 1; }],
  ["changed baseline", ({ manifest }) => { manifest.steps[0].assertions[0].text = "Different"; }],
  ["credential in manifest", ({ manifest }) => { manifest.token = "do-not-print"; }],
  ["empty behavior scope", ({ manifest }) => { manifest.steps = []; }],
]) {
  test(`refuses ${name} before opening the browser`, () => {
    const data = inputs("http://127.0.0.1:12345");
    change(data);
    assert.throws(() => validateInputs(data.manifest, data.receipt));
  });
}
