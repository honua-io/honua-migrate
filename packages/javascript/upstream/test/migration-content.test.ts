import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, describe, expect, it } from "vitest";

import { runContentExport, runContentImport, runContentReconcile, runContentScan } from "../src/migration/content.js";

const tempDirs: string[] = [];
const OUTER_RING_A = [
  [0, 4],
  [4, 4],
  [4, 0],
  [0, 0],
  [0, 4],
];
const HOLE_RING_A = [
  [1, 1],
  [3, 1],
  [3, 3],
  [1, 3],
  [1, 1],
];
const OUTER_RING_B = [
  [10, 4],
  [14, 4],
  [14, 0],
  [10, 0],
  [10, 4],
];
const GEOJSON_OUTER_RING_A = reverseRing(OUTER_RING_A);
const GEOJSON_HOLE_RING_A = reverseRing(HOLE_RING_A);
const GEOJSON_OUTER_RING_B = reverseRing(OUTER_RING_B);
const NONCANONICAL_HOLE_RING_A = reverseRing(HOLE_RING_A);

function makeTempDir(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "honua-migration-content-"));
  tempDirs.push(dir);
  return dir;
}

function reverseRing(ring: number[][]): number[][] {
  return [...ring].reverse();
}

afterEach(() => {
  for (const dir of tempDirs.splice(0)) {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

describe("migration content workflow", () => {
  it("scans and exports portal content", async () => {
    const root = makeTempDir();
    const outputDir = path.join(root, "export");
    const portalUrl = "https://org.maps.arcgis.com";

    const scanFetch = createPortalFetch(portalUrl);

    const scan = await runContentScan({
      portalUrl,
      fetchFn: scanFetch,
    });

    expect(scan.webMaps).toHaveLength(1);
    expect(scan.hostedFeatureServices).toHaveLength(1);

    const report = await runContentExport({
      portalUrl,
      outputDir,
      fetchFn: scanFetch,
      includeFeatures: true,
      layerQueryPageSize: 1,
    });

    expect(report.exportedWebMaps).toHaveLength(1);
    expect(report.exportedHostedFeatureServices).toHaveLength(1);
    expect(fs.existsSync(report.manifestPath)).toBe(true);

    const manifest = JSON.parse(fs.readFileSync(report.manifestPath, "utf8")) as {
      webMaps: Array<{ webMapPath: string }>;
      hostedFeatureServices: Array<{
        layers: Array<{ featureCount?: number; featureSetPath?: string; geoJsonPath?: string }>;
      }>;
    };

    expect(manifest.webMaps).toHaveLength(1);
    expect(manifest.hostedFeatureServices).toHaveLength(1);
    expect(manifest.hostedFeatureServices[0].layers).toHaveLength(1);

    const layer = manifest.hostedFeatureServices[0].layers[0];
    expect(layer.featureCount).toBe(3);
    expect(layer.featureSetPath).toBeDefined();
    expect(layer.geoJsonPath).toBeDefined();

    if (layer.featureSetPath) {
      expect(fs.existsSync(path.join(outputDir, layer.featureSetPath))).toBe(true);
    }
    if (layer.geoJsonPath) {
      const geoJsonFilePath = path.join(outputDir, layer.geoJsonPath);
      expect(fs.existsSync(geoJsonFilePath)).toBe(true);
      const geoJson = JSON.parse(fs.readFileSync(geoJsonFilePath, "utf8")) as {
        features: Array<{ geometry: unknown }>;
      };
      expect(geoJson.features[0]?.geometry).toEqual({
        type: "MultiPolygon",
        coordinates: [[GEOJSON_OUTER_RING_A, GEOJSON_HOLE_RING_A], [GEOJSON_OUTER_RING_B]],
      });
      expect(geoJson.features[1]?.geometry).toEqual({
        type: "Polygon",
        coordinates: [GEOJSON_OUTER_RING_A, GEOJSON_HOLE_RING_A],
      });
      expect(geoJson.features[2]?.geometry).toEqual({
        type: "Polygon",
        coordinates: [GEOJSON_OUTER_RING_A, GEOJSON_HOLE_RING_A],
      });
    }
  });

  it("keeps the last complete generation when a retry receives repeated object IDs", async () => {
    const outputDir = makeTempDir();
    const portalUrl = "https://org.maps.arcgis.com";
    const original = createPortalFetch(portalUrl);
    const before = await runContentExport({ portalUrl, outputDir, fetchFn: original });
    const bytes = fs.readFileSync(before.manifestPath);
    const generationFiles = fs.readdirSync(outputDir);
    let pages = 0;
    const fetchFn: typeof fetch = (input, init) => {
      const url = new URL(String(input));
      if (url.searchParams.has("objectIds")) {
        pages++;
        url.searchParams.set("objectIds", "1");
      }
      return original(url, init);
    };
    await expect(runContentExport({ portalUrl, outputDir, fetchFn, layerQueryPageSize: 1 })).rejects.toThrow(
      "unexpected or repeated",
    );
    expect(pages).toBe(2);
    expect(fs.readFileSync(before.manifestPath)).toEqual(bytes);
    expect(fs.readdirSync(outputDir)).toEqual(generationFiles);
  });

  it("stops before reading features if the ID inventory is incomplete", async () => {
    const portalUrl = "https://org.maps.arcgis.com";
    const original = createPortalFetch(portalUrl);
    let pages = 0;
    const fetchFn: typeof fetch = async (input, init) => {
      const url = new URL(String(input));
      if (url.searchParams.has("objectIds")) pages++;
      if (url.searchParams.has("returnCountOnly")) return jsonResponse({ count: 4 });
      return original(input, init);
    };
    await expect(runContentExport({ portalUrl, outputDir: makeTempDir(), fetchFn })).rejects.toThrow(
      "inventory disagree",
    );
    expect(pages).toBe(0);
  });

  it.each([
    ["projected", { spatialReference: { wkid: 3857 } }, { rings: [OUTER_RING_A] }],
    ["Z", { hasZ: true }, { rings: [OUTER_RING_A] }],
    ["undeclared extra ordinates", {}, { rings: [OUTER_RING_A.map(([x, y]) => [x, y, 12])] }],
    ["curves", {}, { curveRings: [OUTER_RING_A] }],
  ])(
    "preserves %s geometries in the feature set and withholds the GeoJSON derivative",
    async (_name, page, geometry) => {
      const portalUrl = "https://org.maps.arcgis.com";
      const outputDir = makeTempDir();
      const original = createPortalFetch(portalUrl);
      const fetchFn: typeof fetch = async (input, init) => {
        const url = new URL(String(input));
        if (!url.searchParams.has("objectIds")) return original(input, init);
        expect(url.searchParams.get("outSR")).toBe("4326");
        return jsonResponse({
          spatialReference: { wkid: 4326 },
          ...(page as object),
          features: [{ attributes: { OBJECTID: 1 }, geometry }],
        });
      };
      const result = await runContentExport({ portalUrl, outputDir, fetchFn, maxFeaturesPerLayer: 1 });
      const layer = result.exportedHostedFeatureServices[0].layers[0];
      expect(layer).toMatchObject({ featureCount: 1, sourceFeatureCount: 3 });
      expect(layer.geoJsonPath).toBeUndefined();
      const set = JSON.parse(fs.readFileSync(path.join(outputDir, layer.featureSetPath ?? ""), "utf8"));
      expect(set.features[0].geometry).toEqual(geometry);
    },
  );

  it.each([
    [0, 4, 7, 1],
    [0, 4, 4, 1],
    [0, 0.00002, 0.00003, 0.00001],
  ])("retains distinct islands at scale %s,%s,%s,%s", async (origin, size, offset, small) => {
    const square = (lo: number, n: number) => [
      [lo, lo],
      [lo, lo + n],
      [lo + n, lo + n],
      [lo + n, lo],
      [lo, lo],
    ];
    const rings = [square(origin, size), square(offset, small)];
    const portalUrl = "https://org.maps.arcgis.com";
    const outputDir = makeTempDir();
    const original = createPortalFetch(portalUrl);
    const fetchFn: typeof fetch = async (input, init) =>
      new URL(String(input)).searchParams.has("objectIds")
        ? jsonResponse({
            spatialReference: { wkid: 4326 },
            features: [{ attributes: { OBJECTID: 1 }, geometry: { rings } }],
          })
        : original(input, init);
    const result = await runContentExport({ portalUrl, outputDir, fetchFn, maxFeaturesPerLayer: 1 });
    const geoJsonPath = result.exportedHostedFeatureServices[0].layers[0].geoJsonPath;
    const data = JSON.parse(fs.readFileSync(path.join(outputDir, geoJsonPath ?? ""), "utf8"));
    expect(data.features[0].geometry).toEqual({
      type: "MultiPolygon",
      coordinates: rings.map((ring) => [reverseRing(ring)]),
    });
  });

  it("imports exported content and reconciles reports", async () => {
    const root = makeTempDir();
    const sourceDir = path.join(root, "export");
    const portalUrl = "https://org.maps.arcgis.com";

    await runContentExport({
      portalUrl,
      outputDir: sourceDir,
      fetchFn: createPortalFetch(portalUrl),
      includeFeatures: true,
    });

    const importReport = await runContentImport({
      sourceDir,
      targetBaseUrl: "http://127.0.0.1:5050",
      adminApiKey: "demo-key",
      sourceUrlPrefix: "https://org.maps.arcgis.com",
      targetUrlPrefix: "https://honua.example.com",
      fetchFn: createImportFetch(),
      pollIntervalMs: 1,
      timeoutMs: 10_000,
    });

    expect(importReport.summary.hostedLayersCompleted).toBe(1);
    expect(importReport.summary.hostedLayersFailed).toBe(0);
    expect(importReport.summary.webMapsConverted).toBe(1);
    expect(importReport.summary.webMapsFailed).toBe(0);

    const reconcile = runContentReconcile({ sourceDir });
    expect(reconcile.summary.hostedLayersPassed).toBe(1);
    expect(reconcile.summary.hostedLayersFailed).toBe(0);
    expect(reconcile.summary.webMapsPassed).toBe(1);
    expect(reconcile.summary.webMapsManual).toBe(0);
    expect(reconcile.summary.webMapsFailed).toBe(0);

    const writeReport = (overrides: object) =>
      fs.writeFileSync(importReport.reportPath, JSON.stringify({ ...importReport, ...overrides }));
    const row = importReport.importedHostedLayers[0];
    writeReport({ importedHostedLayers: [{ ...row, job: { ...row.job, featuresProcessed: undefined } }] });
    expect(runContentReconcile({ sourceDir }).summary.hostedLayersManual).toBe(1);
    const missing = { importedHostedLayers: [], importedWebMaps: [] };
    writeReport(missing);
    expect(runContentReconcile({ sourceDir }).summary).toMatchObject({ hostedLayersFailed: 1, webMapsFailed: 1 });
    writeReport({ ...missing, selection: undefined });
    expect(runContentReconcile({ sourceDir }).summary).toMatchObject({ hostedLayersManual: 1, webMapsManual: 1 });
    writeReport({ ...missing, selection: { hostedLayers: false, webMaps: false } });
    expect(runContentReconcile({ sourceDir })).toMatchObject({ hostedLayers: [], webMaps: [] });
    writeReport({
      importedHostedLayers: [row, row],
      importedWebMaps: [{ ...importReport.importedWebMaps[0], itemId: "other" }],
    });
    expect(runContentReconcile({ sourceDir }).summary).toMatchObject({ hostedLayersFailed: 1, webMapsFailed: 2 });
  });

  it("omits remote bodies from migration content error messages", async () => {
    const portalUrl = "https://org.maps.arcgis.com";
    const token = "super-secret-token";
    const fetchFn: typeof fetch = (async () =>
      new Response(
        JSON.stringify({
          error: {
            code: 498,
            message: `token=${token} is invalid`,
          },
        }),
        {
          status: 500,
          headers: { "Content-Type": "application/json" },
        },
      )) as typeof fetch;

    await expect(
      runContentScan({
        portalUrl,
        token,
        fetchFn,
      }),
    ).rejects.toThrow("ArcGIS request failed with HTTP status 500.");

    await expect(
      runContentScan({
        portalUrl,
        token,
        fetchFn,
      }),
    ).rejects.not.toThrow(token);
  });
});

function createPortalFetch(portalUrl: string): typeof fetch {
  const normalizedPortal = portalUrl.replace(/\/+$/, "");

  return (async (input: RequestInfo | URL) => {
    const urlString = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(urlString);

    if (url.pathname.endsWith("/sharing/rest/search")) {
      const query = url.searchParams.get("q") ?? "";
      if (query.includes("Web Map")) {
        return jsonResponse({
          total: 1,
          start: 1,
          nextStart: -1,
          results: [
            {
              id: "wm-1",
              title: "City Map",
              type: "Web Map",
              owner: "owner-1",
            },
          ],
        });
      }
      if (query.includes("Hosted Service")) {
        return jsonResponse({
          total: 1,
          start: 1,
          nextStart: -1,
          results: [
            {
              id: "svc-1",
              title: "Parcels Service",
              type: "Feature Service",
              owner: "owner-1",
              url: `${normalizedPortal}/arcgis/rest/services/Parcels/FeatureServer`,
            },
          ],
        });
      }
    }

    if (url.pathname.endsWith("/sharing/rest/content/items/wm-1/data")) {
      return jsonResponse({
        version: "2.28",
        operationalLayers: [
          {
            id: "parcels",
            title: "Parcels",
            layerType: "ArcGISFeatureLayer",
            url: `${normalizedPortal}/arcgis/rest/services/Parcels/FeatureServer/0`,
            layerDefinition: {
              drawingInfo: {
                renderer: {
                  type: "simple",
                  symbol: {
                    type: "esriSFS",
                    color: [120, 160, 210, 255],
                  },
                },
              },
            },
          },
        ],
      });
    }

    if (url.pathname.endsWith("/arcgis/rest/services/Parcels/FeatureServer")) {
      return jsonResponse({
        layers: [{ id: 0, name: "Parcels" }],
      });
    }

    if (url.pathname.endsWith("/arcgis/rest/services/Parcels/FeatureServer/0")) {
      return jsonResponse({
        id: 0,
        name: "Parcels",
        geometryType: "esriGeometryPolygon",
      });
    }

    if (url.pathname.endsWith("/arcgis/rest/services/Parcels/FeatureServer/0/query")) {
      if (url.searchParams.has("returnCountOnly")) return jsonResponse({ count: 3 });
      if (url.searchParams.has("returnIdsOnly"))
        return jsonResponse({ objectIdFieldName: "OBJECTID", objectIds: [1, 2, 3] });
      const requestedIds = url.searchParams.get("objectIds")?.split(",").map(Number) ?? [];
      return jsonResponse({
        spatialReference: { wkid: 4326 },
        geometryType: "esriGeometryPolygon",
        features: [
          {
            attributes: { OBJECTID: 1, NAME: "Multipart" },
            geometry: {
              rings: [OUTER_RING_A, HOLE_RING_A, OUTER_RING_B],
            },
          },
          {
            attributes: { OBJECTID: 2, NAME: "Hole first" },
            geometry: {
              rings: [HOLE_RING_A, OUTER_RING_A],
            },
          },
          {
            attributes: { OBJECTID: 3, NAME: "Noncanonical hole winding" },
            geometry: {
              rings: [OUTER_RING_A, NONCANONICAL_HOLE_RING_A],
            },
          },
        ].filter((row) => requestedIds.includes(row.attributes.OBJECTID)),
      });
    }

    return new Response(JSON.stringify({ error: { code: 404, message: `Unhandled URL: ${urlString}` } }), {
      status: 404,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
}

function createImportFetch(): typeof fetch {
  let pollCount = 0;

  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const urlString = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;

    if (urlString.endsWith("/api/v1/admin/import/geoservices/start")) {
      return jsonResponse(
        {
          jobId: "job-1",
          statusUrl: "jobs/job-1",
        },
        202,
      );
    }

    if (urlString.endsWith("/api/v1/admin/import/geoservices/jobs/job-1")) {
      pollCount += 1;
      if (pollCount === 1) {
        return jsonResponse({
          jobId: "job-1",
          status: 0,
          currentPhase: "Queued",
          featuresProcessed: 0,
        });
      }

      return jsonResponse({
        jobId: "job-1",
        status: "Completed",
        sourceServiceUrl: "https://org.maps.arcgis.com/arcgis/rest/services/Parcels/FeatureServer",
        sourceLayerId: 0,
        currentPhase: "Done",
        featuresProcessed: 3,
        estimatedTotalFeatures: 3,
      });
    }

    return new Response(JSON.stringify({ error: `Unhandled URL: ${urlString}`, method: init?.method }), {
      status: 404,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}
