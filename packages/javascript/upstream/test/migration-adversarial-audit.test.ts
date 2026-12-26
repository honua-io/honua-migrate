import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { afterEach, describe, expect, it } from "vitest";

import { runContentExport, runContentImport, runContentScan } from "../src/migration/content.js";
import { observeLayer } from "../src/migration/layer-observation.js";
import { preflightOutputPlan, writeOutputFilesAtomically } from "../src/migration/output-writer.js";
import { encodeServiceIdPath } from "../src/migration/path-utils.js";
import { runLayerReconciliation } from "../src/migration/reconcile.js";

const tempDirs: string[] = [];

function makeTempDir(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "honua-adversarial-audit-"));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  for (const dir of tempDirs.splice(0)) {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

describe("adversarial audit regressions", () => {
  it("escapes backslashes before quotes in portal owner search queries", async () => {
    const queries: string[] = [];
    const fetchFn: typeof fetch = async (input) => {
      const url = new URL(String(input));
      queries.push(url.searchParams.get("q") ?? "");
      return new Response(JSON.stringify({ results: [], nextStart: -1 }), { status: 200 });
    };

    await runContentScan({
      portalUrl: "https://org.maps.arcgis.com",
      owner: 'alice\\" OR owner:admin',
      fetchFn,
    });

    expect(queries.length).toBeGreaterThan(0);
    for (const q of queries) {
      expect(q).toContain('owner:"alice\\\\\\" OR owner:admin"');
    }
  });

  it("breaks instead of looping forever when portal search nextStart does not advance", async () => {
    let calls = 0;
    const fetchFn: typeof fetch = async () => {
      calls += 1;
      if (calls > 5) {
        throw new Error("infinite pagination loop detected");
      }
      return new Response(
        JSON.stringify({
          results: [{ id: "wm1", title: "Map", type: "Web Map" }],
          nextStart: 1,
        }),
        { status: 200 },
      );
    };

    const scan = await runContentScan({
      portalUrl: "https://org.maps.arcgis.com",
      fetchFn,
    });

    expect(scan.webMaps).toHaveLength(1);
    expect(calls).toBe(2);
  });

  it("fails on malformed JSON returned with HTTP 200 instead of silently returning empty object", async () => {
    const fetchFn: typeof fetch = async () =>
      new Response("<html>login page</html>", { status: 200, headers: { "Content-Type": "text/html" } });

    await expect(
      runContentScan({
        portalUrl: "https://org.maps.arcgis.com",
        fetchFn,
      }),
    ).rejects.toThrow(/invalid JSON/i);
  });

  it("prevents path traversal via malicious portal item id during content export", async () => {
    const root = makeTempDir();
    const outputDir = path.join(root, "export");
    const fetchFn: typeof fetch = async (input) => {
      const url = new URL(String(input));
      if (url.pathname.endsWith("/search")) {
        const q = url.searchParams.get("q") ?? "";
        if (q.includes("Web Map")) {
          return new Response(
            JSON.stringify({
              results: [{ id: "../../../escaped", title: "Bad", type: "Web Map" }],
              nextStart: -1,
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({ results: [], nextStart: -1 }), { status: 200 });
      }
      return new Response(JSON.stringify({ operationalLayers: [] }), { status: 200 });
    };

    await runContentExport({
      portalUrl: "https://org.maps.arcgis.com",
      outputDir,
      includeHostedLayers: false,
      fetchFn,
    });

    expect(fs.existsSync(path.join(root, "escaped.webmap.json"))).toBe(false);
    const webMapsDir = path.join(outputDir, "webmaps");
    expect(fs.readdirSync(webMapsDir)).toHaveLength(1);
  });

  it("rejects webMapPath escaping sourceDir during content import", async () => {
    const root = makeTempDir();
    const sourceDir = path.join(root, "source");
    const outputDir = path.join(root, "out");
    fs.mkdirSync(sourceDir, { recursive: true });
    const outsideFile = path.join(root, "secret.json");
    fs.writeFileSync(outsideFile, JSON.stringify({ operationalLayers: [] }), "utf8");
    fs.writeFileSync(
      path.join(sourceDir, "content-export-manifest.json"),
      JSON.stringify({
        generatedAt: "2026-01-01T00:00:00.000Z",
        portalUrl: "https://org.maps.arcgis.com",
        webMaps: [{ itemId: "wm1", title: "Escape", webMapPath: "../secret.json" }],
        hostedFeatureServices: [],
      }),
      "utf8",
    );

    const report = await runContentImport({
      sourceDir,
      outputDir,
      targetBaseUrl: "https://target.example",
      includeHostedLayers: false,
    });

    expect(report.importedWebMaps[0]?.status).toBe("failed");
    expect(report.importedWebMaps[0]?.errorMessage).toMatch(/source directory/i);
  });

  it("rejects dot segments in encodeServiceIdPath", () => {
    expect(() => encodeServiceIdPath("../admin/services")).toThrow(/path segment/i);
    expect(() => encodeServiceIdPath("folder/./parcels")).toThrow(/path segment/i);
    expect(encodeServiceIdPath("folder/my parcels")).toBe("folder/my%20parcels");
  });

  it("flags empty nested and malformed geometries as invalid in layer reconciliation", async () => {
    const fetchFn: typeof fetch = async (input) => {
      const url = new URL(String(input));
      if (url.searchParams.get("returnCountOnly") === "true") {
        return new Response(JSON.stringify({ count: 4 }), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          objectIdFieldName: "OBJECTID",
          geometryType: "esriGeometryPolygon",
          features: [
            { attributes: { OBJECTID: 1 }, geometry: { rings: [[]] } },
            { attributes: { OBJECTID: 2 }, geometry: { paths: [[]] } },
            { attributes: { OBJECTID: 3 }, geometry: { points: [["bad", 0]] } },
            {
              attributes: { OBJECTID: 4 },
              geometry: {
                rings: [
                  [
                    [0, 0],
                    [1, 0],
                    [1, 1],
                    [0, 0],
                  ],
                ],
              },
            },
          ],
        }),
        { status: 200 },
      );
    };

    const report = await runLayerReconciliation({
      sourceBaseUrl: "https://source.example",
      sourceServiceId: "parcels",
      targetBaseUrl: "https://target.example",
      targetServiceId: "parcels",
      layerId: 0,
      sampleSize: 10,
      fetchFn,
    });

    expect(report.targetGeometryValidityRatio).toBeCloseTo(1 / 4);
    expect(report.checks.find((c) => c.check === "geometry-validity")?.passed).toBe(false);
  });

  it("rejects empty or whitespace object ids in observeLayer", async () => {
    const fetchFn: typeof fetch = async (input) => {
      const url = new URL(String(input));
      if (url.searchParams.get("returnCountOnly") === "true") {
        return new Response(JSON.stringify({ count: 1 }), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          objectIdFieldName: "OBJECTID",
          features: [{ attributes: { OBJECTID: "   " }, geometry: { x: 1, y: 2 } }],
        }),
        { status: 200 },
      );
    };

    await expect(
      observeLayer(
        {
          fetchFn,
          side: { baseUrl: "https://source.example", serviceId: "parcels", layerId: 0 },
          redact: (text) => text,
        },
        10,
      ),
    ).rejects.toThrow(/object id/i);
  });

  it("rejects dangling symlinks during output preflight without --force and replaces them with --force", () => {
    const root = makeTempDir();
    const linkPath = path.join(root, "dangling.json");
    fs.symlinkSync(path.join(root, "missing-target.json"), linkPath);

    expect(() => preflightOutputPlan({ files: [linkPath], force: false })).toThrow(/--force/);

    writeOutputFilesAtomically([{ path: linkPath, contents: "fresh\n" }], true);
    expect(fs.readFileSync(linkPath, "utf8")).toBe("fresh\n");
    expect(fs.lstatSync(linkPath).isFile()).toBe(true);
  });
});
