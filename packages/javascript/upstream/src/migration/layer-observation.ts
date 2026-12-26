import { sanitizeArtifactValue } from "./artifact-safety.js";
import { encodeServiceIdPath, trimTrailingSlashes } from "./path-utils.js";

export interface LayerSide {
  baseUrl: string;
  serviceId: string;
  layerId: number;
  credential?: { header: string; headerValue: string };
}

export interface LayerObservation {
  count: number;
  features: LayerFeature[];
  geometryType?: string;
}

export interface LayerFeature {
  attributes: Record<string, unknown>;
  geometry?: unknown;
}

export interface LayerReader {
  fetchFn: typeof fetch;
  side: LayerSide;
  redact: (text: string) => string;
}

interface FeaturePage {
  features: LayerFeature[];
  answer: Record<string, unknown>;
}

const MAX_SERVICE_MESSAGE_LENGTH = 300;
const NO_GEOMETRY_TYPE = "esriGeometryNull";

/** Reads the count and a complete sample of a layer, or throws when the answers contradict each other. */
export async function observeLayer(reader: LayerReader, sampleSize: number): Promise<LayerObservation> {
  const [countAnswer, firstPage] = await Promise.all([
    queryLayer(reader, { returnCountOnly: "true" }),
    queryFeatures(reader, sampleSize),
  ]);
  const count = readCount(countAnswer);
  const features = await completeSample(reader, firstPage, count, sampleSize);
  return { count, features, geometryType: readGeometryType(firstPage.answer, features) };
}

function readCount({ count, exceededTransferLimit }: Record<string, unknown>): number {
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0) {
    throw new Error("the count is missing or not a whole number");
  }
  if (exceededTransferLimit) {
    throw new Error("the count is marked as incomplete (exceededTransferLimit)");
  }
  return count;
}

async function completeSample(
  reader: LayerReader,
  firstPage: FeaturePage,
  count: number,
  sampleSize: number,
): Promise<LayerFeature[]> {
  const expected = Math.min(count, sampleSize);
  const refuseRepeats = createRepeatGuard(firstPage.answer.objectIdFieldName);
  const features: LayerFeature[] = [];
  const addPage = (page: FeaturePage) => {
    if (page.features.length === 0 && features.length < expected) {
      throw new Error(`the sample has ${features.length} of ${expected} expected features`);
    }
    refuseRepeats(page.features);
    features.push(...page.features);
    assertAgreesWithCount(features.length, count, page.answer.exceededTransferLimit);
  };

  addPage(firstPage);
  const pageHint = `if the service cannot return a second page, use --sample-size ${features.length} or less`;
  while (features.length < expected) {
    // The page size stays the same, so that a service that ignores the offset repeats a whole page.
    await queryFeatures(reader, sampleSize, features.length)
      .then(addPage)
      .catch((error: Error) => {
        throw new Error(`${error.message}; ${pageHint}`);
      });
  }
  return features.slice(0, expected);
}

function assertAgreesWithCount(featuresRead: number, count: number, exceededTransferLimit: unknown): void {
  if (featuresRead > count) {
    throw new Error(`the sample has more features than the count of ${count}`);
  }
  const hasMoreFeatures = exceededTransferLimit ?? featuresRead < count;
  if (hasMoreFeatures !== featuresRead < count) {
    throw new Error(`exceededTransferLimit contradicts the count after ${featuresRead} of ${count} features`);
  }
}

/** Without an object id, equal rows can be different features, so only a whole repeated page counts as a repeat. */
function createRepeatGuard(objectIdField: unknown): (features: readonly LayerFeature[]) => void {
  const seen = new Set<string>();
  const refuseSeen = (key: string, message: string) => {
    if (seen.has(key)) {
      throw new Error(message);
    }
    seen.add(key);
  };

  if (typeof objectIdField === "string" && objectIdField !== "") {
    return (features) => {
      for (const feature of features) {
        refuseSeen(readObjectId(feature, objectIdField), "the sample repeats a feature with the same object id");
      }
    };
  }
  return (features) => {
    const rows = features.map((feature) => JSON.stringify(feature)).sort();
    refuseSeen(JSON.stringify(rows), "the service repeats a page instead of returning the next one");
  };
}

function readObjectId({ attributes }: LayerFeature, objectIdField: string): string {
  const name = Object.keys(attributes).find((key) => key.toLowerCase() === objectIdField.toLowerCase());
  const objectId = name === undefined ? undefined : attributes[name];
  if (typeof objectId === "number") {
    if (!Number.isFinite(objectId)) {
      throw new Error("the sample has a feature without its object id");
    }
    return String(objectId);
  }
  if (typeof objectId === "string" && objectId.trim() !== "") {
    return objectId;
  }
  throw new Error("the sample has a feature without its object id");
}

function readGeometryType(
  { geometryType }: Record<string, unknown>,
  features: readonly LayerFeature[],
): string | undefined {
  if (typeof geometryType === "string" && geometryType !== "" && geometryType !== NO_GEOMETRY_TYPE) {
    return geometryType;
  }
  const geometries = features.map(({ geometry }) => geometry).filter((geometry) => geometry != null);
  const types = geometries.map(geometryTypeOf);
  return types.find((type) => type !== undefined) ?? (geometries.length > 0 ? "unrecognized" : undefined);
}

function geometryTypeOf(geometry: unknown): string | undefined {
  if (!isObject(geometry)) {
    return undefined;
  }
  if (typeof geometry.x === "number" && Number.isFinite(geometry.x)) {
    return "esriGeometryPoint";
  }
  if (Array.isArray(geometry.rings)) {
    return "esriGeometryPolygon";
  }
  if (Array.isArray(geometry.paths)) {
    return "esriGeometryPolyline";
  }
  return Array.isArray(geometry.points) ? "esriGeometryMultipoint" : undefined;
}

async function queryFeatures(reader: LayerReader, pageSize: number, offset = 0): Promise<FeaturePage> {
  const answer = await queryLayer(reader, {
    outFields: "*",
    returnGeometry: "true",
    resultRecordCount: String(pageSize),
    ...(offset > 0 ? { resultOffset: String(offset) } : {}),
  });
  if (!Array.isArray(answer.features)) {
    throw new Error("the sample has no feature list");
  }
  if (!answer.features.every(isLayerFeature)) {
    throw new Error("the sample has a feature without attributes");
  }
  return { features: answer.features, answer };
}

function isLayerFeature(feature: unknown): feature is LayerFeature {
  return isObject(feature) && isObject(feature.attributes) && Object.keys(feature.attributes).length > 0;
}

async function queryLayer(reader: LayerReader, params: Record<string, string>): Promise<Record<string, unknown>> {
  const { status, ok, text } = await requestText(reader, buildQueryUrl(reader.side, params));
  if (!ok) {
    throw new Error(`the service answered with HTTP ${status}`);
  }

  const answer = parseJson(text);
  if (!isObject(answer) || Array.isArray(answer)) {
    throw new Error("the answer is not a JSON object");
  }
  if (answer.error !== undefined && answer.error !== null) {
    throw new Error(describeServiceError(answer.error, reader.redact));
  }
  return answer;
}

async function requestText(
  { fetchFn, side: { credential } }: LayerReader,
  url: string,
): Promise<{ status: number; ok: boolean; text: string }> {
  try {
    const response = await fetchFn(url, {
      method: "GET",
      // A followed redirect would hand the credential header to another host.
      redirect: credential ? "manual" : "follow",
      headers: {
        Accept: "application/json",
        // Prevent lingering keep-alive sockets from keeping CLI processes alive.
        Connection: "close",
        ...(credential ? { [credential.header]: credential.headerValue } : {}),
      },
    });
    return { status: response.status, ok: response.ok, text: await response.text() };
  } catch (error) {
    // The original message can contain the credential header or the URL.
    const code = isObject(error) && isObject(error.cause) ? error.cause.code : undefined;
    throw new Error(typeof code === "string" ? `the request failed (${code})` : "the request failed");
  }
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

function describeServiceError(error: unknown, redact: (text: string) => string): string {
  const { code, message } = isObject(error) ? error : {};
  const summary = `the service answered with ${typeof code === "number" ? `error ${redact(String(code))}` : "an error"}`;
  if (typeof message !== "string" || message.trim() === "") {
    return summary;
  }
  const serviceMessage = sanitizeArtifactValue(redact(message))
    .replace(/[\s\p{Cc}]+/gu, " ")
    .trim();
  return `${summary}: ${serviceMessage.slice(0, MAX_SERVICE_MESSAGE_LENGTH)}`;
}

function buildQueryUrl(side: LayerSide, params: Record<string, string>): string {
  const query = new URLSearchParams({ f: "json", where: "1=1", ...params });
  return (
    `${trimTrailingSlashes(side.baseUrl)}/rest/services/${encodeServiceIdPath(side.serviceId)}` +
    `/FeatureServer/${side.layerId}/query?${query.toString()}`
  );
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
