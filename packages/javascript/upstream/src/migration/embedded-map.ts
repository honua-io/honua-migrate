// The source resolver emits this exact single-map document. Other pages keep their own UI.
const shell =
  /^<!doctype html><meta charset="utf-8">(?:<meta name="viewport" content="width=device-width,initial-scale=1">)?<title>([^<]*)<\/title><style>html,body,iframe\{margin:0;width:100%;height:100%;border:0;display:block\}<\/style><iframe title="Source map" src="https:\/\/(?:www\.arcgis\.com|[a-z0-9-]+\.maps\.arcgis\.com)\/apps\/Embed\/index\.html\?[^"<>]+"><\/iframe>\n<script type="application\/json" id="honua-embed-map">([^<]+)<\/script>\n$/i;

type Binding = { serviceId: string; layerId: number };
type Overlay = { source: string; title: string; fields: [string, string][] };

export function convertEmbeddedMap(
  html: string,
  target: string,
  bindings: Record<string, Binding>,
): string | undefined {
  const match = shell.exec(html);
  if (!match) return;
  let config: Record<string, unknown>;
  try {
    const sourceConfig = JSON.parse(match[2]);
    const layers: Overlay[] = sourceConfig.layers;
    if (
      !Array.isArray(layers) ||
      !layers.length ||
      !layers.every((layer) => layer && Object.hasOwn(bindings, layer.source))
    )
      return;
    config = {
      ...sourceConfig,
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
  return `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${match[1]}</title><style>
html,body,#map{height:100%;margin:0}body{font:16px system-ui}#controls{position:absolute;top:10px;right:10px;z-index:900;background:white;border-radius:4px}#controls button,#controls label{display:block;padding:.5rem}#credit,#status{position:absolute;z-index:900;bottom:0;background:white}#status:empty,#credit:empty{display:none}#status{bottom:2em}.leaflet-popup-content th{text-align:left;padding-right:.7em}
</style></head><body><main id="map"></main><aside id="controls"></aside><div id="credit"></div><div id="status" role="alert"></div>
<script type="module">
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { HonuaClient } from "@honua/sdk/grpc-web";
const config = ${literal(config)};
const client = new HonuaClient({baseUrl:${literal(target)},transport:"grpc-web"});
const [west,south,east,north] = config.extent;
const bounds = [[south,west],[north,east]];
const map = L.map("map",{zoomControl:config.zoom,scrollWheelZoom:config.scroll,maxZoom:22,minZoom:0}).fitBounds(bounds);
document.querySelector("#map").setAttribute("aria-label",config.title);
document.querySelector("#credit").textContent = config.credit;
const controls = document.querySelector("#controls");
function button(text,action) {
  const element = document.createElement("button");
  element.textContent = text;
  element.onclick = action;
  controls.append(element);
  return element;
}
if (config.home) button("Default extent",() => map.fitBounds(bounds));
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
function popup(title,fields,attrs) {
  const article = document.createElement("article");
  const heading = document.createElement("h2");
  heading.textContent = title;
  const table = document.createElement("table");
  for (const [key,label] of fields) {
    const row = table.insertRow();
    const header = document.createElement("th");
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
  article.append(heading,table);
  return article;
}
async function addOverlay(spec) {
  const group = L.layerGroup();
  if (spec.visible) group.addTo(map);
  if (config.legend) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = spec.visible;
    input.onchange = () => input.checked ? group.addTo(map) : group.remove();
    label.append(input,document.createTextNode(spec.title));
    legend.append(label);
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
      if (!record.geometry) continue;
      const {x,y} = record.geometry;
      if (!Number.isFinite(x) || !Number.isFinite(y)) throw Error("Expected point geometry");
      const name = spec.popup.replace(/\\{([^{}]+)\\}/g,(_match,key) => attrs[key.toLowerCase()] ?? "");
      const marker = L.circleMarker([y,x],{radius:spec.size*2/3,fillColor:"rgb("+spec.fill.slice(0,3)+")",fillOpacity:spec.fill[3]/255,
        color:"rgb("+spec.stroke.slice(0,3)+")",opacity:spec.stroke[3]/255,weight:spec.width*4/3});
      marker.on("add",() => {
        marker.getElement().setAttribute("aria-label",name);
        marker.getElement().dataset.overlay = spec.title;
        marker.getElement().dataset.objectId = String(id);
      });
      marker.bindPopup(() => popup(name,spec.fields,attrs)).addTo(group);
    }
    if (!page.exceededTransferLimit) break;
    if (!page.features.length) throw Error("Incomplete feature pagination");
    offset += page.features.length;
  }
}
async function loadMap() {
  for (const spec of config.layers) await addOverlay(spec);
}
loadMap().catch(error => {
  document.querySelector("#status").textContent = "Could not load map features.";
  console.error(error);
});
</script></body></html>\n`;
}
