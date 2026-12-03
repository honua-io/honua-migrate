import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { readFile, stat, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, resolve, sep } from "node:path";
import { chromium } from "playwright-core";
import { byteRange, decodeQuery, routeKind, rpcPath, snapshotRead, verifyReads, verifySnapshots } from "./real-app-evidence.mjs";
import { scenarios } from "./real-app-scenarios.mjs";

const config = JSON.parse(await readFile(process.argv[2], "utf8"));
let origin;
const site = resolve(config.site);
const types = { ".html": "text/html", ".js": "application/javascript", ".css": "text/css",
  ".json": "application/json", ".wasm": "application/wasm", ".svg": "image/svg+xml",
  ".png": "image/png", ".woff2": "font/woff2", ".mjs": "application/javascript" };
const server = createServer(async (req, res) => {
  try {
    const path = decodeURIComponent(new URL(req.url, origin).pathname);
    const file = resolve(site, "." + (path === "/" ? "/index.html" : path));
    if (!file.startsWith(site + sep)) throw Error();
    const info = await stat(file);
    if (!info.isFile()) throw Error();
    if (!["GET", "HEAD"].includes(req.method)) return res.writeHead(405).end();
    const range = byteRange(req.headers.range, info.size);
    if (range === null) return res.writeHead(416, { "content-range": "bytes */" + info.size }).end();
    const headers = { "content-type": types[extname(file)] || "application/octet-stream",
      "accept-ranges": "bytes", "content-length": info.size };
    if (range) {
      headers["content-range"] = `bytes ${range.start}-${range.end}/${info.size}`;
      headers["content-length"] = range.end - range.start + 1;
    }
    res.writeHead(range ? 206 : 200, headers);
    if (req.method === "HEAD") return res.end();
    createReadStream(file, range).on("error", () => res.destroy()).pipe(res);
  } catch {
    res.writeHead(404).end();
  }
});
const report = { phase: config.phase, status: "failed", requests: {}, blocked: [], errors: [], verifiedQueries: 0 };
const pending = [];
const reads = [];
const deliveredUnary = new Set();
const failedQueries = [];
const snapshotReads = [];
let upstreamData = false;
let imageryData = false;
let browser;
let page;
let observation;

async function collect(response) {
  const u = new URL(response.url());
  const request = response.request();
  if (config.phase === "baseline") {
    if (response.ok() && u.origin !== origin && /\/(?:query|queryRelatedRecords|nodes|nodepages)(?:\/|$)/i.test(u.pathname)) upstreamData = true;
    if (config.sample === "layers-imagery-pixelvalues") {
      if (response.ok() && /^https:\/\/sampleserver6\.arcgisonline\.com\/arcgis\/rest\/services\/ScientificData\/SeaTemperature\/ImageServer\/(?:exportImage|identify)$/i.test(u.origin + u.pathname)) imageryData = true;
    }
    return;
  }
  if (u.origin === origin && request.method() === "GET") {
    const asset = Object.values(config.snapshots || {}).find(a => a.path === decodeURIComponent(u.pathname));
    if (asset) {
      const read = snapshotRead(asset, request.headers().range, response.status(), response.headers());
      if (read && !(await response.finished())) snapshotReads.push(read);
    }
    return;
  }
}

async function targetRead(request, response) {
  if (request.method() === "OPTIONS") return;
  const u = new URL(request.url());
  const target = new URL(config.target);
  const prefix = target.pathname.replace(/\/$/, "");
  if (config.phase === "honua-native" && u.pathname === prefix + rpcPath) {
    assert.equal(request.method(), "POST");
    assert.equal(response.status(), 200);
    for (const mime of [request.headers()["content-type"], response.headers()["content-type"]]) {
      assert(/^application\/grpc-web(?:\+proto)?(?:;|$)/i.test(mime), "Expected binary gRPC-Web");
    }
    return decodeQuery(request.postDataBuffer(), await response.body(), response.headers()["grpc-status"]);
  }
  if (config.phase === "honua-compat" && /\/FeatureServer\/\d+\/(?:query|queryRelatedRecords)$/i.test(u.pathname)) {
    const match = /^\/rest\/services\/([^/]+)\/FeatureServer\/(\d+)\/(?:query|queryRelatedRecords)$/i.exec(u.pathname.slice(prefix.length));
    assert(match && response.ok(), "Unexpected REST query route or status");
    const payload = await response.json();
    assert(!payload.error, "REST error in successful HTTP response");
    const related = /\/queryRelatedRecords$/i.test(u.pathname);
    const rows = related ? (payload.relatedRecordGroups || []).flatMap(g => g.relatedRecords) : payload.features || [];
    const features = rows.map(f => f.attributes || {});
    return { kind: related ? "related" : "features", serviceId: decodeURIComponent(match[1]), layerId: Number(match[2]), features, count: payload.count,
      data: features.length > 0 || payload.count > 0 || payload.objectIds?.length > 0 };
  }
}

try {
  await new Promise((ok, fail) => { server.once("error", fail); server.listen(config.phase === "baseline" ? 0 : (config.port ?? 4173), "127.0.0.1", ok); });
  origin = "http://127.0.0.1:" + server.address().port;
  browser = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
  const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1440, height: 1000 }, locale: "en-US", timezoneId: "UTC" });
  const block = (raw) => {
    const u = new URL(raw);
    const endpoint = u.origin + u.pathname;
    if (!report.blocked.includes(endpoint)) report.blocked.push(endpoint);
  };
  await context.routeWebSocket("**/*", socket => { block(socket.url()); socket.close(); });
  await context.route("**/*", async route => {
    const request = route.request();
    const kind = routeKind(request.url(), origin, config);
    const key = kind + " " + new URL(request.url()).hostname;
    report.requests[key] = (report.requests[key] || 0) + 1;
    if (kind === "blocked" || (["assets", "basemap", "sdk"].includes(kind) && !["GET", "HEAD"].includes(request.method()))) {
      block(request.url());
      await route.abort();
    } else if (config.phase === "baseline" || kind === "app" || kind === "inline") {
      await route.continue();
    } else {
      // Playwright routes only the first request in a redirect chain.
      try {
        const response = await route.fetch({ maxRedirects: 0, timeout: 45000 });
        try {
          if (response.status() >= 300 && response.status() < 400) {
            block(request.url());
            await route.abort();
          } else {
            // Inspect the publisher response while its body is available. A
            // finished unary Connect call aborts its fetch signal during cleanup.
            let read;
            if (kind === "target") {
              try {
                read = await targetRead(request, response);
              } catch {
                report.errors.push("queryEvidence");
              }
            }
            await route.fulfill({ response });
            if (read) {
              reads.push(read);
              if (config.phase === "honua-native") deliveredUnary.add(request);
            }
          }
        } finally {
          await response.dispose();
        }
      } catch {
        report.errors.push("transport");
        await route.abort().catch(() => {});
      }
    }
  });
  context.on("response", response => pending.push(collect(response).catch(() => report.errors.push("queryEvidence"))));
  page = await context.newPage();
  page.setDefaultTimeout(45000);
  page.on("pageerror", () => report.errors.push("application"));
  page.on("requestfailed", request => {
    const u = new URL(request.url());
    if (config.phase !== "baseline" && routeKind(u.href, origin, config) === "target" &&
        (u.pathname.endsWith(rpcPath) || /\/FeatureServer\/\d+\/(?:query|queryRelatedRecords)$/i.test(u.pathname))) {
      failedQueries.push(request);
    }
    const key = "failed " + u.hostname + " " + (request.failure()?.errorText || "request");
    report.requests[key] = (report.requests[key] || 0) + 1;
  });
  await page.goto(origin, { waitUntil: "domcontentloaded" });
  const interaction = { ...config.interaction };
  observation = await Promise.race([
    scenarios[config.sample](page, interaction, config.phase === "honua-native" ? () => reads.length : undefined),
    new Promise((_, reject) => setTimeout(() => reject(Error("Scenario timed out")), 120000).unref()),
  ]);
  if (interaction.point) report.interaction = interaction;
  if (!["city-count", "city-filter", "finder-boundary", "towns-pan"].includes(config.sample)) await page.locator("canvas").first().waitFor();
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
  await Promise.all(pending);
  for (const request of failedQueries) {
    // These scenarios compare the displayed counts or feature identities with
    // decoded responses. Connect can abort its fetch after a successful unary call.
    const matchedControl = ["city-filter", "city-count", "towns-pan", "heritage-chart"].includes(config.sample);
    if (!matchedControl || !deliveredUnary.has(request) || request.failure()?.errorText !== "net::ERR_ABORTED") {
      report.errors.push("targetQuery");
    } else {
      report.completedUnaryAborts = (report.completedUnaryAborts || 0) + 1;
    }
  }
  assert.equal(report.blocked.length, 0, "App used a blocked network route");
  assert.equal(report.errors.length, 0, "App or query verification raised an error");
  if (config.phase === "baseline") assert(config.sample === "layers-imagery-pixelvalues" ? imageryData : upstreamData, "No upstream data response observed");
  else if (config.delivery && config.delivery !== "feature-service") verifySnapshots(config, snapshotReads, observation);
  else verifyReads(config, reads, observation);
  report.verifiedAssetReads = snapshotReads.length;
  report.verifiedQueries = reads.length;
  report.geographicPolygonQueries = reads.filter(r => r.geographicPolygonFilter).length;
  if (config.sample === "heritage-chart") report.chartObservation = observation;
  report.behaviorDigest = createHash("sha256").update(JSON.stringify(observation)).digest("hex");
  report.status = "passed";
} catch (err) {
  // Playwright's full exception may contain URLs, user-visible content or query strings.
  const frame = err.stack?.split("\n").find(l => /real-app-(browser|scenarios|evidence)\.mjs:\d+/.test(l));
  report.failure = { type: err.name, location: frame?.match(/real-app-[\w-]+\.mjs:\d+/)?.[0] };
  if (config.sample === "towns-pan" && page) {
    report.polygonDiagnostics = {
      decodedReads: reads.length,
      decodedRows: reads.reduce((sum, r) => sum + r.features.length, 0),
      decodedPolygons: reads.reduce((sum, r) => sum + (r.geometryCount || 0), 0),
      ...await page.evaluate(() => {
        const counts = { maps: Number(typeof window.map?.eachLayer === "function"), polygons: 0, drawn: 0, visible: 0, identified: 0 };
        window.map?.eachLayer?.(layer => {
          if (!(layer instanceof L.Polygon)) return;
          counts.polygons++;
          if (layer.getElement()?.getAttribute("d")) counts.drawn++;
          if (layer.getBounds().intersects(window.map.getBounds())) counts.visible++;
          if (Object.keys(layer.feature?.properties || {}).some(k => k.toUpperCase() === "GEOID10")) counts.identified++;
        });
        return counts;
      }).catch(() => ({})),
    };
  }
  console.error("Failed", config.phase, config.sample, report.failure);
  process.exitCode = 1;
} finally {
  await browser?.close();
  if (server.listening) await new Promise(ok => server.close(ok));
  await writeFile(config.output, JSON.stringify(report, null, 2) + "\n");
}
