// npm script entry point used by the trusted, disposable boundary test checkout.
import { copyFile, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { verifyNativeSource } from "./real-app-native.mjs";
const [sample, rawPort, failureOutput] = process.argv.slice(2);
const port = Number(rawPort);
const phase = process.env.HONUA_MIGRATION_MODE || "baseline";
if (phase === "honua-native") await verifyNativeSource(process.cwd());
const output = resolve("browser-result.json");
const config = resolve("browser-config.json");
await writeFile(config, JSON.stringify({ sample, phase, output, port, site: resolve("dist"),
  target: process.env.HONUA_MIGRATION_TARGET,
  bindings: JSON.parse(process.env.HONUA_MIGRATION_BINDINGS || "{}") }));
process.argv[2] = config;
await import("./real-app-browser.mjs");
if (process.exitCode && failureOutput && phase !== "baseline") await copyFile(output, failureOutput);
if (process.env.HONUA_MIGRATION_EVIDENCE && !process.exitCode) {
  const { status, behaviorDigest, verifiedQueries } = JSON.parse(await readFile(output));
  if (status !== "passed") throw Error("Missing successful browser evidence");
  await writeFile(process.env.HONUA_MIGRATION_EVIDENCE,
    JSON.stringify({ behaviorDigest, verifiedQueries: verifiedQueries ?? 0 }), { flag: "wx" });
}
