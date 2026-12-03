import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { create, toBinary } from "@bufbuild/protobuf";
import { byteRange, decodeQuery, routeKind, snapshotRead, townCheckpoints, verifyReads, verifySnapshots } from "../scripts/real-app-evidence.mjs";
import { verifyNativeSource } from "../scripts/real-app-native.mjs";

const schemas = await import(new URL("./gen/geospatial/v1/feature_service_pb.js", import.meta.resolve("@honua/sdk")));
const app = "http://127.0.0.1:4173";
const native = { phase: "honua-native", target: "https://honua.example/gis" };
const compat = { ...native, phase: "honua-compat" };
const venue = "https://services1.arcgis.com/tp9wqSVX1AitKgjd/arcgis/rest/services/LA2028Venues/FeatureServer/0";
const binding = { serviceId: "imported", layerId: 7 };
const config = { sample: "finder", bindings: { [venue]: binding } };

function frame(flag, payload) {
  const body = Buffer.from(payload);
  const header = Buffer.alloc(5);
  header[0] = flag;
  header.writeUInt32BE(body.length, 1);
  return Buffer.concat([header, body]);
}

test("only the selected target and approved asset paths can supply target traffic", () => {
  const rest = native.target + "/rest/services/imported/FeatureServer/7/query";
  assert.equal(routeKind(rest, app, native), "blocked");
  assert.equal(routeKind(native.target + "/ogc/features/collections/7/items", app, native), "blocked");
  assert.equal(routeKind(rest, app, compat), "target");
  for (const url of [venue + "/query", native.target + "-other/read", "https://www.arcgis.com/sharing/rest/content/items/123/data"]) {
    assert.equal(routeKind(url, app, compat), "blocked");
  }
  assert.equal(routeKind("https://js.arcgis.com/5.1/", app, native), "blocked");
  assert.equal(routeKind("https://js.arcgis.com/5.1/", app, compat), "sdk");
  assert.equal(routeKind(native.target + "/geospatial.v1.FeatureService/QueryFeatures", app, native), "target");
});

test("native reads require a complete successful gRPC-Web reply to the actual request", () => {
  const request = (fields) => frame(0, toBinary(schemas.QueryFeaturesRequestSchema, create(schemas.QueryFeaturesRequestSchema, fields)));
  const count = request({ ...binding, where: "1=0", returnCountOnly: true });
  const answer = frame(0, toBinary(schemas.QueryFeaturesResponseSchema, create(schemas.QueryFeaturesResponseSchema, { count: 5n })));
  const withStatus = code => Buffer.concat([answer, frame(128, "grpc-status: " + code + "\r\n")]);
  assert.deepEqual(decodeQuery(count, withStatus("0")), { ...binding, where: "1=0", count: 5, geometryCount: 0, pointCoordinates: [], features: [], data: true });
  assert.equal(decodeQuery(count, answer, "0").data, true);
  assert.equal(decodeQuery(request(binding), withStatus("0")).data, false);
  const filtered = wkid => request({ ...binding, spatialFilter: {
    geometry: { shape: { case: "polygon", value: { rings: [{ coords: [
      { x: 1, y: 1 }, { x: 2, y: 1 }, { x: 2, y: 2 }, { x: 1, y: 1 },
    ] }] } } }, spatialReference: { wkid },
  } });
  assert.equal(decodeQuery(filtered(4326), withStatus("0")).geographicPolygonFilter, true);
  assert.equal(decodeQuery(filtered(3857), withStatus("0")).geographicPolygonFilter, undefined);
  for (const bad of [Buffer.alloc(0), answer, withStatus("13"), withStatus("0").subarray(0, -1)]) {
    assert.throws(() => decodeQuery(count, bad));
  }
  assert.throws(() => decodeQuery(count, withStatus("0"), "7"));
  assert.throws(() => decodeQuery(frame(128, ""), withStatus("0")));
});

test("feature evidence preserves null, zero and integer precision", () => {
  const request = frame(0, toBinary(schemas.QueryFeaturesRequestSchema, create(schemas.QueryFeaturesRequestSchema, binding)));
  const attrs = { HEIGHT: ["nullValue", 0], DIAMETER: ["int64Value", 0n], BIG: ["int64Value", 9007199254740993n] };
  const features = [{ attributes: Object.fromEntries(Object.entries(attrs).map(([k, [type, v]]) =>
    [k, { value: { case: type, value: v } }])) }];
  features.push({ geometry: { shape: { case: "point", value: { x: 0, y: -10.25 } } } });
  const answer = frame(0, toBinary(schemas.QueryFeaturesResponseSchema, create(schemas.QueryFeaturesResponseSchema, { features })));
  const decoded = decodeQuery(request, answer, "0");
  assert.deepEqual(decoded.features, [{ HEIGHT: null, DIAMETER: 0, BIG: "9007199254740993" }, {}]);
  assert.deepEqual(decoded.pointCoordinates, [null, [0, -10.25]]);
});

test("Finder needs productive reads from a verified binding that match the visible selection", () => {
  const observation = { venue: "Venue A", sports: "Cycling", cluster: "West" };
  const read = { ...binding, features: [{ Venue: "Venue A", Sports: "Cycling", Cluster: "West" }], data: true };
  verifyReads(config, [read], observation);
  for (const reads of [[], [{ ...read, data: false }], [{ ...read, serviceId: "other" }], [{ ...read, layerId: 0 }],
    [{ ...read, features: [] }], [{ ...read, features: [{ ...read.features[0], Sports: "Golf" }] }]]) {
    assert.throws(() => verifyReads(config, reads, observation));
  }
  assert.throws(() => verifyReads({ ...config, bindings: { other: binding } }, [read], observation));
});

test("native source uses the Honua SDK and rejects residual ArcGIS runtime loaders", async t => {
  const dir = await mkdtemp(join(tmpdir(), "real-app-source-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  await writeFile(join(dir, "app.ts"), 'import "@honua/sdk";');
  await verifyNativeSource(dir);
  for (const runtime of ['import "@arcgis/core/Map.js"', 'await $arcgis.import(["Map"])', 'require("esri/Map")',
    'require(["esri/Map"], setup)', 'define(["esri/layers/FeatureLayer"], setup)']) {
    await writeFile(join(dir, "index.html"), "<script>" + runtime + "</script>");
    await assert.rejects(verifyNativeSource(dir), /ArcGIS runtime/);
  }
  await writeFile(join(dir, "index.html"), '<script src="https://js.arcgis.com/5.1/"></script>');
  await assert.rejects(verifyNativeSource(dir), /ArcGIS runtime/);
  await writeFile(join(dir, "index.html"), "");
  await writeFile(join(dir, "app.ts"), 'console.log("ready")');
  await assert.rejects(verifyNativeSource(dir), /no Honua SDK/);
});

test("boundary results must match a productive query for the licensed source", () => {
  const source = "https://maps.lacity.org/lahub/rest/services/Boundaries/MapServer/7";
  const bound = { bindings: { [source]: binding } };
  const read = { ...binding, count: 1, data: true, features: [{ CITY: "LA", OBJECTID: 17 }] };
  const selection = { venue: "Boundary LA", sports: "Object ID 17", cluster: "LA" };
  verifyReads({ ...bound, sample: "city-count" }, [read], { count: 1 });
  const nativeCount = { ...bound, phase: "honua-native", sample: "city-count" };
  const nativeRead = { ...read, where: "1=1" };
  verifyReads(nativeCount, [nativeRead], { count: 1 });
  assert.throws(() => verifyReads(nativeCount, [read], { count: 1 }));
  assert.throws(() => verifyReads(nativeCount, [nativeRead, nativeRead], { count: 1 }));
  verifyReads({ ...bound, sample: "finder-boundary" }, [read], selection);
  assert.throws(() => verifyReads({ ...bound, sample: "city-count" }, [read], { count: 2 }));
  assert.throws(() => verifyReads({ ...bound, sample: "finder-boundary" },
    [{ ...read, data: false }, { ...read, features: [] }], selection));
  assert.throws(() => verifyReads({ ...bound, sample: "finder-boundary" }, [read], { ...selection, cluster: "Other" }));
  const assets = "https://js.arcgis.com/calcite-components/3.3.0/assets/";
  assert.equal(routeKind(assets + "icon/filter.json", app, native), "assets");
  assert.equal(routeKind(assets + "list/t9n/messages.en.json", app, native), "assets");
  assert.equal(routeKind(assets + "operational/query", app, native), "blocked");
});

test("changing the city filter requires all three bound count requests in order", () => {
  const source = "https://maps.lacity.org/lahub/rest/services/Boundaries/MapServer/7";
  const config = { sample: "city-filter", bindings: { [source]: binding } };
  const observation = { count: 1, counts: [0, 1] };
  const all = { ...binding, where: "1=1", count: 1, features: [], data: true };
  const none = { ...all, where: "1=0", count: 0, data: false };
  verifyReads(config, [all, none, all], observation);
  for (const reads of [[all, all], [all, none, all, { ...all, count: undefined }], [all, { ...none, where: "1=1" }, all],
    [all, { ...none, count: 1 }, all], [all, { ...none, layerId: 5 }, all], [none, all, all]]) {
    assert.throws(() => verifyReads(config, reads, observation));
  }
});

const dashboard = { all: ["3", "67%", "33%"], restored: ["3", "67%", "33%"], solar: ["2", "100%", "0%"] };
const fuels = [{ fuel1: "Solar", n: 2 }, { fuel1: "Coal", n: 1 }];

test("dashboard metrics must agree with the published power plant response", () => {
  const expected = { ...config, sample: "dashboard", expectedLayers: [venue] };
  const read = { ...binding, data: true, features: ["Solar", "Solar", "Coal"].map(fuel1 => ({ fuel1 })) };
  verifyReads(expected, [read], dashboard);
  assert.throws(() => verifyReads(expected, [read], { ...dashboard, solar: ["3", "100%", "0%"] }));
  assert.throws(() => verifyReads({ ...expected, expectedLayers: ["other"] }, [read], dashboard));
});

test("both county pages and their order and total must match the published data", () => {
  const expected = { ...config, sample: "featurelayer-query", expectedLayers: [venue] };
  const rows = names => names.map(NAME => ({ NAME, MEDHINC_CY: 123 }));
  const read = features => ({ ...binding, data: true, features });
  const reads = [{ ...read([]), count: 3 }, read(rows(["A", "B"])), read(rows(["C"]))];
  const shown = names => names.map(name => [name, "median income: 123"]);
  const observation = { total: 3, first: shown(["A", "B"]), second: shown(["C"]) };
  verifyReads(expected, reads, observation);
  assert.throws(() => verifyReads(expected, reads, { ...observation, total: 4 }));
  assert.throws(() => verifyReads(expected, reads, { ...observation, first: shown(["B", "A"]) }));
});

test("related records need a matching relationship response", () => {
  const expected = { ...config, sample: "query-related-features", expectedLayers: [venue] };
  const read = { ...binding, data: true, kind: "related", features: [{ NAME: "City", SUM_POPULATION: 24 }] };
  const observation = { records: [["City", "24"]] };
  verifyReads(expected, [read], observation);
  assert.throws(() => verifyReads(expected, [{ ...read, kind: "features" }], observation));
});

test("snapshot reads require matching HTTP ranges, response status and length", () => {
  assert.deepEqual(byteRange("bytes=-8", 20), { start: 12, end: 19 });
  assert.deepEqual(byteRange("bytes=10-", 20), { start: 10, end: 19 });
  assert.deepEqual(byteRange("bytes=12-64", 20), { start: 12, end: 19 });
  for (const header of ["bytes=-", "bytes=-0", "bytes=20-", "bytes=10-1", "bytes=1-2,3-4"]) {
    assert.equal(byteRange(header, 20), null);
  }
  const asset = { path: "/map.pmtiles", size: 20 };
  const headers = { "content-length": "10", "content-range": "bytes 10-19/20" };
  assert.deepEqual(snapshotRead(asset, "bytes=10-", 206, headers), { path: asset.path, start: 10, end: 19, partial: true });
  assert.equal(snapshotRead(asset, "bytes=10-", 200, headers), null);
  assert.equal(snapshotRead(asset, "bytes=10-", 206, { ...headers, "content-length": "20" }), null);
  assert.equal(snapshotRead(asset, "bytes=10-", 206, { ...headers, "content-range": "bytes 0-9/20" }), null);
});

test("snapshot delivery requires distinct asset ranges, tile data and data-backed UI values", () => {
  const interval = (path, start) => ({ path, start, end: start + 3, partial: true });
  const cog = { delivery: "cog", snapshots: { cog: { path: "/sea.tif", temperature: 24.25 } } };
  const first = interval("/sea.tif", 0), last = interval("/sea.tif", 1000);
  verifySnapshots(cog, [first, last], { temperature: 24.25 });
  for (const reads of [[first, first], [first, { ...last, partial: false }]]) {
    assert.throws(() => verifySnapshots(cog, reads, { temperature: 24.25 }));
  }
  assert.throws(() => verifySnapshots(cog, [first, last], { temperature: 25 }));
  const vector = { delivery: "vector-snapshots", snapshots: {
    pmtiles: { path: "/map.pmtiles", tileStart: 100, tileEnd: 199 },
    geoparquet: { path: "/plants.parquet", fuelCounts: fuels },
  } };
  const reads = [interval("/map.pmtiles", 0), interval("/map.pmtiles", 100), interval("/plants.parquet", 0)];
  verifySnapshots(vector, reads, dashboard);
  assert.throws(() => verifySnapshots(vector, [reads[0], interval("/map.pmtiles", 10), reads[2]], dashboard));
  assert.throws(() => verifySnapshots(vector, reads.slice(0, 2), dashboard));
  assert.throws(() => verifySnapshots(vector, reads, { ...dashboard, all: [] }));
  assert.equal(routeKind(native.target + "/geospatial.v1.FeatureService/QueryFeatures", app, { ...native, ...vector }), "blocked");
});

test("heritage chart uses the published identity for hover even with a similarly named attribute", () => {
  const source = "https://www.portlandmaps.com/arcgis/rest/services/Public/Parks_Misc/MapServer/21";
  const config = { sample: "heritage-chart", bindings: { [source]: binding } };
  const features = [
    { objectid: 8, objectid_1: 91, DIAMETER: null, HEIGHT: 0 },
    { objectid: 34, objectid_1: 92, DIAMETER: 3, HEIGHT: 4 },
  ];
  const read = { ...binding, data: true, features };
  const observation = { highlighted: 8, initial: [[8, null, 0], [34, 3, 4]] };
  verifyReads(config, [read], observation);
  assert.throws(() => verifyReads(config, [read], { ...observation, highlighted: 91 }));
  assert.throws(() => verifyReads(config, [{ ...read, features: features.map(({ objectid, ...attrs }) => attrs) }], observation));
});

const { SpatialRelationship } = await import(new URL("./gen/geospatial/v1/common_pb.js", import.meta.resolve("@honua/sdk")));
const rectangle = ([w, s, e, n]) => [{ x: w, y: s }, { x: w, y: n }, { x: e, y: n }, { x: e, y: s }, { x: w, y: s }];

function townRead(extent, polygons, { wkid = 4326, relationship = SpatialRelationship.INTERSECTS, filterRing } = {}) {
  const spatialFilter = extent && {
    geometry: { shape: { case: "polygon", value: { rings: [{ coords: filterRing ?? rectangle(extent) }] } } },
    spatialReference: { wkid }, spatialRelationship: relationship,
  };
  const features = polygons.map(([id, coords, multi]) => {
    const polygon = { rings: [{ coords }] };
    return {
      attributes: { GEOID10: { value: { case: "stringValue", value: id } } },
      geometry: { shape: multi ? { case: "multiPolygon", value: { polygons: [polygon] } } : { case: "polygon", value: polygon } },
    };
  });
  const encode = (schema, fields) => frame(0, toBinary(schema, create(schema, fields)));
  return decodeQuery(encode(schemas.QueryFeaturesRequestSchema, { ...binding, spatialFilter }),
    encode(schemas.QueryFeaturesResponseSchema, { features }), "0");
}

function townFixture() {
  const source = "https://services1.arcgis.com/5rblLCKLgS4Td60j/arcgis/rest/services/CTtowns/FeatureServer/0";
  const config = { sample: "towns-pan", bindings: { [source]: binding } };
  const west = [-1, -1, 3, 3], east = [1, -1, 5, 3];
  const a = ["A", rectangle([0.2, 0.2, 0.4, 0.4])], b = ["B", rectangle([4.2, 0.2, 4.4, 0.4]), true];
  const between = ["C", rectangle([2.2, 0.2, 2.4, 0.4])];
  const reads = [townRead(west, [a, between]), townRead(east, [between]), townRead(east, [b]), townRead(west, [a, between])];
  const observation = { initial: ["A"], east: ["B"], restored: ["A"], [townCheckpoints]: [
    { viewport: [0, 0, 2, 2], buffered: [west], readEnd: 1 },
    { viewport: [3, 0, 5, 2], buffered: [[0, -1, 4, 3], east, [2, -1, 6, 3]], readEnd: 3 },
    { viewport: [0, 0, 2, 2], buffered: [east, west], readEnd: 4 },
  ] };
  return { config, reads, observation, west, east, a, b, between };
}

test("towns pan matches each settled view to polygons from its own buffered request and pages", () => {
  const { config, reads, observation } = townFixture();
  verifyReads(config, reads, observation);
  assert.deepEqual(JSON.parse(JSON.stringify(observation)), { initial: ["A"], east: ["B"], restored: ["A"] });
  assert.throws(() => verifyReads(config, reads, { ...observation, east: ["A", "B"] }), /Rendered towns/);
  assert.throws(() => verifyReads(config, reads, { ...observation, restored: ["C"] }), /Rendered towns/);
});

test("towns pan rejects one global load, stale requests and wrong geographic filters", () => {
  const { config, reads, observation, west, east, a, b, between } = townFixture();
  const check = batch => verifyReads(config, batch, observation);
  assert.throws(() => check([townRead(undefined, [a, b])]));
  assert.throws(() => check(reads.slice(0, -1)), /new target request/);
  assert.throws(() => check([...reads, reads[0]]), /after the last observation/);
  const global = townRead(undefined, [a, b]);
  assert.throws(() => check([global, global, global, global]), /geographic rectangle/);
  const ring = rectangle(east);
  for (const altered of [
    townRead(east, [b], { wkid: 3857 }), townRead(east, [b], { relationship: SpatialRelationship.CONTAINS }),
    townRead(east, [b], { filterRing: [ring[0], ring[1], ring[2], ring[0]] }),
    townRead([-180, -90, 180, 90], [b]), townRead(west, [a, between]),
  ]) {
    assert.throws(() => check([reads[0], reads[1], altered, reads[3]]), /geographic rectangle|buffered viewport/);
  }
  // This real intermediate buffer was reached, but it does not cover the settled east viewport.
  assert.throws(() => check([reads[0], reads[1], townRead([0, -1, 4, 3], [between]), reads[3]]), /cover the settled viewport/);
  // An east request repeated on the way back cannot qualify the restoration.
  const unchanged = { ...observation, [townCheckpoints]: observation[townCheckpoints].map((c, i) =>
    i === 2 ? { ...c, viewport: [2, 0, 4, 2] } : c) };
  assert.throws(() => verifyReads(config, [...reads.slice(0, 3), reads[1]], unchanged), /move with the pan/);
});

test("towns pan rejects borrowed IDs, omitted visible towns and malformed or misplaced polygons", () => {
  const { config, reads, observation, east, a, b, between } = townFixture();
  function withEast(polygons) {
    verifyReads(config, [reads[0], reads[1], townRead(east, polygons), reads[3]], observation);
  }
  assert.throws(() => withEast([[a[0], b[1]]]), /Rendered towns/);
  assert.throws(() => withEast([b, ["EXTRA", b[1]]]), /Rendered towns/);
  assert.throws(() => withEast([["B", between[1]]]), /Rendered towns/);
  assert.throws(() => withEast([b, a]), /outside the requested area/);
  for (const ring of [[], b[1].slice(0, 3), b[1].slice(0, 4), [b[1][0], { x: NaN, y: 0 }, ...b[1].slice(2)]]) {
    assert.throws(() => withEast([["B", ring, true]]), /closed polygon rings/);
  }
});
