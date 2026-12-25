import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";

import { getProjectRoot, withCliLockAsync } from "./migration-cli-lock.js";
import { getPreparedMigrationCliPath } from "./prepared-sdk-artifacts.js";

export interface StubService {
  baseUrl: string;
  requests: http.IncomingMessage[];
}

export interface CliResult {
  status: number | null;
  stdout: string;
  stderr: string;
}

export const SIGN_IN_REQUIRED = { error: { code: 499, message: "Token Required" } };
export const ONE_FEATURE = { count: 1, features: [{ attributes: { OBJECTID: 1 }, geometry: { x: 1, y: 2 } }] };
export const CREDENTIALS = {
  args: ["--source-token-env", "SOURCE_TOKEN", "--target-api-key-env", "TARGET_API_KEY"],
  env: { SOURCE_TOKEN: "source-secret", TARGET_API_KEY: "target-secret" },
};

const servers: http.Server[] = [];
const directories: string[] = [];

export async function startService(
  answer: (request: http.IncomingMessage, response: http.ServerResponse) => unknown,
): Promise<StubService> {
  const requests: http.IncomingMessage[] = [];
  const server = http.createServer((request, response) => {
    requests.push(request);
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify(answer(request, response)));
  });
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, requests };
}

export function makeDirectory(): string {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "honua-cli-sides-"));
  directories.push(directory);
  return directory;
}

export async function cleanUp(): Promise<void> {
  await Promise.all(servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))));
  for (const directory of directories.splice(0)) {
    fs.rmSync(directory, { recursive: true, force: true });
  }
}

export function reconcileArgs(sides: { source: StubService; target: StubService }): string[] {
  return [
    "reconcile",
    ...["--source-base-url", sides.source.baseUrl, "--source-service-id", "parcels"],
    ...["--target-base-url", sides.target.baseUrl, "--target-service-id", "parcels"],
    ...["--layer-id", "0"],
  ];
}

export function runCli(args: readonly string[], env: Record<string, string> = {}): Promise<CliResult> {
  return withCliLockAsync(
    () =>
      new Promise((resolve, reject) => {
        const child = spawn(process.execPath, [getPreparedMigrationCliPath(), ...args], {
          cwd: getProjectRoot(),
          env: { ...process.env, ...env },
          stdio: ["ignore", "pipe", "pipe"],
        });
        let stdout = "";
        let stderr = "";
        child.stdout.on("data", (chunk) => {
          stdout += String(chunk);
        });
        child.stderr.on("data", (chunk) => {
          stderr += String(chunk);
        });
        child.on("error", reject);
        child.on("close", (status) => resolve({ status, stdout, stderr }));
      }),
  );
}

export function runReconcile(
  sides: { source: StubService; target: StubService },
  extra: { args?: readonly string[]; env?: Record<string, string> } = {},
): Promise<CliResult> {
  return runCli([...reconcileArgs(sides), ...(extra.args ?? [])], extra.env);
}
