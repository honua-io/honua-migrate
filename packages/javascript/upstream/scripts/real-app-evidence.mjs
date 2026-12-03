import assert from "node:assert/strict";
import { fromBinary } from "@bufbuild/protobuf";

const schemas = await import(new URL("./gen/geospatial/v1/feature_service_pb.js", import.meta.resolve("@honua/sdk")));
const { SpatialRelationship } = await import(new URL("./gen/geospatial/v1/common_pb.js", import.meta.resolve("@honua/sdk")));
export const rpcPath = "/" + schemas.FeatureService.typeName + "/QueryFeatures";
// Request checkpoints are local evidence. Only the rendered IDs belong in the behavior digest.
export const townCheckpoints = Symbol("town viewport checkpoints");
const citySource = "https://maps.lacity.org/lahub/rest/services/Boundaries/MapServer/7";
const heritageSource = "https://www.portlandmaps.com/arcgis/rest/services/Public/Parks_Misc/MapServer/21";
const venueSource = "https://services1.arcgis.com/tp9wqSVX1AitKgjd/arcgis/rest/services/LA2028Venues/FeatureServer/0";

export function routeKind(raw, app, config) {
  const u = new URL(raw);
  if (["blob:", "data:"].includes(u.protocol)) return "inline";
  if (u.origin === app) return "app";
  if (config.phase === "baseline") return "upstream";
  const target = new URL(config.target);
  if (u.origin === target.origin && (u.pathname + "/").startsWith(target.pathname.replace(/\/$/, "") + "/")) {
    if (config.delivery && config.delivery !== "feature-service") return "blocked";
    if (config.phase === "honua-native") {
      const relative = u.pathname.slice(target.pathname.replace(/\/$/, "").length);
      if (!/^\/(?:[\w]+\.)+[A-Za-z]\w*Service\/[A-Z]\w*$/.test(relative)) return "blocked";
    }
    return "target";
  }
  if (config.sample === "heritage-chart") {
    if (u.origin === "https://cdnjs.cloudflare.com" && u.pathname === "/ajax/libs/Chart.js/2.9.4/Chart.min.js") return "assets";
    if (u.origin === "https://unpkg.com" && /^\/leaflet@1\.7\.1\/dist\/(?:leaflet\.(?:js|css)|images\/marker-(?:icon(?:-2x)?|shadow)\.png)$/.test(u.pathname)) return "assets";
  }
  if (config.sample === "towns-pan") {
    if (u.origin === "https://unpkg.com" && /^\/leaflet@1\.0\.2\/dist\/(?:leaflet-src\.js|leaflet\.css)$/.test(u.pathname)) return "assets";
    if (["https://server.arcgisonline.com", "https://services.arcgisonline.com"].includes(u.origin) &&
        /^\/ArcGIS\/rest\/services\/Canvas\/World_Light_Gray_(?:Base|Reference)\/MapServer\/tile\/\d+\/\d+\/\d+$/i.test(u.pathname)) return "basemap";
  }
  // These exact static asset routes may be read by the original component UI.
  if (config.phase === "honua-compat" && u.origin === "https://js.arcgis.com" && /^\/5\.\d+\//.test(u.pathname)) return "sdk";
  if (u.origin === "https://js.arcgis.com" && /^\/calcite-components\/\d+\.\d+\.\d+\/assets\/(?:icon\/[\w-]+|[\w-]+\/t9n\/messages\.[\w-]+)\.json$/.test(u.pathname)) return "assets";
  if (u.origin === "https://js.arcgis.com" && /^\/(?:calcite-components\/[\w.-]+\/dist\/calcite\/assets\/|[\d.]+\/@arcgis\/core\/assets\/esri\/themes\/)/.test(u.pathname)) return "assets";
  if (u.origin === "https://services.arcgisonline.com" && /^\/ArcGIS\/rest\/services\/World_Topo_Map\/MapServer\/tile\/\d+\/\d+\/\d+$/i.test(u.pathname)) return "basemap";
  return "blocked";
}

function frameParts(buf) {
  const frames = [];
  let i = 0;
  while (i < buf.length) {
    assert(i + 5 <= buf.length, "truncated gRPC-Web header");
    const end = i + 5 + buf.readUInt32BE(i + 1);
    assert(end <= buf.length, "truncated gRPC-Web data");
    frames.push({ flag: buf[i], body: buf.subarray(i + 5, end) });
    i = end;
  }
  return frames;
}

function attributeValue({ value }) {
  if (value.case === "nullValue" || value.case === undefined) return null;
  if (typeof value.value === "bigint") {
    const number = Number(value.value);
    return Number.isSafeInteger(number) ? number : value.value.toString();
  }
  return value.value;
}

function polygonBounds(feature) {
  const shape = feature.geometry?.shape;
  const polygons = shape?.case === "polygon" ? [shape.value] : shape?.case === "multiPolygon" ? shape.value.polygons : [];
  if (!polygons.length) return;
  let west = Infinity, south = Infinity, east = -Infinity, north = -Infinity;
  for (const { rings } of polygons) {
    if (!rings.length) return;
    for (const { coords } of rings) {
      if (coords.length < 4 || coords[0].x !== coords.at(-1).x || coords[0].y !== coords.at(-1).y) return;
      for (const { x, y } of coords) {
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        west = Math.min(west, x); south = Math.min(south, y);
        east = Math.max(east, x); north = Math.max(north, y);
      }
    }
  }
  return [west, south, east, north];
}

function rectangleBounds({ rings }) {
  const coords = rings[0]?.coords;
  if (rings.length !== 1 || coords.length !== 5) return;
  if (coords[0].x !== coords[4].x || coords[0].y !== coords[4].y) return;
  const corners = new Set();
  for (let i = 0; i < 4; i++) {
    const { x, y } = coords[i], next = coords[i + 1];
    if (!Number.isFinite(x) || !Number.isFinite(y) || Math.abs(x) > 180 || Math.abs(y) > 90) return;
    if ((x === next.x) === (y === next.y)) return;
    corners.add(x + "," + y);
  }
  if (corners.size !== 4) return;
  const xs = coords.map(c => c.x), ys = coords.map(c => c.y);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

export function decodeQuery(request, response, status) {
  const sent = frameParts(request);
  const received = frameParts(response);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].flag, 0);
  assert.equal(received[0]?.flag, 0);
  if (received.length === 2) {
    assert.equal(received[1].flag, 128);
    const codes = [...received[1].body.toString().matchAll(/^grpc-status:\s*(\d+)\s*$/gmi)];
    assert.equal(codes.length, 1);
    assert.equal(codes[0][1], "0");
  } else {
    assert.equal(received.length, 1);
    assert.equal(status, "0");
  }
  if (status != null) assert.equal(status, "0");
  const q = fromBinary(schemas.QueryFeaturesRequestSchema, sent[0].body);
  const answer = fromBinary(schemas.QueryFeaturesResponseSchema, received[0].body);
  const filter = q.spatialFilter;
  const geographic = filter?.geometry?.shape.case === "polygon" && filter.spatialReference?.wkid === 4326;
  const extent = geographic && filter.spatialRelationship === SpatialRelationship.INTERSECTS
    ? rectangleBounds(filter.geometry.shape.value) : undefined;
  const bounds = answer.features.map(polygonBounds);
  return {
    serviceId: q.serviceId, layerId: q.layerId, where: q.where,
    ...(geographic ? { geographicPolygonFilter: true } : {}),
    ...(extent ? { filterBounds: extent, polygonBounds: bounds } : {}),
    count: q.returnCountOnly ? Number(answer.count) : undefined,
    geometryCount: bounds.filter(Boolean).length,
    pointCoordinates: answer.features.map(f => {
      const shape = f.geometry?.shape;
      return shape?.case === "point" ? [shape.value.x, shape.value.y] : null;
    }),
    features: answer.features.map(f => ({
      ...(answer.objectIdFieldName && f.id !== 0n ? { [answer.objectIdFieldName]: String(f.id) } : {}),
      ...Object.fromEntries(Object.entries(f.attributes).map(([k, v]) => [k, attributeValue(v)])),
    })),
    data: answer.features.length > 0 || (q.returnCountOnly && answer.count > 0n) || (q.returnIdsOnly && answer.objectIds.length > 0),
  };
}

const renewable = new Set(["hydro", "solar", "wind", "biomass", "geothermal", "wave", "tidal", "cogeneration", "storage"]);
const nonRenewable = new Set(["coal", "oil", "gas", "nuclear", "petcoke", "other", "waste"]);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function dashboardMatch(groups, observation) {
  if (!groups.length) return false;
  let total = 0, clean = 0, conventional = 0, solar = 0;
  for (const { fuel1, n } of groups) {
    if (!Number.isSafeInteger(n) || n <= 0) return false;
    const fuel = String(fuel1 || "other").toLowerCase().replaceAll(" ", "");
    total += n;
    if (renewable.has(fuel)) clean += n;
    if (nonRenewable.has(fuel)) conventional += n;
    if (fuel === "solar") solar += n;
  }
  const all = [String(total), Math.round(100 * clean / total) + "%", Math.round(100 * conventional / total) + "%"];
  return solar > 0 && same(all, observation.all) && same(all, observation.restored) &&
    same([String(solar), "100%", "0%"], observation.solar);
}

// Single inclusive HTTP byte range, including open-ended and suffix requests.
export function byteRange(header, size) {
  if (!header) return undefined;
  const match = /^bytes=(\d*)-(\d*)$/.exec(header);
  if (!match || (!match[1] && !match[2]) || size === 0) return null;
  const start = match[1] ? Number(match[1]) : Math.max(0, size - Number(match[2]));
  const end = match[1] && match[2] ? Math.min(Number(match[2]), size - 1) : size - 1;
  if (!Number.isSafeInteger(start) || start > end) return null;
  return { start, end };
}

export function snapshotRead(asset, range, status, headers) {
  const requested = byteRange(range, asset.size);
  if (requested === null) return null;
  const { start, end } = requested || { start: 0, end: asset.size - 1 };
  const length = end - start + 1;
  if (!length || Number(headers["content-length"]) !== length) return null;
  if (status !== (requested ? 206 : 200)) return null;
  if (requested && headers["content-range"] !== `bytes ${start}-${end}/${asset.size}`) return null;
  return { path: asset.path, start, end, partial: length < asset.size };
}

export function verifySnapshots(config, reads, observation) {
  const kinds = config.delivery === "cog" ? ["cog"] : ["pmtiles", "geoparquet"];
  for (const kind of kinds) {
    const asset = config.snapshots[kind];
    const loaded = reads.filter(r => r.path === asset.path);
    if (kind === "geoparquet") {
      assert(loaded.length > 0 && dashboardMatch(asset.fuelCounts, observation),
        "Displayed plant metrics must match the GeoParquet read by the app");
    } else {
      const offsets = new Set(loaded.filter(r => r.partial).map(r => r.start));
      assert(offsets.size >= 2, "Expected multiple distinct byte ranges for " + kind);
      if (kind === "pmtiles") assert(loaded.some(r => r.partial && r.start <= asset.tileEnd && r.end >= asset.tileStart),
        "No browser range read the PMTiles tile data section");
      if (kind === "cog") assert(Math.abs(asset.temperature - observation.temperature) <= 0.01,
        "Displayed temperature differs from the independently decoded COG pixel");
    }
  }
}

const boundsEpsilon = 1e-8; // The SDK normalizes longitude before encoding the rectangle.
const sameBounds = (a, b) => a.every((value, i) => Math.abs(value - b[i]) <= boundsEpsilon);
const intersects = (a, b) => a[0] <= b[2] && a[1] <= b[3] && a[2] >= b[0] && a[3] >= b[1];

function verifyTownReads(binding, reads, observation) {
  const checkpoints = observation[townCheckpoints];
  assert.equal(checkpoints?.length, 3, "Each town observation needs a request checkpoint");
  let start = 0, previousExtent;
  for (const [i, phase] of ["initial", "east", "restored"].entries()) {
    const { readEnd, viewport, buffered } = checkpoints[i];
    assert(Number.isInteger(readEnd) && start < readEnd && readEnd <= reads.length,
      "Each town observation needs a new target request");
    const phaseReads = reads.slice(start, readEnd);
    const extent = phaseReads.at(-1).filterBounds;
    assert(extent, "Town request needs a geographic rectangle and the intersects relationship");
    const visible = new Set();
    for (const read of phaseReads) {
      assert(binding && read.serviceId === binding.serviceId && read.layerId === binding.layerId);
      assert(read.filterBounds && buffered.some(area => sameBounds(area, read.filterBounds)),
        "Town request must intersect the actual buffered viewport for this pan");
      assert.equal(read.geometryCount, read.features.length, "Town response needs closed polygon rings");
      for (const [j, feature] of read.features.entries()) {
        const bounds = read.polygonBounds[j];
        assert(intersects(bounds, read.filterBounds), "Returned town polygon lies outside the requested area");
        const id = Object.entries(feature).find(([k]) => k.toUpperCase() === "GEOID10")?.[1];
        assert(id != null, "Town response lacks a polygon ID");
        if (sameBounds(read.filterBounds, extent) && intersects(bounds, viewport)) visible.add(String(id));
      }
    }
    assert(extent[0] <= viewport[0] + boundsEpsilon && extent[1] <= viewport[1] + boundsEpsilon &&
      extent[2] >= viewport[2] - boundsEpsilon && extent[3] >= viewport[3] - boundsEpsilon,
      "Final town request must cover the settled viewport");
    if (i) assert(i === 1 ? extent[0] > previousExtent[0] + boundsEpsilon : extent[0] < previousExtent[0] - boundsEpsilon,
      "Town request viewport must move with the pan");
    assert.deepEqual([...visible].sort(), observation[phase], "Rendered towns must match this viewport's polygon response");
    previousExtent = extent;
    start = readEnd;
  }
  assert.equal(start, reads.length, "Unexpected town requests after the last observation");
}

export function verifyReads(config, reads, observation) {
  const bindings = Object.entries(config.bindings);
  const expected = config.expectedLayers || [];
  const primary = reads.filter(r => expected.some(source => {
    const b = config.bindings[source];
    return b && r.serviceId === b.serviceId && r.layerId === b.layerId && r.data;
  }));
  let productive = 0;
  let boundaryMatch = false;
  let venueMatch = false;
  for (const read of reads) {
    const sources = bindings.filter(([, b]) => b.serviceId === read.serviceId && b.layerId === read.layerId);
    assert(sources.length > 0, "Read from an unverified target layer");
    if (!read.data) continue;
    productive++;
    if (sources.some(([source]) => source === citySource)) {
      if (config.sample === "city-count") boundaryMatch ||= read.count === observation.count;
      if (config.sample === "finder-boundary") boundaryMatch ||= read.features.some(feature => {
        const f = Object.fromEntries(Object.entries(feature).map(([k, v]) => [k.toLowerCase(), v]));
        return f.city && f.objectid != null && observation.venue === "Boundary " + f.city &&
          observation.sports === "Object ID " + f.objectid && observation.cluster === f.city;
      });
    }
    if (sources.some(([source]) => source === venueSource) && config.sample === "finder") {
      venueMatch ||= read.features.some(f => f.Venue === observation.venue && f.Sports === observation.sports && f.Cluster === observation.cluster);
    }
  }
  if (config.sample === "city-count" && config.phase === "honua-native") {
    assert.equal(reads.length, 1, "Expected one count query");
    assert.equal(reads[0].where, "1=1");
  }
  if (config.sample === "city-filter") {
    const binding = config.bindings[citySource];
    assert.equal(reads.length, 3, "Expected exactly three filter requests");
    const counts = reads.filter(r => binding && r.serviceId === binding.serviceId &&
      r.layerId === binding.layerId && r.count !== undefined);
    assert.deepEqual(counts.map(r => [r.where, r.count]), [
      ["1=1", observation.count], ["1=0", observation.counts[0]], ["1=1", observation.counts[1]],
    ], "Each filter selection must issue the corresponding count query");
  }
  if (config.sample === "heritage-chart") {
    const binding = config.bindings[heritageSource];
    const tuples = new Map();
    for (const read of reads) {
      assert(binding && read.serviceId === binding.serviceId && read.layerId === binding.layerId);
      for (const feature of read.features) {
        const attrs = Object.fromEntries(Object.entries(feature).map(([k, v]) => [k.toLowerCase(), v]));
        assert(attrs.objectid != null);
        const id = Number(attrs.objectid);
        assert(Number.isSafeInteger(id));
        tuples.set(id, [attrs.diameter ?? null, attrs.height ?? null]);
      }
    }
    assert(observation.initial.length > 1 && tuples.has(observation.highlighted));
    for (const [id, x, y] of observation.initial) assert.deepEqual(tuples.get(id), [x, y]);
  }
  if (config.sample === "towns-pan") {
    const binding = config.bindings["https://services1.arcgis.com/5rblLCKLgS4Td60j/arcgis/rest/services/CTtowns/FeatureServer/0"];
    verifyTownReads(binding, reads, observation);
  }
  if (config.sample === "dashboard") {
    assert(primary.some(r => r.features.every(f => Object.hasOwn(f, "fuel1")) && dashboardMatch(r.features.map(f => ({ fuel1: f.fuel1, n: 1 })), observation)), "Plant responses disagree with the dashboard metrics");
  }
  if (config.sample === "featurelayer-query") {
    assert(primary.some(r => r.count === observation.total), "Displayed county count differs from the published layer");
    for (const page of [observation.first, observation.second]) {
      assert(primary.some(r => same(r.features.map(f => [f.NAME, "median income: " + f.MEDHINC_CY]), page)),
        "County page differs from the ordered target response");
    }
  }
  if (config.sample === "query-related-features") {
    assert(primary.some(r => r.kind === "related" &&
      same(r.features.map(f => [String(f.NAME), String(f.SUM_POPULATION)]), observation.records)),
      "No relationship response matches the displayed cities and populations");
  }
  assert(productive > 0, "No successful target query returned data");
  if (["city-count", "finder-boundary"].includes(config.sample)) assert(boundaryMatch, "Displayed boundary lacks a matching target response");
  if (config.sample === "finder") assert(venueMatch, "Venue in the detail panel lacks a matching published feature");
}
