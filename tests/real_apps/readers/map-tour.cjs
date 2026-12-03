/* Exercise the public preview CLI and its generated controls with synthetic stops. */
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright-core");

async function run() {
  const [pageFile, mapFile, item, layer, title, intro, nameField = "Name", captionField = "description"] = process.argv.slice(2);
  assert.ok(title && ["true", "false"].includes(intro), "Supply the cached page, web map, map ID, layer ID, expected title and intro flag");
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), "honua-tour-"));
  const report = { inputTokens: 0, outputTokens: 0, modelInvocations: 0 };
  let browser;
  try {
    const points = path.join(scratch, "points.json");
    const output = path.join(scratch, "preview.html");
    const features = [
      { attributes: { ID: 31, [nameField]: "Welcome", [captionField]: "Starting point" }, geometry: intro === "true" ? null : { x: -83, y: 36 } },
      { attributes: { ID: 7, [nameField]: "First stop", [captionField]: "<p>First &amp; second</p>" }, geometry: { x: -84, y: 37 } },
      { attributes: { ID: 99, [nameField]: "Last stop", [captionField]: "Final caption" }, geometry: { x: -85, y: 38 } },
    ];
    await fs.writeFile(points, JSON.stringify({
      geometryType: "esriGeometryPoint", spatialReference: { wkid: 4326 },
      objectIdFieldName: "ID", features,
    }));
    const start = performance.now();
    try {
      execFileSync(process.env.PYTHON || "python", [
        "-m", "honua_migrate", "code", "map-tour-preview", pageFile, "--web-map", mapFile,
        "--web-map-id", item, "--layer-id", layer, "--name-field", nameField,
        "--caption-field", captionField, "--synthetic-stops", "--points", points, "--output", output,
      ], { stdio: "ignore", timeout: 30000 });
    } finally {
      report.conversionMs = Math.round(performance.now() - start);
    }
    const browserStart = performance.now();
    browser = await chromium.launch();
    const context = await browser.newContext({ offline: true, serviceWorkers: "block" });
    let externalRequests = 0;
    await context.route(/^https?:/, (route) => { externalRequests++; return route.abort(); });
    const page = await context.newPage();
    page.setDefaultTimeout(3000);
    let errors = 0;
    page.on("pageerror", () => errors++);
    await page.goto(pathToFileURL(output).href);
    assert.equal(await page.title(), title);
    assert.equal(await page.getByText("Synthetic stop rehearsal", { exact: true }).count(), 1);
    const selector = page.getByRole("combobox", { name: "Tour stops" });
    const previous = page.getByRole("button", { name: "Previous" });
    const next = page.getByRole("button", { name: "Next" });
    async function checkStop(id, heading, location) {
      assert.equal(await selector.inputValue(), id);
      assert.equal(await page.getByRole("heading", { level: 2 }).textContent(), heading);
      assert.equal(await page.locator("#location").textContent(), location);
    }
    const startingLocation = intro === "true" ? "Introduction" : "36, -83";
    await checkStop("31", "Welcome", startingLocation);
    assert.ok(await previous.isDisabled());
    await next.click();
    await checkStop("7", "First stop", "37, -84");
    assert.equal(await page.locator("#description").textContent(), "First & second");
    await selector.selectOption("99");
    await checkStop("99", "Last stop", "38, -85");
    assert.ok(await next.isDisabled());
    await previous.click();
    await checkStop("7", "First stop", "37, -84");
    await previous.click();
    await checkStop("31", "Welcome", startingLocation);
    assert.equal(errors, 0);
    assert.equal(externalRequests, 0);
    Object.assign(report, { verifiedStates: 5, externalRequests, browserMs: Math.round(performance.now() - browserStart) });
  } finally {
    try {
      if (browser) await browser.close();
    } finally {
      await fs.rm(scratch, { recursive: true, force: true });
      console.log(JSON.stringify(report));
    }
  }
}
run().catch(() => { console.error("Map Tour navigation qualification failed."); process.exitCode = 1; });
