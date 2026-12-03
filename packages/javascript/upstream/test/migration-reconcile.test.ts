import { describe, expect, it } from "vitest";

import { runLayerReconciliation, summarizeLayerReconciliation } from "../src/migration/reconcile.js";

describe("runLayerReconciliation", () => {
  const options = {
    sourceBaseUrl: "https://source.example",
    sourceServiceId: "folder/roads",
    targetBaseUrl: "https://target.example",
    targetServiceId: "roads",
    layerId: 7,
  };
  it.each(["{}", "{", '{"error":{"code":403}}', '{"features":[]}', '{"count":1,"features":[]}'])(
    "rejects incomplete or failed GeoServices reads (%s)",
    async (body) => {
      await expect(runLayerReconciliation({ ...options, fetchFn: async () => new Response(body) })).rejects.toThrow();
    },
  );
  it.each([{ paths: [[]] }, { rings: [[]] }, { points: [null] }])(
    "fails on empty nested geometry",
    async (geometry) => {
      const report = await runLayerReconciliation({
        sourceBaseUrl: "https://source.example",
        sourceServiceId: "source",
        targetBaseUrl: "https://target.example",
        targetServiceId: "dest",
        layerId: 4,
        fetchFn: createMockFetch({
          sourceCount: 1,
          targetCount: 1,
          sourceFeatures: [
            {
              geometry: {
                paths: [
                  [
                    [0, 0],
                    [1, 1],
                  ],
                ],
              },
              attributes: {},
            },
          ],
          targetFeatures: [{ geometry, attributes: {} }],
        }),
      });
      expect(report.passed).toBe(false);
      expect(report.targetGeometryValidityRatio).toBe(0);
    },
  );
  it("reads the published MapServer and the imported FeatureServer for an empty layer", async () => {
    const paths: string[] = [];
    const report = await runLayerReconciliation({
      ...options,
      sourceServiceType: "MapServer",
      fetchFn: async (input) => {
        paths.push(new URL(String(input)).pathname);
        return Response.json({
          count: 0,
          features: [],
          type: "Table",
          fields: [{ name: "FID", type: "esriFieldTypeOID" }],
        });
      },
    });
    expect(report.passed).toBe(true);
    expect(paths.filter((p) => p === "/rest/services/folder/roads/MapServer/7/query")).toHaveLength(2);
    expect(paths.filter((p) => p === "/rest/services/roads/FeatureServer/7/query")).toHaveLength(2);
  });
  it.each([
    { difference: "a different published field type", targetFields: [{ name: "value", type: "esriFieldTypeDate" }] },
    {
      difference: "a target-only published field",
      targetFields: [
        { name: "value", type: "esriFieldTypeDouble" },
        { name: "extra", type: "esriFieldTypeString" },
      ],
    },
  ])("rejects an empty target with $difference", async ({ targetFields }) => {
    const report = await runLayerReconciliation({
      ...options,
      verifyObjectIds: true,
      fetchFn: async (input) => {
        const source = new URL(String(input)).hostname === "source.example";
        return Response.json({
          count: 0,
          features: [],
          objectIdFieldName: "FID",
          objectIds: [],
          type: "Table",
          fields: source ? [{ name: "value", type: "esriFieldTypeDouble" }] : targetFields,
        });
      },
    });
    expect(report.checks).toContainEqual(expect.objectContaining({ check: "layer-schema", passed: false }));
    expect(report.passed).toBe(false);
  });
  it.each([
    {
      name: "different extent WKIDs",
      source: { extent: { spatialReference: { wkid: 4326 } } },
      target: { extent: { spatialReference: { wkid: 3857 } } },
      passed: false,
    },
    {
      name: "equivalent legacy and current WKIDs",
      source: { extent: { spatialReference: { wkid: 102100, latestWkid: 3857 } } },
      target: { spatialReference: { wkid: 3857 } },
      passed: true,
    },
    {
      name: "different vertical coordinate systems",
      source: { spatialReference: { wkid: 4326, vcsWkid: 5703 } },
      target: { spatialReference: { wkid: 4326, vcsWkid: 5714 } },
      passed: false,
    },
    {
      name: "different extent CRS despite matching layer CRS",
      source: { spatialReference: { wkid: 4326 }, extent: { spatialReference: { wkid: 3857 } } },
      target: { spatialReference: { wkid: 4326 } },
      passed: false,
    },
    {
      name: "custom WKT",
      source: { spatialReference: { wkid: 0, wkt: 'LOCAL_CS["Site"]' } },
      target: { spatialReference: { wkt: 'LOCAL_CS["Site"]' } },
      passed: true,
    },
    { name: "missing target CRS", source: { spatialReference: { wkid: 4326 } }, target: {}, passed: false },
    { name: "unknown CRS at both endpoints", source: {}, target: {}, passed: false },
  ])(
    "compares published coordinate systems for empty feature layers with $name",
    async ({ source, target, passed }) => {
      const report = await runLayerReconciliation({
        ...options,
        verifyObjectIds: true,
        fetchFn: async (input) => {
          const url = new URL(String(input));
          if (url.searchParams.has("returnCountOnly")) return Response.json({ count: 0 });
          if (url.searchParams.has("returnIdsOnly")) return Response.json({ objectIdFieldName: "FID", objectIds: [] });
          if (url.pathname.endsWith("/query")) return Response.json({ features: [] });
          return Response.json({
            type: "Feature Layer",
            geometryType: "esriGeometryPoint",
            fields: [{ name: "FID", type: "esriFieldTypeOID" }],
            ...(url.hostname === "source.example" ? source : target),
          });
        },
      });
      expect(report.checks).toContainEqual(expect.objectContaining({ check: "layer-schema", passed }));
      expect(report.passed).toBe(passed);
    },
  );
  it("compares feature-set spatial references for otherwise identical coordinates", async () => {
    const report = await runLayerReconciliation({
      ...options,
      fetchFn: async (input) =>
        Response.json({
          count: 1,
          features: [{ attributes: { FID: 1 }, geometry: { x: 30, y: 10 } }],
          spatialReference: { wkid: new URL(String(input)).hostname === "source.example" ? 4326 : 3857 },
        }),
    });
    expect(report.passed).toBe(false);
  });
  it.each([0, 1])("distinguishes elevations from measures with %i rows", async (count) => {
    for (const swapped of [false, true]) {
      const report = await runLayerReconciliation({
        ...options,
        verifyObjectIds: true,
        fetchFn: async (input) => {
          const url = new URL(String(input));
          const source = url.hostname === "source.example";
          const objectIds = count ? [1] : [];
          if (url.searchParams.has("returnIdsOnly")) return Response.json({ objectIdFieldName: "FID", objectIds });
          if (url.searchParams.has("returnCountOnly")) return Response.json({ count });
          const dimensions = source || !swapped ? { hasZ: true } : { hasZ: false, hasM: true };
          if (!url.pathname.endsWith("/query")) {
            return Response.json({
              type: "Feature Layer",
              geometryType: "esriGeometryPolyline",
              spatialReference: { wkid: 4326 },
              fields: [{ name: "FID", type: "esriFieldTypeOID" }],
              ...dimensions,
            });
          }
          const paths = [
            [
              [0, 0, 3],
              [1, 1, 4],
            ],
          ];
          // The source declares the layout once. The equivalent target can repeat it per geometry.
          const geometry = source || swapped ? { paths } : { paths, hasZ: true, hasM: false };
          return Response.json({
            ...(source || swapped ? dimensions : {}),
            features: count ? [{ attributes: { FID: 1 }, geometry }] : [],
          });
        },
      });
      expect(report.passed).toBe(!swapped);
    }
  });
  it.each(["z", "m"])("detects a changed %s when horizontal coordinates match", async (dimension) => {
    const report = await runLayerReconciliation({
      ...options,
      verifyObjectIds: true,
      fetchFn: async (input) => {
        const url = new URL(String(input));
        if (url.searchParams.has("returnIdsOnly")) return Response.json({ objectIdFieldName: "FID", objectIds: [1] });
        if (url.searchParams.has("returnCountOnly")) return Response.json({ count: 1 });
        const requested = url.searchParams.get(dimension === "z" ? "returnZ" : "returnM") === "true";
        const ordinate = url.hostname === "source.example" ? 5 : 6;
        const geometry = { x: 1, y: 2, ...(requested ? { [dimension]: ordinate } : {}) };
        return Response.json({ features: [{ attributes: { FID: 1 }, geometry }] });
      },
    });
    expect(report.checks).toContainEqual(expect.objectContaining({ check: "feature-values", passed: false }));
    expect(report.passed).toBe(false);
  });
  it("compares native curves including their control points and rejects a densified target", async () => {
    const nativePath = {
      curvePaths: [
        [
          [0, 0],
          {
            c: [
              [2, 0],
              [1, 1],
            ],
          },
        ],
      ],
    };
    const nativeRing = {
      curveRings: [
        [
          [0, 0],
          {
            b: [
              [2, 0],
              [0, 1],
              [2, 1],
            ],
          },
          { a: [[0, 0], [1, 0], 0, 1] },
        ],
      ],
    };
    const linear = {
      paths: [
        [
          [0, 0],
          [1, 1],
          [2, 0],
        ],
      ],
    };
    for (const [sourceGeometry, targetGeometry, shouldPass] of [
      [nativePath, nativePath, true],
      [nativeRing, nativeRing, true],
      [
        nativePath,
        {
          curvePaths: [
            [
              [0, 0],
              {
                c: [
                  [2, 0],
                  [1, 2],
                ],
              },
            ],
          ],
        },
        false,
      ],
      [nativePath, { curvePaths: [[[0, 0], { c: [[2, 0]] }]] }, false],
      [nativePath, linear, false],
    ] as const) {
      const report = await runLayerReconciliation({
        ...options,
        verifyObjectIds: true,
        fetchFn: async (input) => {
          const url = new URL(String(input));
          if (url.searchParams.has("returnIdsOnly")) return Response.json({ objectIdFieldName: "FID", objectIds: [1] });
          if (url.searchParams.has("returnCountOnly")) return Response.json({ count: 1 });
          const native = url.hostname === "source.example" ? sourceGeometry : targetGeometry;
          const geometry = url.searchParams.get("returnTrueCurves") === "true" ? native : linear;
          return Response.json({ features: [{ attributes: { FID: 1 }, geometry }] });
        },
      });
      expect(report.passed).toBe(shouldPass);
    }
  });

  it("checks the requested strict sample when the service caps each feature response", async () => {
    const report = await runLayerReconciliation({
      ...options,
      verifyObjectIds: true,
      sampleSize: 2,
      fetchFn: async (input) => {
        const url = new URL(String(input));
        const id = Number((url.searchParams.get("objectIds") ?? "1").split(",")[0]);
        return Response.json({
          count: 2,
          objectIds: [1, 2],
          objectIdFieldName: "FID",
          features: [
            {
              attributes: { FID: id, value: id === 2 && url.hostname === "target.example" ? 5 : 0 },
              geometry: { x: id, y: id },
            },
          ],
          exceededTransferLimit: !url.searchParams.has("returnIdsOnly"),
        });
      },
    });
    expect(report.comparedFeatureCount).toBe(2);
    expect(report.passed).toBe(false);
  });
  it("rejects changed attributes or geometry even with equal counts and IDs", async () => {
    const row = { attributes: { OID: 3, NAME: "East" }, geometry: { x: 1, y: 2 } };
    for (const changed of [
      { ...row, attributes: { ...row.attributes, NAME: "West" } },
      { ...row, geometry: { x: 100, y: 2 } },
    ]) {
      const report = await runLayerReconciliation({
        ...options,
        fetchFn: createMockFetch({ sourceCount: 1, targetCount: 1, sourceFeatures: [row], targetFeatures: [changed] }),
      });
      expect(report.checks).toContainEqual(expect.objectContaining({ check: "feature-values", passed: false }));
      expect(report.passed).toBe(false);
    }
  });
  it("compares complete ID inventories and fetches the matching mapped target sample", async () => {
    const row = (id: number) => ({ attributes: { FID: id }, geometry: { x: id, y: 2 } });
    const urls: URL[] = [];
    for (const changed of [false, true]) {
      const report = await runLayerReconciliation({
        ...options,
        targetLayerId: 2,
        sourceServiceType: "MapServer",
        sampleSize: 1,
        verifyObjectIds: true,
        fetchFn: async (input) => {
          const url = new URL(String(input));
          urls.push(url);
          const source = url.hostname === "source.example";
          if (url.searchParams.has("returnIdsOnly"))
            return Response.json({ objectIdFieldName: "FID", objectIds: source ? [3, 9] : [changed ? 10 : 9, 3] });
          if (url.searchParams.has("returnCountOnly")) return Response.json({ count: 2 });
          return Response.json({ features: [row(source || url.searchParams.get("objectIds") === "3" ? 3 : 9)] });
        },
      });
      expect(report.passed).toBe(!changed);
      expect(report.targetLayerId).toBe(2);
    }
    expect(
      urls.every((u) =>
        u.pathname.endsWith(u.hostname === "source.example" ? "/MapServer/7/query" : "/FeatureServer/2/query"),
      ),
    ).toBe(true);
  });
  it.each([[3, 3], [3], [3, Number.MAX_SAFE_INTEGER + 1]])("rejects an unprovable ID inventory", async (...ids) => {
    await expect(
      runLayerReconciliation({
        ...options,
        verifyObjectIds: true,
        fetchFn: async (input) => {
          const url = new URL(String(input));
          if (url.searchParams.has("returnIdsOnly")) return Response.json({ objectIdFieldName: "FID", objectIds: ids });
          if (url.searchParams.has("returnCountOnly")) return Response.json({ count: 2 });
          return Response.json({ features: [{ attributes: { FID: 3 }, geometry: { x: 1, y: 2 } }] });
        },
      }),
    ).rejects.toThrow(/inventory/);
  });
  it("accepts identical standalone tables only when both published endpoint types agree", async () => {
    for (const targetType of ["Table", "Feature Layer"]) {
      const report = await runLayerReconciliation({
        ...options,
        fetchFn: async (input) => {
          const url = new URL(String(input));
          if (!url.pathname.endsWith("/query"))
            return Response.json({ type: url.hostname === "source.example" ? "Table" : targetType });
          return Response.json({ count: 1, features: [{ attributes: { id: 1 } }] });
        },
      });
      expect(report.passed).toBe(targetType === "Table");
    }
  });
  it("reports pass when counts, geometries, and source keys align", async () => {
    const fetchFn = createMockFetch({
      sourceCount: 2,
      targetCount: 2,
      sourceFeatures: [
        { attributes: { OBJECTID: 1, NAME: "A" }, geometry: { x: -157.8, y: 21.3 } },
        { attributes: { OBJECTID: 2, NAME: "B" }, geometry: { x: -157.7, y: 21.2 } },
      ],
      targetFeatures: [
        { attributes: { OBJECTID: 1, NAME: "A", EXTRA: "ok" }, geometry: { x: -157.8, y: 21.3 } },
        { attributes: { OBJECTID: 2, NAME: "B", EXTRA: "ok" }, geometry: { x: -157.7, y: 21.2 } },
      ],
    });

    const report = await runLayerReconciliation({
      sourceBaseUrl: "https://source.example",
      sourceServiceId: "parcels",
      targetBaseUrl: "https://target.example",
      targetServiceId: "parcels",
      layerId: 0,
      sampleSize: 10,
      fetchFn,
    });

    expect(report.passed).toBe(true);
    expect(report.sourceFeatureCount).toBe(2);
    expect(report.targetFeatureCount).toBe(2);
    expect(report.countDelta).toBe(0);
    expect(report.targetGeometryValidityRatio).toBe(1);
    expect(report.missingInTargetAttributeKeys).toEqual([]);
    expect(report.extraInTargetAttributeKeys).toContain("EXTRA");
    expect(report.checks.every((check) => check.passed)).toBe(true);
    expect(summarizeLayerReconciliation(report)).toContain("passed=yes");
  });

  it("reports failures when target reconciliation checks do not match", async () => {
    const fetchFn = createMockFetch({
      sourceCount: 3,
      targetCount: 2,
      sourceFeatures: [
        { attributes: { OBJECTID: 1, NAME: "A", TYPE: "x" }, geometry: { x: -157.8, y: 21.3 } },
        { attributes: { OBJECTID: 2, NAME: "B", TYPE: "y" }, geometry: { x: -157.7, y: 21.2 } },
      ],
      targetFeatures: [
        { attributes: { OBJECTID: 1 }, geometry: { x: -157.8, y: 21.3 } },
        { attributes: { OBJECTID: 2 }, geometry: {} },
      ],
    });

    const report = await runLayerReconciliation({
      sourceBaseUrl: "https://source.example",
      sourceServiceId: "parcels",
      targetBaseUrl: "https://target.example",
      targetServiceId: "parcels",
      layerId: 0,
      sampleSize: 10,
      fetchFn,
    });

    expect(report.passed).toBe(false);
    expect(report.sourceFeatureCount).toBe(3);
    expect(report.targetFeatureCount).toBe(2);
    expect(report.countDelta).toBe(-1);
    expect(report.targetGeometryValidityRatio).toBe(0.5);
    expect(report.missingInTargetAttributeKeys).toEqual(["NAME", "TYPE"]);
    expect(report.checks.find((check) => check.check === "feature-count")?.passed).toBe(false);
    expect(report.checks.find((check) => check.check === "geometry-validity")?.passed).toBe(false);
    expect(report.checks.find((check) => check.check === "attribute-keys")?.passed).toBe(false);
    expect(summarizeLayerReconciliation(report)).toContain("passed=no");
  });

  it("issues reconciliation requests with connection-close headers", async () => {
    const seenHeaders: Array<HeadersInit | undefined> = [];
    const fetchFn: typeof fetch = async (_input, init) => {
      seenHeaders.push(init?.headers);
      return new Response(JSON.stringify({ features: [], count: 0 }), { status: 200 });
    };

    await runLayerReconciliation({
      sourceBaseUrl: "https://source.example",
      sourceServiceId: "parcels",
      targetBaseUrl: "https://target.example",
      targetServiceId: "parcels",
      layerId: 0,
      sampleSize: 5,
      fetchFn,
    });

    expect(seenHeaders).toHaveLength(6);
    for (const headers of seenHeaders) {
      expect(readHeader(headers, "Accept")).toBe("application/json");
      expect(readHeader(headers, "Connection")).toBe("close");
    }
  });
});

function createMockFetch(args: {
  sourceCount: number;
  targetCount: number;
  sourceFeatures: unknown[];
  targetFeatures: unknown[];
}): typeof fetch {
  return async (input) => {
    const url = String(input);
    const isSource = url.includes("source.example");
    const isCountRequest = url.includes("returnCountOnly=true");

    const payload = isCountRequest
      ? { count: isSource ? args.sourceCount : args.targetCount }
      : { features: isSource ? args.sourceFeatures : args.targetFeatures };

    return new Response(JSON.stringify(payload), { status: 200 });
  };
}

function readHeader(headers: HeadersInit | undefined, key: string): string | undefined {
  if (!headers) {
    return undefined;
  }

  const lowerKey = key.toLowerCase();
  if (headers instanceof Headers) {
    return headers.get(key) ?? headers.get(lowerKey) ?? undefined;
  }

  if (Array.isArray(headers)) {
    const hit = headers.find(([name]) => name.toLowerCase() === lowerKey);
    return hit?.[1];
  }

  const map = headers as Record<string, string>;
  for (const [name, value] of Object.entries(map)) {
    if (name.toLowerCase() === lowerKey) {
      return value;
    }
  }
  return undefined;
}
