import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import ts from "typescript";
import { boundLayerViewer, convertEmbeddedMap } from "./embedded-map.js";
import { convertLeafletPage } from "./leaflet-page.js";
import {
  applyJsMigration,
  createUnifiedDiff,
  HONUA_COMPAT_BUNDLER_WORKAROUND_DEPENDENCIES,
  planJsMigration,
} from "./pipeline.js";
import { observeViewerCamera, type ViewerObservation } from "./viewer-camera.js";

interface Binding {
  serviceId: string;
  servicePath?: string;
  layerId: number;
}
interface AppPreview {
  observeLayerViewer?: boolean;
  root: string;
  mode: "honua-native" | "honua-compat";
  target: string;
  bindings: Record<string, Binding>;
}

function publicLayerUrl(target: string, binding: Binding): string {
  const path = binding.servicePath ?? encodeURIComponent(binding.serviceId);
  return `${target}/rest/services/${path}/FeatureServer/${binding.layerId}`;
}

const scanFile = /\.(?:[cm]?js|jsx|tsx?|[cm]ts|s?css|html|json|svelte|vue)$/i;
const scriptFile = /\.(?:[cm]?js|jsx|tsx?|[cm]ts)$/i;
const nativeSdkVersion = "0.5.2";
const skip = new Set(["node_modules", "dist", "build", "coverage", "vendor", "__pycache__"]);
const sourceRuntime =
  /(?:@arcgis\/|arcgis-js-api|esri-leaflet|esri-loader|(?:["']|\/)esri\/|<arcgis-|js\.arcgis\.com|(?:Feature|Map|Image|VectorTile)Server\b)/i;
function snapshot(dir: string, base = dir, files = new Map<string, string>()): Map<string, string> {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith(".") || skip.has(entry.name)) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) snapshot(full, base, files);
    if (entry.isFile() && scanFile.test(entry.name))
      files.set(path.relative(base, full).split(path.sep).join("/"), fs.readFileSync(full, "utf8"));
  }
  return files;
}

interface Edit {
  start: number;
  end: number;
  text: string;
}
function visit(node: ts.Node, fn: (child: ts.Node) => void): void {
  fn(node);
  ts.forEachChild(node, (child) => visit(child, fn));
}

function editText(source: ts.SourceFile, edits: Edit[]): string {
  let text = source.text;
  for (const edit of edits.sort((a, b) => b.start - a.start))
    text = text.slice(0, edit.start) + edit.text + text.slice(edit.end);
  return text;
}

// GeoServices FeatureSet and Graphic have capabilities beyond Honua's wire result.
// Only rewrite a query when the caller immediately projects plain attributes.
function readsAttributes(call: ts.CallExpression): boolean {
  let result: ts.Expression = call.parent as ts.Expression;
  if (!ts.isAwaitExpression(result)) return false;
  while (ts.isParenthesizedExpression(result.parent)) result = result.parent;
  const features = result.parent;
  if (!ts.isPropertyAccessExpression(features) || features.expression !== result || features.name.text !== "features")
    return false;
  const map = features.parent;
  if (!ts.isPropertyAccessExpression(map) || map.expression !== features || map.name.text !== "map") return false;
  const project = map.parent;
  if (!ts.isCallExpression(project) || project.expression !== map || project.arguments.length !== 1) return false;
  const arrow = project.arguments[0];
  if (!ts.isArrowFunction(arrow) || arrow.parameters.length !== 1) return false;
  const param = arrow.parameters[0];
  return (
    ts.isIdentifier(param.name) &&
    !param.initializer &&
    !param.dotDotDotToken &&
    !arrow.modifiers?.length &&
    ts.isPropertyAccessExpression(arrow.body) &&
    ts.isIdentifier(arrow.body.expression) &&
    arrow.body.expression.text === param.name.text &&
    arrow.body.name.text === "attributes"
  );
}

function attributeLayer(n: ts.Identifier, request: AppPreview, client: string): Edit | undefined {
  const ctor = n.parent;
  if (!ts.isNewExpression(ctor) || ctor.expression !== n || ctor.arguments?.length !== 1 || ctor.typeArguments) return;
  const options = ctor.arguments[0];
  if (!ts.isObjectLiteralExpression(options) || options.properties.length !== 1) return;
  const url = options.properties[0];
  if (
    !ts.isPropertyAssignment(url) ||
    !ts.isIdentifier(url.name) ||
    url.name.text !== "url" ||
    !ts.isStringLiteralLike(url.initializer) ||
    !Object.hasOwn(request.bindings, url.initializer.text)
  )
    return;
  const method = ctor.parent;
  if (!ts.isPropertyAccessExpression(method) || method.expression !== ctor || method.name.text !== "queryFeatures")
    return;
  const call = method.parent;
  if (!ts.isCallExpression(call) || call.expression !== method || call.arguments.length !== 1 || !readsAttributes(call))
    return;
  const query = call.arguments[0];
  if (!ts.isObjectLiteralExpression(query)) return;
  const fields = new Set<string>();
  for (const prop of query.properties) {
    if (!ts.isPropertyAssignment(prop) || !ts.isIdentifier(prop.name) || fields.has(prop.name.text)) return;
    const value = prop.initializer;
    if (
      (prop.name.text === "where" && ts.isStringLiteralLike(value)) ||
      (prop.name.text === "returnGeometry" && value.kind === ts.SyntaxKind.FalseKeyword) ||
      (prop.name.text === "outFields" &&
        ts.isArrayLiteralExpression(value) &&
        value.elements.length &&
        value.elements.every(ts.isStringLiteralLike))
    )
      fields.add(prop.name.text);
    else return;
  }
  if (fields.size !== 3) return;
  const b = request.bindings[url.initializer.text];
  return {
    start: ctor.getStart(),
    end: ctor.end,
    text: `new ${client}({ baseUrl: ${JSON.stringify(request.target)}, transport: "grpc-web" }).featureLayer(${JSON.stringify(b.serviceId)}, ${b.layerId})`,
  };
}

function isWhereOption(prop: ts.ObjectLiteralElementLike): boolean {
  if (ts.isShorthandPropertyAssignment(prop)) {
    return prop.name.text === "where" && !prop.objectAssignmentInitializer;
  }
  return (
    ts.isPropertyAssignment(prop) &&
    (ts.isIdentifier(prop.name) || ts.isStringLiteral(prop.name)) &&
    prop.name.text === "where" &&
    (ts.isStringLiteralLike(prop.initializer) || ts.isIdentifier(prop.initializer))
  );
}

// Convert a named import only when every reference is a supported, bound query.
// Resolving lexical symbols preserves shadowed locals with the same spelling.
function nativeQueries(source: ts.SourceFile, checker: ts.TypeChecker, request: AppPreview): string {
  const ids = new Set<string>();
  visit(source, (n) => {
    if (ts.isIdentifier(n)) ids.add(n.text);
  });
  let client = "HonuaMigrationClient";
  while (ids.has(client)) client += "_";
  const edits: Edit[] = [];
  let imported = false;
  for (const statement of source.statements) {
    if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier)) continue;
    const clause = statement.importClause;
    if (!clause || clause.isTypeOnly) continue;
    const module = statement.moduleSpecifier.text;
    const isLayerImport = /^@arcgis\/core\/layers\/FeatureLayer(?:\.js)?$/.test(module);
    const names = clause.namedBindings;
    const spec = names && ts.isNamedImports(names) && names.elements.length === 1 ? names.elements[0] : undefined;
    const member = (spec?.propertyName ?? spec?.name)?.text;
    const method =
      member === "executeForCount" ? "queryFeatureCount" : member === "executeForIds" ? "queryObjectIds" : undefined;
    if (
      isLayerImport
        ? names || !clause.name
        : !/^@arcgis\/core\/rest\/query(?:\.js)?$/.test(module) || clause.name || !method || spec?.isTypeOnly
    )
      continue;
    const local = isLayerImport ? clause.name : spec?.name;
    if (!local) continue;
    const symbol = checker.getSymbolAtLocation(local);
    if (!symbol) continue;
    const changes: Edit[] = [];
    let supported = true;
    visit(source, (n) => {
      if (!ts.isIdentifier(n) || n.text !== local.text || n === local || n === spec?.propertyName) return;
      const p = n.parent;
      // Export specifiers and shorthand properties can expose an import via another symbol.
      const reference = ts.isShorthandPropertyAssignment(p)
        ? checker.getShorthandAssignmentValueSymbol(p)
        : ts.isExportSpecifier(p)
          ? checker.getExportSpecifierLocalTargetSymbol(p)
          : checker.getSymbolAtLocation(n);
      if (reference !== symbol) return;
      if (isLayerImport) {
        const edit = attributeLayer(n, request, client);
        if (edit) changes.push(edit);
        else supported = false;
        return;
      }
      if (
        !ts.isCallExpression(p) ||
        p.expression !== n ||
        p.questionDotToken ||
        p.typeArguments ||
        p.arguments.length < 1 ||
        p.arguments.length > 2
      ) {
        supported = false;
        return;
      }
      const [url, query] = p.arguments;
      if (!ts.isStringLiteralLike(url) || !Object.hasOwn(request.bindings, url.text)) {
        supported = false;
        return;
      }
      if (query && (!ts.isObjectLiteralExpression(query) || !query.properties.every(isWhereOption))) {
        supported = false;
        return;
      }
      const b = request.bindings[url.text];
      const options = `{ baseUrl: ${JSON.stringify(request.target)}, transport: "grpc-web" }`;
      const layer = `${JSON.stringify(b.serviceId)}, ${b.layerId}`;
      const expression = `new ${client}(${options}).featureLayer(${layer}).${method}(${query?.getText(source) ?? ""})`;
      changes.push({ start: p.getStart(source), end: p.end, text: expression });
    });
    if (supported && changes.length) {
      edits.push(...changes, {
        start: statement.getStart(source),
        end: statement.end,
        text: imported ? "" : `import { HonuaClient as ${client} } from "@honua/sdk/grpc-web";`,
      });
      imported = true;
    }
  }
  return editText(source, edits);
}

function isFeatureLayerOptions(options: ts.Node, checker: ts.TypeChecker): boolean {
  const call = options.parent;
  if (!ts.isNewExpression(call) || call.arguments?.[0] !== options || !ts.isIdentifier(call.expression)) return false;
  const declarations = checker.getSymbolAtLocation(call.expression)?.declarations;
  return !!declarations?.some((decl) => {
    if (!ts.isImportClause(decl) || decl.isTypeOnly) return false;
    const module = decl.parent.moduleSpecifier;
    return ts.isStringLiteral(module) && /^@arcgis\/core\/layers\/FeatureLayer(?:\.js)?$/.test(module.text);
  });
}

function compatUrls(source: ts.SourceFile, checker: ts.TypeChecker, request: AppPreview): string {
  const edits: Edit[] = [];
  visit(source, (n) => {
    if (
      !ts.isStringLiteralLike(n) ||
      !Object.hasOwn(request.bindings, n.text) ||
      !/\/(?:Feature|Map)Server\/\d+$/i.test(n.text)
    )
      return;
    const parent = n.parent;
    if (
      !ts.isPropertyAssignment(parent) ||
      parent.initializer !== n ||
      !(ts.isIdentifier(parent.name) || ts.isStringLiteral(parent.name)) ||
      parent.name.text !== "url" ||
      (/\/MapServer\/\d+$/i.test(n.text) && !isFeatureLayerOptions(parent.parent, checker))
    )
      return;
    const b = request.bindings[n.text];
    const value = publicLayerUrl(request.target, b);
    edits.push({ start: n.getStart(source), end: n.end, text: JSON.stringify(value) });
  });
  return editText(source, edits);
}

export async function previewAppWithBrowser(request: AppPreview) {
  if (request.mode === "honua-native" && request.observeLayerViewer === true) {
    const file = path.join(request.root, "index.html");
    if (fs.lstatSync(file, { throwIfNoEntry: false })?.isFile()) {
      const viewer = boundLayerViewer(fs.readFileSync(file, "utf8"), request.bindings);
      if (viewer) {
        let observation: ViewerObservation | undefined;
        try {
          observation = await observeViewerCamera(viewer);
        } catch {
          // The public viewer or its browser may be unavailable. Keep this reviewable.
        }
        const result = previewBoundApp(request, observation);
        if (!observation) result.holds.push("Verify the source viewer's desktop and mobile opening views.");
        return result;
      }
    }
  }
  return previewBoundApp(request);
}

export function previewBoundApp(request: AppPreview, observation?: ViewerObservation) {
  if (
    !["honua-compat", "honua-native"].includes(request.mode) ||
    !request.bindings ||
    typeof request.bindings !== "object" ||
    Array.isArray(request.bindings)
  )
    throw new Error("Invalid app preview");
  const target = new URL(request.target);
  if (
    !["https:", "http:"].includes(target.protocol) ||
    target.search ||
    target.hash ||
    target.username ||
    target.password
  )
    throw new Error("Invalid target");
  for (const b of Object.values(request.bindings)) {
    if (!b || typeof b.serviceId !== "string" || !b.serviceId || !Number.isSafeInteger(b.layerId) || b.layerId < 0)
      throw new Error("Invalid layer binding");
    if (
      b.servicePath !== undefined &&
      (typeof b.servicePath !== "string" ||
        !/^(?:[A-Za-z][A-Za-z0-9_-]{0,63}\/)?[A-Za-z0-9_-]{1,64}$/.test(b.servicePath))
    )
      throw new Error("Invalid published service path");
  }
  const original = snapshot(request.root);
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), "honua-app-preview-"));
  const holds = new Set<string>();
  const notes: string[] = [];
  const checks = ["install", "build", "browser"];
  try {
    for (const [file, text] of original) {
      const dest = path.join(stage, file);
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.writeFileSync(dest, text);
    }
    const paths = [...original.keys()].filter((file) => scriptFile.test(file)).map((file) => path.join(stage, file));
    const program = ts.createProgram(paths, { allowJs: true, jsx: ts.JsxEmit.Preserve, noLib: true, noResolve: true });
    const checker = program.getTypeChecker();
    let changed = false;
    for (const file of paths) {
      const source = program.getSourceFile(file);
      if (!source) continue;
      const updated =
        request.mode === "honua-native"
          ? nativeQueries(source, checker, request)
          : compatUrls(source, checker, request);
      if (updated !== source.text) {
        fs.writeFileSync(file, updated);
        changed = true;
      }
    }
    let convertedLeaflet = false;
    let convertedEmbed = false;
    let vectorBasemap = false;
    if (request.mode === "honua-native") {
      for (const [name, html] of original) {
        if (!name.endsWith(".html")) continue;
        const embed = convertEmbeddedMap(html, request.target, request.bindings, observation);
        if (embed !== undefined) {
          fs.writeFileSync(path.join(stage, name), embed.html);
          changed = true;
          convertedEmbed = true;
          vectorBasemap ||= embed.vectorBasemap;
          holds.add("Review the hosting page, original basemap, labels, search and viewer configuration.");
          continue;
        }
        const converted = convertLeafletPage(html, request.target, request.bindings);
        if (converted !== undefined) {
          fs.writeFileSync(path.join(stage, name), converted);
          changed = true;
          convertedLeaflet = true;
        }
      }
    }
    if (request.mode === "honua-compat") {
      const options = { appRoot: stage, target: "honua-compat" } as const;
      const plan = planJsMigration(options);
      const report = applyJsMigration({ ...options, approvedDigest: plan.planDigest });
      for (const item of report.residualWork) {
        const message = `${item.message.replaceAll(stage, ".")} ${item.action.replaceAll(stage, ".")}`;
        if (item.source === "workaround") notes.push(message);
        else if (
          !(
            item.source === "stage" &&
            report.stages.some(
              (s) => checks.includes(s.stage) && s.status === "not-run" && item.message === `${s.stage}: ${s.detail}`,
            )
          )
        )
          holds.add(message);
      }
      if (report.arcgisRuntime.required) holds.add("Review remaining ArcGIS runtime dependencies.");
      if (report.stages.some((s) => s.status === "failed" || s.status === "refused"))
        throw new Error("Compatibility preview failed");
    } else if (
      changed ||
      [...original].some(
        ([file, text]) =>
          file.endsWith(".html") &&
          /\bL\.esri\.featureLayer\s*\(/.test(text) &&
          Object.keys(request.bindings).some((url) => text.includes(url)),
      )
    ) {
      const file = path.join(stage, "package.json");
      if (fs.existsSync(file)) {
        const manifest = JSON.parse(fs.readFileSync(file, "utf8"));
        manifest.dependencies ??= {};
        const remaining = [...snapshot(stage)].filter(
          ([name]) => !["package.json", "package-lock.json", "npm-shrinkwrap.json"].includes(name),
        );
        if (
          manifest.private === true &&
          !manifest.workspaces &&
          ![manifest.dependencies, manifest.devDependencies].some((deps) =>
            Object.keys(deps ?? {}).some((name) => name !== "@arcgis/core" && name.startsWith("@arcgis/")),
          ) &&
          !Object.entries(manifest).some(
            ([key, value]) =>
              !["dependencies", "devDependencies"].includes(key) && sourceRuntime.test(JSON.stringify(value)),
          ) &&
          !remaining.some(([name, text]) => name.endsWith("/package.json") || sourceRuntime.test(text))
        ) {
          delete manifest.dependencies["@arcgis/core"];
          if (manifest.devDependencies) delete manifest.devDependencies["@arcgis/core"];
        }
        for (const [name, version] of Object.entries({
          "@honua/sdk": nativeSdkVersion,
          ...(convertedEmbed ? { leaflet: "1.9.4" } : {}),
          ...(vectorBasemap ? { "maplibre-gl": "6.4.1", "@maplibre/maplibre-gl-leaflet": "0.1.4" } : {}),
          ...(convertedLeaflet ? { "@terraformer/arcgis": "2.2.2" } : {}),
          ...HONUA_COMPAT_BUNDLER_WORKAROUND_DEPENDENCIES,
        })) {
          const declared =
            manifest.dependencies[name] ??
            manifest.devDependencies?.[name] ??
            manifest.peerDependencies?.[name] ??
            manifest.optionalDependencies?.[name];
          if (declared === undefined) manifest.dependencies[name] = version;
          else if (name === "@honua/sdk" && declared !== version)
            holds.add(
              `Verify the declared @honua/sdk version exports @honua/sdk/grpc-web. The preview was tested with ${version}.`,
            );
        }
        fs.writeFileSync(file, `${JSON.stringify(manifest, null, 2)}\n`);
      } else holds.add("Declare @honua/sdk and its gRPC-Web peers in the package that builds this app.");
    }
    const boundUrls = Object.values(request.bindings).map((b) => publicLayerUrl(request.target, b));
    const patches: string[] = [];
    for (const [file, text] of [...snapshot(stage)].sort(([a], [b]) => a.localeCompare(b))) {
      const before = original.get(file);
      if (before !== text) patches.push(createUnifiedDiff(file, before, text));
      if (
        !["package-lock.json", "npm-shrinkwrap.json"].includes(path.basename(file)) &&
        sourceRuntime.test(boundUrls.reduce((content, url) => content.replaceAll(url, ""), text))
      )
        holds.add(`${file}: review remaining ArcGIS dependencies or service references.`);
    }
    return { patch: patches.join(""), holds: [...holds].sort(), checks, notes };
  } finally {
    fs.rmSync(stage, { recursive: true, force: true });
  }
}
