import assert from "node:assert/strict";
import { readFile, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { chromium } from "playwright-core";

const evidence = process.env.HONUA_MIGRATION_EVIDENCE;
const samples = evidence ? [[0, 0, 0], [512, 128, 20], [1023, 1023, 62]] : JSON.parse(process.argv[3]);
const tif = await readFile(evidence ? "dist/grid.tif" : process.argv[2]);
const html = evidence ? await readFile("dist/index.html") : '<!DOCTYPE html><script src="/geotiff.js"></script>';
const reader = await readFile(evidence ? "dist/geotiff.js" : new URL("./node_modules/geotiff/dist-browser/geotiff.js", import.meta.url));
const offsets = new Set();
const server = createServer((req, res) => {
  if (req.url === "/") return res.writeHead(200, {"Content-Type": "text/html"}).end(html);
  if (req.url === "/geotiff.js") return res.writeHead(200, {"Content-Type": "application/javascript"}).end(reader);
  if (req.url !== "/grid.tif") return res.writeHead(404).end();
  const bounds = /^bytes=(\d+)-(\d+)$/.exec(req.headers.range || "");
  if (!bounds) return res.writeHead(416).end();
  const start = Number(bounds[1]);
  const end = Math.min(Number(bounds[2]), tif.length - 1);
  if (start > end || end - start + 1 === tif.length) return res.writeHead(416).end();
  offsets.add(start);
  res.writeHead(206, {
    "Accept-Ranges": "bytes", "Content-Range": `bytes ${start}-${end}/${tif.length}`,
    "Content-Length": end - start + 1, "Content-Type": "image/tiff",
  }).end(tif.subarray(start, end + 1));
});
await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
let browser;
try {
  browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto("http://127.0.0.1:" + server.address().port);
  let pixels;
  if (evidence) {
    assert.deepEqual(JSON.parse(process.env.HONUA_MIGRATION_COG_ASSETS), ["public/grid.tif"]);
    pixels = [];
    for (const [i, [, , value]] of samples.entries()) {
      await page.locator("button").nth(i).click();
      await page.waitForFunction(expected => document.querySelector("output").textContent === String(expected), value);
      pixels.push(Number(await page.locator("output").textContent()));
    }
  } else {
    pixels = await page.evaluate(async samples => {
      const tiff = await GeoTIFF.fromUrl("/grid.tif", {blockSize: 512});
      const image = await tiff.getImage();
      const values = [];
      for (const [x, y] of samples) {
        const [band] = await image.readRasters({window: [x, y, x + 1, y + 1], samples: [0]});
        values.push(band[0]);
      }
      return values;
    }, samples);
  }
  assert.deepEqual(pixels, samples.map(([, , value]) => value));
  assert(offsets.size > 1 && [...offsets].some(offset => offset > 0), "Expected distinct partial reads");
  if (evidence) {
    await writeFile(evidence, JSON.stringify({
      behaviorDigest: createHash("sha256").update(JSON.stringify(pixels)).digest("hex"),
      verifiedQueries: 0, verifiedAssetRanges: {"public/grid.tif": offsets.size},
    }));
  } else console.log(JSON.stringify({browser: "chromium", samples, rangeOffsets: [...offsets]}));
} finally {
  await browser?.close();
  server.close();
}
