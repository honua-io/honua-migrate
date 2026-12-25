import fs from "node:fs";
import path from "node:path";

import { stringifyArtifact } from "./artifact-safety.js";
import { preflightOutputPlan, writeOutputFilesAtomically } from "./output-writer.js";

type ReportCommand = "reconcile" | "demo";

const REPORT_FIELDS: Record<ReportCommand, Record<string, string>> = {
  reconcile: { sourceServiceId: "string", targetServiceId: "string", layerId: "number", checks: "object" },
  demo: { fixtureName: "string", codemodTarget: "string", workingAppDir: "string", migration: "object" },
};

/**
 * Takes over the report path before the command validates anything else, so that no failure leaves the verdict of
 * an earlier run in place. Only a report of the same command is removed, and only with --force.
 */
export function claimReportFile(command: string, argv: readonly string[]): void {
  const optionIndex = argv.lastIndexOf("--report");
  const requestedPath = optionIndex < 0 ? undefined : argv[optionIndex + 1];
  if (!isReportCommand(command) || !requestedPath) {
    return;
  }
  const reportPath = path.resolve(requestedPath);
  const existing = fs.lstatSync(reportPath, { throwIfNoEntry: false });
  const force = argv.some((token, index) => token === "--force" && index !== optionIndex + 1);
  if (existing && !force) {
    throw new Error("The --report path exists; rerun with --force to replace an earlier report.");
  }
  if (existing && !(existing.isFile() && isReportOf(command, reportPath))) {
    throw new Error(`The --report path exists and is not a ${command} report; it was left unchanged.`);
  }
  preflightOutputPlan({ files: [requestedPath], force });
  assertWritableDirectory(path.dirname(reportPath));
  if (existing) {
    fs.unlinkSync(reportPath);
  }
}

export function writeReportFile(reportPath: string, report: unknown): void {
  try {
    writeOutputFilesAtomically([{ path: reportPath, contents: stringifyArtifact(report) }]);
  } catch (error) {
    throw new Error("The report could not be written, so this run has no result.", { cause: error });
  }
}

function isReportCommand(command: string): command is ReportCommand {
  return Object.hasOwn(REPORT_FIELDS, command);
}

function isReportOf(command: ReportCommand, filePath: string): boolean {
  let content: unknown;
  try {
    content = JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch {
    return false;
  }
  if (typeof content !== "object" || content === null) {
    return false;
  }
  const fields = new Map(Object.entries(content));
  return Object.entries({ ...REPORT_FIELDS[command], passed: "boolean" }).every(
    ([name, type]) => typeof fields.get(name) === type && fields.get(name) !== null,
  );
}

function assertWritableDirectory(directory: string): void {
  let existing = directory;
  while (!fs.existsSync(existing)) {
    existing = path.dirname(existing);
  }
  try {
    fs.accessSync(existing, fs.constants.W_OK | fs.constants.X_OK);
  } catch {
    throw new Error("The --report path is in a folder that this command cannot write to.");
  }
}
