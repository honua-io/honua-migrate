import fs from "node:fs";
import path from "node:path";

import { afterEach, describe, expect, it } from "vitest";
import {
  cleanUp,
  makeDirectory,
  ONE_FEATURE,
  reconcileArgs,
  runCli,
  runReconcile,
  SIGN_IN_REQUIRED,
  startService,
} from "./reconcile-cli-harness.js";

const DEMO_ARGS = ["demo", "--acknowledge-mutations", "--skip-import"];

afterEach(cleanUp);

function withOption(args: readonly string[], option: string, value: string): string[] {
  return args.map((arg, index) => (args[index - 1] === option ? value : arg));
}

function without(args: readonly string[], option: string): string[] {
  return args.filter((arg, index) => arg !== option && args[index - 1] !== option);
}

async function writePassingReport(command: "reconcile" | "demo", reportPath: string): Promise<void> {
  const service = await startService(() => ONE_FEATURE);
  const outputDir = path.join(path.dirname(reportPath), "app");
  const args =
    command === "reconcile"
      ? reconcileArgs({ source: service, target: service })
      : [...DEMO_ARGS, "--skip-reconcile", "--output-dir", outputDir];
  const result = await runCli([...args, "--report", reportPath, "--force"]);
  expect(result.status).toBe(0);
  expect(JSON.parse(fs.readFileSync(reportPath, "utf8")).passed).toBe(true);
}

describe("the report of a failed run", { timeout: 60_000 }, () => {
  it.each<[string, (args: string[]) => string[]]>([
    ["a bad URL", (args) => withOption(args, "--target-base-url", "target")],
    ["a missing option", (args) => without(args, "--target-service-id")],
    ["a bad layer id", (args) => withOption(args, "--layer-id", "first")],
    ["an unknown option", (args) => [...args, "--unknown"]],
    ["an unset credential variable", (args) => [...args, "--source-token-env", "HONUA_UNSET_VARIABLE"]],
    ["an error of the service", (args) => args],
  ])("reconcile leaves no earlier report after %s", async (_name, change) => {
    const reportPath = path.join(makeDirectory(), "report.json");
    await writePassingReport("reconcile", reportPath);
    const failing = await startService(() => SIGN_IN_REQUIRED);
    const args = change(reconcileArgs({ source: failing, target: failing }));
    const result = await runCli([...args, "--report", reportPath, "--force"]);
    expect(result.status).toBe(1);
    expect(result.stdout).not.toContain("passed=yes");
    expect(fs.existsSync(reportPath)).toBe(false);
  });

  it.each([
    ["a bad URL", [...DEMO_ARGS, "--source-base-url", "source"]],
    ["a missing option", DEMO_ARGS],
    ["an unknown option", [...DEMO_ARGS, "--unknown"]],
    ["a missing acknowledgement", ["demo", "--skip-import", "--skip-reconcile"]],
  ])("demo leaves no earlier report after %s", async (_name, args) => {
    const directory = makeDirectory();
    const reportPath = path.join(directory, "report.json");
    await writePassingReport("demo", reportPath);
    const outputArgs = ["--output-dir", path.join(directory, "next"), "--report", reportPath, "--force"];
    expect((await runCli([...args, ...outputArgs])).status).toBe(1);
    expect(fs.existsSync(reportPath)).toBe(false);
  });
});

describe("a report path that this command must not use", { timeout: 60_000 }, () => {
  it("keeps an existing report without --force", async () => {
    const reportPath = path.join(makeDirectory(), "report.json");
    await writePassingReport("reconcile", reportPath);
    const before = fs.readFileSync(reportPath, "utf8");
    const service = await startService(() => ONE_FEATURE);
    const result = await runReconcile({ source: service, target: service }, { args: ["--report", reportPath] });
    expect(result).toMatchObject({ status: 1, stdout: "" });
    expect(fs.readFileSync(reportPath, "utf8")).toBe(before);
    expect(service.requests).toEqual([]);
  });

  it("refuses a link that leads nowhere before the comparison, also without --force", async () => {
    const linkPath = path.join(makeDirectory(), "link.json");
    fs.symlinkSync(`${linkPath}.missing`, linkPath);
    const service = await startService(() => ONE_FEATURE);
    const result = await runReconcile({ source: service, target: service }, { args: ["--report", linkPath] });
    expect(result).toMatchObject({ status: 1, stdout: "" });
    expect(service.requests).toEqual([]);
  });

  it.each<[string, (existingPath: string) => void]>([
    ["notes", (existingPath) => fs.writeFileSync(existingPath, "# Notes\n")],
    ["other JSON", (existingPath) => fs.writeFileSync(existingPath, '{"passed":true}')],
    ["a folder", (existingPath) => fs.mkdirSync(existingPath)],
    ["a link that leads nowhere", (existingPath) => fs.symlinkSync(`${existingPath}.missing`, existingPath)],
  ])("--force refuses %s and leaves it unchanged", async (_name, create) => {
    const existingPath = path.join(makeDirectory(), "existing");
    create(existingPath);
    const before = fs.lstatSync(existingPath);
    const service = await startService(() => ONE_FEATURE);
    const sides = { source: service, target: service };
    const result = await runReconcile(sides, { args: ["--report", existingPath, "--force"] });
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=The --report path exists and is not a reconcile report; it was left unchanged.\n",
    });
    const { ino, mtimeMs, size } = fs.lstatSync(existingPath);
    expect({ ino, mtimeMs, size }).toEqual({ ino: before.ino, mtimeMs: before.mtimeMs, size: before.size });
    expect(service.requests).toEqual([]);
  });

  it("--force refuses a link to a report, and the report of the other command", async () => {
    const directory = makeDirectory();
    const reportPath = path.join(directory, "report.json");
    await writePassingReport("reconcile", reportPath);
    const linkPath = path.join(directory, "link.json");
    fs.symlinkSync(reportPath, linkPath);
    const service = await startService(() => ONE_FEATURE);
    const sides = { source: service, target: service };
    expect((await runReconcile(sides, { args: ["--report", linkPath, "--force"] })).status).toBe(1);
    expect((await runCli([...DEMO_ARGS, "--skip-reconcile", "--report", reportPath, "--force"])).status).toBe(1);
    expect(fs.lstatSync(linkPath).isSymbolicLink()).toBe(true);
    expect(JSON.parse(fs.readFileSync(reportPath, "utf8")).passed).toBe(true);
  });

  it.skipIf(process.getuid?.() === 0)("fails before the comparison when the folder is not writable", async () => {
    const directory = path.join(makeDirectory(), "locked");
    fs.mkdirSync(directory, { mode: 0o500 });
    const service = await startService(() => ONE_FEATURE);
    const args = ["--report", path.join(directory, "new", "report.json")];
    const result = await runReconcile({ source: service, target: service }, { args });
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=The --report path is in a folder that this command cannot write to.\n",
    });
    expect(service.requests).toEqual([]);
  });

  it("does not report a result when the file cannot be written after the comparison", async () => {
    const reportPath = path.join(makeDirectory(), "report.json");
    const service = await startService(() => {
      fs.writeFileSync(reportPath, "written by someone else");
      return ONE_FEATURE;
    });
    const result = await runReconcile(
      { source: service, target: service },
      { args: ["--report", reportPath, "--force"] },
    );
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "reconcileError=The report could not be written, so this run has no result.\n",
    });
    expect(fs.readFileSync(reportPath, "utf8")).toBe("written by someone else");
  });
});

describe("demo with a credential over plain HTTP", { timeout: 60_000 }, () => {
  it("fails before it creates the output folder", async () => {
    const outputDir = path.join(makeDirectory(), "output", "app");
    const result = await runCli(
      [
        ...[...DEMO_ARGS, "--output-dir", outputDir, "--layer-id", "0"],
        ...["--source-base-url", "https://source.example", "--source-service-id", "parcels"],
        ...["--target-base-url", "http://target.example", "--target-service-id", "parcels"],
        ...["--target-api-key-env", "TARGET_API_KEY"],
      ],
      { TARGET_API_KEY: "target-secret" },
    );
    expect(result).toEqual({
      status: 1,
      stdout: "",
      stderr: "demoError=target: a credential is sent only over HTTPS or to a loopback address\n",
    });
    expect(fs.existsSync(path.dirname(outputDir))).toBe(false);
  });
});
