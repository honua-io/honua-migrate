import fs from "node:fs";
import type http from "node:http";
import path from "node:path";

import { afterEach, describe, expect, it } from "vitest";
import {
  CREDENTIALS,
  cleanUp,
  makeDirectory,
  ONE_FEATURE,
  runReconcile,
  SIGN_IN_REQUIRED,
  startService,
} from "./reconcile-cli-harness.js";

const EMPTY = { count: 0, features: [] };

afterEach(cleanUp);

describe("migration cli reconcile between two services", { timeout: 60_000 }, () => {
  it("fails when both services answer with an error", async () => {
    const source = await startService(() => SIGN_IN_REQUIRED);
    const target = await startService(() => SIGN_IN_REQUIRED);
    const result = await runReconcile({ source, target });
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr:
        "reconcileError=source: the service answered with error 499: Token Required; " +
        "target: the service answered with error 499: Token Required\n",
    });
  });

  it("reports the error, not a count difference, when one service answers with an error", async () => {
    const source = await startService(() => ONE_FEATURE);
    const target = await startService(() => SIGN_IN_REQUIRED);
    const result = await runReconcile({ source, target });
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=target: the service answered with error 499: Token Required\n",
    });
  });

  it.each([
    ["empty", EMPTY],
    ["equal", ONE_FEATURE],
  ])("matches two %s layers", async (_name, layer) => {
    const source = await startService(() => layer);
    const target = await startService(() => layer);
    const result = await runReconcile({ source, target });
    expect(result.status).toBe(0);
    expect(result.stdout).toContain(`sourceCount=${layer.count} targetCount=${layer.count}`);
    expect(result.stdout).toContain("passed=yes");
  });

  it("signs in to each side with the credential from its environment variable", async () => {
    const source = await startService((request) =>
      request.headers["x-esri-authorization"] === "Bearer source-secret" ? ONE_FEATURE : SIGN_IN_REQUIRED,
    );
    const target = await startService((request) =>
      request.headers["x-api-key"] === "target-secret" ? ONE_FEATURE : SIGN_IN_REQUIRED,
    );
    const result = await runReconcile({ source, target }, CREDENTIALS);
    expect(result.status).toBe(0);
    expect(result.stdout).toContain("passed=yes");
    expect(result.stdout + result.stderr).not.toContain("secret");
    for (const { url } of [...source.requests, ...target.requests]) {
      expect(url).not.toContain("secret");
    }
  });

  it("does not follow a redirect with a credential", async () => {
    const elsewhere = await startService(() => ONE_FEATURE);
    const source = await startService(() => ONE_FEATURE);
    const target = await startService((_request, response) => {
      response.writeHead(302, { Location: `${elsewhere.baseUrl}/` });
      return {};
    });
    const result = await runReconcile({ source, target }, CREDENTIALS);
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=target: the service answered with HTTP 302\n",
    });
    expect(elsewhere.requests).toEqual([]);
  });

  it("reports a difference without the credentials that the services repeat", async () => {
    const echoing = (header: string) => (request: http.IncomingMessage) => {
      const credential = String(request.headers[header]).replace("Bearer ", "");
      return { count: 1, features: [{ attributes: { [credential]: 1 }, geometry: { x: 1, y: 2 } }] };
    };
    const source = await startService(echoing("x-esri-authorization"));
    const target = await startService(echoing("x-api-key"));
    const reportPath = path.join(makeDirectory(), "report.json");
    const result = await runReconcile(
      { source, target },
      { ...CREDENTIALS, args: [...CREDENTIALS.args, "--report", reportPath] },
    );
    expect(result.status).toBe(2);
    expect(result.stdout).toContain("passed=no");
    const report = fs.readFileSync(reportPath, "utf8");
    expect(JSON.parse(report)).toMatchObject({ passed: false, missingInTargetAttributeKeys: ["[REDACTED]"] });
    expect(result.stdout + result.stderr + report).not.toMatch(/(source|target)-secret/);
  });

  it("refuses an unset variable before any request, without repeating the argument", async () => {
    const source = await startService(() => ONE_FEATURE);
    const target = await startService(() => ONE_FEATURE);
    const result = await runReconcile({ source, target }, { args: ["--source-token-env", "pasted-secret"] });
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=--source-token-env must name an environment variable that is set and not empty.\n",
    });
    expect([...source.requests, ...target.requests]).toEqual([]);
  });

  it.each([
    [
      "a count marked as incomplete",
      { ...ONE_FEATURE, exceededTransferLimit: true },
      "the count is marked as incomplete",
    ],
    ["one feature for a count of 500", { ...ONE_FEATURE, count: 500 }, "use --sample-size 1 or less"],
    ["features for a count of zero", { ...ONE_FEATURE, count: 0 }, "more features than the count of 0"],
  ])("fails on %s", async (_name, answer, reason) => {
    const service = await startService(() => answer);
    const result = await runReconcile({ source: service, target: service });
    expect(result).toMatchObject({ status: 1, stdout: "" });
    expect(result.stderr).toContain(reason);
  });

  it("fails when the last feature is followed by more", async () => {
    const service = await startService(({ url }) => ({
      ...ONE_FEATURE,
      exceededTransferLimit: !url?.includes("returnCountOnly"),
    }));
    const result = await runReconcile({ source: service, target: service });
    expect(result).toMatchObject({ status: 1, stdout: "" });
    expect(result.stderr).toContain("exceededTransferLimit contradicts the count after 1 of 1 features");
  });

  it("fails when a later page repeats an earlier feature in another order", async () => {
    const service = await startService(({ url }) => {
      const objectIds = url?.includes("resultOffset") ? [3, 1] : [1, 2];
      return { count: 4, objectIdFieldName: "ID", features: objectIds.map((ID) => ({ attributes: { ID } })) };
    });
    const result = await runReconcile({ source: service, target: service });
    expect(result).toMatchObject({ status: 1, stdout: "" });
    expect(result.stderr).toContain(
      "source: the sample repeats a feature with the same object id; " +
        "if the service cannot return a second page, use --sample-size 2 or less",
    );
  });

  it("compares a layer that cannot be paged with the suggested sample size", async () => {
    const service = await startService(({ url }) =>
      url?.includes("resultOffset")
        ? { error: { code: 400, message: "Pagination is not supported" } }
        : { ...ONE_FEATURE, count: 500 },
    );
    const sides = { source: service, target: service };
    const refused = await runReconcile(sides);
    expect(refused.status).toBe(1);
    expect(refused.stderr).toContain(
      "Pagination is not supported; if the service cannot return a second page, use --sample-size 1",
    );
    expect((await runReconcile(sides, { args: ["--sample-size", "1"] })).status).toBe(0);
  });

  it("matches two equal tables without geometry and reports a table that became a point layer", async () => {
    const table = await startService(() => ({
      count: 2,
      features: [{ attributes: { A: 1 } }, { attributes: { A: 1 } }],
    }));
    const points = await startService(() => ({
      count: 2,
      features: Array.from({ length: 2 }, () => ({ attributes: { A: 1 }, geometry: { x: 1, y: 2 } })),
    }));
    const equal = await runReconcile({ source: table, target: table });
    expect(equal.status).toBe(0);
    expect(equal.stdout).toContain("passed=yes");
    const different = await runReconcile({ source: table, target: points });
    expect(different.status).toBe(2);
    expect(different.stdout).toContain("geometry-type:fail");
  });

  it("leaves no part of two overlapping credentials", async () => {
    const service = await startService(() => ({ error: { message: "Unknown abc-shared-xyz." } }));
    const result = await runReconcile(
      { source: service, target: service },
      { ...CREDENTIALS, env: { SOURCE_TOKEN: "abc-shared", TARGET_API_KEY: "shared-xyz" } },
    );
    expect(result.stderr).toBe(
      "reconcileError=source: the service answered with an error: Unknown [REDACTED].; " +
        "target: the service answered with an error: Unknown [REDACTED].\n",
    );
  });

  it("refuses a base URL that contains the credential, without repeating it", async () => {
    const service = await startService(() => ONE_FEATURE);
    const target = { ...service, baseUrl: `${service.baseUrl}/target-secret` };
    const result = await runReconcile({ source: service, target }, CREDENTIALS);
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=target: the base URL or the service ID contains a credential\n",
    });
    expect(service.requests).toEqual([]);
  });
});
