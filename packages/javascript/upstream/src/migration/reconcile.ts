import { encodeServiceIdPath, numericPathSegment, trimTrailingSlashes } from "./path-utils.js";

type ServiceType = "MapServer" | "FeatureServer";

export interface LayerReconciliationOptions {
  sourceServiceType?: ServiceType;
  sourceBaseUrl: string;
  sourceServiceId: string;
  targetBaseUrl: string;
  targetServiceId: string;
  layerId: number;
  targetLayerId?: number;
  verifyObjectIds?: boolean;
  sampleSize?: number;
  fetchFn?: typeof fetch;
}

export interface ReconciliationCheckResult {
  check: "feature-count" | "geometry-validity" | "attribute-keys" | "object-ids" | "feature-values" | "layer-schema";
  passed: boolean;
  detail: string;
}

export interface LayerReconciliationReport {
  sourceBaseUrl: string;
  sourceServiceId: string;
  targetBaseUrl: string;
  targetServiceId: string;
  layerId: number;
  targetLayerId: number;
  comparedFeatureCount: number;
  sampleSize: number;
  sourceFeatureCount: number;
  targetFeatureCount: number;
  countDelta: number;
  sourceGeometryValidityRatio: number;
  targetGeometryValidityRatio: number;
  sourceAttributeKeys: string[];
  targetAttributeKeys: string[];
  missingInTargetAttributeKeys: string[];
  extraInTargetAttributeKeys: string[];
  checks: ReconciliationCheckResult[];
  passed: boolean;
}

interface Feature {
  attributes: Record<string, unknown>;
  geometry?: unknown;
}

interface LayerReader {
  fetchFn: typeof fetch;
  url: string;
}

const DEFAULT_SAMPLE_SIZE = 100;

export async function runLayerReconciliation(options: LayerReconciliationOptions): Promise<LayerReconciliationReport> {
  const fetchFn = options.fetchFn ?? fetch.bind(globalThis);
  const sampleSize =
    typeof options.sampleSize === "number" && Number.isFinite(options.sampleSize)
      ? Math.max(1, Math.trunc(options.sampleSize))
      : DEFAULT_SAMPLE_SIZE;

  const targetLayerId = options.targetLayerId ?? options.layerId;
  const layer = (base: string, id: string, type: ServiceType, index: number): LayerReader => ({
    fetchFn,
    url: `${normalizeBaseUrl(base)}/rest/services/${encodeServiceIdPath(id)}/${type}/${numericPathSegment(index, "layerId")}`,
  });
  const source = layer(
    options.sourceBaseUrl,
    options.sourceServiceId,
    options.sourceServiceType ?? "FeatureServer",
    options.layerId,
  );
  const target = layer(options.targetBaseUrl, options.targetServiceId, "FeatureServer", targetLayerId);
  const [sourceCount, targetCount, initialSource, targetFeatures] = await Promise.all([
    featureCount(source),
    featureCount(target),
    sample(source, sampleSize),
    sample(target, sampleSize),
  ]);
  for (const [count, rows] of [
    [sourceCount, initialSource.length],
    [targetCount, targetFeatures.length],
  ] as const) {
    if ((count === 0) !== (rows === 0) || rows > count) throw new Error("Reconciliation count and sample disagree.");
  }
  let sourceFeatures = initialSource;
  const inventories = options.verifyObjectIds
    ? await Promise.all([inventory(source, sourceCount), inventory(target, targetCount)])
    : undefined;
  if (inventories && initialSource.length < Math.min(sampleSize, sourceCount)) {
    const ids = Array.from(inventories[0].ids).slice(0, sampleSize);
    sourceFeatures = await matchingRows(source, ids, inventories[0].field);
  }
  const needSchema = sourceCount === 0 || targetCount === 0;
  const metadata =
    needSchema || sourceFeatures.every((row) => row.geometry == null)
      ? await Promise.all([source, target].map((reader) => fetchJson(reader.fetchFn, `${reader.url}?f=json`)))
      : undefined;
  // A table may have rows without geometry. Confirm the type at both published endpoints.
  const table =
    sourceFeatures.length > 0 &&
    sourceFeatures.every((row) => row.geometry == null) &&
    metadata?.every((layer) => layer.type === "Table");
  const sourceGeometryValidityRatio = table ? 1 : computeGeometryValidityRatio(sourceFeatures);
  const targetGeometryValidityRatio =
    table && targetFeatures.every((row) => row.geometry == null) ? 1 : computeGeometryValidityRatio(targetFeatures);
  const sourceAttributeKeys = collectAttributeKeys(sourceFeatures);
  const targetAttributeKeys = collectAttributeKeys(targetFeatures);
  const missingInTargetAttributeKeys = sourceAttributeKeys.filter((key) => !targetAttributeKeys.includes(key));
  const extraInTargetAttributeKeys = targetAttributeKeys.filter((key) => !sourceAttributeKeys.includes(key));
  const countDelta = targetCount - sourceCount;

  const checks: ReconciliationCheckResult[] = [
    {
      check: "feature-count",
      passed: sourceCount === targetCount,
      detail:
        sourceCount === targetCount
          ? `counts match (${sourceCount})`
          : `source=${sourceCount}, target=${targetCount}, delta=${countDelta}`,
    },
    {
      check: "geometry-validity",
      passed: targetGeometryValidityRatio >= 1,
      detail: `target valid geometry ratio=${targetGeometryValidityRatio.toFixed(3)}`,
    },
    {
      check: "attribute-keys",
      passed: missingInTargetAttributeKeys.length === 0,
      detail:
        missingInTargetAttributeKeys.length === 0
          ? "target covers source attribute keys"
          : `missing keys in target: ${missingInTargetAttributeKeys.join(", ")}`,
    },
  ];

  if (needSchema && metadata) {
    checks.push({
      check: "layer-schema",
      passed: equalEmptyLayerSchemas(metadata[0], metadata[1]),
      detail:
        "compared published layer type, geometry type, spatial references, coordinate dimensions and field names and types",
    });
  }
  let comparable: Feature[] | undefined;
  if (sourceCount === sourceFeatures.length && targetCount === targetFeatures.length) comparable = targetFeatures;
  if (inventories) {
    const [left, right] = inventories;
    const passed =
      left.field === right.field &&
      left.ids.size === right.ids.size &&
      Array.from(left.ids).every((id) => right.ids.has(id));
    checks.push({
      check: "object-ids",
      passed,
      detail: `source IDs=${left.ids.size}, target IDs=${right.ids.size}, field matches=${left.field === right.field}`,
    });
    const ids = sourceFeatures.map((row) => row.attributes[left.field]);
    if (
      !ids.every((id): id is number => typeof id === "number" && left.ids.has(id)) ||
      new Set(ids).size !== ids.length
    ) {
      throw new Error("Sampled object IDs do not match the published source inventory.");
    }
    if (passed && !comparable) comparable = await matchingRows(target, ids, right.field);
  }
  if (!options.verifyObjectIds && !comparable && sourceFeatures.length > 0) {
    if (equalRows(sourceFeatures, targetFeatures, sourceAttributeKeys)) comparable = targetFeatures;
  }
  if (!options.verifyObjectIds && !comparable && sourceFeatures.length > 0 && sourceCount === targetCount) {
    const field = (await fetchJson(source.fetchFn, `${source.url}?f=json`)).objectIdField;
    if (typeof field !== "string") throw new Error("A published object ID field is required to align partial samples.");
    const ids = sourceFeatures.map((row) => row.attributes[field]);
    if (
      !ids.every((id): id is number => typeof id === "number" && Number.isSafeInteger(id)) ||
      new Set(ids).size !== ids.length
    ) {
      throw new Error("Cannot align partial samples with missing, duplicate or unsafe source IDs.");
    }
    const sampledIds = new Set(targetFeatures.map((row) => row.attributes[field]));
    comparable =
      targetFeatures.length === ids.length && ids.every((id) => sampledIds.has(id))
        ? targetFeatures
        : await matchingRows(target, ids, field);
  }
  if (comparable) {
    const passed = equalRows(sourceFeatures, comparable, sourceAttributeKeys);
    checks.push({
      check: "feature-values",
      passed,
      detail: `compared ${sourceFeatures.length} source rows including geometry and attributes`,
    });
  }
  return {
    sourceBaseUrl: normalizeBaseUrl(options.sourceBaseUrl),
    sourceServiceId: options.sourceServiceId,
    targetBaseUrl: normalizeBaseUrl(options.targetBaseUrl),
    targetServiceId: options.targetServiceId,
    layerId: options.layerId,
    targetLayerId,
    comparedFeatureCount: comparable ? sourceFeatures.length : 0,
    sampleSize,
    sourceFeatureCount: sourceCount,
    targetFeatureCount: targetCount,
    countDelta,
    sourceGeometryValidityRatio,
    targetGeometryValidityRatio,
    sourceAttributeKeys,
    targetAttributeKeys,
    missingInTargetAttributeKeys,
    extraInTargetAttributeKeys,
    checks,
    passed: checks.every((check) => check.passed),
  };
}

export function summarizeLayerReconciliation(report: LayerReconciliationReport): string {
  return [
    `sourceCount=${report.sourceFeatureCount}`,
    `targetCount=${report.targetFeatureCount}`,
    `countDelta=${report.countDelta}`,
    `comparedFeatures=${report.comparedFeatureCount}`,
    `sourceGeometryValid=${report.sourceGeometryValidityRatio.toFixed(3)}`,
    `targetGeometryValid=${report.targetGeometryValidityRatio.toFixed(3)}`,
    `missingTargetKeys=${report.missingInTargetAttributeKeys.length}`,
    `extraTargetKeys=${report.extraInTargetAttributeKeys.length}`,
    `passed=${report.passed ? "yes" : "no"}`,
  ].join(" ");
}

function query(reader: LayerReader, params: Record<string, string>) {
  return fetchJson(reader.fetchFn, `${reader.url}/query?${new URLSearchParams({ f: "json", ...params })}`);
}

async function featureCount(reader: LayerReader): Promise<number> {
  const { count } = await query(reader, { where: "1=1", returnCountOnly: "true" });
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0)
    throw new Error("Reconciliation requires a nonnegative integer count.");
  return count;
}

async function inventory(reader: LayerReader, count: number) {
  const { objectIdFieldName, objectIds, exceededTransferLimit } = await query(reader, {
    where: "1=1",
    returnIdsOnly: "true",
  });
  if (
    typeof objectIdFieldName !== "string" ||
    !objectIdFieldName ||
    !Array.isArray(objectIds) ||
    exceededTransferLimit ||
    objectIds.length !== count ||
    !objectIds.every(Number.isSafeInteger) ||
    new Set(objectIds).size !== count
  ) {
    throw new Error(
      "Object ID reconciliation requires a complete, unique inventory of exactly representable IDs and its field name.",
    );
  }
  return { field: objectIdFieldName, ids: new Set<number>(objectIds) };
}

async function features(reader: LayerReader, params: Record<string, string>): Promise<Feature[]> {
  const result = await query(reader, {
    ...params,
    outFields: "*",
    returnGeometry: "true",
    returnZ: "true",
    returnM: "true",
    returnTrueCurves: "true",
  });
  if (
    !Array.isArray(result.features) ||
    !result.features.every((row) => isObject(row) && isObject(row.attributes) && !Array.isArray(row.attributes))
  ) {
    throw new Error("Reconciliation requires features with attribute objects.");
  }
  // A feature set can declare the coordinate system and the meaning of its third ordinate once for all rows.
  return result.features.map((row: Feature) => {
    if (!isObject(row.geometry)) return row;
    const geometry = { ...row.geometry };
    if (!geometry.spatialReference && result.spatialReference) geometry.spatialReference = result.spatialReference;
    for (const [dimension, ordinate] of [
      ["hasZ", "z"],
      ["hasM", "m"],
    ] as const) {
      const flag = geometry[dimension] ?? result[dimension] ?? Object.hasOwn(geometry, ordinate);
      if (typeof flag !== "boolean") throw new Error("Invalid coordinate dimension on a published feature.");
      if (flag) geometry[dimension] = true;
      else delete geometry[dimension];
    }
    return { ...row, geometry };
  });
}

function sample(reader: LayerReader, size: number) {
  return features(reader, { where: "1=1", resultRecordCount: String(size) });
}

async function matchingRows(reader: LayerReader, ids: number[], field: string) {
  const rows: Feature[] = [];
  // Bound GET URL length even for a caller-selected large sample.
  async function readBatch(batch: number[]) {
    const page = await features(reader, { objectIds: batch.join(",") });
    const received = new Set(page.map((row) => row.attributes[field]));
    if (page.length === batch.length && batch.every((id) => received.has(id))) {
      rows.push(...page);
      return;
    }
    if (page.length >= batch.length || batch.length <= 1)
      throw new Error("Targeted query did not return the requested object IDs.");
    const middle = Math.ceil(batch.length / 2);
    await readBatch(batch.slice(0, middle));
    await readBatch(batch.slice(middle));
  }
  for (let i = 0; i < ids.length; i += 32) await readBatch(ids.slice(i, i + 32));
  return rows;
}

function publishedSpatialReferences(metadata: Record<string, unknown>): string | undefined {
  const extentReference = isObject(metadata.extent) ? metadata.extent.spatialReference : undefined;
  const layerReference = metadata.spatialReference;
  const signature = [];
  // Either location can supply the published CRS. When both are present, preserve both declarations.
  for (const reference of [layerReference ?? extentReference, extentReference ?? layerReference]) {
    if (!isObject(reference)) return undefined;
    const wkid = reference.latestWkid ?? reference.wkid;
    const vertical = reference.latestVcsWkid ?? reference.vcsWkid;
    if (vertical != null && !(typeof vertical === "number" && Number.isSafeInteger(vertical) && vertical > 0)) {
      return undefined;
    }
    if (typeof wkid === "number" && Number.isSafeInteger(wkid) && wkid > 0) {
      signature.push([wkid, vertical]);
    } else {
      const wkt = reference.wkt2 ?? reference.wkt;
      if (typeof wkt !== "string" || !wkt.trim()) return undefined;
      signature.push([wkt.trim(), vertical]);
    }
  }
  return JSON.stringify(signature);
}

function equalEmptyLayerSchemas(source: Record<string, unknown>, target: Record<string, unknown>): boolean {
  if (!["Feature Layer", "Table"].includes(String(source.type)) || source.type !== target.type) return false;
  if (source.type === "Feature Layer") {
    const spatialReferences = publishedSpatialReferences(source);
    if (
      typeof source.geometryType !== "string" ||
      source.geometryType !== target.geometryType ||
      !spatialReferences ||
      spatialReferences !== publishedSpatialReferences(target) ||
      ["hasZ", "hasM"].some((key) => (source[key] ?? false) !== (target[key] ?? false))
    )
      return false;
  }
  const signature = (metadata: Record<string, unknown>) => {
    if (!Array.isArray(metadata.fields) || !metadata.fields.length) return undefined;
    const fields = new Map<string, string>();
    for (const field of metadata.fields) {
      if (
        !isObject(field) ||
        typeof field.name !== "string" ||
        typeof field.type !== "string" ||
        fields.has(field.name)
      )
        return undefined;
      fields.set(field.name, field.type);
    }
    return fields;
  };
  const left = signature(source);
  const right = signature(target);
  return (
    !!left && !!right && left.size === right.size && Array.from(left).every(([name, type]) => right.get(name) === type)
  );
}

function equalRows(source: Feature[], target: Feature[], keys: string[]): boolean {
  const signature = (row: Feature) =>
    JSON.stringify(
      [keys.filter((key) => Object.hasOwn(row.attributes, key)).map((key) => [key, row.attributes[key]]), row.geometry],
      (_key, value: unknown) => {
        if (typeof value === "number" && Number.isInteger(value) && !Number.isSafeInteger(value))
          throw new Error("Cannot compare unsafe integer feature values exactly.");
        return isObject(value) && !Array.isArray(value)
          ? Object.fromEntries(
              Object.keys(value)
                .sort()
                .map((key) => [key, value[key]]),
            )
          : value;
      },
    );
  if (source.length !== target.length) return false;
  const expected = source.map(signature).sort();
  return target
    .map(signature)
    .sort()
    .every((value, index) => value === expected[index]);
}

async function fetchJson(fetchFn: typeof fetch, url: string): Promise<Record<string, unknown>> {
  const response = await fetchFn(url, {
    method: "GET",
    headers: {
      Accept: "application/json",
      // Prevent lingering keep-alive sockets from keeping CLI processes alive.
      Connection: "close",
    },
  });
  if (!response.ok) throw new Error(`Reconciliation query failed (${response.status}).`);
  const payload: unknown = await response.json();
  if (!isObject(payload) || Array.isArray(payload) || Object.hasOwn(payload, "error")) {
    throw new Error("Reconciliation requires a successful GeoServices response.");
  }
  return payload;
}

function normalizeBaseUrl(baseUrl: string): string {
  return trimTrailingSlashes(baseUrl);
}

function computeGeometryValidityRatio(features: readonly unknown[]): number {
  if (features.length === 0) {
    return 1;
  }

  let valid = 0;
  for (const feature of features) {
    if (isFeatureGeometryValid(feature)) {
      valid += 1;
    }
  }
  return valid / features.length;
}

function position(xy: unknown): xy is number[] {
  return Array.isArray(xy) && xy.length >= 2 && Number.isFinite(xy[0]) && Number.isFinite(xy[1]);
}

function curveEndpoint(segment: unknown): number[] | undefined {
  if (position(segment)) return segment;
  if (!isObject(segment) || Object.keys(segment).length !== 1) return undefined;
  // Each arc or Bézier segment begins with its end point, followed by its control parameters.
  if (Array.isArray(segment.c) && segment.c.length === 2 && segment.c.every(position)) return segment.c[0];
  if (Array.isArray(segment.b) && segment.b.length === 3 && segment.b.every(position)) return segment.b[0];
  const arc = segment.a;
  if (!Array.isArray(arc) || !position(arc[0]) || !position(arc[1])) return undefined;
  if (![arc[2], arc[3]].every((flag) => flag === 0 || flag === 1 || typeof flag === "boolean")) return undefined;
  if (arc.length === 4) return arc[0];
  if (arc.length === 7 && arc.slice(4).every(Number.isFinite) && arc[5] > 0 && arc[6] > 0) return arc[0];
  return undefined;
}

function isCurvePart(part: unknown, ring: boolean): boolean {
  if (!Array.isArray(part) || part.length < 2 || !position(part[0])) return false;
  const endpoints = part.slice(1).map(curveEndpoint);
  if (endpoints.some((point) => point === undefined)) return false;
  if (!ring) return true;
  const last = endpoints.at(-1);
  return last?.[0] === part[0][0] && last?.[1] === part[0][1] && (part.length >= 4 || !part.every(position));
}

function isFeatureGeometryValid(feature: unknown): boolean {
  if (!isObject(feature) || !isObject(feature.geometry)) {
    return false;
  }

  const geometry = feature.geometry as Record<string, unknown>;
  if ("curvePaths" in geometry || "curveRings" in geometry) {
    const ring = "curveRings" in geometry;
    const parts = ring ? geometry.curveRings : geometry.curvePaths;
    return Array.isArray(parts) && parts.length > 0 && parts.every((part) => isCurvePart(part, ring));
  }
  if ("x" in geometry || "y" in geometry) return position([geometry.x, geometry.y]);
  if (Array.isArray(geometry.rings)) {
    return (
      geometry.rings.length > 0 &&
      geometry.rings.every(
        (ring) =>
          Array.isArray(ring) &&
          ring.length >= 4 &&
          ring.every(position) &&
          ring[0][0] === ring.at(-1)?.[0] &&
          ring[0][1] === ring.at(-1)?.[1],
      )
    );
  }
  if (Array.isArray(geometry.paths)) {
    return (
      geometry.paths.length > 0 &&
      geometry.paths.every((path) => Array.isArray(path) && path.length >= 2 && path.every(position))
    );
  }
  if (Array.isArray(geometry.points)) return geometry.points.length > 0 && geometry.points.every(position);
  return false;
}

function collectAttributeKeys(features: readonly unknown[]): string[] {
  const keys = new Set<string>();
  for (const feature of features) {
    if (!isObject(feature) || !isObject(feature.attributes)) {
      continue;
    }
    for (const key of Object.keys(feature.attributes)) {
      keys.add(key);
    }
  }
  return Array.from(keys).sort();
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
