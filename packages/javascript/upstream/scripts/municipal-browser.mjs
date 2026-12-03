// The source-selected popup identities exist only for the lifetime of the scratch run.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { chromium, devices } from "playwright-core";
import { checkPaintedMarkers } from "./marker-paint.cjs";
import { decodeQuery, rpcPath } from "./real-app-evidence.mjs";

const layer = "https://services.arcgis.com/ZOyb2t4B0UYuYNYH/arcgis/rest/services/P_Patch/FeatureServer/0";
const sourceMapItem = "https://www.arcgis.com/sharing/rest/content/items/73a5e4bb473440e28778c4915851d7ed/data?f=json";
const overlays = ["P Patch", "P Patch - SHA Site"];
const app = "http://127.0.0.1:4173";
export function gardenMember(attributes, oid) {
  const values = Object.fromEntries(Object.entries(attributes).map(([k,v]) => [k.toLowerCase(), v]));
  const id = values[oid.toLowerCase()];
  assert(Number.isSafeInteger(id) || (typeof id === "string" && /^-?(0|[1-9]\d*)$/.test(id)), "Missing exact object ID");
  return [String(id), ...["name", "address", "url"].map(k => String(values[k] ?? "").trim())];
}

export function gardenPredicates(sourceMap, wrapper) {
  const bindings = sourceMap.operationalLayers.map(s => [s.title, s.url, s.layerDefinition.definitionExpression]);
  assert.deepEqual(bindings.map(([title, url]) => [title, url]), overlays.map(title => [title, layer]));
  assert.deepEqual(wrapper.layers.map(s => [s.title, s.source, s.where]), bindings);
  const predicates = bindings.map(([, , where]) => where);
  assert(predicates.every(where => typeof where === "string" && where.trim()));
  assert.equal(new Set(predicates).size, overlays.length);
  return predicates;
}
const sorted = rows => rows.sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b), "en"));
async function until(check, timeout = 30000) {
  const end = Date.now() + timeout;
  do {
    const result = await check();
    if (result) return result;
    await delay(100);
  } while (Date.now() < end);
  throw Error("Timed out waiting for browser state");
}
async function popup(panel, head, rows) {
  const title = (await panel.locator(head).innerText()).trim();
  const fields = await panel.locator(rows).evaluateAll(elements => elements.map(row => {
    const [key, value] = row.cells;
    return [key.textContent.trim(), value.querySelector("a")?.href ?? value.textContent.trim()];
  }));
  assert.deepEqual(fields.map(([key]) => key), ["ADDRESS", "URL"]);
  return [title, ...fields.map(([,value]) => value)];
}

const profiles = {
  desktop: {viewport:{width:1200,height:800}},
  mobile: devices["Pixel 7"],
};

async function checkViewport(page, profile) {
  const actual = await page.evaluate(() => ({width:window.innerWidth, touch:navigator.maxTouchPoints > 0}));
  assert.equal(actual.width, profiles[profile].viewport.width);
  assert.equal(actual.touch, Boolean(profiles[profile].hasTouch));
}

async function sourceMarker(group) {
  const circles = group.locator("circle");
  const index = await circles.evaluateAll(nodes => nodes.findIndex(node => {
    const box = node.getBoundingClientRect();
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    return x > 25 && x < innerWidth - 25 && y > 45 && y < innerHeight - 45
      && document.elementFromPoint(x, y) === node;
  }));
  assert(index >= 0, "No unobscured overlay marker inside the viewport");
  return circles.nth(index);
}

async function verifySource(page, {selectionFile, profile, activate, memberCache, mark, sourceMapData, inventory}) {
  const filters = new Set();
  page.on("request", request => {
    const u = new URL(request.url());
    if (u.origin + u.pathname !== layer + "/query") return;
    const where = u.searchParams.get("where") || new URLSearchParams(request.postData()).get("where");
    if (where) filters.add(where);
  });
  await page.goto(app, {waitUntil:"domcontentloaded"});
  await checkViewport(page, profile);
  const handle = await page.locator("iframe").elementHandle();
  const frame = await handle.contentFrame();
  const config = JSON.parse(await page.locator("#honua-embed-map").textContent());
  const predicates = gardenPredicates(sourceMapData, config);
  const iframeExtent = new URL(await page.locator("iframe").getAttribute("src")).searchParams.get("extent");
  if (iframeExtent) assert.deepEqual(config.extent, iframeExtent.split(",").map(Number));
  else {
    if (!memberCache.has("itemExtent")) {
      const response = await fetch(sourceMapItem.replace("/data?", "?"), {signal:AbortSignal.timeout(20000)});
      assert(response.ok);
      memberCache.set("itemExtent", (await response.json()).extent.flat());
    }
    assert.deepEqual(config.extent, memberCache.get("itemExtent"));
  }
  const groups = frame.locator('g[id*="-layer-"][id$="_layer"]');
  mark("sourceMarkers");
  await until(async () => await groups.count() === 2 && (await Promise.all([0,1].map(i => groups.nth(i).locator("circle").count()))).every(Boolean), 60000);
  const members = [];
  for (const where of predicates) {
    assert(filters.has(where));
    if (!memberCache.has(where)) {
      const params = new URLSearchParams({f:"json",where,outFields:[inventory.oid,"NAME","ADDRESS","URL"].join(","),returnGeometry:"true",outSR:"4326"});
      const response = await fetch(layer + "/query?" + params);
      assert(response.ok);
      const answer = await response.json();
      assert(!answer.exceededTransferLimit);
      assert.equal(answer.spatialReference?.latestWkid ?? answer.spatialReference?.wkid, 4326);
      const members = [], points = {};
      for (const feature of answer.features) {
        const member = gardenMember(feature.attributes, inventory.oid);
        const {x, y} = feature.geometry;
        assert(Number.isFinite(x) && Math.abs(x) <= 180 && Number.isFinite(y) && Math.abs(y) < 85.051129);
        assert(!Object.hasOwn(points, member[0]));
        points[member[0]] = [x, y];
        members.push(member);
      }
      memberCache.set(where, {members:sorted(members), points});
    }
    members.push(memberCache.get(where).members);
  }
  const samples = new Array(2);
  const sourceMap = await frame.evaluateHandle(() => new Promise(resolve => {
    window.require(["dijit/registry"], registry => {
      resolve(registry.toArray().map(widget => widget.map).find(map => map?.loaded && map.root?.isConnected));
    });
  }));
  mark("sourcePopups");
  for (const i of [0,1]) {
    await activate(await sourceMarker(groups.nth(i)));
    const panel = frame.locator(".esriPopup");
    await panel.locator(".attrTable tr").first().waitFor();
    const selected = await popup(panel, ".mainSection .header", ".attrTable tr");
    const attributes = await sourceMap.evaluate(map => map.infoWindow.getSelectedFeature().attributes);
    const row = gardenMember(attributes, inventory.oid);
    assert.deepEqual(row.slice(1), selected);
    const matches = members.map(rows => rows.some(member => JSON.stringify(member) === JSON.stringify(row)));
    assert.equal(matches.filter(Boolean).length, 1);
    samples[matches.indexOf(true)] = row;
    await activate(panel.locator(".titleButton.close"));
  }
  assert(samples[0] && samples[1]);
  mark("sourceLegend");
  await activate(frame.locator("#toggle_button"));
  for (const title of overlays) await frame.getByText(title, {exact:true}).filter({visible:true}).first().waitFor();
  await activate(frame.locator("#toggle_button"));
  mark("sourceZoom");
  const level = () => sourceMap.evaluate(map => map.getLevel());
  const start = await level();
  assert(Number.isInteger(start) && start >= 0);
  await activate(frame.locator('[title="Zoom In"]'));
  await until(async () => (await level()) === start + 1);
  await activate(frame.locator('[title="Zoom Out"]'));
  await until(async () => (await level()) === start);
  await sourceMap.dispose();
  const points = predicates.map(where => memberCache.get(where).points);
  await writeFile(selectionFile, JSON.stringify({samples,predicates,points,extent:config.extent}));
  return {samples, members};
}

// Project the publisher's WGS84 points independently of the converted app's map and SDK.
function world([lon, lat]) {
  return [(lon + 180) / 360, (1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2];
}

export async function checkGardenMarkers(page, extent, points, activate, observe = () => {}) {
  const map = await page.locator("#map").boundingBox();
  assert(map && map.width > 0 && map.height > 0);
  const [west, south, east, north] = extent;
  const nw = world([west, north]), se = world([east, south]);
  const dx = se[0] - nw[0], dy = se[1] - nw[1];
  assert(dx > 0 && dy > 0);
  const scale = Math.min(map.width / dx, map.height / dy) / 256;
  const initial = Math.max(0, Math.min(22, Math.floor(Math.round(100 * Math.log2(scale)) / 100)));
  const center = [(nw[0] + se[0]) / 2, (nw[1] + se[1]) / 2];
  const paths = page.locator("#map path[data-overlay]");
  const expected = points.flatMap((overlay, i) => Object.entries(overlay).map(([id, lonLat]) => ({
    overlay: overlays[i], id, position: world(lonLat),
  })));
  assert(expected.length > 0);
  const zoomButton = direction => page.getByRole("button", {name:"Zoom " + direction, exact:true});
  const renderFrames = () => page.evaluate(() => new Promise(resolve =>
    requestAnimationFrame(() => requestAnimationFrame(resolve))));
  async function zoom(direction) {
    await activate(zoomButton(direction));
    // Leaflet schedules the start of a zoom on its next animation frame.
    await renderFrames();
    await page.waitForFunction(() => document.querySelector(".leaflet-zoom-anim") === null);
    // Leaflet updates SVG clipping bounds on the frame after the animation.
    await renderFrames();
  }
  async function checkLevel(level) {
    const actual = await paths.evaluateAll(nodes => nodes.map(node => {
      const {x, y, width, height} = node.getBoundingClientRect();
      return [JSON.stringify([node.dataset.overlay, node.dataset.objectId]), {x,y,width,height}];
    }));
    const boxes = new Map(actual.map(([key, rect], index) => [key, {...rect, index}]));
    assert.equal(actual.length, expected.length);
    assert.equal(boxes.size, expected.length);
    let allInside = true;
    const visible = [];
    let empty = 0, displaced = 0, maxHorizontal = 0, maxVertical = 0;
    for (const {overlay, id, position} of expected) {
      const rect = boxes.get(JSON.stringify([overlay, id]));
      assert(rect, "Publisher feature has no corresponding marker");
      const x = map.width / 2 + (position[0] - center[0]) * 256 * 2 ** level;
      const y = map.height / 2 + (position[1] - center[1]) * 256 * 2 ** level;
      const margin = Math.min(x, y, map.width - x, map.height - y);
      if (margin < 16) allInside = false;
      if (margin < 0) continue;
      if (rect.width <= 0 || rect.height <= 0) empty++;
      else {
        const horizontal = Math.abs(rect.x + rect.width / 2 - map.x - x);
        const vertical = Math.abs(rect.y + rect.height / 2 - map.y - y);
        if (horizontal > 2 || vertical > 2) displaced++;
        maxHorizontal = Math.max(maxHorizontal, horizontal);
        maxVertical = Math.max(maxVertical, vertical);
      }
      visible.push(rect.index);
    }
    const view = {initialZoom:initial, zoom:level, inView:visible.length, empty, displaced,
      maxHorizontalPixels:Math.ceil(maxHorizontal), maxVerticalPixels:Math.ceil(maxVertical)};
    observe(view);
    assert(empty === 0 && displaced === 0, "Marker must appear at the projected publisher coordinates");
    if (visible.length) await checkPaintedMarkers(page, paths, visible, paint => observe({...view, paint}));
    return allInside;
  }
  let level = initial;
  while (!await checkLevel(level)) {
    assert(level > 0, "Cannot bring all publisher points inside the map");
    await zoom("out");
    level--;
  }
  if (level < initial) {
    for (; level < initial; level++) await zoom("in");
    await checkLevel(initial);
  }
}

async function verifyTarget(page, {selectionFile, profile, activate, mark, inventory, diagnostics}) {
  const {samples: selected, predicates, points, extent} = JSON.parse(await readFile(selectionFile));
  const [binding] = Object.values(JSON.parse(process.env.HONUA_MIGRATION_BINDINGS));
  const endpoint = process.env.HONUA_MIGRATION_TARGET.replace(/\/$/,"") + rpcPath;
  const reads = [];
  let blocked = 0, errors = 0;
  page.on("pageerror", () => errors++);
  await page.context().routeWebSocket("**/*", socket => { blocked++; socket.close(); });
  await page.context().route("**/*", async route => {
    const request = route.request();
    const u = new URL(request.url());
    if (u.origin === app && ["GET","HEAD"].includes(request.method())) return route.continue();
    if (u.href !== endpoint || !["POST","OPTIONS"].includes(request.method())) {
      blocked++;
      return route.abort();
    }
    try {
      const response = await route.fetch({maxRedirects:0});
      try {
        assert(response.ok());
        if (request.method() === "POST") {
          assert.match(response.headers()["content-type"], /^application\/grpc-web(?:\+proto)?(?:;|$)/);
          reads.push(decodeQuery(request.postDataBuffer(), await response.body(), response.headers()["grpc-status"]));
        }
        await route.fulfill({response});
      } finally { await response.dispose(); }
    } catch { errors++; await route.abort().catch(() => {}); }
  });
  mark("targetMarkers");
  await page.goto(app, {waitUntil:"domcontentloaded"});
  await checkViewport(page, profile);
  const markers = i => page.locator('path[data-overlay="' + overlays[i] + '"]');
  await until(async () => {
    assert.equal(blocked + errors, 0);
    assert.equal(await page.locator("#status").textContent(), "");
    return (await markers(0).count()) && (await markers(1).count());
  });
  mark("targetPointGeometry");
  let compared = 0, missing = 0, outsideWgs84 = 0, maxDeltaDegrees = 0;
  for (const read of reads) {
    const overlay = points[predicates.indexOf(read.where)];
    assert(overlay, "Query must use a publisher overlay predicate");
    for (const [i, attributes] of read.features.entries()) {
      const id = gardenMember(attributes, inventory.oid)[0];
      const expected = overlay[id], actual = read.pointCoordinates[i];
      if (!expected || !actual) { missing++; continue; }
      const [x, y] = actual;
      if (!Number.isFinite(x) || !Number.isFinite(y) || Math.abs(x) > 180 || Math.abs(y) > 90) {
        outsideWgs84++;
        continue;
      }
      maxDeltaDegrees = Math.max(maxDeltaDegrees, Math.abs(x - expected[0]), Math.abs(y - expected[1]));
      compared++;
    }
  }
  diagnostics.pointGeometry = {compared, missing, outsideWgs84, maxDeltaDegrees};
  assert(compared && !missing && !outsideWgs84, "Native point geometry must contain comparable geographic coordinates");
  mark("targetMarkerPositions");
  await checkGardenMarkers(page, extent, points, activate, view => { diagnostics.markerPositions = view; });
  const samples = [];
  const members = [];
  for (const i of [0,1]) {
    mark("targetMembers");
    const filtered = reads.filter(r => r.where === predicates[i]);
    assert(filtered.length > 0);
    const rows = sorted(filtered.flatMap(r => {
      assert.equal(r.serviceId, binding.serviceId);
      assert.equal(r.layerId, binding.layerId);
      return r.features.map(f => gardenMember(f, inventory.oid));
    }));
    const rendered = await markers(i).evaluateAll(paths => paths.map(p => [p.dataset.objectId, p.getAttribute("aria-label")]));
    assert.deepEqual(sorted(rendered), sorted(rows.map(row => row.slice(0, 2))));
    members.push(rows);
    const selectedMarker = markers(i).and(page.locator('[data-object-id="' + selected[i][0] + '"]'));
    mark("targetPopups");
    await activate(selectedMarker);
    const panel = page.locator(".leaflet-popup-content");
    samples.push([selected[i][0], ...await popup(panel, "h2", "table tr")]);
    await activate(page.locator(".leaflet-popup-close-button"));
    await panel.waitFor({state:"detached"});
  }
  mark("targetLegend");
  await activate(page.getByRole("button",{name:"Layers"}));
  for (const i of [0,1]) {
    const control = page.getByLabel(overlays[i],{exact:true});
    assert(await control.isChecked());
    await activate(control);
    assert(!(await control.isChecked()));
    assert.equal(await markers(i).count(), 0);
    assert.equal(await markers(1-i).count(), members[1-i].length);
    await activate(control);
    assert(await control.isChecked());
    assert.equal(await markers(i).count(), members[i].length);
  }
  mark("targetZoom");
  const marker = markers(0).and(page.locator('[data-object-id="' + selected[0][0] + '"]'));
  const path = () => marker.getAttribute("d");
  const start = await path();
  await activate(page.getByRole("button",{name:"Zoom in",exact:true}));
  await until(async () => (await path()) !== start);
  await activate(page.getByRole("button",{name:"Zoom out",exact:true}));
  await until(async () => (await path()) === start);
  assert.equal(blocked + errors, 0);
  assert(reads.every(r => predicates.includes(r.where)));
  return {samples, members, queries:reads.length};
}

export async function verifyGarden(scratch, inventory) {
  const mode = process.env.HONUA_MIGRATION_MODE;
  const server = spawn(process.execPath, ["node_modules/vite/bin/vite.js","preview","--host","127.0.0.1","--port","4173","--strictPort"], {stdio:"ignore"});
  let browser, profile, diagnostics, stage = "serve";
  const results = {}, counts = {}, memberCache = new Map();
  let verifiedQueries = 0;
  const mark = value => { stage = value; };
  try {
    let sourceMapData;
    if (mode === "baseline") {
      const response = await fetch(sourceMapItem, {signal:AbortSignal.timeout(20000)});
      assert(response.ok);
      sourceMapData = await response.json();
    }
    await until(async () => { assert.equal(server.exitCode,null); return fetch(app).then(r=>r.ok,()=>false); },10000);
    browser = await chromium.launch();
    for (const [name, options] of Object.entries(profiles)) {
      profile = name;
      diagnostics = {};
      const context = await browser.newContext({...options, serviceWorkers:"block"});
      try {
        const page = await context.newPage();
        page.setDefaultTimeout(15000);
        const activate = locator => options.hasTouch ? locator.tap() : locator.click();
        const selectionFile = join(scratch, "selections-" + name + ".json");
        const verify = mode === "baseline" ? verifySource : verifyTarget;
        const {samples, members, queries = 0} = await verify(page, {selectionFile, profile, activate, memberCache, mark, sourceMapData, inventory, diagnostics});
        assert.deepEqual(members.flat().map(row => row[0]).sort(), inventory.ids);
        if (results.desktop) assert.deepEqual(members, results.desktop.members);
        results[name] = {samples, members};
        counts[name] = {overlayCounts:members.map(rows => rows.length), verifiedQueries:queries};
        verifiedQueries += queries;
      } finally {
        await context.close();
      }
    }
    const behaviorDigest = createHash("sha256").update(JSON.stringify(results)).digest("hex");
    await writeFile(process.env.HONUA_MIGRATION_EVIDENCE, JSON.stringify({behaviorDigest,verifiedQueries}), {flag:"wx"});
    await writeFile(join(scratch, mode + "-checks.json"), JSON.stringify({stage:"passed", devices:counts}));
  } catch (error) {
    const line = error.stack?.match(/municipal-browser\.mjs:(\d+)/)?.[1];
    await writeFile(join(scratch, mode + "-checks.json"), JSON.stringify({profile,stage,line,devices:counts,diagnostics}));
    throw error;
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      const stopped = new Promise(resolve => server.once("exit",resolve));
      server.kill(); await stopped;
    }
  }
}
