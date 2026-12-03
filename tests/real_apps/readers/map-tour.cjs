/* Exercise the public preview CLI and its generated controls with synthetic stops. */
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright-core");

async function syntheticInputs(scratch) {
  const item = "b".repeat(32);
  const layer = "stops";
  const title = "Sample tour";
  const pageFile = path.join(scratch, "entry.html");
  const mapFile = path.join(scratch, "map.json");
  await fs.writeFile(pageFile, `<script>loadJS("app/maptour-config.js");</script>
    <script>var configOptions = {webmap: "${item}", title: "${title}", firstRecordAsIntro: false};</script>`);
  await fs.writeFile(mapFile, JSON.stringify({ operationalLayers: [{
    id: layer, layerType: "ArcGISFeatureLayer",
    popupInfo: { fieldInfos: [{ fieldName: "Name" }, { fieldName: "description" }] },
  }] }));
  return [pageFile, mapFile, item, layer, title, "false"];
}

async function checkPaintedStop(page) {
  const marker = page.locator('.stop[data-index="1"] circle');
  const capture = async () => (await marker.screenshot({ animations: "disabled" })).toString("base64");
  const shown = await capture();
  const hideStops = await page.addStyleTag({ content: "#markers { opacity: 0 !important; }" });
  let hidden;
  try {
    hidden = await capture();
  } finally {
    await hideStops.evaluate((style) => style.remove());
  }
  const restored = await capture();
  const paintedFraction = await page.evaluate(async (screenshots) => {
    const [before, withoutStops, after] = await Promise.all(screenshots.map(async (png) => {
      const img = new Image();
      img.src = "data:image/png;base64," + png;
      await img.decode();
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height;
      const context = canvas.getContext("2d");
      context.drawImage(img, 0, 0);
      return context.getImageData(0, 0, img.width, img.height).data;
    }));
    if (before.length !== withoutStops.length || before.length !== after.length) return 0;
    function distance(a, b, i) {
      return Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2]));
    }
    let painted = 0;
    for (let i = 0; i < before.length; i += 4) {
      // A marker changes the same pixels twice. Allow small rasterization differences.
      if (distance(before, withoutStops, i) > 24 && distance(after, withoutStops, i) > 24 && distance(before, after, i) <= 12) {
        painted++;
      }
    }
    return painted / (before.length / 4);
  }, [shown, hidden, restored]);
  assert.ok(paintedFraction >= 0.15, "The stop layer must visibly paint the sampled marker");
}

async function run() {
  const scratch = await fs.mkdtemp(path.join(os.tmpdir(), "honua-tour-"));
  const report = { inputTokens: 0, outputTokens: 0, modelInvocations: 0 };
  let browser;
  let browserStart;
  try {
    const args = process.argv.slice(2);
    const [pageFile, mapFile, item, layer, title, intro, nameField = "Name", captionField = "description"] =
      args.length === 1 && args[0] === "--synthetic" ? await syntheticInputs(scratch) : args;
    assert.ok(title && ["true", "false"].includes(intro), "Supply --synthetic or the cached Map Tour inputs");
    const points = path.join(scratch, "points.json");
    const output = path.join(scratch, "preview.html");
    const denseStops = Array.from({ length: 50 }, (_, i) => ({
      attributes: { ID: 100 + i, [nameField]: "Stop " + (i + 1), [captionField]: "" },
      geometry: { x: -84, y: 37 },
    }));
    const features = [
      { attributes: { ID: 31, [nameField]: "Welcome", [captionField]: "Starting point" }, geometry: intro === "true" ? null : { x: -83, y: 36 } },
      { attributes: { ID: 7, [nameField]: "First stop", [captionField]: "<p>First &amp; second</p>" }, geometry: { x: -84, y: 37 } },
      ...denseStops,
      { attributes: { ID: 99, [nameField]: "Last stop", [captionField]: "Final caption" }, geometry: { x: -84.00001, y: 37.00001 } },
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
    browserStart = performance.now();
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
      const selected = page.locator(".stop.selected title");
      if (location === "Introduction") assert.equal(await selected.count(), 0);
      else assert.equal(await selected.textContent(), heading);
    }
    const startingLocation = intro === "true" ? "Introduction" : "36, -83";
    await checkStop("31", "Welcome", startingLocation);
    assert.ok(await previous.isDisabled());
    await next.click();
    await checkStop("7", "First stop", "37, -84");
    assert.equal(await page.locator("#description").textContent(), "First & second");
    await selector.selectOption("99");
    await checkStop("99", "Last stop", "37.00001, -84.00001");
    assert.ok(await next.isDisabled());
    await previous.click();
    const preceding = denseStops.at(-1).attributes;
    await checkStop(String(preceding.ID), preceding[nameField], "37, -84");
    await selector.selectOption("7");
    await previous.click();
    await checkStop("31", "Welcome", startingLocation);
    const map = await page.getByRole("img", { name: "Map of tour stops" }).boundingBox();
    assert.ok(map && map.width > 0 && map.height > 0);
    await checkPaintedStop(page);
    await page.setViewportSize({ width: 320, height: 812 });
    await page.waitForFunction(() => document.querySelector("svg").viewBox.baseVal.height > 520);
    await checkPaintedStop(page);
    for (let index = Number(intro === "true"); index < features.length; index++) {
      const marker = page.locator('.stop[data-index="' + index + '"] circle');
      await marker.scrollIntoViewIfNeeded();
      const bounds = await marker.boundingBox();
      assert.ok(bounds.width >= 23.9 && bounds.height >= 23.9);
      await page.mouse.click(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
      const { attributes, geometry } = features[index];
      await checkStop(String(attributes.ID), attributes[nameField], geometry.y + ", " + geometry.x);
    }
    assert.equal(errors, 0);
    assert.equal(externalRequests, 0);
    Object.assign(report, { verifiedStates: 7 + features.length - Number(intro === "true"), externalRequests });
  } finally {
    if (browserStart !== undefined) report.browserMs = Math.round(performance.now() - browserStart);
    try {
      if (browser) await browser.close();
    } finally {
      await fs.rm(scratch, { recursive: true, force: true });
      console.log(JSON.stringify(report));
    }
  }
}
run().catch(() => { console.error("Map Tour navigation qualification failed."); process.exitCode = 1; });
