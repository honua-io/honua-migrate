import { execFile } from "node:child_process";

export function invokeImportSdk(
  operation: "start" | "status",
  options: { adminBaseUrl: string; adminApiKey?: string },
  payload: Record<string, unknown>,
  timeout: number,
): Promise<unknown> {
  const input = JSON.stringify({ target: options.adminBaseUrl, apiKey: options.adminApiKey ?? "", payload });
  return new Promise((resolve, reject) => {
    const child = execFile(
      "honua-migrate-import",
      [operation],
      { encoding: "utf8", timeout, maxBuffer: 8 * 1024 * 1024 },
      (error, stdout) => {
        if (error?.code === "ENOENT") {
          reject(
            new Error("Install the .NET import helper honua-migrate-import on PATH. See the GeoServices import setup."),
          );
          return;
        }
        let reply: unknown;
        try {
          reply = JSON.parse(stdout);
        } catch {
          reject(new Error("The .NET import helper did not return a valid response."));
          return;
        }
        if (error) {
          const status = reply && typeof reply === "object" && "httpStatus" in reply ? reply.httpStatus : undefined;
          reject(
            new Error(
              typeof status === "number" && Number.isInteger(status) && status >= 100 && status <= 599
                ? `Import request failed with HTTP status ${status}.`
                : "The .NET import helper could not complete the SDK operation.",
            ),
          );
          return;
        }
        resolve(reply);
      },
    );
    // execFile reports launch failures through its callback, even if stdin closes first.
    child.stdin?.on("error", () => {});
    child.stdin?.end(input);
  });
}
