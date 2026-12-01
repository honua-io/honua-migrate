import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { extname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import ts from "typescript";

const arcgis = /^(?:@arcgis\/(?:core|map-components(?:-react)?|charts-components)|esri\/|esri-leaflet(?:[@/]|$)|https:\/\/unpkg\.com\/esri-leaflet(?:[@/]|$)|https:\/\/js\.arcgis\.com\/\d)/;
const honua = /^@honua\/sdk(?:\/|$)/;

function imports(name, code) {
  const file = ts.createSourceFile(name, code, ts.ScriptTarget.Latest, true);
  const modules = [];
  function visit(node) {
    if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier) {
      modules.push(node.moduleSpecifier.text);
    }
    if (ts.isCallExpression(node)) {
      const loader = node.expression.getText(file);
      if (["require", "define", "import", "$arcgis.import"].includes(loader)) {
        if (loader === "$arcgis.import") modules.push("esri/runtime");
        for (const arg of node.arguments) {
          const names = ts.isArrayLiteralExpression(arg) ? arg.elements : [arg];
          for (const name of names) if (ts.isStringLiteralLike(name)) modules.push(name.text);
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  return modules;
}

export async function verifyNativeSource(root) {
  const modules = [];
  async function scan(dir) {
    for (const entry of await readdir(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory() && ![".git", "node_modules", "dist"].includes(entry.name)) await scan(path);
      if (!entry.isFile()) continue;
      if (/\.(?:[cm]?[jt]s|[jt]sx)$/.test(entry.name)) modules.push(...imports(entry.name, await readFile(path, "utf8")));
      if (extname(path) === ".html") {
        for (const script of (await readFile(path, "utf8")).matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
          const src = /\bsrc\s*=\s*["']([^"']+)["']/i.exec(script[1]);
          if (src) modules.push(src[1]);
          modules.push(...imports("inline.js", script[2]));
        }
      }
    }
  }
  await scan(root);
  assert(!modules.some(name => arcgis.test(name)), "Migrated source still loads the ArcGIS runtime");
  assert(modules.some(name => honua.test(name)), "Migrated source has no Honua SDK import");
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) await verifyNativeSource(process.argv[2]);
