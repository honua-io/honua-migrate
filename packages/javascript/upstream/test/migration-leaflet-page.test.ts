import { expect, it } from "vitest";
import { convertLeafletPage } from "../src/migration/leaflet-page.js";

const source = "https://example.org/rest/services/Example/FeatureServer/42";
const target = "https://honua.example";
const bindings = { [source]: { serviceId: "verified-service", layerId: 7 } };
const plugin = ' src="https://unpkg.com/esri-leaflet@3/dist/esri-leaflet.js"';
const options = `{url: "${source}/"}`;
const createLayer = `const data = L.esri.featureLayer(${options});`;
function page(body: string, attributes = plugin) {
  return `<html><script${attributes}></script><script>${body}</script></html>`;
}

it("preserves app interactions and binds a classic Esri Leaflet page to its verified target", () => {
  const sourcePage = page(
    [
      "L.esri.basemapLayer('Gray').addTo(map);",
      createLayer,
      "data.addTo(map);",
      "data.on('load', update);",
      "function update() { data.eachActiveFeature(layer => select(layer.feature.id, layer.feature.properties.Code, layer.feature.properties['Height'])); }",
    ].join("\n"),
    `${plugin} crossorigin="anonymous" integrity="example"`,
  );
  const result = convertLeafletPage(sourcePage, target, bindings);
  expect(result).toContain('honuaLeafletMigration.layer("verified-service", 7)');
  expect(result).toContain('from "@honua/sdk/grpc-web"');
  expect(result).toContain('from "@terraformer/arcgis"');
  expect(result).toContain('["Code","Height"]');
  expect(result).toContain("data.on('load', update)");
  expect(result).not.toContain("esri-leaflet");
  expect(result).not.toContain(source);
});

it.each([
  `${createLayer}data.setStyle({});`,
  `${createLayer}data.on('click', handler);`,
  `${createLayer}data.on('load', handler).setStyle({});`,
  `${createLayer}another(data);`,
  `${createLayer}data = other;`,
  `${createLayer}const labels = L.esri.basemapLayer('Gray');`,
  `function different(L) {${createLayer}data.addTo(map);}`,
  `L.esri.featureLayer({url: "${source}", style}).addTo(map);`,
  `L.esri.featureLayer({url: chosenUrl}).addTo(map);`,
  `L.esri.featureLayer({url: "${source}0"}).addTo(map);`,
])("leaves unsupported app code for bounded repair", (body) => {
  expect(convertLeafletPage(page(body), target, bindings)).toBeUndefined();
});

it.each([`${plugin} defer`, plugin.replace("src=", "data-src="), plugin.replace("@3", "@4")])(
  "holds a plugin with unsupported script semantics",
  (attributes) => expect(convertLeafletPage(page(createLayer, attributes), target, bindings)).toBeUndefined(),
);
