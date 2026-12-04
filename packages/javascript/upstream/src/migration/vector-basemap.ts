// Vite bundles the ESM worker and its shared imports into the generated application.
export const vectorBasemapImports = `
import { maplibreGL } from "@maplibre/maplibre-gl-leaflet";
import { addProtocol, setWorkerUrl } from "maplibre-gl";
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
  const style = await readBasemapJson(spec.styleUrl);
  if (style.version !== 8 || !Array.isArray(style.layers) || !style.sources ||
      Object.keys(style.sources).length !== 1 || style.imports || style.terrain ||
      (style.projection && style.projection.type !== "mercator")) throw Error("Unsupported vector style");
  const [sourceId,source] = Object.entries(style.sources)[0];
  if (source.type !== "vector" || typeof source.url !== "string" || !source.url.trim() ||
      (source.scheme && source.scheme !== "xyz")) throw Error("Unsupported vector source");
  const styleAddress = new URL(spec.styleUrl);
  const address = new URL(source.url,styleAddress);
  const serviceUrl = address.href.replace(/\\/$/,"");
  if (address.protocol !== "https:" || address.username || address.password || address.search || address.hash ||
      !/\\/VectorTileServer\\/?$/i.test(address.pathname) || decodeURIComponent(address.pathname).includes(";"))
    throw Error("Unsupported tile service address");
  if (spec.url !== undefined) {
    if (spec.url !== serviceUrl) throw Error("Style uses a different tile source");
  } else if (address.origin !== styleAddress.origin) {
    const portalStyle = /^https:\\/\\/(?:www|[a-z0-9-]+\\.maps)\\.arcgis\\.com\\/sharing\\/rest\\/content\\/items\\/[a-f0-9]{32}\\/resources\\/styles\\/[^/?#]+\\.json$/i;
    const hostedCache = /^https:\\/\\/tiles[0-9]*\\.arcgis\\.com\\/tiles\\/[a-z0-9]+\\/arcgis\\/rest\\/services\\/[a-z0-9_.%-]+\\/VectorTileServer$/i;
    if (!portalStyle.test(styleAddress.href) || !hostedCache.test(serviceUrl) ||
        /[%](?:2f|5c|25)/i.test(address.pathname)) throw Error("Unrecognized cross-origin tile source");
  }
  const allowedOrigins = new Set([address.origin,styleAddress.origin]);
  function resource(value) {
    if (typeof value !== "string" || !value.trim()) throw Error("Missing style resource");
    const url = new URL(value,spec.styleUrl);
    if (url.protocol !== "https:" || !allowedOrigins.has(url.origin) || url.username || url.password || url.search ||
        url.hash || decodeURIComponent(url.pathname).includes(";")) throw Error("Unsupported style resource");
    return url.href.replaceAll("%7B","{").replaceAll("%7D","}");
  }
  if (source.tiles !== undefined && (!Array.isArray(source.tiles) || !source.tiles.length ||
      !source.tiles.every(tile => resource(tile) === serviceUrl+"/tile/{z}/{y}/{x}.pbf")))
    throw Error("Style uses a different tile template");
  if (!services.has(serviceUrl)) services.set(serviceUrl,readBasemapJson(serviceUrl+"?f=json"));
  const service = await services.get(serviceUrl);
  const grid = service.tileInfo, sr = grid?.spatialReference;
  if (sr && ![3857,102100,102113,900913].includes(sr.latestWkid ?? sr.wkid)) {
    reportError("The vector basemap uses a tile coordinate system this viewer cannot display.");
    return;
  }
  if (!sr || grid.rows !== 512 || grid.cols !== 512 || !(Math.abs(grid.origin?.x + 20037508.342789) < .01) ||
      !(Math.abs(grid.origin?.y - 20037508.342789) < .01) || !Array.isArray(grid.lods) || !grid.lods.length ||
      !grid.lods.every(({level,resolution},i,lods) => Number.isInteger(level) && level >= 0 && level <= 30 &&
        (i === 0 || level === lods[i-1].level+1) && Math.abs(resolution * 2 ** level - 78271.516964) < .02) ||
      !Array.isArray(service.tiles) || !service.tiles.includes("tile/{z}/{y}/{x}.pbf")) throw Error("Unsupported vector cache");
  delete source.url;
  const protocol = "honua-vector-"+index, prefix = protocol+"://tiles/";
  const missing = new Set();
  source.tiles = [prefix+"{z}/{y}/{x}"];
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
  // MapLibre treats HTTP 404 as an empty tile. Remember it so the viewer can
  // distinguish an unavailable viewport from an available, sparsely populated one.
  addProtocol(protocol,async (request,controller) => {
    const key = request.url.slice(prefix.length), coordinates = key.split("/");
    if (!request.url.startsWith(prefix) || coordinates.length !== 3 ||
        !coordinates.every(part => /^[0-9]+$/.test(part))) throw Error("Invalid vector tile address");
    const response = await fetch(serviceUrl+"/tile/"+key+".pbf",{
      credentials:"omit",redirect:"error",referrerPolicy:"no-referrer",signal:controller.signal});
    if (response.status === 404) {
      missing.delete(key);
      missing.add(key);
      if (missing.size > 4096) missing.delete(missing.values().next().value);
      return {data:new ArrayBuffer(0)};
    }
    if (!response.ok) throw Error("Basemap tile unavailable");
    missing.delete(key);
    return {data:await response.arrayBuffer(),cacheControl:response.headers.get("cache-control"),
      expires:response.headers.get("expires"),etag:response.headers.get("etag") ?? undefined};
  });
  const layer = maplibreGL({style,pane:spec.isReference ? "basemapReference" : "tilePane",
    attributionControl:false,interactive:false,canvasContextAttributes:{alpha:true},
    transformRequest:(url,type) => ({url:type === "Tile" && url.startsWith(prefix) ? url : resource(url),credentials:"omit",referrerPolicy:"no-referrer"})});
  layer.on("add",() => { for (const credit of attributions) map.attributionControl?.addAttribution(credit); });
  layer.on("remove",() => {
    setError(layer,undefined);
    for (const credit of attributions) map.attributionControl?.removeAttribution(credit);
  });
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
    renderer.on("idle",() => {
      // The GL canvas includes a buffer beyond Leaflet's visible edges. A tile
      // in that buffer, or outside the source bounds, cannot establish coverage.
      const pixels = map.getPixelBounds(), worldWidth = map.getPixelWorldBounds().getSize().x;
      const tileSource = renderer.getSource(sourceId);
      const visible = renderer.coveringTiles({tileSize:512,minzoom:source.minzoom,maxzoom:source.maxzoom}).filter(tile => {
        if (!tileSource.hasTile(tile)) return false;
        const {x,y,z} = tile.canonical, size = worldWidth / 2 ** z;
        const left = x * size + tile.wrap * worldWidth, top = y * size;
        return left < pixels.max.x && left+size > pixels.min.x && top < pixels.max.y && top+size > pixels.min.y;
      });
      const unavailable = visible.length > 0 && visible.every(({canonical:{z,y,x}}) => missing.has([z,y,x].join("/")));
      const viewport = map.getContainer().getBoundingClientRect(), canvas = renderer.getCanvas().getBoundingClientRect();
      const box = [[viewport.left-canvas.left,viewport.top-canvas.top],[viewport.right-canvas.left,viewport.bottom-canvas.top]];
      setError(layer,unavailable && !renderer.queryRenderedFeatures(box).length ? "No vector basemap tiles were available for this view." : undefined);
    });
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
