import { createSecretRedactor } from "./artifact-safety.js";
import { type LayerFeature, type LayerObservation, type LayerSide, observeLayer } from "./layer-observation.js";
import { trimTrailingSlashes } from "./path-utils.js";

export interface LayerReconciliationOptions {
  sourceBaseUrl: string;
  sourceServiceId: string;
  targetBaseUrl: string;
  targetServiceId: string;
  layerId: number;
  sampleSize?: number;
  sourceToken?: string;
  targetApiKey?: string;
  fetchFn?: typeof fetch;
}

export interface ReconciliationCheckResult {
  check: "feature-count" | "geometry-type" | "geometry-validity" | "attribute-keys";
  passed: boolean;
  detail: string;
}

export interface LayerReconciliationReport {
  sourceBaseUrl: string;
  sourceServiceId: string;
  targetBaseUrl: string;
  targetServiceId: string;
  layerId: number;
  sampleSize: number;
  sourceFeatureCount: number;
  targetFeatureCount: number;
  countDelta: number;
  sourceGeometryType: string | null;
  targetGeometryType: string | null;
  sourceGeometryValidityRatio: number;
  targetGeometryValidityRatio: number;
  sourceAttributeKeys: string[];
  targetAttributeKeys: string[];
  missingInTargetAttributeKeys: string[];
  extraInTargetAttributeKeys: string[];
  checks: ReconciliationCheckResult[];
  passed: boolean;
}

const DEFAULT_SAMPLE_SIZE = 100;

export async function runLayerReconciliation(options: LayerReconciliationOptions): Promise<LayerReconciliationReport> {
  assertPrivateCredentials(options);
  const fetchFn = options.fetchFn ?? fetch.bind(globalThis);
  const sampleSize =
    typeof options.sampleSize === "number" && Number.isFinite(options.sampleSize)
      ? Math.max(1, Math.trunc(options.sampleSize))
      : DEFAULT_SAMPLE_SIZE;
  const redact = createSecretRedactor(credentialsOf(options));

  const { source, target } = await observeBothSides(fetchFn, layerSides(options), sampleSize, redact);
  const names = compareAttributeKeys(source.features, target.features, redact);
  const sourceGeometryType = source.geometryType === undefined ? null : redact(source.geometryType);
  const targetGeometryType = target.geometryType === undefined ? null : redact(target.geometryType);
  const targetGeometryValidityRatio = computeGeometryValidityRatio(target);
  const checks: ReconciliationCheckResult[] = [
    checkFeatureCount(source.count, target.count),
    {
      check: "geometry-type",
      passed: source.geometryType === target.geometryType,
      detail: `source=${sourceGeometryType ?? "none"}, target=${targetGeometryType ?? "none"}`,
    },
    {
      check: "geometry-validity",
      passed: targetGeometryValidityRatio >= 1,
      detail:
        target.geometryType === undefined
          ? "the target layer has no geometry"
          : `target valid geometry ratio=${targetGeometryValidityRatio.toFixed(3)}`,
    },
    {
      check: "attribute-keys",
      passed: names.missingInTargetAttributeKeys.length === 0,
      detail:
        names.missingInTargetAttributeKeys.length === 0
          ? "target covers source attribute keys"
          : `missing keys in target: ${names.missingInTargetAttributeKeys.join(", ")}`,
    },
  ];

  return {
    sourceBaseUrl: sanitizeUrlForReport(options.sourceBaseUrl),
    sourceServiceId: options.sourceServiceId,
    targetBaseUrl: sanitizeUrlForReport(options.targetBaseUrl),
    targetServiceId: options.targetServiceId,
    layerId: options.layerId,
    sampleSize,
    sourceFeatureCount: source.count,
    targetFeatureCount: target.count,
    countDelta: target.count - source.count,
    sourceGeometryType,
    targetGeometryType,
    sourceGeometryValidityRatio: computeGeometryValidityRatio(source),
    targetGeometryValidityRatio,
    ...names,
    checks,
    passed: checks.every((check) => check.passed),
  };
}

function checkFeatureCount(sourceCount: number, targetCount: number): ReconciliationCheckResult {
  const passed = sourceCount === targetCount;
  return {
    check: "feature-count",
    passed,
    detail: passed
      ? `counts match (${sourceCount})`
      : `source=${sourceCount}, target=${targetCount}, delta=${targetCount - sourceCount}`,
  };
}

/** Compares the names as the services sent them, and redacts them only for the report. */
function compareAttributeKeys(
  sourceFeatures: readonly LayerFeature[],
  targetFeatures: readonly LayerFeature[],
  redact: (text: string) => string,
) {
  const source = collectAttributeKeys(sourceFeatures);
  const target = collectAttributeKeys(targetFeatures);
  return {
    sourceAttributeKeys: source.map(redact),
    targetAttributeKeys: target.map(redact),
    missingInTargetAttributeKeys: source.filter((key) => !target.includes(key)).map(redact),
    extraInTargetAttributeKeys: target.filter((key) => !source.includes(key)).map(redact),
  };
}

export function summarizeLayerReconciliation(report: LayerReconciliationReport): string {
  return [
    `sourceCount=${report.sourceFeatureCount}`,
    `targetCount=${report.targetFeatureCount}`,
    `countDelta=${report.countDelta}`,
    `sourceGeometryValid=${report.sourceGeometryValidityRatio.toFixed(3)}`,
    `targetGeometryValid=${report.targetGeometryValidityRatio.toFixed(3)}`,
    `missingTargetKeys=${report.missingInTargetAttributeKeys.length}`,
    `extraTargetKeys=${report.extraInTargetAttributeKeys.length}`,
    `passed=${report.passed ? "yes" : "no"}`,
  ].join(" ");
}

/** Refuses options that would send a credential in the clear or show it as part of a URL or service ID. */
export function assertPrivateCredentials(options: LayerReconciliationOptions | undefined): void {
  if (!options) {
    return;
  }
  const redact = createSecretRedactor(credentialsOf(options));
  for (const [side, { baseUrl, serviceId, credential }] of Object.entries(layerSides(options))) {
    const { pathname, search, hash, username, password } = new URL(baseUrl);
    const visible = [pathname + search + hash, username, password, serviceId];
    if (visible.some((text) => redact(text) !== text)) {
      throw new Error(`${side}: the base URL or the service ID contains a credential`);
    }
    if (credential && !isPrivateTransport(baseUrl)) {
      throw new Error(`${side}: a credential is sent only over HTTPS or to a loopback address`);
    }
  }
}

function credentialsOf({ sourceToken, targetApiKey }: LayerReconciliationOptions): string[] {
  return [sourceToken, targetApiKey].filter((secret) => secret !== undefined);
}

function layerSides(options: LayerReconciliationOptions): { source: LayerSide; target: LayerSide } {
  const { layerId, sourceToken, targetApiKey } = options;
  return {
    source: {
      baseUrl: options.sourceBaseUrl,
      serviceId: options.sourceServiceId,
      layerId,
      credential: sourceToken ? { header: "X-Esri-Authorization", headerValue: `Bearer ${sourceToken}` } : undefined,
    },
    target: {
      baseUrl: options.targetBaseUrl,
      serviceId: options.targetServiceId,
      layerId,
      credential: targetApiKey ? { header: "X-API-Key", headerValue: targetApiKey } : undefined,
    },
  };
}

async function observeBothSides(
  fetchFn: typeof fetch,
  sides: { source: LayerSide; target: LayerSide },
  sampleSize: number,
  redact: (text: string) => string,
): Promise<{ source: LayerObservation; target: LayerObservation }> {
  const [source, target] = await Promise.allSettled([
    observeLayer({ fetchFn, side: sides.source, redact }, sampleSize),
    observeLayer({ fetchFn, side: sides.target, redact }, sampleSize),
  ]);
  if (source.status === "fulfilled" && target.status === "fulfilled") {
    return { source: source.value, target: target.value };
  }

  const failures = Object.entries({ source, target }).flatMap(([side, outcome]) =>
    outcome.status === "rejected" ? [`${side}: ${(outcome.reason as Error).message}`] : [],
  );
  throw new Error(failures.join("; "));
}

function isPrivateTransport(baseUrl: string): boolean {
  const { protocol, hostname } = new URL(baseUrl);
  return protocol === "https:" || hostname === "localhost" || hostname === "[::1]" || /^127(\.\d+){3}$/.test(hostname);
}

function sanitizeUrlForReport(baseUrl: string): string {
  try {
    const parsed = new URL(baseUrl);
    parsed.username = "";
    parsed.password = "";
    parsed.search = "";
    parsed.hash = "";
    return trimTrailingSlashes(parsed.toString());
  } catch {
    return "";
  }
}

function computeGeometryValidityRatio({ features, geometryType }: LayerObservation): number {
  if (features.length === 0 || geometryType === undefined) {
    return 1;
  }
  return features.filter(isFeatureGeometryValid).length / features.length;
}

function isFiniteCoordinatePair(value: unknown): boolean {
  return (
    Array.isArray(value) &&
    value.length >= 2 &&
    typeof value[0] === "number" &&
    Number.isFinite(value[0]) &&
    typeof value[1] === "number" &&
    Number.isFinite(value[1])
  );
}

function isNonEmptyCoordinateArray(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0 && value.every(isFiniteCoordinatePair);
}

function isFeatureGeometryValid({ geometry }: LayerFeature): boolean {
  if (!isObject(geometry)) {
    return false;
  }

  if (
    typeof geometry.x === "number" &&
    Number.isFinite(geometry.x) &&
    typeof geometry.y === "number" &&
    Number.isFinite(geometry.y)
  ) {
    return true;
  }
  if (Array.isArray(geometry.rings)) {
    return geometry.rings.length > 0 && geometry.rings.every(isNonEmptyCoordinateArray);
  }
  if (Array.isArray(geometry.paths)) {
    return geometry.paths.length > 0 && geometry.paths.every(isNonEmptyCoordinateArray);
  }
  if (Array.isArray(geometry.points)) {
    return isNonEmptyCoordinateArray(geometry.points);
  }

  return false;
}

function collectAttributeKeys(features: readonly LayerFeature[]): string[] {
  return Array.from(new Set(features.flatMap(({ attributes }) => Object.keys(attributes)))).sort();
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
