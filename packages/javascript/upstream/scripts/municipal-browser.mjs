// The source-selected popup identities exist only for the lifetime of the scratch run.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { chromium, devices } from "playwright-core";
import { vectorBasemapReads } from "./municipal-basemap.mjs";
import { checkPaintedMarkers, visiblePaintFraction } from "./marker-paint.cjs";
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
  const basemaps = sourceMapData.baseMap.baseMapLayers.map(({url,styleUrl,isReference}) => ({url,styleUrl,isReference}));
  assert.deepEqual(basemaps.map(spec => Boolean(spec.isReference)), [false,true]);
  await writeFile(selectionFile, JSON.stringify({samples,predicates,points,extent:config.extent,basemaps}));
  return {samples, members};
}

export function sourceLayerReady({view, layerView}) {
  return view.stationary && layerView.visible && layerView.visibleAtCurrentScale
    && !layerView.suspended && !layerView.updating;
}

async function verifyPointSource(page, {selectionFile, profile, mark, inventory, diagnostics}) {
  mark("sourceViewer");
  const wrapper = await page.request.get(app);
  assert(wrapper.ok());
  const viewer = await page.evaluate(html => new DOMParser().parseFromString(html, "text/html")
    .querySelector('iframe[title="Source map"]')?.getAttribute("src"), await wrapper.text());
  assert.equal(viewer, inventory.pointViewer);
  await page.goto(viewer, {waitUntil:"domcontentloaded"});
  await checkViewport(page, profile);
  const view = await page.waitForFunction(() => {
    const v = document.querySelector("arcgis-map")?.view;
    return v?.ready && v.stationary && !v.updating && v.map.layers.length === 1
      && v.map.layers.getItemAt(0).loaded && v;
  }, null, {timeout:90000});
  const binding = await view.evaluate(v => {
    const layer = v.map.layers.getItemAt(0);
    return layer.url.replace(/\/$/, "") + "/" + layer.layerId;
  });
  assert.equal(binding, inventory.pointLayer);
  mark("sourceInitialView");
  const openingCamera = await view.evaluate((v, anchors) => ({
    width: v.width,
    height: v.height,
    points: anchors.map(([x, y]) => {
      const point = v.toMap({x: x * v.width, y: y * v.height});
      return [point.longitude, point.latitude];
    }),
  }), cameraAnchors);
  const initialIds = await view.evaluate(async v => {
    const lv = await v.whenLayerView(v.map.layers.getItemAt(0));
    if (!lv.visible || !lv.visibleAtCurrentScale) return [];
    const query = lv.createQuery();
    query.returnGeometry = true;
    return (await lv.queryFeatures(query)).features.filter(f => {
      const p = v.toScreen(f.geometry);
      return p && p.x >= 0 && p.x < v.width && p.y >= 0 && p.y < v.height;
    }).map(f => String(f.getObjectId())).sort();
  });
  diagnostics.initialInView = initialIds.length;
  // Compare popups at a controlled camera independently of the publisher's landing view.
  mark("sourceLayerExtent");
  await view.evaluate(v => v.goTo(v.map.layers.getItemAt(0).fullExtent.expand(1.2), {animate:false}));
  const layerView = await view.evaluateHandle(v => v.whenLayerView(v.map.layers.getItemAt(0)));
  try {
    await page.waitForFunction(sourceLayerReady, {view, layerView}, {timeout:30000});
  } finally {
    await layerView.dispose();
  }
  const {ids, pick} = await view.evaluate(async v => {
    const layer = v.map.layers.getItemAt(0), lv = await v.whenLayerView(layer);
    const query = lv.createQuery();
    query.returnGeometry = true;
    const features = (await lv.queryFeatures(query)).features;
    const bounds = v.container.getBoundingClientRect();
    let pick = null;
    for (const feature of features) {
      const p = v.toScreen(feature.geometry);
      if (!p) continue;
      const x = bounds.x + p.x, y = bounds.y + p.y;
      let front = document.elementFromPoint(x, y);
      while (front?.shadowRoot) {
        const inner = front.shadowRoot.elementFromPoint(x, y);
        if (!inner || inner === front) break;
        front = inner;
      }
      if (front?.tagName !== "CANVAS") continue;
      const hit = (await v.hitTest(p, {include:[layer]})).results[0];
      if (hit?.graphic?.getObjectId() === feature.getObjectId()) {
        pick = {id:String(feature.getObjectId()), x, y};
        break;
      }
    }
    return {ids:features.map(f => String(f.getObjectId())).sort(), pick};
  });
  assert.deepEqual(ids, inventory.ids);
  assert(pick, "No selectable feature in the publisher layer extent");
  mark("sourcePopups");
  if (profiles[profile].hasTouch) await page.touchscreen.tap(pick.x, pick.y);
  else await page.mouse.click(pick.x, pick.y);
  await page.waitForFunction(id => {
    const p = document.querySelector("arcgis-popup") ?? document.querySelector("arcgis-map").view.popup;
    return (p?.open === true || p?.visible === true) && String(p.selectedFeature?.getObjectId()) === id;
  }, pick.id);
  const panel = page.locator("arcgis-popup, .esri-popup");
  const sample = [pick.id];
  for (const value of [inventory.pointRows[pick.id].title, inventory.pointRows[pick.id].body]) {
    assert(value.trim());
    const field = panel.getByText(value, {exact:true}).filter({visible:true}).first();
    await field.waitFor();
    sample.push((await field.innerText()).trim());
  }
  await writeFile(selectionFile, JSON.stringify({sample, openingCamera}));
  return {samples:[sample], members:[ids.map(id => [id])], initialIds};
}

// Project the publisher's WGS84 points independently of the converted app's map and SDK.
function world([lon, lat]) {
  return [(lon + 180) / 360, (1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2];
}

const cameraAnchors = [[0.5, 0.5], [0.75, 0.5], [0.5, 0.75]];

export async function observeLeafletMap(page) {
  // Register a public Leaflet init hook before the bundled viewer creates its map.
  await page.addInitScript(() => Object.defineProperty(window, "L", {
    configurable: true,
    set(leaflet) {
      Object.defineProperty(window, "L", {value: leaflet, configurable: true, writable: true, enumerable: true});
      leaflet.Map.addInitHook(function () {
        if (this.getContainer().id === "map") window.qualificationMap = this;
      });
    },
  }));
}

export function readLeafletCamera(page) {
  return page.evaluate(anchors => {
    const map = window.qualificationMap;
    const {x: width, y: height} = map.getSize();
    return {width, height, points: anchors.map(([x, y]) => {
      const {lng, lat} = map.containerPointToLatLng([x * width, y * height]);
      return [lng, lat];
    })};
  }, cameraAnchors);
}

export function cameraErrorPixels(source, target) {
  const projected = camera => {
    assert(Number.isFinite(camera.width) && camera.width > 0);
    assert.equal(camera.points.length, cameraAnchors.length);
    return camera.points.map(([lon, lat]) => {
      assert(Number.isFinite(lon) && Number.isFinite(lat) && Math.abs(lat) < 90);
      return world([lon, lat]);
    });
  };
  const distance = ([x, y], [u, v]) => Math.hypot((x - u) - Math.round(x - u), y - v);
  const original = projected(source), converted = projected(target);
  const resolution = distance(original[0], original[1]) / (source.width / 4);
  assert(resolution > 0);
  // Equal geographic bounds can mask a different zoom when a viewer resizes its map.
  const convertedResolution = distance(converted[0], converted[1]) / (target.width / 4);
  const scaleError = Math.abs(convertedResolution / resolution - 1) * source.width / 4;
  return Math.max(scaleError, ...original.map((p, i) => distance(p, converted[i]) / resolution));
}

export async function checkGardenMarkers(page, extent, points, activate, observe = () => {}, camera = {}) {
  const map = await page.locator("#map").boundingBox();
  assert(map && map.width > 0 && map.height > 0);
  const [west, south, east, north] = extent;
  const nw = world([west, north]), se = world([east, south]);
  const dx = se[0] - nw[0], dy = se[1] - nw[1];
  assert(dx > 0 && dy > 0);
  const scale = Math.min(map.width / dx, map.height / dy) / 256;
  const initial = Math.max(camera.minZoom ?? 0, Math.min(camera.maxZoom ?? 22, Math.floor(Math.round(100 * Math.log2(scale)) / 100)));
  const center = camera.geographicCenter ? world([(west + east) / 2, (south + north) / 2]) : [(nw[0] + se[0]) / 2, (nw[1] + se[1]) / 2];
  const paths = page.locator("#map path[data-overlay]");
  const expected = points.flatMap((overlay, i) => Object.entries(overlay).map(([id, lonLat]) => ({
    overlay: (camera.labels ?? overlays)[i], id, position: world(lonLat),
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
  async function checkLevel(level, phase) {
    const observed = await page.evaluate(() => {
      const map = window.qualificationMap;
      if (!map) return null;
      const {lng, lat} = map.containerPointToLatLng(map.getSize().divideBy(2));
      return {center:[lng, lat], zoom:map.getZoom()};
    });
    const actualCenter = observed && world(observed.center);
    let markerError = 0;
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
        const screenX = rect.x + rect.width / 2 - map.x, screenY = rect.y + rect.height / 2 - map.y;
        const horizontal = Math.abs(screenX - x), vertical = Math.abs(screenY - y);
        if (observed) {
          const pixels = 256 * 2 ** observed.zoom;
          markerError = Math.max(markerError,
            Math.abs(screenX - map.width / 2 - (position[0] - actualCenter[0]) * pixels),
            Math.abs(screenY - map.height / 2 - (position[1] - actualCenter[1]) * pixels));
        }
        if (horizontal > 2 || vertical > 2) displaced++;
        maxHorizontal = Math.max(maxHorizontal, horizontal);
        maxVertical = Math.max(maxVertical, vertical);
      }
      visible.push(rect.index);
    }
    const view = {phase, initialZoom:initial, zoom:level, inView:visible.length, empty, displaced,
      maxHorizontalPixels:Math.ceil(maxHorizontal), maxVerticalPixels:Math.ceil(maxVertical)};
    if (observed) {
      view.actualZoom = observed.zoom;
      view.cameraCenterErrorPixels = Math.ceil(Math.max(Math.abs(actualCenter[0] - center[0]),
        Math.abs(actualCenter[1] - center[1])) * 256 * 2 ** level);
      if (visible.length > empty) view.markerErrorAtActualCameraPixels = Math.ceil(markerError);
    }
    observe(view);
    assert(empty === 0 && displaced === 0, "Marker must appear at the projected publisher coordinates");
    if (visible.length) await checkPaintedMarkers(page, paths, visible, paint => observe({...view, paint}));
    return allInside;
  }
  let level = initial;
  while (!await checkLevel(level, level === initial ? "opening" : "zoomOut")) {
    assert(level > 0, "Cannot bring all publisher points inside the map");
    await zoom("out");
    level--;
  }
  if (level < initial) {
    for (; level < initial; level++) await zoom("in");
    await checkLevel(initial, "restored");
  }
  return expected.length;
}

export function checkPublishedMarkers(page, inventory, activate, observe) {
  const {extent, title, minScale, maxScale} = inventory.pointCamera;
  const sr = extent.spatialReference.latestWkid ?? extent.spatialReference.wkid;
  let {xmin:west, ymin:south, xmax:east, ymax:north} = extent;
  assert([west, south, east, north].every(Number.isFinite));
  if (sr !== 4326) {
    assert([3857, 102100, 102113, 900913].includes(sr), "Unsupported published point extent CRS");
    const degrees = 180 / Math.PI, radius = 6378137;
    west = west / radius * degrees;
    east = east / radius * degrees;
    south = Math.atan(Math.sinh(south / radius)) * degrees;
    north = Math.atan(Math.sinh(north / radius)) * degrees;
  }
  const points = Object.fromEntries(Object.entries(inventory.pointRows).map(([id, row]) => [id, row.xy]));
  const camera = {labels:[title], geographicCenter:true};
  if (minScale) camera.minZoom = Math.max(0, Math.ceil(Math.log2(591657527.591555 / minScale)));
  if (maxScale) camera.maxZoom = Math.min(22, Math.floor(Math.log2(591657527.591555 / maxScale)));
  return checkGardenMarkers(page, [west, south, east, north], [points], activate, observe, camera);
}

async function verifySeattleBasemap(page, basemaps, seattle, diagnostics) {
  await page.locator('#map[aria-busy="false"]').waitFor({timeout:45000});
  const status = await page.locator("#status").innerText();
  diagnostics.requestedStyles = basemaps.styleLayers.size;
  diagnostics.basemapStatus = status.includes("tile coordinate system") ? "unsupportedTileCrs" : !status ? "clear" : status.includes("No vector basemap tiles") ? "noTiles" :
    status.includes("did not finish drawing") ? "timeout" : status.includes("resources could not be loaded") ? "resource" :
    status.includes("source basemap") ? "unsupported" : "error";
  const rendered = await page.evaluate(() => {
    const map = window.qualificationMap, features = {};
    const viewport = map.getContainer().getBoundingClientRect();
    map.eachLayer(layer => {
      const renderer = layer.getMaplibreMap?.();
      if (!renderer) return;
      const canvas = renderer.getCanvas().getBoundingClientRect();
      const box = [[viewport.left-canvas.left,viewport.top-canvas.top], [viewport.right-canvas.left,viewport.bottom-canvas.top]];
      features[layer.options.pane] = {
        count:renderer.queryRenderedFeatures(box).length,
        layers:renderer.getStyle().layers.map(layer => layer.id),
      };
    });
    return features;
  });
  diagnostics.basemapFeatures = Object.fromEntries(Object.entries(rendered).map(([pane, data]) => [pane, data.count]));
  assert.equal(diagnostics.basemapStatus, "clear");
  assert.equal(basemaps.styleLayers.size, seattle.basemaps.length);
  for (const {styleUrl,isReference} of seattle.basemaps) {
    const pane = rendered[isReference ? "basemapReference" : "tilePane"];
    assert(pane?.count > 0);
    assert(JSON.stringify(pane.layers) === JSON.stringify(basemaps.styleLayers.get(styleUrl)),
      "Rendered style layers do not match the publisher's pane");
  }
  diagnostics.basemapStylesMatched = true;
  const cityCredit = page.locator("footer").getByText(/Seattle/i).filter({visible:true}).first();
  await cityCredit.waitFor({state:"visible"});
  diagnostics.cityCreditVisible = true;
  diagnostics.basemapPaint = {};
  for (const pane of ["tile-pane", "basemap-reference-pane"]) {
    const fraction = await visiblePaintFraction(page, page.locator("#map"), page.locator(".leaflet-" + pane));
    diagnostics.basemapPaint[pane] = fraction;
    assert(fraction > 0.0001, "Each publisher basemap layer must visibly paint in the opening viewport");
  }
}

async function verifyTarget(page, {selectionFile, profile, activate, mark, inventory, diagnostics}) {
  const [binding] = Object.values(JSON.parse(process.env.HONUA_MIGRATION_BINDINGS));
  const endpoint = process.env.HONUA_MIGRATION_TARGET.replace(/\/$/,"") + rpcPath;
  const reads = [];
  const seattle = inventory.pointRows ? undefined : JSON.parse(await readFile(selectionFile));
  const basemaps = vectorBasemapReads(seattle?.basemaps ?? [], new URL(layer).pathname.split("/")[1]);
  let blocked = 0, errors = 0;
  const network = diagnostics.network = {style:0, tileService:0, tile:0, basemapError:0, other:0, socket:0, pageError:0, rpcError:0};
  page.on("pageerror", () => { network.pageError++; errors++; });
  await page.context().routeWebSocket("**/*", socket => { network.socket++; blocked++; socket.close(); });
  await page.context().route("**/*", async route => {
    const request = route.request();
    const u = new URL(request.url());
    if (u.origin === app && ["GET","HEAD"].includes(request.method())) return route.continue();
    const resource = basemaps.classify(u, request.method());
    if (resource) {
      try {
        const response = await route.fetch({maxRedirects:0});
        try {
          assert(response.ok() || (resource === "tile" && response.status() === 404));
          if (resource === "style") basemaps.addStyle(u.href, await response.json());
          await route.fulfill({response});
        } finally { await response.dispose(); }
      } catch { network.basemapError++; errors++; await route.abort().catch(() => {}); }
      return;
    }
    if (u.href !== endpoint || !["POST","OPTIONS"].includes(request.method())) {
      const kind = /\/styles\/root\.json$/i.test(u.pathname) ? "style"
        : /\/VectorTileServer\/?$/i.test(u.pathname) ? "tileService"
        : /\/tile\/\d+\/\d+\/\d+\.pbf$/i.test(u.pathname) ? "tile" : "other";
      network[kind]++;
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
    } catch { network.rpcError++; errors++; await route.abort().catch(() => {}); }
  });
  mark("targetMarkers");
  await observeLeafletMap(page);
  await page.goto(app, {waitUntil:"domcontentloaded"});
  await checkViewport(page, profile);
  if (inventory.pointRows) {
    const markers = page.locator("#map path[data-object-id]");
    const reveal = page.getByRole("button", {name:/^Zoom to show /});
    await until(async () => {
      assert.equal(blocked + errors, 0);
      assert.equal(await page.locator("#status").textContent(), "");
      return await page.locator("#map").getAttribute("aria-busy") === "false";
    });
    assert.equal(await page.locator("#status").textContent(), "");
    const initialIds = await markers.evaluateAll(nodes => {
      const map = document.querySelector("#map").getBoundingClientRect();
      return nodes.filter(n => {
        const box = n.getBoundingClientRect(), x = box.x + box.width / 2, y = box.y + box.height / 2;
        return box.width > 0 && box.height > 0 && x >= map.left && x < map.right && y >= map.top && y < map.bottom;
      }).map(node => node.dataset.objectId).sort();
    });
    diagnostics.initialInView = initialIds.length;
    const paired = await readFile(selectionFile, "utf8").then(JSON.parse, error => {
      if (error.code !== "ENOENT") throw error;
      return null;
    });
    const openingCamera = await readLeafletCamera(page);
    if (paired) {
      const error = cameraErrorPixels(paired.openingCamera, openingCamera);
      diagnostics.mapHeightDifference = openingCamera.height - paired.openingCamera.height;
      diagnostics.cameraErrorPixels = Math.round(error * 10) / 10;
      diagnostics.cameraMatchedSource = error <= 2;
    }
    await activate(reveal);
    await until(async () => await markers.count() === inventory.ids.length);
    mark("targetPointGeometry");
    const rows = inventory.pointRows;
    const readIds = [];
    for (const read of reads) {
      assert.equal(read.serviceId, binding.serviceId);
      assert.equal(read.layerId, binding.layerId);
      for (const [i, attributes] of read.features.entries()) {
        const id = gardenMember(attributes, inventory.oid)[0];
        const point = read.pointCoordinates[i];
        assert(rows[id] && point && point.every((v, j) => Math.abs(v - rows[id].xy[j]) < 0.000001));
        readIds.push(id);
      }
    }
    assert.deepEqual(readIds.sort(), inventory.ids);
    assert.deepEqual(await markers.evaluateAll(nodes => nodes.map(n => n.dataset.objectId).sort()), inventory.ids);
    mark("targetMarkerPositions");
    diagnostics.paintedMarkers = await checkPublishedMarkers(page, inventory, activate,
      view => { diagnostics.markerPositions = view; });
    const sourceSample = paired?.sample;
    const index = await markers.evaluateAll((nodes, sourceId) => nodes.findIndex(n => {
      if (sourceId && sourceId !== n.dataset.objectId) return false;
      const b = n.getBoundingClientRect();
      return b.width > 0 && document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2) === n;
    }), sourceSample?.[0]);
    assert(index >= 0);
    mark("targetPopups");
    const sample = markers.nth(index);
    const id = await sample.getAttribute("data-object-id");
    await activate(sample);
    const panel = page.locator(".leaflet-popup-content");
    const observed = [id, await panel.locator("h2").innerText(), await panel.locator("p").innerText()];
    assert.deepEqual(observed, [id, rows[id].title, rows[id].body]);
    if (sourceSample) assert.deepEqual(observed, sourceSample);
    diagnostics.popupMatchedSource = Boolean(sourceSample);
    await activate(page.locator(".leaflet-popup-close-button"));
    mark("targetLegend");
    await activate(page.getByRole("button",{name:"Layers", exact:true}));
    const control = page.locator("#layers").getByRole("checkbox");
    assert(await control.isChecked());
    await activate(control);
    assert.equal(await markers.count(), 0);
    await activate(control);
    assert.equal(await markers.count(), inventory.ids.length);
    assert.equal(blocked + errors, 0);
    mark("targetOpeningCamera");
    if (paired) assert(diagnostics.cameraMatchedSource, "Opening maps differ by more than two source CSS pixels");
    return {samples:[observed], members:[readIds.map(k => [k])], initialIds, queries:reads.length};
  }
  const {samples: selected, predicates, points, extent} = seattle;
  mark("targetBasemap");
  try {
    await verifySeattleBasemap(page, basemaps, seattle, diagnostics);
    diagnostics.basemapVerified = true;
  } catch {
    diagnostics.basemapVerified = false;
  }
  mark("targetMarkers");
  const markers = i => page.locator('path[data-overlay="' + overlays[i] + '"]');
  await until(async () => {
    assert.equal(network.rpcError + network.pageError, 0);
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
  diagnostics.paintedMarkers = await checkGardenMarkers(page, extent, points, activate, view => { diagnostics.markerPositions = view; });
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
    assert.deepEqual(samples.at(-1), selected[i]);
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
  mark("targetNetwork");
  assert.equal(blocked + errors, 0);
  assert(reads.every(r => predicates.includes(r.where)));
  return {samples, members, queries:reads.length};
}

export async function verifyGarden(scratch, inventory) {
  const mode = process.env.HONUA_MIGRATION_MODE;
  const server = spawn(process.execPath, ["node_modules/vite/bin/vite.js","preview","--host","127.0.0.1","--port","4173","--strictPort"], {stdio:"ignore"});
  let browser, profile, diagnostics, stage = "serve";
  const results = {}, counts = {}, memberCache = new Map();
  const verifySeattleTarget = mode !== "baseline" && !inventory.pointRows;
  const failures = [];
  let verifiedQueries = 0;
  const mark = value => { stage = value; };
  try {
    let sourceMapData;
    if (mode === "baseline" && !inventory.pointRows) {
      const response = await fetch(sourceMapItem, {signal:AbortSignal.timeout(20000)});
      assert(response.ok);
      sourceMapData = await response.json();
    }
    await until(async () => { assert.equal(server.exitCode,null); return fetch(app).then(r=>r.ok,()=>false); },10000);
    browser = await chromium.launch(mode !== "baseline" && !inventory.pointRows ?
      {args:["--use-angle=swiftshader","--enable-unsafe-swiftshader"]} : {});
    for (const [name, options] of Object.entries(profiles)) {
      profile = name;
      stage = "viewport";
      diagnostics = {};
      const context = await browser.newContext({...options, serviceWorkers:"block"});
      try {
        const page = await context.newPage();
        page.setDefaultTimeout(15000);
        const activate = locator => options.hasTouch ? locator.tap() : locator.click();
        const selectionFile = join(scratch, "selections-" + name + ".json");
        const source = inventory.pointRows ? verifyPointSource : verifySource;
        const verify = mode === "baseline" ? source : verifyTarget;
        const {samples, members, initialIds, queries = 0} = await verify(page, {selectionFile, profile, activate, memberCache, mark, sourceMapData, inventory, diagnostics});
        assert.deepEqual(members.flat().map(row => row[0]).sort(), inventory.ids);
        if (results.desktop) assert.deepEqual(members, results.desktop.members);
        results[name] = {samples, members};
        counts[name] = {overlayCounts:members.map(rows => rows.length), verifiedQueries:queries};
        if (verifySeattleTarget) {
          counts[name].overlayVerified = true;
          counts[name].basemapVerified = diagnostics.basemapVerified;
          if (!diagnostics.basemapVerified) failures.push({profile, stage:"targetBasemap", diagnostics});
        }
        if (inventory.pointRows) {
          results[name].initialIds = initialIds;
          counts[name].initialInView = initialIds.length;
          if (mode !== "baseline") {
            counts[name].popupMatchedSource = diagnostics.popupMatchedSource;
            counts[name].cameraMatchedSource = diagnostics.cameraMatchedSource === true;
            counts[name].cameraErrorPixels = diagnostics.cameraErrorPixels;
          }
        }
        if (diagnostics.basemapPaint) {
          counts[name].basemapPaint = diagnostics.basemapPaint;
          counts[name].basemapStylesMatched = diagnostics.basemapStylesMatched;
          counts[name].cityCreditVisible = diagnostics.cityCreditVisible;
        }
        if (mode !== "baseline") counts[name].paintedMarkers = diagnostics.paintedMarkers;
        verifiedQueries += queries;
      } catch (error) {
        if (!verifySeattleTarget) throw error;
        const line = error.stack?.match(/municipal-browser\.mjs:(\d+)/)?.[1];
        failures.push({profile, stage, line, diagnostics});
      } finally {
        await context.close();
      }
    }
    if (failures.length) throw new Error("Seattle browser qualification failed");
    const behaviorDigest = createHash("sha256").update(JSON.stringify(results)).digest("hex");
    if (process.env.HONUA_MIGRATION_EVIDENCE) {
      await writeFile(process.env.HONUA_MIGRATION_EVIDENCE, JSON.stringify({behaviorDigest,verifiedQueries}), {flag:"wx"});
    }
    await writeFile(join(scratch, mode + "-checks.json"), JSON.stringify({stage:"passed", devices:counts}));
  } catch (error) {
    const line = error.stack?.match(/municipal-browser\.mjs:(\d+)/)?.[1];
    const failure = failures[0] ?? {profile, stage, line, diagnostics};
    await writeFile(join(scratch, mode + "-checks.json"), JSON.stringify({
      ...failure, devices:counts, ...(failures.length ? {failures} : {}),
    }));
    throw error;
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      const stopped = new Promise(resolve => server.once("exit",resolve));
      server.kill(); await stopped;
    }
  }
}
