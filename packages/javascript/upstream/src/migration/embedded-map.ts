import { vectorBasemapImports, vectorBasemapRenderer } from "./vector-basemap.js";
import type { ViewerObservation } from "./viewer-camera.js";

// The source resolver emits this exact single-map document. Other pages keep their own UI.
const shell =
  /^<!doctype html><meta charset="utf-8">(?:<meta name="viewport" content="width=device-width,initial-scale=1">)?<title>([^<]*)<\/title><style>html,body,iframe\{margin:0;width:100%;height:100%;border:0;display:block\}<\/style><iframe title="Source map" src="(https:\/\/(?:www\.arcgis\.com|[a-z0-9-]+\.maps\.arcgis\.com)\/apps\/(?:Embed\/index\.html\?[^"<>]+|mapviewer\/(?:index\.html)?\?(?:layers|webmap)=[0-9a-f]{32}))"><\/iframe>\n<script type="application\/json" id="honua-embed-map">([^<]+)<\/script>\n$/i;

type Binding = { serviceId: string; layerId: number };
type Overlay = { source: string; title: string; fields: [string, string][] };

// Included only in viewers with referenced basemaps. Leaflet uses the
// standard Web Mercator grid; a different cache origin would misplace every tile.
const basemapRenderer = (vector: boolean) => `
async function addBasemap() {
  const services = new Map();
  const referencePane = map.createPane("basemapReference");
  referencePane.style.zIndex = "450";
  referencePane.style.pointerEvents = "none";
  async function readCache(url) {
    const response = await fetch(url+"?f=json",{credentials:"omit",referrerPolicy:"no-referrer",signal:AbortSignal.timeout(15000)});
    if (!response.ok) throw Error("Basemap service unavailable");
    const service = await response.json();
    const grid = service.tileInfo;
    const sr = grid?.spatialReference;
    const near = (a,b,tolerance) => Number.isFinite(a) && Math.abs(a-b) < tolerance;
    if (service.singleFusedMapCache !== true || ![3857,102100,102113,900913].includes(sr?.latestWkid ?? sr?.wkid) ||
        grid.rows !== 256 || grid.cols !== 256 || grid.dpi !== 96 ||
        !near(grid.origin?.x,-20037508.342789,0.01) || !near(grid.origin?.y,20037508.342789,0.01) ||
        !Array.isArray(grid.lods) || !grid.lods.length ||
        !grid.lods.every(({level,resolution},i,lods) => Number.isInteger(level) && level >= 0 && level <= 30 &&
          (i === 0 || level === lods[i-1].level+1) && near(resolution * 2 ** level,156543.033928,0.02))) {
      throw Error("Unsupported basemap tile grid");
    }
    const credit = service.copyrightText ?? "";
    if (service.attributionDataUrl || typeof credit !== "string" || /<[^>]+>/.test(credit)) {
      throw Error("Basemap requires provider-specific attribution");
    }
    const text = document.createElement("span");
    text.textContent = credit;
    return {credit:text.innerHTML,first:grid.lods[0].level,last:grid.lods.at(-1).level,
      minScale:service.minScale ?? 0,maxScale:service.maxScale ?? 0};
  }
  async function addTiles(spec,index) {
    if (spec.visibility === false) return;
    ${vector ? "if (spec.styleUrl) return addVectorBasemap(spec,index,services);" : ""}
    if (!services.has(spec.url)) services.set(spec.url,readCache(spec.url));
    const cache = await services.get(spec.url);
    const minScale = spec.minScale ?? cache.minScale, maxScale = spec.maxScale ?? cache.maxScale;
    const tiles = L.tileLayer(spec.url+"/tile/{z}/{y}/{x}",{
      pane:spec.isReference ? "basemapReference" : "tilePane",zIndex:index+1,
      opacity:spec.opacity ?? 1,attribution:cache.credit,minZoom:cache.first,maxZoom:cache.last,
      referrerPolicy:"no-referrer",
    });
    tiles.on("tileerror",() => reportError("Some basemap tiles could not be loaded."));
    function update() {
      const zoom = map.getZoom(), scale = 591657527.591555 / 2 ** zoom;
      if (Math.round(zoom) >= cache.first && Math.round(zoom) <= cache.last &&
          (!minScale || scale <= minScale) && (!maxScale || scale >= maxScale)) tiles.addTo(map);
      else tiles.remove();
    }
    map.on("zoom",update);
    update();
  }
  await Promise.all(config.basemapLayers.map((spec,index) =>
    addTiles(spec,index).catch(() => reportError("Could not display the referenced basemap."))));
}
`;

export function boundLayerViewer(html: string, bindings: Record<string, Binding>) {
  const match = shell.exec(html);
  if (!match || !new URL(match[2]).pathname.toLowerCase().startsWith("/apps/mapviewer/")) return;
  try {
    const layers = JSON.parse(match[3]).layers;
    if (
      Array.isArray(layers) &&
      layers.length === 1 &&
      typeof layers[0]?.source === "string" &&
      Object.hasOwn(bindings, layers[0].source)
    ) {
      return { url: match[2], layer: layers[0].source as string };
    }
  } catch {
    return;
  }
}

export function convertEmbeddedMap(
  sourceHtml: string,
  target: string,
  bindings: Record<string, Binding>,
  observation?: ViewerObservation,
): { html: string; vectorBasemap: boolean } | undefined {
  const match = shell.exec(sourceHtml);
  if (!match) return;
  let config: Record<string, unknown>;
  try {
    const sourceConfig = JSON.parse(match[3]);
    const layers: Overlay[] = sourceConfig.layers;
    if (
      !Array.isArray(layers) ||
      !layers.length ||
      !layers.every((layer) => layer && Object.hasOwn(bindings, layer.source))
    )
      return;
    config = {
      ...sourceConfig,
      openingViews: observation?.url === match[2] ? observation.views : undefined,
      layers: layers.map(({ source, ...overlay }) => ({
        ...overlay,
        service: bindings[source].serviceId,
        layer: bindings[source].layerId,
      })),
    };
  } catch {
    return;
  }
  const literal = (value: unknown) => JSON.stringify(value).replaceAll("<", "\\u003c");
  const vectorBasemap = Array.isArray(config.basemapLayers) && config.basemapLayers.some((layer) => layer?.styleUrl);
  const html = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${match[1]}</title><style>
html,body{height:100%;margin:0}body{display:grid;grid-template-rows:auto minmax(0,1fr) auto auto;font:16px system-ui}
#controls{grid-row:1;display:flex;align-items:center;flex-wrap:wrap;gap:.25rem}
#controls button,#controls label{padding:.5rem}#controls label{display:block}
#controls .leaflet-control-zoom{display:flex;float:none;margin:0 auto 0 0}
#layers{flex-basis:100%;max-height:30vh;overflow:auto}
#layers ul{margin:.25em 0 .5em;padding-inline-start:1.25em;list-style:none}
#layers li{display:flex;align-items:center;gap:.5em}
.point-swatch{display:inline-block;box-sizing:border-box;border-radius:50%;flex:none}
#map{grid-row:2;min-height:0;min-width:0}footer{grid-row:3;display:flex;justify-content:space-between;flex-wrap:wrap;font-size:.8rem}
footer .leaflet-control-attribution{margin-left:auto}#status{grid-row:4}
body.observed{grid-template-rows:var(--viewer-chrome) minmax(0,1fr) auto}
body.observed #controls{align-self:start;grid-column:1;z-index:800;pointer-events:none}
body.observed #controls>*{pointer-events:auto}body.observed #layers{background:Canvas;color:CanvasText}
body.observed #map,body.observed footer{grid-column:1;grid-row:2}
body.observed footer{align-self:end;z-index:700;pointer-events:none}body.observed footer a{pointer-events:auto}
body.observed #status{grid-row:3}
.leaflet-popup-content th{text-align:left;padding-right:.7em}
.leaflet-tooltip.honua-point-label{margin:0;border:0;background:transparent;box-shadow:none;padding:0;pointer-events:none;line-height:1}
.honua-point-label::before{display:none}
</style></head><body><aside id="controls"></aside><main id="map" aria-busy="true"></main><footer><span id="credit"></span></footer><div id="status" role="alert"></div>
<script type="module">
${vectorBasemap ? vectorBasemapImports : ""}
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { HonuaClient } from "@honua/sdk/grpc-web";
const config = ${literal(config)};
const errors = new Map();
function setError(key,message) {
  if (message === errors.get(key)) return;
  if (message) errors.set(key,message);
  else errors.delete(key);
  document.querySelector("#status").textContent = [...new Set(errors.values())].join(" ");
}
function reportError(message) { setError(message,message); }
${config.unsupportedBasemap === true ? 'reportError("The source basemap could not be converted.");' : ""}
const client = new HonuaClient({baseUrl:${literal(target)},transport:"grpc-web"});
const [west,south,east,north] = config.extent;
const bounds = [[south,west],[north,east]];
function openingView() {
  return config.openingViews?.reduce((best,view) =>
    Math.abs(view.viewportWidth-innerWidth) < Math.abs(best.viewportWidth-innerWidth) ? view : best);
}
function sizeViewer() {
  const opening = openingView();
  if (opening) {
    document.body.classList.add("observed");
    document.body.style.setProperty("--viewer-chrome",opening.chromeHeight+"px");
  }
}
sizeViewer();
if (config.openingViews) window.addEventListener("resize",sizeViewer);
const exactZoom = Boolean(config.openingViews || config.openingScale);
const map = L.map("map",{trackResize:false,zoomSnap:exactZoom ? 0 : 1,zoomAnimation:!exactZoom,zoomControl:config.zoom,scrollWheelZoom:config.scroll,maxZoom:22,minZoom:0});
document.querySelector("#map").setAttribute("aria-label",config.title);
document.querySelector("#credit").textContent = config.credit;
const controls = document.querySelector("#controls");
if (map.zoomControl) controls.append(map.zoomControl.getContainer());
if (map.attributionControl) document.querySelector("footer").append(map.attributionControl.getContainer());
function button(text,action) {
  const element = document.createElement("button");
  element.textContent = text;
  element.onclick = action;
  controls.append(element);
  return element;
}
function goHome() {
  const opening = openingView();
  if (opening) return map.setView(opening.center,opening.zoom,{animate:false});
  if (config.openingScale) {
    const midpoint = map.project(bounds[0],0).add(map.project(bounds[1],0)).divideBy(2);
    return map.setView(map.unproject(midpoint,0),Math.log2(591657527.591555 / config.openingScale),{animate:false});
  }
  return map.fitBounds(bounds);
}
if (config.home) button("Default extent",goHome);
const legend = document.createElement("section");
legend.id = "layers";
if (config.legend) {
  legend.hidden = true;
  const toggle = button("Layers",() => {
    legend.hidden = !legend.hidden;
    toggle.setAttribute("aria-expanded",String(!legend.hidden));
  });
  toggle.setAttribute("aria-controls",legend.id);
  toggle.setAttribute("aria-expanded","false");
  controls.append(legend);
}
goHome();
new ResizeObserver(() => {
  const container = map.getContainer(), size = map.getSize();
  if (size.x === container.clientWidth && size.y === container.clientHeight) return;
  const center = map.getCenter();
  // Keep the geographic center. A pixel pan during resize accumulates rounding across zoom levels.
  map.invalidateSize({pan:false});
  map.setView(center,map.getZoom(),{reset:true});
}).observe(map.getContainer());
function popupTable(fields,attrs) {
  const table = document.createElement("table");
  for (const [key,label] of fields) {
    const row = table.insertRow();
    const header = document.createElement("th");
    header.scope = "row";
    header.textContent = label;
    row.append(header);
    const cell = row.insertCell();
    const value = String(attrs[key.toLowerCase()] ?? "");
    cell.textContent = value;
    if (/^https?:\\/\\//i.test(value)) {
      const link = document.createElement("a");
      link.href = value;
      link.textContent = value;
      cell.replaceChildren(link);
    }
  }
  return table;
}
function popupText(parent,nodes) {
  for (const node of nodes) {
    if (typeof node === "string") {
      parent.append(node);
      continue;
    }
    if (!["p","a","strong","b","em","i","br"].includes(node.tag)) throw Error("Unsupported popup text");
    const el = document.createElement(node.tag);
    if (node.tag === "a") {
      const href = new URL(node.href);
      if (!["https:","http:"].includes(href.protocol) || href.username || href.password) throw Error("Unsupported popup link");
      el.href = href.href;
      el.target = node.target === "_blank" ? "_blank" : "_self";
      const rel = (node.rel || "").split(" ").filter(value => ["nofollow","ugc","noopener","noreferrer"].includes(value));
      if (el.target === "_blank") rel.push("noopener","noreferrer");
      el.rel = [...new Set(rel)].join(" ");
    }
    if (node.tag === "p" && ["left","right","center","justify"].includes(node.align)) el.style.textAlign = node.align;
    popupText(el,node.children);
    parent.append(el);
  }
}
function popup(title,spec,attrs) {
  const article = document.createElement("article");
  function appendText(tag,text) {
    const element = document.createElement(tag);
    element.textContent = text;
    article.append(element);
  }
  appendText("h2",title);
  if (spec.descriptionField) appendText("p",attrs[spec.descriptionField.toLowerCase()] ?? "");
  else if (spec.popupSections) {
    for (const section of spec.popupSections) {
      if (section.type === "text") {
        const body = document.createElement("div");
        popupText(body,section.nodes);
        article.append(body);
      } else if (section.type === "fields") {
        if (section.title) appendText("h3",section.title);
        if (section.description) appendText("p",section.description);
        article.append(popupTable(section.fields,attrs));
      }
    }
  } else article.append(popupTable(spec.fields,attrs));
  return article;
}
function rgba([r,g,b,a]) { return "rgba("+[r,g,b,a/255].join(",")+")"; }
function addCategoryLegend(categories) {
  function addHeading(text) {
    if (!text) return;
    const heading = document.createElement("div");
    heading.textContent = text;
    legend.append(heading);
  }
  function addClasses(entries) {
    const list = document.createElement("ul");
    for (const {label,style} of entries) {
      const item = document.createElement("li");
      const swatch = document.createElement("span");
      swatch.className = "point-swatch";
      swatch.setAttribute("aria-hidden","true");
      Object.assign(swatch.style,{width:style.size+"pt",height:style.size+"pt",
        backgroundColor:rgba(style.fill),border:style.width+"pt solid "+rgba(style.stroke)});
      item.append(swatch,document.createTextNode(label));
      list.append(item);
    }
    legend.append(list);
  }
  addHeading(categories.title);
  for (const group of categories.groups) {
    addHeading(group.heading);
    addClasses(group.classes);
  }
  if (categories.default) addClasses([categories.default]);
}
function addPointLabel(group,position,spec,radius,text) {
  if (typeof text !== "string" || !text.length) return;
  const span = document.createElement("span");
  span.textContent = text;
  Object.assign(span.style,{
    fontFamily:spec.family+", sans-serif",fontSize:spec.size+"pt",fontWeight:spec.weight,color:rgba(spec.color),
    webkitTextStroke:2*spec.haloSize+"pt "+rgba(spec.haloColor),paintOrder:"stroke fill",
  });
  const [dx,dy] = spec.offset;
  L.tooltip({direction:"top",opacity:1,interactive:false,className:"honua-point-label",
    offset:[dx*4/3,-radius-dy*4/3]}).setLatLng(position).setContent(span).addTo(group);
}
async function addOverlay(spec) {
  const group = L.layerGroup();
  const labels = spec.label && L.layerGroup();
  const categories = spec.categories;
  const styles = new Map();
  for (const group of categories?.groups ?? []) {
    for (const entry of group.classes) {
      for (const value of entry.values) styles.set(value,entry.style);
    }
  }
  let enabled = spec.visible;
  let layerZoom;
  if (spec.extent) {
    layerZoom = button("Zoom to show " + spec.title,() => {
      const [west,south,east,north] = spec.extent;
      const layerBounds = L.latLngBounds([south,west],[north,east]);
      const minZoom = spec.minScale ? Math.ceil(Math.log2(591657527.591555 / spec.minScale)) : 0;
      const maxZoom = spec.maxScale ? Math.floor(Math.log2(591657527.591555 / spec.maxScale)) : 22;
      const fitZoom = Math.floor(Math.round(map.getBoundsZoom(layerBounds)*100)/100);
      map.setView(layerBounds.getCenter(),Math.max(minZoom,Math.min(maxZoom,fitZoom)),{animate:false});
    });
  }
  function refreshVisibility() {
    const scale = 591657527.591555 / 2 ** map.getZoom();
    const visible = enabled && (!spec.minScale || scale <= spec.minScale) && (!spec.maxScale || scale >= spec.maxScale);
    if (layerZoom) layerZoom.hidden = !enabled;
    if (visible) group.addTo(map);
    else group.remove();
    if (labels) {
      if (visible && (!spec.label.minScale || scale <= spec.label.minScale) &&
          (!spec.label.maxScale || scale >= spec.label.maxScale)) labels.addTo(map);
      else labels.remove();
    }
  }
  refreshVisibility();
  if (spec.minScale || spec.maxScale || labels) map.on("zoomend",refreshVisibility);
  if (config.legend) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = spec.visible;
    input.onchange = () => { enabled = input.checked; refreshVisibility(); };
    label.append(input,document.createTextNode(spec.title));
    legend.append(label);
    if (categories) addCategoryLegend(categories);
  }
  const layer = client.featureLayer(spec.service,spec.layer);
  const seen = new Set();
  let offset = 0;
  while (true) {
    const page = await layer.queryFeatures({where:spec.where,outSr:4326,outFields:["*"],returnGeometry:true,resultOffset:offset,resultRecordCount:500});
    for (const record of page.features) {
      const attrs = Object.fromEntries(Object.entries(record.attributes).map(([k,v]) => [k.toLowerCase(),v]));
      const id = attrs[(page.objectIdFieldName || "OBJECTID").toLowerCase()];
      if (id == null || seen.has(id)) throw Error("Incomplete feature pagination");
      seen.add(id);
      const style = categories ? styles.get(attrs[categories.field.toLowerCase()]) ?? categories.default?.style : spec;
      if (!record.geometry || !style) continue;
      const {x,y} = record.geometry;
      if (!Number.isFinite(x) || !Number.isFinite(y)) throw Error("Expected point geometry");
      const name = spec.popup.replace(/\\{([^{}]+)\\}/g,(_match,key) => attrs[key.toLowerCase()] ?? "");
      const marker = L.circleMarker([y,x],{radius:style.size*2/3,fillColor:"rgb("+style.fill.slice(0,3)+")",fillOpacity:style.fill[3]/255,
        color:"rgb("+style.stroke.slice(0,3)+")",opacity:style.stroke[3]/255,weight:style.width*4/3});
      marker.on("add",() => {
        marker.getElement().setAttribute("aria-label",name);
        marker.getElement().dataset.overlay = spec.title;
        marker.getElement().dataset.objectId = String(id);
      });
      marker.bindPopup(() => popup(name,spec,attrs)).addTo(group);
      if (labels) addPointLabel(labels,[y,x],spec.label,marker.getRadius(),attrs[spec.label.field.toLowerCase()]);
    }
    if (!page.exceededTransferLimit) break;
    if (!page.features.length) throw Error("Incomplete feature pagination");
    offset += page.features.length;
  }
}
${vectorBasemap ? vectorBasemapRenderer : ""}
${config.basemapLayers ? basemapRenderer(vectorBasemap) : ""}
async function loadOverlays() {
  for (const spec of config.layers) {
    try { await addOverlay(spec); }
    catch (error) {
      reportError("Could not load map features.");
      console.error(error);
    }
  }
}
Promise.all([loadOverlays()${config.basemapLayers ? ',addBasemap().catch(() => reportError("Could not display the referenced basemap."))' : ""}])
  .finally(() => document.querySelector("#map").setAttribute("aria-busy","false"));
</script></body></html>\n`;
  return { html, vectorBasemap };
}
