// The source-selected popup identities exist only for the lifetime of the scratch run.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright-core";
import { checkPaintedMarker } from "./marker-paint.cjs";
import { decodeQuery, rpcPath } from "./real-app-evidence.mjs";

const layer = "https://services.arcgis.com/ZOyb2t4B0UYuYNYH/arcgis/rest/services/P_Patch/FeatureServer/0";
const overlays = ["P Patch", "P Patch - SHA Site"];
const app = "http://127.0.0.1:4173";
const triple = attributes => {
  const values = Object.fromEntries(Object.entries(attributes).map(([k,v]) => [k.toLowerCase(), v]));
  return ["name", "address", "url"].map(k => String(values[k] ?? "").trim());
};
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

async function verifySource(page, scratch, mark) {
  const filters = new Set();
  page.on("request", request => {
    const u = new URL(request.url());
    if (u.origin + u.pathname !== layer + "/query") return;
    const where = u.searchParams.get("where") || new URLSearchParams(request.postData()).get("where");
    if (where) filters.add(where);
  });
  await page.goto(app, {waitUntil:"domcontentloaded"});
  const handle = await page.locator("iframe").elementHandle();
  const frame = await handle.contentFrame();
  const config = JSON.parse(await page.locator("#honua-embed-map").textContent());
  assert.deepEqual(config.layers.map(s => s.title), overlays);
  const predicates = config.layers.map(s => s.where);
  assert.equal(new Set(predicates).size, 2);
  const groups = frame.locator('g[id*="-layer-"][id$="_layer"]');
  mark("sourceMarkers");
  await until(async () => await groups.count() === 2 && (await Promise.all([0,1].map(i => groups.nth(i).locator("circle").count()))).every(Boolean), 60000);
  const members = [];
  for (const where of predicates) {
    assert(filters.has(where));
    const params = new URLSearchParams({f:"json",where,outFields:"NAME,ADDRESS,URL",returnGeometry:"false"});
    const response = await fetch(layer + "/query?" + params);
    assert(response.ok);
    const answer = await response.json();
    assert(!answer.exceededTransferLimit);
    members.push(sorted(answer.features.map(f => triple(f.attributes))));
  }
  const samples = new Array(2);
  mark("sourcePopups");
  for (const i of [0,1]) {
    await groups.nth(i).locator("circle").first().click();
    const panel = frame.locator(".esriPopup");
    await panel.locator(".attrTable tr").first().waitFor();
    const selected = await popup(panel, ".mainSection .header", ".attrTable tr");
    const matches = members.map(rows => rows.some(row => JSON.stringify(row) === JSON.stringify(selected)));
    assert.equal(matches.filter(Boolean).length, 1);
    samples[matches.indexOf(true)] = selected;
    await panel.locator(".titleButton.close").click();
  }
  assert(samples[0] && samples[1]);
  mark("sourceLegend");
  await frame.locator("#toggle_button").click();
  for (const title of overlays) await frame.getByText(title, {exact:true}).filter({visible:true}).first().waitFor();
  await frame.locator("#toggle_button").click();
  mark("sourceZoom");
  const sourceMap = await frame.evaluateHandle(() => new Promise(resolve => {
    window.require(["dijit/registry"], registry => {
      resolve(registry.toArray().map(widget => widget.map).find(map => map?.loaded && map.root?.isConnected));
    });
  }));
  const level = () => sourceMap.evaluate(map => map.getLevel());
  const start = await level();
  assert(Number.isInteger(start) && start >= 0);
  await frame.locator('[title="Zoom In"]').click();
  await until(async () => (await level()) === start + 1);
  await frame.locator('[title="Zoom Out"]').click();
  await until(async () => (await level()) === start);
  await sourceMap.dispose();
  await writeFile(join(scratch, "selections.json"), JSON.stringify({samples,predicates}));
  return {samples, members};
}

async function verifyTarget(page, scratch, mark) {
  const {samples: selected, predicates} = JSON.parse(await readFile(join(scratch, "selections.json")));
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
  const markers = i => page.locator('path[data-overlay="' + overlays[i] + '"]');
  await until(async () => {
    assert.equal(blocked + errors, 0);
    assert.equal(await page.locator("#status").textContent(), "");
    return (await markers(0).count()) && (await markers(1).count());
  });
  const samples = [];
  const members = [];
  for (const i of [0,1]) {
    mark("targetMembers");
    const filtered = reads.filter(r => r.where === predicates[i]);
    assert(filtered.length > 0);
    const rows = sorted(filtered.flatMap(r => {
      assert.equal(r.serviceId, binding.serviceId);
      assert.equal(r.layerId, binding.layerId);
      return r.features.map(triple);
    }));
    assert.deepEqual((await markers(i).evaluateAll(paths => paths.map(p => p.getAttribute("aria-label")))).sort(), rows.map(r => r[0]).sort());
    members.push(rows);
    const selectedMarker = markers(i).and(page.getByLabel(selected[i][0],{exact:true})).first();
    mark("targetMarkerPaint");
    await checkPaintedMarker(page, selectedMarker);
    mark("targetPopups");
    await selectedMarker.click();
    const panel = page.locator(".leaflet-popup-content");
    samples.push(await popup(panel, "h2", "table tr"));
    await page.locator(".leaflet-popup-close-button").click();
    await panel.waitFor({state:"detached"});
  }
  mark("targetLegend");
  await page.getByRole("button",{name:"Layers"}).click();
  for (const i of [0,1]) {
    const control = page.getByLabel(overlays[i],{exact:true});
    await control.uncheck();
    assert.equal(await markers(i).count(), 0);
    assert.equal(await markers(1-i).count(), members[1-i].length);
    await control.check();
    assert.equal(await markers(i).count(), members[i].length);
  }
  mark("targetZoom");
  const marker = markers(0).and(page.getByLabel(selected[0][0], {exact:true})).first();
  const path = () => marker.getAttribute("d");
  const start = await path();
  await page.getByRole("button",{name:"Zoom in",exact:true}).click();
  await until(async () => (await path()) !== start);
  await page.getByRole("button",{name:"Zoom out",exact:true}).click();
  await until(async () => (await path()) === start);
  assert.equal(blocked + errors, 0);
  assert(reads.every(r => predicates.includes(r.where)));
  return {samples, members, queries:reads.length};
}

export async function verifyGarden(scratch) {
  const mode = process.env.HONUA_MIGRATION_MODE;
  const server = spawn(process.execPath, ["node_modules/vite/bin/vite.js","preview","--host","127.0.0.1","--port","4173","--strictPort"], {stdio:"ignore"});
  let browser, stage = "serve";
  const mark = value => { stage = value; };
  try {
    await until(async () => { assert.equal(server.exitCode,null); return fetch(app).then(r=>r.ok,()=>false); },10000);
    browser = await chromium.launch();
    const context = await browser.newContext({viewport:{width:1200,height:800}, serviceWorkers:"block"});
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    const {samples, members, queries = 0} = await (mode === "baseline" ? verifySource : verifyTarget)(page, scratch, mark);
    const behaviorDigest = createHash("sha256").update(JSON.stringify({samples,members})).digest("hex");
    await writeFile(process.env.HONUA_MIGRATION_EVIDENCE, JSON.stringify({behaviorDigest,verifiedQueries:queries}), {flag:"wx"});
    await writeFile(join(scratch, mode + "-checks.json"), JSON.stringify({stage:"passed", overlayCounts:members.map(rows=>rows.length)}));
  } catch (error) {
    const line = error.stack?.match(/municipal-browser\.mjs:(\d+)/)?.[1];
    await writeFile(join(scratch, mode + "-checks.json"), JSON.stringify({stage,line}));
    throw error;
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      const stopped = new Promise(resolve => server.once("exit",resolve));
      server.kill(); await stopped;
    }
  }
}
