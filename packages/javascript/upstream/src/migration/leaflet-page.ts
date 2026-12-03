import ts from "typescript";

const tiles = {
  Gray: ["Canvas/World_Light_Gray_Base", 16],
  GrayLabels: ["Canvas/World_Light_Gray_Reference", 16],
  Topographic: ["World_Topo_Map", 19],
} as const;

const credits = {
  Gray: "Esri, HERE, Garmin, © OpenStreetMap contributors, and the GIS user community",
  GrayLabels: "Esri, HERE, Garmin, © OpenStreetMap contributors, and the GIS user community",
  Topographic:
    "Esri, HERE, Garmin, Intermap, increment P Corp., GEBCO, USGS, FAO, NPS, NRCAN, GeoBase, IGN, Kadaster NL, Ordnance Survey, Esri Japan, METI, Esri China (Hong Kong), © OpenStreetMap contributors, and the GIS User Community",
};

function jsLiteral(value: unknown): string {
  return JSON.stringify(value).replaceAll("<", "\\u003c");
}

// A classic script can create the Leaflet layer immediately. Its data loader
// becomes available when the bundler's module entry has evaluated.
function layerScripts(target: string, fields: string[]): string {
  return `<script>
globalThis.honuaLeafletMigration = {};
globalThis.honuaLeafletMigration.ready = new Promise(resolve => { globalThis.honuaLeafletMigration.install = resolve; });
globalThis.honuaLeafletMigration.layer = function(service, index, where = "1=1") {
  const group = L.geoJSON();
  group.eachFeature = group.eachLayer;
  group.eachActiveFeature = function(callback, context) {
    const bounds = group._map && group._map.getBounds();
    if (bounds) group.eachLayer(layer => {
      const visible = layer.getLatLng ? bounds.contains(layer.getLatLng()) : bounds.intersects(layer.getBounds());
      if (visible) callback.call(context, layer);
    });
    return group;
  };
  let loadedBounds, activeMap, pending = false, generation = 0;
  async function refresh() {
    const map = activeMap, requestGeneration = generation;
    if (!map || pending || loadedBounds?.contains(map.getBounds())) return;
    const area = map.getBounds().pad(0.5);
    pending = true;
    let completed = false;
    try {
      const load = await globalThis.honuaLeafletMigration.ready;
      const rows = await load(service, index, area, where);
      if (requestGeneration === generation && area.contains(map.getBounds())) {
        group.clearLayers();
        group.addData(rows);
        loadedBounds = area;
        group.fire("load");
      }
      completed = true;
    } catch (error) {
      if (requestGeneration === generation) { group.fire("requesterror", {error}); console.error(error); }
    } finally {
      pending = false;
      if (completed || generation !== requestGeneration) refresh();
    }
  }
  group.on("add", () => {
    activeMap = group._map;
    activeMap.on("moveend", refresh);
    refresh();
  });
  group.on("remove", () => {
    activeMap.off("moveend", refresh);
    activeMap = loadedBounds = undefined;
    generation++;
  });
  return group;
};
</script>
<script type="module">
import { HonuaClient } from "@honua/sdk/grpc-web";
import { arcgisToGeoJSON } from "@terraformer/arcgis";
const client = new HonuaClient({baseUrl: ${jsLiteral(target)}, transport: "grpc-web"});
globalThis.honuaLeafletMigration.install(async (service, index, area, where) => {
  const layer = client.featureLayer(service, index);
  const rows = new Map();
  const width = area.getEast() - area.getWest(), west = ((area.getWest() + 180) % 360 + 360) % 360 - 180;
  const east = west + width;
  const ranges = width >= 360 ? [[-180, 180]] : east <= 180 ? [[west, east]] : [[west, 180], [-180, east - 360]];
  for (const [xmin, xmax] of ranges) {
    const geometry = {xmin, xmax, ymin: Math.max(-90, area.getSouth()), ymax: Math.min(90, area.getNorth()),
      spatialReference: {wkid: 4326}};
    const seen = new Set();
    let offset = 0;
    while (true) {
      const page = await layer.queryFeatures({where, geometry, geometryType: "esriGeometryEnvelope",
        outFields: ["*"], outSr: 4326, returnGeometry: true, resultOffset: offset, resultRecordCount: 500});
      for (const record of page.features) {
        const attributes = record.attributes;
        const keys = new Map(Object.keys(attributes).map(key => [key.toLowerCase(), key]));
        const id = attributes[keys.get((page.objectIdFieldName || "OBJECTID").toLowerCase())];
        if (id == null || seen.has(id)) throw new Error("Missing or repeated feature ID in paged response");
        seen.add(id);
        if (!record.geometry || rows.has(id)) continue;
        for (const field of ${jsLiteral(fields)}) {
          const key = keys.get(field.toLowerCase());
          if (key !== undefined && field !== key) attributes[field] = attributes[key];
        }
        rows.set(id, {type: "Feature", id, properties: attributes, geometry: arcgisToGeoJSON(record.geometry)});
      }
      if (!page.exceededTransferLimit) break;
      if (!page.features.length) throw new Error("Empty page before the end of the layer");
      offset += page.features.length;
    }
  }
  return Array.from(rows.values());
});
</script>`;
}

type Binding = { serviceId: string; layerId: number };

function classicPlugin(attributes: string): boolean {
  const parts = /\s+(src|integrity|crossorigin)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'))?/giy;
  const values = new Map<string, string>();
  attributes = attributes.trimEnd();
  while (parts.lastIndex < attributes.length) {
    const matched = parts.exec(attributes);
    if (!matched || values.has(matched[1].toLowerCase())) return false;
    values.set(matched[1].toLowerCase(), matched[2] ?? matched[3] ?? "");
  }
  return /^https:\/\/unpkg\.com\/esri-leaflet@[23](?:\.\d+){0,2}(?:\/dist\/esri-leaflet\.js)?$/.test(
    values.get("src") ?? "",
  );
}

function standaloneAdd(call: ts.CallExpression): boolean {
  const method = call.parent;
  return (
    ts.isPropertyAccessExpression(method) &&
    method.name.text === "addTo" &&
    ts.isCallExpression(method.parent) &&
    method.parent.arguments.length === 1 &&
    ts.isExpressionStatement(method.parent.parent)
  );
}

type LoadListener = ts.FunctionDeclaration | ts.FunctionExpression | ts.ArrowFunction;

function inspectableLoadListener(call: ts.CallExpression): LoadListener | undefined {
  const [event, listener] = call.arguments;
  if (call.arguments.length !== 2 || !ts.isStringLiteral(event) || event.text !== "load") return;
  if (ts.isFunctionExpression(listener) || ts.isArrowFunction(listener)) return listener;
  const scope = call.parent.parent;
  if (!ts.isIdentifier(listener) || !(ts.isBlock(scope) || ts.isSourceFile(scope))) return;

  const name = listener.text;
  let definition: LoadListener | undefined;
  let ambiguous = false;
  function resolve(node: ts.Node) {
    if (ts.isIdentifier(node) && node.text === name) {
      const parent = node.parent;
      if (ts.isFunctionDeclaration(parent) && parent.name === node && parent.parent === scope) {
        if (definition) ambiguous = true;
        definition = parent;
      } else if (
        ts.isVariableDeclaration(parent) &&
        parent.name === node &&
        (parent.parent.flags & ts.NodeFlags.Const) !== 0 &&
        parent.parent.parent.parent === scope &&
        parent.initializer &&
        (ts.isFunctionExpression(parent.initializer) || ts.isArrowFunction(parent.initializer))
      ) {
        if (definition) ambiguous = true;
        definition = parent.initializer;
      } else if (!ts.isCallExpression(parent)) {
        // Includes reassignment and shadowed declarations.
        ambiguous = true;
      }
    }
    ts.forEachChild(node, resolve);
  }
  resolve(scope);
  return ambiguous ? undefined : definition;
}

function supportedLoadListener(call: ts.CallExpression): boolean {
  const listener = inspectableLoadListener(call);
  if (!listener?.body) return false;
  const parameters = new Set<string>();
  for (const parameter of listener.parameters) {
    if (!ts.isIdentifier(parameter.name) || parameter.initializer) return false;
    parameters.add(parameter.name.text);
  }
  // Esri's event target and callback receiver expose methods absent on L.GeoJSON.
  // Only carry callbacks whose behavior is independent of those objects.
  function usesEventOrReceiver(node: ts.Node): boolean {
    return (
      node.kind === ts.SyntaxKind.ThisKeyword ||
      (ts.isIdentifier(node) && (node.text === "arguments" || parameters.has(node.text))) ||
      !!ts.forEachChild(node, usesEventOrReceiver)
    );
  }
  return !usesEventOrReceiver(listener.body);
}

export function convertLeafletPage(
  html: string,
  target: string,
  bindings: Record<string, Binding>,
): string | undefined {
  if (
    !html.includes("L.esri") ||
    html.includes("honuaLeafletMigration") ||
    [...html.matchAll(/<!--[\s\S]*?-->/g)].some((match) => /<script\b/i.test(match[0]))
  )
    return;
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi)];
  const plugin = scripts.filter((s) => !s[2].trim() && classicPlugin(s[1]));
  const inline = scripts.filter((s) => !s[1].trim() && /\bL\.esri\b/.test(s[2]));
  if (plugin.length !== 1 || inline.length !== 1 || inline[0] !== scripts.at(-1) || plugin[0].index >= inline[0].index)
    return;
  const body = inline[0][2];
  const file = ts.createSourceFile("leaflet.js", body, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  const edits: { start: number; end: number; value: string }[] = [];
  const references = new Set<string>();
  const fields = new Set<string>();
  let valid = true;
  let featureLayers = 0;
  function visit(node: ts.Node) {
    if (
      ts.isIdentifier(node) &&
      node.text === "L" &&
      !(ts.isPropertyAccessExpression(node.parent) && node.parent.expression === node)
    )
      valid = false;
    if (
      ts.isPropertyAccessExpression(node) &&
      ts.isPropertyAccessExpression(node.expression) &&
      node.expression.name.text === "properties"
    )
      fields.add(node.name.text);
    if (
      ts.isElementAccessExpression(node) &&
      ts.isPropertyAccessExpression(node.expression) &&
      node.expression.name.text === "properties" &&
      ts.isStringLiteral(node.argumentExpression)
    )
      fields.add(node.argumentExpression.text);
    if (
      ts.isPropertyAccessExpression(node) &&
      ts.isIdentifier(node.expression) &&
      node.expression.text === "L" &&
      node.name.text === "esri"
    ) {
      const method = node.parent;
      const call = method.parent;
      if (
        !ts.isPropertyAccessExpression(method) ||
        !ts.isCallExpression(call) ||
        call.expression !== method ||
        call.arguments.length !== 1
      ) {
        valid = false;
        return;
      }
      const arg = call.arguments[0];
      let value: string;
      if (
        method.name.text === "basemapLayer" &&
        ts.isStringLiteral(arg) &&
        Object.hasOwn(tiles, arg.text) &&
        standaloneAdd(call)
      ) {
        const name = arg.text as keyof typeof tiles;
        const [service, maxZoom] = tiles[name];
        value = `L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/${service}/MapServer/tile/{z}/{y}/{x}", {maxZoom: ${maxZoom}, attribution: ${jsLiteral(credits[name])}})`;
      } else if (method.name.text === "featureLayer" && ts.isObjectLiteralExpression(arg)) {
        const options = new Map<string, string>();
        for (const property of arg.properties) {
          if (
            !ts.isPropertyAssignment(property) ||
            !(ts.isIdentifier(property.name) || ts.isStringLiteral(property.name)) ||
            !["url", "where"].includes(property.name.text) ||
            !ts.isStringLiteral(property.initializer) ||
            options.has(property.name.text)
          ) {
            valid = false;
            return;
          }
          options.set(property.name.text, property.initializer.text);
        }
        const key = options.get("url")?.replace(/\/$/, "");
        if (!key || !Object.hasOwn(bindings, key)) {
          valid = false;
          return;
        }
        const parent = call.parent;
        if (ts.isVariableDeclaration(parent) && ts.isIdentifier(parent.name)) references.add(parent.name.text);
        else if (!standaloneAdd(call)) {
          valid = false;
          return;
        }
        value = `globalThis.honuaLeafletMigration.layer(${jsLiteral(bindings[key].serviceId)}, ${bindings[key].layerId}${options.has("where") ? `, ${jsLiteral(options.get("where"))}` : ""})`;
        featureLayers++;
      } else {
        valid = false;
        return;
      }
      edits.push({ start: call.getStart(), end: call.end, value });
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  if (!valid || !featureLayers) return;
  function checkReferences(node: ts.Node) {
    if (ts.isIdentifier(node) && references.has(node.text)) {
      const parent = node.parent;
      if (!(ts.isVariableDeclaration(parent) && parent.name === node)) {
        if (
          !(
            ts.isPropertyAccessExpression(parent) &&
            parent.expression === node &&
            ts.isCallExpression(parent.parent) &&
            ts.isExpressionStatement(parent.parent.parent)
          )
        )
          valid = false;
        else if (parent.name.text === "on") {
          if (!supportedLoadListener(parent.parent)) valid = false;
        } else if (!["eachActiveFeature", "eachFeature", "addTo"].includes(parent.name.text)) valid = false;
      }
    }
    ts.forEachChild(node, checkReferences);
  }
  checkReferences(file);
  if (!valid) return;
  let updated = body;
  for (const { start, end, value } of edits.reverse()) updated = updated.slice(0, start) + value + updated.slice(end);
  const result =
    html.slice(0, inline[0].index) +
    "<script>" +
    updated +
    "</script>" +
    html.slice(inline[0].index + inline[0][0].length);
  // Only drop the plugin if the entire document no longer references its API.
  const withoutPlugin = result.slice(0, plugin[0].index) + result.slice(plugin[0].index + plugin[0][0].length);
  if (/\bL\s*(?:\.\s*esri\b|\[\s*["']esri["'])|esri-leaflet/i.test(withoutPlugin)) return;
  return (
    result.slice(0, plugin[0].index) +
    layerScripts(target, [...fields]) +
    result.slice(plugin[0].index + plugin[0][0].length)
  );
}
