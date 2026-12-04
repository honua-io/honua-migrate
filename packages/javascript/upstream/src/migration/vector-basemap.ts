// Vite bundles the ESM worker and its shared imports into the generated application.
export const vectorBasemapImports = `
import { maplibreGL } from "@maplibre/maplibre-gl-leaflet";
import { setWorkerUrl } from "maplibre-gl";
import worker from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import "maplibre-gl/dist/maplibre-gl.css";
setWorkerUrl(worker);
`;

export const vectorBasemapRenderer = `
async function readBasemapJson(url) {
  const response = await fetch(url, {credentials:"omit",redirect:"error",referrerPolicy:"no-referrer",signal:AbortSignal.timeout(15000)});
  if (!response.ok) throw Error("Basemap resource unavailable");
  return response.json();
}
async function addVectorBasemap(spec,index,services) {
  if (!services.has(spec.url)) services.set(spec.url,readBasemapJson(spec.url+"?f=json"));
  const [service,style] = await Promise.all([services.get(spec.url),readBasemapJson(spec.styleUrl)]);
  const grid = service.tileInfo, sr = grid?.spatialReference;
  if (![3857,102100,102113,900913].includes(sr?.latestWkid ?? sr?.wkid) ||
      grid.rows !== 512 || grid.cols !== 512 || !(Math.abs(grid.origin?.x + 20037508.342789) < .01) ||
      !(Math.abs(grid.origin?.y - 20037508.342789) < .01) || !Array.isArray(grid.lods) || !grid.lods.length ||
      !grid.lods.every(({level,resolution},i,lods) => Number.isInteger(level) && level >= 0 && level <= 30 &&
        (i === 0 || level === lods[i-1].level+1) && Math.abs(resolution * 2 ** level - 78271.516964) < .02) ||
      !Array.isArray(service.tiles) || !service.tiles.includes("tile/{z}/{y}/{x}.pbf")) throw Error("Unsupported vector cache");
  if (style.version !== 8 || !Array.isArray(style.layers) || !style.sources ||
      Object.keys(style.sources).length !== 1 || style.imports || style.terrain ||
      (style.projection && style.projection.type !== "mercator")) throw Error("Unsupported vector style");
  const source = Object.values(style.sources)[0];
  const allowedOrigins = new Set([new URL(spec.url).origin,new URL(spec.styleUrl).origin]);
  function resource(value) {
    if (typeof value !== "string" || !value.trim()) throw Error("Missing style resource");
    const url = new URL(value,spec.styleUrl);
    if (url.protocol !== "https:" || !allowedOrigins.has(url.origin) || url.username || url.password || url.search ||
        url.hash || decodeURIComponent(url.pathname).includes(";")) throw Error("Unsupported style resource");
    return url.href.replaceAll("%7B","{").replaceAll("%7D","}");
  }
  if (source.type !== "vector" || source.tiles || resource(source.url).replace(/\\/$/,"") !== spec.url ||
      (source.scheme && source.scheme !== "xyz")) throw Error("Style uses a different tile source");
  delete source.url;
  source.tiles = [spec.url+"/tile/{z}/{y}/{x}.pbf"];
  source.minzoom = Math.max(source.minzoom ?? 0,grid.lods[0].level);
  source.maxzoom = Math.min(source.maxzoom ?? 30,grid.lods.at(-1).level);
  if (style.glyphs) style.glyphs = resource(style.glyphs);
  if (style.sprite) style.sprite = resource(style.sprite);
  const credits = [service.copyrightText,source.attribution].filter(Boolean);
  if (service.attributionDataUrl || credits.some(v => typeof v !== "string" || /<[^>]+>/.test(v))) throw Error("Unsupported vector attribution");
  const attributions = [...new Set(credits)].map(credit => {
    const text = document.createElement("span");
    text.textContent = credit;
    return text.innerHTML;
  });
  const layer = maplibreGL({style,pane:spec.isReference ? "basemapReference" : "tilePane",
    attributionControl:false,interactive:false,canvasContextAttributes:{alpha:true},
    transformRequest:url => ({url:resource(url),credentials:"omit",referrerPolicy:"no-referrer"})});
  layer.on("add",() => { for (const credit of attributions) map.attributionControl?.addAttribution(credit); });
  layer.on("remove",() => { for (const credit of attributions) map.attributionControl?.removeAttribution(credit); });
  const minScale = spec.minScale ?? service.minScale, maxScale = spec.maxScale ?? service.maxScale;
  function update() {
    const scale = 591657527.591555 / 2 ** map.getZoom();
    if ((minScale && scale > minScale) || (maxScale && scale < maxScale)) {
      layer.remove();
      return;
    }
    if (map.hasLayer(layer)) return;
    layer.addTo(map);
    Object.assign(layer.getContainer().style,{position:"absolute",zIndex:String(index+1),opacity:String(spec.opacity ?? 1),pointerEvents:"none"});
    const renderer = layer.getMaplibreMap();
    renderer.on("error",() => reportError("Some vector basemap resources could not be loaded."));
    return new Promise(resolve => {
      const timeout = setTimeout(() => {
        reportError("The vector basemap did not finish drawing.");
        finish();
      },15000);
      function finish() {
        clearTimeout(timeout);
        renderer.off("idle",finish);
        renderer.off("remove",finish);
        resolve();
      }
      renderer.once("idle",finish);
      renderer.once("remove",finish);
    });
  }
  map.on("zoomend",() => { try { update(); } catch { reportError("Could not display the referenced basemap."); } });
  await update();
}
`;
