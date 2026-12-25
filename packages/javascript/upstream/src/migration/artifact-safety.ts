const REDACTED_SECRET = "[REDACTED]";
const CREDENTIAL_KEY_PATTERN = /password|passwd|secret|token|authorization|api[-_]?key|credential/i;
const CREDENTIAL_NAME_PATTERN = "password|passwd|secret|token|authorization|api[-_]?key|credential";

export function sanitizeArtifactValue<T>(value: T): T {
  if (typeof value === "string") {
    return sanitizeArtifactString(value) as T;
  }
  if (Array.isArray(value)) {
    return value.map((entry) => sanitizeArtifactValue(entry)) as T;
  }
  if (typeof value === "object" && value !== null) {
    return Object.fromEntries(
      Object.entries(value).map(([key, entry]) => [
        key,
        isCredentialKey(key) ? REDACTED_SECRET : sanitizeArtifactValue(entry),
      ]),
    ) as T;
  }
  return value;
}

/** Finds each secret in a text, plain or percent-encoded, also where two of them overlap. */
export function createSecretRedactor(secrets: readonly string[]): (text: string) => string {
  const alternatives = secrets
    .map((secret) => secret.trim())
    .filter((secret) => secret !== "")
    .sort((left, right) => right.length - left.length)
    .map(secretPattern);
  if (alternatives.length === 0) {
    return (text) => text;
  }

  // The lookahead reports a match at every position, so that overlapping matches become one span.
  const pattern = new RegExp(`(?=(${alternatives.join("|")}))`, "giu");
  return (text) => {
    let redacted = "";
    let spanEnd = -1;
    for (const { index, 1: secret } of text.matchAll(pattern)) {
      if (index > spanEnd) {
        redacted += text.slice(Math.max(spanEnd, 0), index) + REDACTED_SECRET;
      }
      spanEnd = Math.max(spanEnd, index + secret.length);
    }
    return redacted + text.slice(Math.max(spanEnd, 0));
  };
}

function secretPattern(secret: string): string {
  return Array.from(secret, (character) => {
    const literal = character.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&");
    const encoded = Array.from(Buffer.from(character), (byte) => `%(?:25)*${Buffer.of(byte).toString("hex")}`);
    return `(?:${literal}|${encoded.join("")})`;
  }).join("");
}

export function stringifyArtifact(value: unknown): string {
  return `${JSON.stringify(sanitizeArtifactValue(value), null, 2)}\n`;
}

function sanitizeArtifactString(value: string): string {
  const sanitizedUrl = sanitizeHttpUrl(value);
  if (sanitizedUrl !== undefined) {
    return sanitizedUrl;
  }
  return value
    .replace(/(\bauthorization\s*[:=]\s*)[^\r\n,;]+/gi, `$1${REDACTED_SECRET}`)
    .replace(/\bBearer\s+[^\s,;]+/gi, `Bearer ${REDACTED_SECRET}`)
    .replace(new RegExp(`([?&](?:${CREDENTIAL_NAME_PATTERN})=)[^&#\\s]*`, "gi"), `$1${REDACTED_SECRET}`)
    .replace(new RegExp(`("(?:${CREDENTIAL_NAME_PATTERN})"\\s*:\\s*")([^"]*)(")`, "gi"), `$1${REDACTED_SECRET}$3`)
    .replace(new RegExp(`((?:${CREDENTIAL_NAME_PATTERN})\\s*[=:]\\s*)([^,\\s]+)`, "gi"), `$1${REDACTED_SECRET}`);
}

function sanitizeHttpUrl(value: string): string | undefined {
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    return undefined;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return undefined;
  }
  parsed.username = "";
  parsed.password = "";
  parsed.search = "";
  parsed.hash = "";
  return parsed.toString();
}

function isCredentialKey(key: string): boolean {
  return CREDENTIAL_KEY_PATTERN.test(key);
}
