import { describe, expect, it } from "vitest";
import { createSecretRedactor, sanitizeArtifactValue, stringifyArtifact } from "../src/migration/artifact-safety.js";

describe("migration artifact safety", () => {
  it("removes credentials, every URL query string, and fragments from persisted values", () => {
    const artifact = stringifyArtifact({
      url: "https://user:password@example.test/items?context=innocent-secret#details",
      accessCredential: "credential-value",
      databasePasswd: "password-value",
      clientSecret: "secret-value",
      api_key: "api-key-value",
    });

    expect(JSON.parse(artifact)).toEqual({
      url: "https://example.test/items",
      accessCredential: "[REDACTED]",
      databasePasswd: "[REDACTED]",
      clientSecret: "[REDACTED]",
      api_key: "[REDACTED]",
    });
    expect(artifact).not.toMatch(/password-value|secret-value|api-key-value|innocent-secret|details/);
  });

  it("redacts bearer authorization strings at any nesting depth", () => {
    const sanitized = sanitizeArtifactValue({
      headers: ["Authorization: Bearer bearer-value"],
      nested: { note: "uses bearer another-value; for authentication" },
    });

    expect(sanitized).toEqual({
      headers: ["Authorization: [REDACTED]"],
      nested: { note: "uses Bearer [REDACTED]; for authentication" },
    });
  });

  it.each([
    [["abc", "abcdef"], "x abcdef y", "x [REDACTED] y"],
    [["abcd", "cdef"], "x abcdef y", "x [REDACTED] y"],
    [["aba"], "x ababa y", "x [REDACTED] y"],
    [["a/b"], "a/b A%2fb a%2Fb a%252Fb", "[REDACTED] [REDACTED] [REDACTED] [REDACTED]"],
    [["a.b"], "a.b axb", "[REDACTED] axb"],
    [["", " "], "a b", "a b"],
  ])("redacts the secrets %j from %j", (secrets, text, expected) => {
    expect(createSecretRedactor(secrets)(text)).toBe(expected);
  });
});
