import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { previewBoundApp } from "../src/migration/bound-app.js";

const url = "https://source.example/rest/services/data/FeatureServer/7";
const mapUrl = "https://source.example/rest/services/city/MapServer/7";
const bindings = {
  [url]: { serviceId: "roads", servicePath: "Public/Streets", layerId: 96 },
  [mapUrl]: { serviceId: "city", layerId: 1 },
};
let root: string;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "bound-app-test-"));
});
afterEach(() => {
  fs.rmSync(root, { recursive: true, force: true });
});
function run(source: string, mode: "honua-native" | "honua-compat" = "honua-native", manifest = {}) {
  fs.writeFileSync(path.join(root, "main.ts"), source);
  fs.writeFileSync(
    path.join(root, "package.json"),
    `${JSON.stringify({ name: "test", private: true, ...manifest }, null, 2)}\n`,
  );
  const preview = previewBoundApp({ root, mode, target: "https://honua.example", bindings });
  expect(fs.readFileSync(path.join(root, "main.ts"), "utf8")).toBe(source);
  return preview;
}
it.each([
  ["executeForCount", "queryFeatureCount"],
  ["executeForIds", "queryObjectIds"],
])("binds %s using the published layer id", (method, native) => {
  const input = `${[
    `import { ${method} as query } from "@arcgis/core/rest/query.js";`,
    `export const result=query("${url}",{where:"active=1"});`,
    "export function other(query:()=>number){ return query(); }",
  ].join("\n")}\n`;
  const { patch } = run(input);
  expect(patch).toContain('transport: "grpc-web"');
  expect(patch).toContain(`featureLayer("roads", 96).${native}({where:"active=1"})`);
  expect(patch).toContain('from "@honua/sdk/grpc-web"');
  expect(patch).toContain('"@honua/sdk": "0.5.2"');
  expect(patch).not.toContain("-export function other");
});
it.each(["{where}", "{where: where}", '{"where": where}'])("preserves runtime filter %s", (options) => {
  const { patch, holds } = run(
    `import { executeForCount } from "@arcgis/core/rest/query.js";\nexport function count(where: string) {return executeForCount("${url}", ${options});}\n`,
    "honua-native",
    { dependencies: { "@arcgis/core": "4.34.8" } },
  );
  expect(holds).toEqual([]);
  expect(patch).toContain(`featureLayer("roads", 96).queryFeatureCount(${options})`);
  expect(patch).toContain('-    "@arcgis/core":');
});
it.each(["{...opts, where}", "{[key]: where}", "{where, geometry}", "{where: getPredicate()}"])(
  "holds unrecognized query options %s",
  (options) => {
    const { patch, holds } = run(
      `import { executeForCount } from "@arcgis/core/rest/query.js";\nexecuteForCount("${url}", ${options});\n`,
    );
    expect(patch).toBe("");
    expect(holds.join(" ")).toContain("main.ts");
  },
);
it("prepares the native SDK for a bound Leaflet page and holds its legacy runtime", () => {
  fs.writeFileSync(path.join(root, "index.html"), `<script>L.esri.featureLayer({url: "${mapUrl}/"})</script>\n`);
  const { patch, holds } = run("");
  expect(patch).toContain('"@honua/sdk": "0.5.2"');
  expect(holds.join(" ")).toContain("index.html");
});
it("flags an existing SDK declaration for browser entry point review", () => {
  const { patch, holds } = run(
    `import { executeForCount } from "@arcgis/core/rest/query.js";\nexecuteForCount("${url}");\n`,
    "honua-native",
    { devDependencies: { "@honua/sdk": "0.2.3" } },
  );
  expect(patch).not.toContain('"@honua/sdk": "0.5.2"');
  expect(holds.join(" ")).toContain("exports @honua/sdk/grpc-web");
});
it("holds an import with mixed static and dynamic uses", () => {
  const { patch, holds } = run(
    [
      'import {executeForCount} from "@arcgis/core/rest/query.js";',
      `executeForCount("${url}"); executeForCount(getUrl());`,
    ].join("\n"),
  );
  expect(patch).toBe("");
  expect(holds.join(" ")).toContain("main.ts");
});
it("holds renderers and component-only samples", () => {
  const { patch, holds } = run('import "@arcgis/map-components/components/arcgis-map";');
  expect(patch).toBe("");
  expect(holds.join(" ")).toContain("main.ts");
});
it("rebinds a literal REST layer URL in compatibility mode", () => {
  const result = run(`export const params={url:"${url}"};\n`, "honua-compat");
  expect(result.patch).toContain("https://honua.example/rest/services/Public/Streets/FeatureServer/96");
});
it("rebinds a MapServer sublayer only for an imported FeatureLayer constructor", () => {
  const result = run(
    `${[
      'import Feature from "@arcgis/core/layers/FeatureLayer.js";',
      `export const city = new Feature({url:"${mapUrl}"});`,
      `export function shadow(Feature) {return new Feature({url:"${mapUrl}"});}`,
      `export const pending = {url:"${mapUrl}"};`,
    ].join("\n")}\n`,
    "honua-compat",
  );
  expect(result.patch).toContain("https://honua.example/rest/services/city/FeatureServer/1");
  expect(result.patch).not.toMatch(/^\+.*(?:function shadow|const pending).*https:\/\/honua\.example/m);
  expect(result.holds.join(" ")).toContain("main.ts");
});

const projected = `import Feature from "@arcgis/core/layers/FeatureLayer.js";
export const rows = (await new Feature({url:"${mapUrl}"}).queryFeatures({where:"1=1",outFields:["*"],returnGeometry:false})).features.map(f => f.attributes);
`;
it("binds an attributes-only query and removes the unused direct SDK dependency", () => {
  const { patch, holds } = run(projected, "honua-native", { dependencies: { "@arcgis/core": "4.34.8" } });
  expect(holds).toEqual([]);
  expect(patch).toContain('featureLayer("city", 1).queryFeatures(');
  expect(patch).toContain('-    "@arcgis/core":');
});
it.each([
  projected.replace("f.attributes", "f.geometry"),
  projected.replace("returnGeometry:false", "returnGeometry:true"),
  `${projected}export const second = new Feature({url: getUrl()});`,
])("holds FeatureLayer uses that require Graphic behavior or dynamic inputs", (source) => {
  const { patch, holds } = run(source);
  expect(patch).not.toContain('transport: "grpc-web"');
  expect(holds.join(" ")).toContain("main.ts");
});
it("retains ArcGIS core when another ArcGIS package can need it", () => {
  const result = run(projected, "honua-native", {
    dependencies: { "@arcgis/core": "4.34.8", "@arcgis/map-components": "4.34.8" },
  });
  expect(result.patch).not.toMatch(/^-\s*"@arcgis\/core":/m);
  expect(result.holds.join(" ")).toContain("package.json");
});

it.each([
  ["Embed/index.html?webmap=", ""],
  ["Embed/index.html?webmap=", '<meta name="viewport" content="width=device-width,initial-scale=1">'],
  ["mapviewer/index.html?layers=", '<meta name="viewport" content="width=device-width,initial-scale=1">'],
  ["mapviewer/index.html?webmap=", '<meta name="viewport" content="width=device-width,initial-scale=1">'],
  ["mapviewer/?webmap=", ""],
])("binds the complete hosted viewer shell with all overlay bindings (%s)", (viewer, viewport) => {
  const layers = ["category=1", "category=2"].map((where, i) => ({
    source: url,
    title: `Group ${i}`,
    fields: [["NAME", "Name"]],
    where,
  }));
  const html =
    `<!doctype html><meta charset="utf-8">${viewport}<title>City sites</title>` +
    "<style>html,body,iframe{margin:0;width:100%;height:100%;border:0;display:block}</style>" +
    `<iframe title="Source map" src="https://city.maps.arcgis.com/apps/${viewer}0123456789abcdef0123456789abcdef"></iframe>\n` +
    '<script type="application/json" id="honua-embed-map">' +
    JSON.stringify({ layers }) +
    "</script>\n";
  const file = path.join(root, "index.html");
  fs.writeFileSync(file, html);
  const { patch, holds } = run("");
  const added = patch
    .split("\n")
    .filter((line) => line.startsWith("+"))
    .join("\n");
  expect(added).toContain('from "@honua/sdk/grpc-web"');
  expect(added).toContain('"leaflet": "1.9.4"');
  expect(added.match(/"service":"roads","layer":96/g)).toHaveLength(2);
  expect(added).toContain("category=1");
  expect(added).toContain("category=2");
  expect(added).not.toContain(url);
  expect(holds.join(" ")).toContain("basemap");
  const unsupportedPages = [`${html}<footer>Other UI</footer>`, html.replace(url, `${url}0`)];
  if (viewer.startsWith("mapviewer/")) unsupportedPages.push(html.replace('"></iframe>', '&amp;other=1"></iframe>'));
  for (const unsupported of unsupportedPages) {
    fs.writeFileSync(file, unsupported);
    expect(run("").patch).not.toContain("const config = ");
  }
});
