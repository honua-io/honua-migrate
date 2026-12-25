import { describe, expect, it } from "vitest";

import { runLayerReconciliation, summarizeLayerReconciliation } from "../src/migration/reconcile.js";

describe("runLayerReconciliation", () => {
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
        { attributes: { OBJECTID: 3, NAME: "C", TYPE: "z" }, geometry: { x: -157.6, y: 21.1 } },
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

    expect(seenHeaders).toHaveLength(4);
    for (const headers of seenHeaders) {
      expect(readHeader(headers, "Accept")).toBe("application/json");
      expect(readHeader(headers, "Connection")).toBe("close");
    }
  });
});

const FEATURE = { attributes: { OBJECTID: 1 }, geometry: { x: 1, y: 2 } };
const EQUAL_LAYER: LayerAnswer = { count: '{"count":1}', sample: JSON.stringify({ features: [FEATURE] }) };
const EMPTY_LAYER: LayerAnswer = { count: '{"count":0}', sample: '{"features":[]}' };
const SIGN_IN_REQUIRED = '{"error":{"code":499,"message":"Token Required"}}';
const REFUSED_LAYER: LayerAnswer = { count: SIGN_IN_REQUIRED, sample: SIGN_IN_REQUIRED };

interface LayerAnswer {
  count: string;
  sample: string;
  status?: number;
}

function reconcileAnswers(source: LayerAnswer, target: LayerAnswer) {
  return runLayerReconciliation({
    sourceBaseUrl: "https://source.example",
    sourceServiceId: "parcels",
    targetBaseUrl: "https://target.example",
    targetServiceId: "parcels",
    layerId: 0,
    fetchFn: async (input) => {
      const url = new URL(String(input));
      const layer = url.hostname === "source.example" ? source : target;
      const body = url.searchParams.has("returnCountOnly") ? layer.count : layer.sample;
      return new Response(body, { status: layer.status ?? 200 });
    },
  });
}

describe("answers that prove nothing about a layer", () => {
  it("rejects an error answer from both services and names both", async () => {
    await expect(reconcileAnswers(REFUSED_LAYER, REFUSED_LAYER)).rejects.toThrow(
      "source: the service answered with error 499: Token Required; target: the service answered with error 499: Token Required",
    );
  });

  it.each([
    ["an error body", SIGN_IN_REQUIRED, "error 499: Token Required"],
    ["an error body without detail", '{"error":{}}', "the service answered with an error"],
    ["a missing count", "{}", "the count is missing or not a whole number"],
    ["a count that is text", '{"count":"1"}', "the count is missing or not a whole number"],
    ["a count that is null", '{"count":null}', "the count is missing or not a whole number"],
    ["a negative count", '{"count":-1}', "the count is missing or not a whole number"],
    ["a count that is a fraction", '{"count":1.5}', "the count is missing or not a whole number"],
    ["features in place of a count", '{"features":[]}', "the count is missing or not a whole number"],
    ["an empty body", "", "the answer is not a JSON object"],
    ["a sign-in page", "<html>Sign in</html>", "the answer is not a JSON object"],
    ["a JSON list", "[]", "the answer is not a JSON object"],
  ])("rejects %s in place of the count, on the side that sent it", async (_name, count, reason) => {
    const faulty = { ...EQUAL_LAYER, count };
    await expect(reconcileAnswers(faulty, EQUAL_LAYER)).rejects.toThrow(new RegExp(`^source: .*${reason}$`));
    await expect(reconcileAnswers(EQUAL_LAYER, faulty)).rejects.toThrow(new RegExp(`^target: .*${reason}$`));
  });

  it("rejects a sample without features", async () => {
    await expect(reconcileAnswers(EQUAL_LAYER, { ...EQUAL_LAYER, sample: "{}" })).rejects.toThrow(
      "target: the sample has no feature list",
    );
    await expect(reconcileAnswers(EQUAL_LAYER, { ...EQUAL_LAYER, sample: '{"features":[]}' })).rejects.toThrow(
      "target: the sample has 0 of 1 expected features",
    );
  });

  it("rejects features next to a count of zero", async () => {
    const contradictory = { ...EQUAL_LAYER, count: '{"count":0}' };
    await expect(reconcileAnswers(contradictory, contradictory)).rejects.toThrow(
      "source: the sample has more features than the count of 0; target: the sample has more features than the count of 0",
    );
  });

  it.each(["{}", '{"attributes":null}', '{"attributes":[]}', '{"attributes":{}}', "null"])(
    "rejects the feature %s, which has no attributes",
    async (feature) => {
      const faulty = { ...EQUAL_LAYER, sample: `{"features":[${feature}]}` };
      await expect(reconcileAnswers(faulty, faulty)).rejects.toThrow(
        "source: the sample has a feature without attributes; target: the sample has a feature without attributes",
      );
    },
  );

  it.each([{}, { exceededTransferLimit: true }])(
    "rejects one repeated feature for a count of 500 with %j",
    async (flags) => {
      const partial = { count: '{"count":500}', sample: JSON.stringify({ features: [FEATURE], ...flags }) };
      await expect(reconcileAnswers(partial, partial)).rejects.toThrow(
        "source: the service repeats a page instead of returning the next one; " +
          "if the service cannot return a second page, use --sample-size 1 or less",
      );
    },
  );

  it.each([
    [
      "a count marked as incomplete",
      '{"count":1,"exceededTransferLimit":true}',
      {},
      "the count is marked as incomplete",
    ],
    [
      "more features after the last one",
      '{"count":1}',
      { exceededTransferLimit: true },
      "contradicts the count after 1 of 1",
    ],
    [
      "no more features before the last one",
      '{"count":2}',
      { exceededTransferLimit: false },
      "contradicts the count after 1 of 2",
    ],
  ])("rejects %s", async (_name, count, flags, reason) => {
    const faulty = { count, sample: JSON.stringify({ features: [FEATURE], ...flags }) };
    await expect(reconcileAnswers(faulty, EQUAL_LAYER)).rejects.toThrow(reason);
  });

  it("accepts transfer limits that agree with the count", async () => {
    const layer = {
      count: '{"count":1,"exceededTransferLimit":false}',
      sample: JSON.stringify({ features: [FEATURE], exceededTransferLimit: false }),
    };
    expect((await reconcileAnswers(layer, layer)).passed).toBe(true);
  });

  it("names the side that refused the request", async () => {
    await expect(reconcileAnswers(EQUAL_LAYER, { ...EQUAL_LAYER, status: 401 })).rejects.toThrow(
      "target: the service answered with HTTP 401",
    );
  });

  it("matches two layers that are really empty", async () => {
    const report = await reconcileAnswers(EMPTY_LAYER, EMPTY_LAYER);
    expect(report.passed).toBe(true);
    expect(report.sourceFeatureCount).toBe(0);
  });
});

interface PagedService {
  count: number;
  rows: unknown[];
  pageLimit: number;
  objectIdFieldName?: string;
  start?: (offset: number) => number;
}

function reconcilePages({ count, rows, pageLimit, objectIdFieldName, start = (offset) => offset }: PagedService) {
  const pages: string[] = [];
  const report = runLayerReconciliation({
    sourceBaseUrl: "https://source.example",
    sourceServiceId: "parcels",
    targetBaseUrl: "https://target.example",
    targetServiceId: "parcels",
    layerId: 0,
    fetchFn: async (input) => {
      const { hostname, searchParams } = new URL(String(input));
      if (searchParams.has("returnCountOnly")) {
        return new Response(JSON.stringify({ count }));
      }
      const first = start(Number(searchParams.get("resultOffset")));
      const features = rows.slice(first, first + Math.min(pageLimit, Number(searchParams.get("resultRecordCount"))));
      if (hostname === "source.example") {
        pages.push(`${first}+${features.length}`);
      }
      return new Response(JSON.stringify({ features, objectIdFieldName }));
    },
  });
  return { report, pages };
}

describe("a service that limits its page size", () => {
  const rows = Array.from({ length: 500 }, (_, index) => ({
    attributes: { OBJECTID: index, ...(index === 99 ? { LAST: 1 } : {}), ...(index === 100 ? { BEYOND: 1 } : {}) },
    geometry: { x: 1, y: 2 },
  }));
  const service = { count: 500, rows, pageLimit: 40, objectIdFieldName: "objectid" };
  const HINT = "if the service cannot return a second page, use --sample-size 40 or less";

  it("reads pages until the sample is complete", async () => {
    const { report, pages } = reconcilePages(service);
    expect(await report).toMatchObject({ passed: true, sourceAttributeKeys: ["LAST", "OBJECTID"] });
    expect(pages).toEqual(["0+40", "40+40", "80+40"]);
  });

  it("rejects a sample that stays short of the count", async () => {
    await expect(reconcilePages({ ...service, rows: rows.slice(0, 50) }).report).rejects.toThrow(
      `source: the sample has 50 of 100 expected features; ${HINT}`,
    );
  });

  it.each([
    ["ignores the offset", () => 0],
    ["overlaps the page before", (offset: number) => Math.max(0, offset - 1)],
    ["returns to the first page after the second", (offset: number) => (offset === 80 ? 0 : offset)],
  ])("rejects a service that %s", async (_name, start) => {
    await expect(reconcilePages({ ...service, start }).report).rejects.toThrow(
      `source: the sample repeats a feature with the same object id; ${HINT}`,
    );
  });

  it("rejects an object id that occurs twice in one page", async () => {
    const [first] = rows;
    await expect(reconcilePages({ ...service, count: 2, rows: [first, first] }).report).rejects.toThrow(
      "source: the sample repeats a feature with the same object id; target",
    );
  });

  it("rejects a feature without the object id that the layer declares", async () => {
    await expect(reconcilePages({ ...service, objectIdFieldName: "FID" }).report).rejects.toThrow(
      "source: the sample has a feature without its object id",
    );
  });

  it("rejects a whole repeated page without object ids, also when the next page is shorter than the first", async () => {
    const { report } = reconcilePages({ ...service, pageLimit: 60, objectIdFieldName: undefined, start: () => 0 });
    await expect(report).rejects.toThrow("source: the service repeats a page instead of returning the next one");
  });

  it("accepts equal rows in a table without object ids", async () => {
    const equalRows = ["a", "a", "b", "a", "c"].map((NAME) => ({ attributes: { NAME } }));
    const { report } = reconcilePages({ count: 5, rows: equalRows, pageLimit: 2 });
    expect((await report).passed).toBe(true);
  });
});

describe("geometry types", () => {
  const layer = (geometryType: string | undefined, geometry?: unknown): LayerAnswer => ({
    count: '{"count":1}',
    sample: JSON.stringify({ geometryType, features: [{ attributes: { OBJECTID: 1 }, geometry }] }),
  });
  const TABLE = layer(undefined);
  const POINTS = layer("esriGeometryPoint", { x: 1, y: 2 });
  const POLYGONS = layer("esriGeometryPolygon", { rings: [[[0, 0]]] });

  it.each([
    ["two tables", TABLE, TABLE],
    ["two tables that say so", layer("esriGeometryNull", null), TABLE],
    ["a declared and an undeclared point layer", POINTS, layer(undefined, { x: 1, y: 2 })],
  ])("matches %s", async (_name, source, target) => {
    expect((await reconcileAnswers(source, target)).passed).toBe(true);
  });

  it.each([
    ["a point layer and a table", POINTS, TABLE, "source=esriGeometryPoint, target=none"],
    ["a table and a point layer", TABLE, POINTS, "source=none, target=esriGeometryPoint"],
    ["points and polygons", POINTS, POLYGONS, "source=esriGeometryPoint, target=esriGeometryPolygon"],
  ])("reports a difference between %s", async (_name, source, target, detail) => {
    const report = await reconcileAnswers(source, target);
    expect(report.passed).toBe(false);
    expect(report.checks).toContainEqual({ check: "geometry-type", passed: false, detail });
  });

  it("reports a declared geometry type without geometries as invalid", async () => {
    const report = await reconcileAnswers(POINTS, layer("esriGeometryPoint"));
    expect(report.checks.filter(({ passed }) => !passed).map(({ check }) => check)).toEqual(["geometry-validity"]);
  });
});

describe("credentials for each side", () => {
  const options = {
    sourceBaseUrl: "https://source.example",
    sourceServiceId: "parcels",
    targetBaseUrl: "https://target.example",
    targetServiceId: "parcels",
    layerId: 0,
    sourceToken: "source-secret",
    targetApiKey: "target-secret",
  };

  it("sends each credential to its own side, in a header, without following redirects", async () => {
    const requests: Array<{ url: string; init?: RequestInit }> = [];
    await runLayerReconciliation({
      ...options,
      fetchFn: async (input, init) => {
        requests.push({ url: String(input), init });
        return new Response('{"count":0,"features":[]}');
      },
    });

    expect(requests).toHaveLength(4);
    for (const { url, init } of requests) {
      const isSource = url.startsWith("https://source.example/");
      expect(readHeader(init?.headers, "X-Esri-Authorization")).toBe(isSource ? "Bearer source-secret" : undefined);
      expect(readHeader(init?.headers, "X-API-Key")).toBe(isSource ? undefined : "target-secret");
      expect(init?.redirect).toBe("manual");
      expect(url).not.toContain("secret");
    }
  });

  it("keeps a credential that the service or the client repeats out of the message", async () => {
    const echo = '{"error":{"code":498,"message":"Unknown source-secret at https://x.example/?token=source-secret"}}';
    const answered = runLayerReconciliation({
      ...options,
      fetchFn: async (input) =>
        new Response(String(input).startsWith(options.sourceBaseUrl) ? echo : '{"count":0,"features":[]}'),
    });
    await expect(answered).rejects.toThrow("source: the service answered with error 498");
    await expect(answered).rejects.not.toThrow("source-secret");

    const failed = runLayerReconciliation({
      ...options,
      fetchFn: async () => {
        throw new TypeError('"target-secret" is an invalid header value');
      },
    });
    await expect(failed).rejects.toThrow("target: the request failed");
    await expect(failed).rejects.not.toThrow("target-secret");
  });

  it("keeps a credential that a service returns as an attribute name out of the report", async () => {
    const report = await runLayerReconciliation({
      ...options,
      sourceToken: "source/secret+1",
      fetchFn: async (input) => {
        const names = String(input).startsWith(options.sourceBaseUrl)
          ? ["source/secret+1", "a source%2fsecret%2B1", "target-secret"]
          : ["OBJECTID"];
        const attributes = Object.fromEntries(names.map((name) => [name, 1]));
        return new Response(JSON.stringify({ count: 1, features: [{ attributes, geometry: { x: 1, y: 2 } }] }));
      },
    });
    expect(report.sourceAttributeKeys).toEqual(["a [REDACTED]", "[REDACTED]", "[REDACTED]"]);
    expect(JSON.stringify(report)).not.toContain("secret");
  });

  it("redacts only what a service sent, and compares the names as they were sent", async () => {
    const report = await runLayerReconciliation({
      ...options,
      sourceToken: "count",
      targetApiKey: "source",
      fetchFn: async (input) => {
        const attributes = { [String(input).startsWith(options.sourceBaseUrl) ? "count" : "source"]: 1 };
        return new Response(JSON.stringify({ count: 1, features: [{ attributes, geometry: { x: 1, y: 2 } }] }));
      },
    });
    expect(report).toMatchObject({
      sourceBaseUrl: "https://source.example",
      sourceAttributeKeys: ["[REDACTED]"],
      targetAttributeKeys: ["[REDACTED]"],
      passed: false,
    });
    expect(report.checks[0]).toEqual({ check: "feature-count", passed: true, detail: "counts match (1)" });
    expect(report.checks.at(-1)?.detail).toBe("missing keys in target: [REDACTED]");
  });

  it.each([
    { targetBaseUrl: "https://target.example/target-secret/api" },
    { targetBaseUrl: "https://target.example/target%2Dsecret" },
    { targetServiceId: "source-secret" },
  ])("refuses %j, which contains a credential, before any request", async (visible) => {
    const fetchFn: typeof fetch = async () => {
      throw new Error("no request expected");
    };
    await expect(runLayerReconciliation({ ...options, ...visible, fetchFn })).rejects.toThrow(
      "target: the base URL or the service ID contains a credential",
    );
  });

  it("keeps the percent-encoded form of a credential out of the message", async () => {
    const answered = runLayerReconciliation({
      ...options,
      targetApiKey: "target/secret",
      fetchFn: async () => new Response('{"error":{"message":"Unknown target%2Fsecret and target%2fsecret"}}'),
    });
    await expect(answered).rejects.toThrow(
      "target: the service answered with an error: Unknown [REDACTED] and [REDACTED]",
    );
  });

  it("sends a credential only over HTTPS or to this computer", async () => {
    const requested: string[] = [];
    const fetchFn: typeof fetch = async (input) => {
      requested.push(String(input));
      return new Response('{"count":0,"features":[]}');
    };
    await expect(
      runLayerReconciliation({ ...options, targetBaseUrl: "http://target.example", fetchFn }),
    ).rejects.toThrow("target: a credential is sent only over HTTPS or to a loopback address");
    expect(requested.filter((url) => url.startsWith("http://target.example"))).toEqual([]);

    const local = await runLayerReconciliation({ ...options, targetBaseUrl: "http://127.0.0.1:8080", fetchFn });
    expect(local.passed).toBe(true);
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
