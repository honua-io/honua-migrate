import assert from "node:assert/strict";
import { mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { chromium, devices } from "playwright-core";
import { build, preview } from "vite";
import { boundLayerViewer, convertEmbeddedMap } from "../../dist/migration/embedded-map.js";
import { checkPaintedMarker } from "../scripts/marker-paint.cjs";
import { cameraErrorPixels, checkGardenMarkers, observeLeafletMap, readLeafletCamera, sourceLayerReady } from "../scripts/municipal-browser.mjs";

let root, server, browser, url;
const cachePath = "/tiles/synthetic/arcgis/rest/services/atlas/VectorTileServer";
const vectorCache = "https://tiles.arcgis.com" + cachePath;
const referencePath = "/sharing/rest/content/items/" + "1".repeat(32) + "/resources/styles/reference.json";
const layerTitle = "Neighborhood survey sites and public observation stations";
const roundTripExtent = [30.48839,30.49871,30.52873,30.51713];
before(async () => {
  root = await mkdtemp(join(tmpdir(), "honua-camera-"));
  const layer = {
    source: "synthetic", title: layerTitle, extent: [-1, -1, 1, 1], visible: true,
    where: "1=1", popup: "{NAME}", fields: [], size: 9, fill: [0, 80, 200, 255],
    stroke: [0, 0, 0, 255], width: 1,
  };
  const config = {
    title: "Synthetic layer", extent: [30, 30, 31, 31], layers: [layer],
    home: true, zoom: true, legend: true, credit: "",
  };
  const source = '<!doctype html><meta charset="utf-8"><title>Synthetic layer</title>' +
    '<style>html,body,iframe{margin:0;width:100%;height:100%;border:0;display:block}</style>' +
    '<iframe title="Source map" src="https://www.arcgis.com/apps/mapviewer/index.html?webmap=' +
    '0'.repeat(32) + '"></iframe>\n<script type="application/json" id="honua-embed-map">' +
    JSON.stringify(config) + '</script>\n';
  const bindings = {synthetic: {serviceId: "test", layerId: 0}};
  const viewer = boundLayerViewer(source, bindings);
  assert.equal(viewer.layer, "synthetic");
  assert.equal(boundLayerViewer(source, {}), undefined);
  const html = convertEmbeddedMap(source, "http://127.0.0.1", bindings, {
    url: viewer.url,
    views: [
      {viewportWidth: 1200, chromeHeight: 62, center: [62, 70], zoom: 6.25},
      {viewportWidth: 412, chromeHeight: 52, center: [69, 78], zoom: 3},
    ],
  });
  assert.equal(typeof html.html, "string");
  await writeFile(join(root, "index.html"), html.html);
  const guide = {
    tag:"a", href:"https://guide.example.test/stations/", target:"_blank", rel:"ugc nofollow",
    children:[{tag:"strong", children:["Field guide"]}],
  };
  const popupSections = [
    {type:"fields", title:"Observations", fields:[["NAME","Station name"]]},
    {type:"text", nodes:[{tag:"p", align:"center", children:[guide," & notes"]}]},
    {type:"fields", fields:[["OID","Identifier"]]},
  ];
  const popupConfig = {...config, layers:[{...layer,popupSections}]};
  const ordered = convertEmbeddedMap(source.replace(JSON.stringify(config),JSON.stringify(popupConfig)), "http://127.0.0.1", bindings);
  await writeFile(join(root,"popup.html"),ordered.html);
  const scaleConfig = {...config, extent:[10,60,20,80], openingScale:2000000};
  const scaled = convertEmbeddedMap(source.replace(JSON.stringify(config),JSON.stringify(scaleConfig)), "http://127.0.0.1", bindings);
  await writeFile(join(root,"scale.html"),scaled.html);
  const label = {field:"Name",family:"sans-serif",size:12,weight:"bold",color:[25,46,77,255],
    haloColor:[255,255,255,255],haloSize:1,offset:[0,0],minScale:300000,maxScale:100000};
  const labelConfig = {...config,openingScale:200000,layers:[{...layer,label}]};
  const labeled = convertEmbeddedMap(source.replace(JSON.stringify(config),JSON.stringify(labelConfig)), "http://127.0.0.1", bindings);
  await writeFile(join(root,"labels.html"),labeled.html);
  const point = fill => ({size:12,fill,stroke:[0,0,0,255],width:1});
  const categories = {field:"Kind", title:"Use", groups:[{heading:"Sites",classes:[
    {label:"Active",values:["open","staffed"],style:point([0,80,200,255])},
    {label:"Closed",values:["closed"],style:point([205,60,20,255])},
  ]}]};
  for (const other of [false,true]) {
    const render = other ? {...categories,default:{label:"Remaining",style:point([35,115,45,255])}} : categories;
    const cfg = {...config,layers:[{...layer,categories:render}]};
    const converted = convertEmbeddedMap(source.replace(JSON.stringify(config),JSON.stringify(cfg)), "http://127.0.0.1",bindings);
    await writeFile(join(root,other ? "category-default.html" : "categories.html"),converted.html);
  }
  const tileUrl = name => "https://tiles.example.test/" + name + "/MapServer";
  const tiledConfig = {...config, basemapLayers: [
    {url: tileUrl("regional"), maxScale: 4700000},
    {url: tileUrl("detail"), minScale: 4800000},
    {url: tileUrl("reference"), isReference: true, opacity: 0.5},
    {url: tileUrl("hidden"), visibility: false},
  ]};
  const tiled = convertEmbeddedMap(source.replace(JSON.stringify(config), JSON.stringify(tiledConfig)), "http://127.0.0.1", bindings);
  assert.equal(typeof tiled.html, "string");
  await writeFile(join(root, "tiled.html"), tiled.html);
  const unsupported = convertEmbeddedMap(source.replace(JSON.stringify(config),
    JSON.stringify({...config, unsupportedBasemap: true})), "http://127.0.0.1", bindings);
  await writeFile(join(root, "unsupported.html"), unsupported.html);
  const roundTrip = convertEmbeddedMap(source.replace(JSON.stringify(config),
    JSON.stringify({...config, extent:roundTripExtent, basemapLayers:[{url:tileUrl("regional")}]})), "http://127.0.0.1", bindings);
  await writeFile(join(root, "roundtrip.html"), roundTrip.html);
  const service = vectorCache;
  const vectorConfig = {...config, basemapLayers: [
    {url: service, styleUrl: "https://tiles.example.test/styles/background.json"},
    {styleUrl: "https://www.arcgis.com" + referencePath, isReference: true, opacity: 0.5},
  ]};
  const vector = convertEmbeddedMap(source.replace(JSON.stringify(config), JSON.stringify(vectorConfig)), "http://127.0.0.1", bindings);
  assert.equal(vector.vectorBasemap, true);
  assert.equal(tiled.vectorBasemap, false);
  await writeFile(join(root, "vector.html"), vector.html);
  await symlink(fileURLToPath(new URL("../../node_modules",import.meta.url)),join(root,"node_modules"),"dir");
  // Exercise the generated viewer and real Leaflet with one controlled service response.
  const sdk = join(root, "test-sdk.mjs");
  await writeFile(sdk, "export class HonuaClient {featureLayer() {return {queryFeatures: options => window.readSyntheticPage(options)};}}");
  const leaflet = dirname(fileURLToPath(import.meta.resolve("leaflet/package.json")));
  await build({
    root, configFile: false, logLevel: "error",
    resolve: { alias: {leaflet, "@honua/sdk/grpc-web": sdk} },
    build: {target: "esnext", rollupOptions: {input: ["index.html", "tiled.html", "unsupported.html", "roundtrip.html", "vector.html", "popup.html", "scale.html", "labels.html", "categories.html", "category-default.html"].map(name => join(root, name))}},
  });
  server = await preview({root, configFile: false, logLevel: "error", preview: {host: "127.0.0.1", port: 0}});
  url = "http://127.0.0.1:" + server.httpServer.address().port;
  browser = await chromium.launch({args:["--use-angle=swiftshader","--enable-unsafe-swiftshader"]});
});
after(async () => {
  await browser?.close();
  await server?.close();
  if (root) await rm(root, {recursive: true, force: true});
});

function markerAtScreenPosition(element) {
  const box = element.getBoundingClientRect();
  return box.width > 0 && box.height > 0 &&
    document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === element;
}

async function syntheticTileServices(page, {invalidOrigins = [], beforeMetadata, readFeatures, path = "/tiled.html"} = {}) {
  const metadata = [], tiles = new Set();
  const colors = {regional:"red", detail:"lime", reference:"blue"};
  await page.route("https://tiles.example.test/**", async route => {
    const address = new URL(route.request().url());
    const [, name, service, operation, z, row, col] = address.pathname.split("/");
    assert.equal(service, "MapServer");
    if (address.search === "?f=json" && !operation) {
      metadata.push(name);
      await beforeMetadata?.(name);
      return route.fulfill({json: {singleFusedMapCache:true, copyrightText:name + " survey",
        tileInfo:{spatialReference:{wkid:102100,latestWkid:3857},rows:256,cols:256,dpi:96,
          origin:{x:invalidOrigins.includes(name) ? 0 : -20037508.342789,y:20037508.342789},
          lods:Array.from({length:15}, (_, level) => ({level,resolution:156543.033928 / 2 ** level}))}}});
    }
    assert.equal(operation, "tile");
    tiles.add([name,z,row,col].join("/"));
    assert(Object.hasOwn(colors, name));
    return route.fulfill({contentType:"image/svg+xml",body:
      '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><rect width="256" height="256" fill="' + colors[name] + '"/></svg>'});
  });
  await observeLeafletMap(page);
  await page.exposeFunction("readSyntheticPage", readFeatures ?? (() => ({
    objectIdFieldName: "OID",
    features: [{attributes: {OID: 7, NAME: "Site"}, geometry: {x: 100, y: 40}}],
  })));
  await page.goto(url + path);
  return {metadata,tiles};
}

async function paintedCenter(page, offsetX = 0) {
  const box = await page.locator("#map").boundingBox();
  const clip = {x:Math.floor(box.x + box.width/2) + offsetX,y:Math.floor(box.y + box.height/2),width:1,height:1};
  const png = (await page.screenshot({clip,scale:"css"})).toString("base64");
  return page.evaluate(async png => {
    const image = new Image();
    image.src = "data:image/png;base64," + png;
    await image.decode();
    const ctx = document.createElement("canvas").getContext("2d");
    ctx.drawImage(image,0,0);
    return [...ctx.getImageData(0,0,1,1).data].slice(0,3);
  }, png);
}

test("marker diagnostics distinguish a panned map from displaced geometry", async () => {
  const page = await browser.newPage({viewport:{width:1200,height:800}});
  try {
    await observeLeafletMap(page);
    await page.exposeFunction("readSyntheticPage", () => ({objectIdFieldName:"OID",
      features:[{attributes:{OID:7, NAME:"Site"}, geometry:{x:30.5,y:30.5}}]}));
    await page.goto(url + "/unsupported.html");
    await page.locator('#map[aria-busy="false"]').waitFor();
    let result;
    const verify = () => checkGardenMarkers(page, [30,30,31,31], [{"7":[30.5,30.5]}],
      button => button.click(), view => { result = view; }, {labels:[layerTitle]});
    assert.equal(await verify(), 1);
    await page.evaluate(() => window.qualificationMap.panBy([14,9],{animate:false}));
    await assert.rejects(verify, /projected publisher coordinates/);
    assert(result.cameraCenterErrorPixels >= 13);
    assert(result.markerErrorAtActualCameraPixels <= 2);
    await page.evaluate(() => {
      const map = window.qualificationMap;
      map.panBy([-14,-9],{animate:false});
      map.eachLayer(layer => {
        if (layer.getElement?.()?.dataset.objectId === "7") layer.setLatLng([30.5,30.55]);
      });
    });
    await assert.rejects(verify, /projected publisher coordinates/);
    assert(result.cameraCenterErrorPixels <= 2);
    assert(result.markerErrorAtActualCameraPixels >= 8);
  } finally { await page.close(); }
});

test("map controls keep projected points aligned through a multi-level zoom round trip", async () => {
  const page = await browser.newPage({viewport:{width:1200,height:800}});
  try {
    const points = {"7":[30.51,30.51], "8":[30.87,30.59]};
    const pending = Promise.withResolvers();
    await syntheticTileServices(page, {path:"/roundtrip.html", invalidOrigins:["regional"],
      beforeMetadata:() => pending.promise, readFeatures:() => ({objectIdFieldName:"OID",
        features:Object.entries(points).map(([id,[x,y]]) => ({attributes:{OID:Number(id), NAME:"Site"}, geometry:{x,y}}))})});
    await page.locator("#map path[data-object-id]").first().waitFor({state:"attached"});
    const initialHeight = await page.locator("#map").evaluate(el => el.clientHeight);
    pending.resolve();
    await page.locator('#map[aria-busy="false"]').waitFor();
    assert(await page.locator("#map").evaluate(el => el.clientHeight) < initialHeight);
    const views = new Map();
    assert.equal(await checkGardenMarkers(page, roundTripExtent, [points], button => button.click(),
      view => views.set(view.phase, view), {labels:[layerTitle]}), 2);
    assert.equal(views.get("opening").inView, 1);
    assert.equal(views.get("zoomOut").inView, 2);
    assert(views.get("opening").zoom - views.get("zoomOut").zoom >= 3);
    assert.equal(views.get("restored").zoom, views.get("opening").zoom);
  } finally { await page.close(); }
});

// A complete 4096-unit clockwise polygon in a single "area" layer of a vector tile.
const ring = [9,0,0,26,128,64,0,0,128,64,255,63,0,15];
const polygon = [8,1,24,3,34,ring.length,...ring];
const area = [10,4,...Buffer.from("area"),18,polygon.length,...polygon,40,128,32,120,2];
const vectorTile = Buffer.from([26,area.length,...area]);

function tileAddress(zoom, longitude, latitude) {
  const count = 2 ** zoom;
  const x = Math.floor((longitude + 180) / 360 * count);
  const y = Math.floor((1 - Math.asinh(Math.tan(latitude * Math.PI / 180)) / Math.PI) / 2 * count);
  return cachePath + "/tile/" + [zoom, y, x].join("/") + ".pbf";
}

async function openVectorViewer(page, {brokenReference = false, alternateTemplate = false, wkid = 3857, unavailableTiles, paintedTile, bounds} = {}) {
  const requests = [];
  await page.route(u => ["tiles.example.test","www.arcgis.com","tiles.arcgis.com"].includes(u.hostname), async route => {
    const {pathname,search} = new URL(route.request().url());
    requests.push(pathname + search);
    const service = cachePath;
    if (pathname === service && search === "?f=json") {
      return route.fulfill({json:{copyrightText:"City survey",tiles:["tile/{z}/{y}/{x}.pbf"],
        tileInfo:{rows:512,cols:512,spatialReference:{wkid},origin:{x:-20037508.342789,y:20037508.342789},
          lods:Array.from({length:15},(_,level) => ({level,resolution:78271.516964 / 2 ** level}))}}});
    }
    if (pathname === "/styles/background.json" || pathname === referencePath) {
      const reference = pathname.endsWith("reference.json");
      if (reference && brokenReference) return route.fulfill({status:404,body:""});
      return route.fulfill({json:{version:8,sources:{survey:{type:"vector",url:vectorCache,tiles:[vectorCache + (reference && alternateTemplate ? "/archive/" : "/tile/") + "{z}/{y}/{x}.pbf"],bounds,attribution:reference ? "City labels" : "City base"}},
        layers:[{id:"area",type:"fill",source:"survey","source-layer":"area",paint:{"fill-color":reference ? "#0000ff" : "#ff0000"}}]}});
    }
    const tile = pathname.startsWith(cachePath) && /^\/tile\/(\d+)\/\d+\/\d+\.pbf$/.exec(pathname.slice(cachePath.length));
    if (tile) {
      const zoom = Number(tile[1]);
      const painted = paintedTile?.(pathname) ?? [tileAddress(zoom,30.5,30.5),tileAddress(zoom,100,40)].includes(pathname);
      if (unavailableTiles?.(pathname,zoom) ?? !painted) return route.fulfill({status:404,body:""});
      return route.fulfill({contentType:"application/vnd.mapbox-vector-tile",body:painted ? vectorTile : Buffer.alloc(0)});
    }
    return route.fulfill({status:404,body:""});
  });
  await observeLeafletMap(page);
  await page.exposeFunction("readSyntheticPage", () => ({objectIdFieldName:"OID",
    features:[{attributes:{OID:7,NAME:"Site"},geometry:{x:100,y:40}}]}));
  await page.goto(url + "/vector.html");
  await page.locator('#map[aria-busy="false"]').waitFor();
  return requests;
}

for (const [profile,options] of [["desktop",{viewport:{width:1200,height:800}}],["touch",devices["Pixel 7"]]]) {
  test("point labels follow authored scale and layer visibility on " + profile, async () => {
    const page = await browser.newPage(options);
    try {
      await syntheticTileServices(page,{path:"/labels.html",readFeatures:() => ({objectIdFieldName:"OID",
        features:[{attributes:{OID:7,NAME:"<b>Field site</b>"},geometry:{x:30.5,y:30.5}},
          {attributes:{OID:8,NAME:null},geometry:{x:30.51,y:30.52}}]})});
      const label = page.locator(".honua-point-label");
      const marker = page.locator('path[data-object-id="7"]');
      await label.waitFor();
      assert.equal(await label.textContent(),"<b>Field site</b>");
      assert.equal(await label.locator("b").count(),0);
      const style = await label.locator("span").evaluate(el => {
        const css = getComputedStyle(el);
        return [css.color,css.fontSize,css.fontWeight];
      });
      assert.deepEqual(style,["rgb(25, 46, 77)","16px","700"]);
      const box = await label.boundingBox(), point = await marker.boundingBox();
      assert(box.y + box.height <= point.y + 2);
      assert(Math.abs(box.x + box.width / 2 - point.x - point.width / 2) < 2);
      for (const zoom of [9,14,12]) {
        await page.evaluate(zoom => window.qualificationMap.setZoom(zoom,{animate:false}),zoom);
        await label.waitFor({state:zoom === 12 ? "visible" : "detached"});
        assert.equal(await marker.count(),1);
      }
      await page.getByRole("button",{name:"Layers",exact:true}).click();
      const checkbox = page.getByRole("checkbox");
      await checkbox.uncheck();
      await label.waitFor({state:"detached"});
      await checkbox.check();
      await label.waitFor();
      assert.equal(await page.getByRole("alert").textContent(),"");
    } finally { await page.close(); }
  });

  test("saved scale opens at the projected midpoint and Home restores it on " + profile, async () => {
    const page = await browser.newPage(options);
    try {
      await syntheticTileServices(page,{path:"/scale.html", readFeatures:() => ({objectIdFieldName:"OID",
        features:[{attributes:{OID:17,NAME:"Survey site"},geometry:{x:15,y:72.59014795}}]})});
      const marker = page.locator('path[data-object-id="17"]');
      await marker.waitFor();
      const camera = await page.evaluate(() => {
        const map = window.qualificationMap;
        const {lng,lat} = map.getCenter();
        const center = map.latLngToContainerPoint([lat,lng]);
        const east = map.containerPointToLatLng(center.add([100,0]));
        return {lng,lat,degreesPer100px:east.lng-lng};
      });
      assert(Math.abs(camera.lng - 15) < 0.001 && Math.abs(camera.lat - 72.59014795) < 0.001);
      // A 96-dpi CSS inch covers 50,800 projected metres at 1:2,000,000.
      const expected = 100 * (50800 / 96) * 360 / 40075016.68557849;
      assert(Math.abs(camera.degreesPer100px / expected - 1) < 0.01);
      await checkPaintedMarker(page,marker);
      const opening = await readLeafletCamera(page);
      await page.evaluate(() => window.qualificationMap.setView([45,0],4,{animate:false}));
      const home = page.getByRole("button",{name:"Default extent"});
      if (options.hasTouch) await home.tap(); else await home.click();
      assert(cameraErrorPixels(opening,await readLeafletCamera(page)) <= 2);
      await checkPaintedMarker(page,marker);
    } finally { await page.close(); }
  });

  test("ordered popup preserves tables and a rich text link on " + profile, async () => {
    const page = await browser.newPage(options);
    try {
      await syntheticTileServices(page,{path:"/popup.html", readFeatures:() => ({objectIdFieldName:"OID",
        features:[{attributes:{OID:17, NAME:"Survey site"},geometry:{x:30.5,y:30.5}}]})});
      const marker = page.locator('path[data-object-id="17"]');
      if (options.hasTouch) await marker.tap(); else await marker.click();
      const article = page.getByRole("article");
      await article.waitFor();
      assert.deepEqual(await article.evaluate(el => [...el.children].map(node => node.tagName)),["H2","H3","TABLE","DIV","TABLE"]);
      assert.deepEqual(await article.getByRole("rowheader").allTextContents(),["Station name","Identifier"]);
      assert.deepEqual(await article.getByRole("cell").allTextContents(),["Survey site","17"]);
      const link = article.getByRole("link",{name:"Field guide"});
      assert.equal(await link.getAttribute("href"),"https://guide.example.test/stations/");
      assert.equal(await link.getAttribute("target"),"_blank");
      assert.deepEqual((await link.getAttribute("rel")).split(" ").sort(),["nofollow","noopener","noreferrer","ugc"]);
      assert.equal(await link.locator("strong").textContent(),"Field guide");
      assert.equal(await article.locator("p").innerText(),"Field guide & notes");
      assert.equal(await article.locator("p").evaluate(el => getComputedStyle(el).textAlign),"center");
    } finally { await page.close(); }
  });

  test("two vector styles paint a shared tile below and above a clickable feature on " + profile, async () => {
    const page = await browser.newPage(options);
    try {
      const requests = await openVectorViewer(page);
      assert.equal(await page.getByRole("alert").innerText(), "");
      await page.evaluate(() => window.qualificationMap.setView([40,100],8,{animate:false}));
      for (const [dx,expected] of [[18,[127,0,128]],[0,[0,40,228]]]) {
        let rgb;
        for (let i = 0; i < 30; i++) {
          rgb = await paintedCenter(page,dx);
          if (rgb.every((v,c) => Math.abs(v-expected[c]) <= 2)) break;
        }
        assert(rgb.every((v,c) => Math.abs(v-expected[c]) <= 2), JSON.stringify({dx,expected,rgb}));
      }
      const marker = page.locator('path[data-object-id="7"]');
      if (options.hasTouch) await marker.tap(); else await marker.click();
      await page.getByRole("heading",{name:"Site"}).waitFor();
      const credit = await page.locator(".leaflet-control-attribution").innerText();
      for (const label of ["City survey","City base","City labels"]) assert.equal(credit.split(label).length - 1,1,credit);
      for (const path of [cachePath+"?f=json","/styles/background.json",referencePath]) {
        assert.equal(requests.filter(url => url === path).length,1,path);
      }
      // A Leaflet zoom of 8 uses level 7 in this 512-pixel Esri cache.
      assert(requests.includes(tileAddress(7,100,40)));
      assert.equal(await page.getByRole("alert").innerText(), "");
    } finally {
      await page.close();
    }
  });
}

test("unavailable vector tiles produce a visible alert that follows the current view", async () => {
  const page = await browser.newPage();
  try {
    const requests = await openVectorViewer(page, {unavailableTiles:(path,zoom) => path !== tileAddress(zoom,100,40)});
    assert(requests.some(path => path.endsWith(".pbf")));
    const alert = page.getByRole("alert");
    assert.match(await alert.innerText(), /No vector basemap tiles/);
    assert(await alert.isVisible());
    assert.deepEqual(await paintedCenter(page,18), [221,221,221]);
    const original = await page.evaluate(() => {
      const map = window.qualificationMap;
      return {center:map.getCenter(),zoom:map.getZoom()};
    });
    await page.evaluate(() => window.qualificationMap.setView([40,100],8,{animate:false}));
    await page.waitForFunction(() => !document.querySelector("#status").textContent);
    await page.locator('path[data-object-id="7"]').click();
    await page.getByRole("heading",{name:"Site"}).waitFor();
    await page.evaluate(({center,zoom}) => window.qualificationMap.setView(center,zoom,{animate:false}),original);
    await page.waitForFunction(() => document.querySelector("#status").textContent.includes("No vector basemap tiles"));
  } finally {
    await page.close();
  }
});

for (const scenario of ["offscreen polygon", "bounded source"]) {
  test("a blank viewport reports missing vector tiles (" + scenario + ")", async () => {
    const page = await browser.newPage({viewport:{width:1200,height:800}});
    try {
      const offscreen = cachePath+"/tile/8/106/149.pbf";
      const bounded = scenario === "bounded source";
      const requests = await openVectorViewer(page, bounded
        ? {bounds:[30.49,30.49,30.51,30.51],unavailableTiles:() => true}
        : {paintedTile:path => path === offscreen});
      const tiles = new Set(requests.filter(path => path.endsWith(".pbf")));
      if (bounded) assert.deepEqual([...tiles], [tileAddress(8,30.5,30.5)]);
      else assert(tiles.has(offscreen) && tiles.size > 1);
      assert.deepEqual(await paintedCenter(page,18), [221,221,221]);
      assert.match(await page.getByRole("alert").innerText(), /No vector basemap tiles/);
    } finally {
      await page.close();
    }
  });
}

for (const hasTouch of [false, true]) {
  test("a state-plane cache reports its unsupported CRS while markers remain interactive on " + (hasTouch ? "mobile" : "desktop"), async () => {
    const page = await browser.newPage({hasTouch, viewport:hasTouch ? {width:390,height:844} : {width:1200,height:800}});
    try {
      const requests = await openVectorViewer(page, {wkid:2926});
      const alert = page.getByRole("alert");
      assert.match(await alert.innerText(), /tile coordinate system/);
      await page.evaluate(() => window.qualificationMap.setView([40,100],8,{animate:false}));
      const marker = page.locator('path[data-object-id="7"]');
      if (hasTouch) await marker.tap();
      else await marker.click();
      await page.getByRole("heading",{name:"Site"}).waitFor();
      assert.match(await alert.innerText(), /tile coordinate system/);
      assert(!requests.some(path => path.endsWith(".pbf")));
    } finally {
      await page.close();
    }
  });
}

test("a style-only reference with a different tile template cannot paint", async () => {
  const page = await browser.newPage();
  try {
    const requests = await openVectorViewer(page, {alternateTemplate:true});
    assert.match(await page.getByRole("alert").innerText(), /Could not display the referenced basemap/);
    assert.deepEqual(await paintedCenter(page,18), [255,0,0]);
    assert(!requests.some(path => path.includes("/archive/")));
  } finally {
    await page.close();
  }
});

test("an unavailable reference style is visible to the reviewer",async () => {
  const page = await browser.newPage();
  try {
    const requests = await openVectorViewer(page,{brokenReference:true});
    assert.match(await page.getByRole("alert").innerText(),/Could not display the referenced basemap/);
    assert(!requests.some(path => path.includes("root.json")));
    const rgb = await paintedCenter(page,18);
    assert.deepEqual(rgb,[255,0,0]);
  } finally {
    await page.close();
  }
});

test("a missing source basemap leaves a visible alert while feature popups remain usable", async () => {
  const page = await browser.newPage();
  try {
    await page.exposeFunction("readSyntheticPage", () => ({
      objectIdFieldName: "OID",
      features: [{attributes: {OID: 7, NAME: "Site"}, geometry: {x: 30.5, y: 30.5}}],
    }));
    await page.goto(url + "/unsupported.html");
    await page.locator('#map[aria-busy="false"]').waitFor();
    const alert = page.getByRole("alert");
    assert.match(await alert.innerText(), /source basemap/i);
    assert(await alert.isVisible());
    await page.locator('path[data-object-id="7"]').click();
    await page.getByRole("heading", {name: "Site"}).waitFor();
  } finally {
    await page.close();
  }
});

test("a nonstandard cache origin leaves a visible basemap error", async () => {
  const page = await browser.newPage();
  try {
    const {tiles} = await syntheticTileServices(page, {invalidOrigins:["regional","detail","reference"]});
    await page.locator('#map[aria-busy="false"]').waitFor();
    assert.match(await page.getByRole("alert").innerText(), /Could not display the referenced basemap/);
    assert.equal(tiles.size,0);
    await page.locator('path[data-object-id="7"]').waitFor({state: "attached"});
  } finally {
    await page.close();
  }
});

for (const failure of ["basemap", "features"]) {
  test(failure + " failure keeps the map busy until the other referenced service is initialized", async () => {
    const page = await browser.newPage();
    const pending = Promise.withResolvers();
    try {
      await syntheticTileServices(page, {
        invalidOrigins: failure === "basemap" ? ["regional"] : [],
        readFeatures: failure === "features" ? () => { throw Error("Synthetic query failure"); } : undefined,
        beforeMetadata: name => name === "reference" ? pending.promise : undefined,
      });
      const message = failure === "basemap" ? "Could not display the referenced basemap." : "Could not load map features.";
      await page.getByRole("alert").getByText(message).waitFor();
      if (failure === "basemap") await page.locator('path[data-object-id="7"]').waitFor({state:"attached"});
      assert.equal(await page.locator("#map").getAttribute("aria-busy"), "true");
      pending.resolve();
      await page.locator('#map[aria-busy="false"]').waitFor();
      assert.match(await page.locator(".leaflet-control-attribution").innerText(), /reference survey/);
      assert((await page.getByRole("alert").innerText()).includes(message));
    } finally {
      pending.resolve();
      await page.close();
    }
  });
}

test("publisher inspection waits for the visible feature layer while background tiles load", async () => {
  const page = await browser.newPage();
  try {
    const view = await page.evaluateHandle(() => ({stationary:true, updating:true}));
    const layerView = await page.evaluateHandle(() => ({
      visible:true, visibleAtCurrentScale:true, suspended:false, updating:false,
    }));
    await page.waitForFunction(sourceLayerReady, {view, layerView}, {timeout:1500});
    for (const key of ["visible", "visibleAtCurrentScale", "suspended", "updating"]) {
      await layerView.evaluate((layer, key) => { layer[key] = !layer[key]; }, key);
      assert.equal(await page.evaluate(sourceLayerReady, {view, layerView}), false, key);
      await layerView.evaluate((layer, key) => { layer[key] = !layer[key]; }, key);
    }
    await view.evaluate(view => { view.stationary = false; });
    assert.equal(await page.evaluate(sourceLayerReady, {view, layerView}), false);
  } finally {
    await page.close();
  }
});

for (const [profile, options] of [["desktop", {viewport: {width: 1200, height: 800}}], ["touch", devices["Pixel 7"]]]) {
  for (const other of [false,true]) {
    test("categories preserve painted records across pages, legend and default=" + other + " on " + profile, async () => {
      const page = await browser.newPage(options);
      try {
        const kinds = ["open","staffed","closed","unknown",null];
        const records = kinds.map((kind,index) => ({
          attributes:{OID:index + 1,NAME:"Station " + (index+1),KIND:kind},geometry:{x:30.2+0.15*index,y:30.5},
        }));
        const offsets = [];
        await syntheticTileServices(page,{path:other ? "/category-default.html" : "/categories.html",readFeatures:({resultOffset,resultRecordCount}) => {
          offsets.push(resultOffset);
          const end = resultOffset + Math.min(2,resultRecordCount);
          return {objectIdFieldName:"OID",features:records.slice(resultOffset,end),exceededTransferLimit:end < records.length};
        }});
        await page.locator('#map[aria-busy="false"]').waitFor();
        assert.equal(await page.getByRole("alert").innerText(),"");
        assert.deepEqual(offsets,[0,2,4]);
        const markers = page.locator("path[data-object-id]");
        const expected = other ? ["1","2","3","4","5"] : ["1","2","3"];
        assert.deepEqual(await markers.evaluateAll(paths => paths.map(path => path.dataset.objectId)),expected);
        const fills = ["rgb(0, 80, 200)","rgb(0, 80, 200)","rgb(205, 60, 20)","rgb(35, 115, 45)","rgb(35, 115, 45)"];
        for (const [i,id] of expected.entries()) {
          const marker = page.locator('path[data-object-id="'+id+'"]');
          assert.equal(await marker.evaluate(el => getComputedStyle(el).fill),fills[i]);
          await checkPaintedMarker(page,marker);
        }
        await page.getByRole("button",{name:"Layers",exact:true}).click();
        assert.deepEqual(await page.locator("#layers li").allTextContents(),other ? ["Active","Closed","Remaining"] : ["Active","Closed"]);
        assert(await page.locator("#layers").getByText("Sites",{exact:true}).isVisible());
        assert.equal(await page.locator("#layers .point-swatch").nth(1).evaluate(el => getComputedStyle(el).backgroundColor),fills[2]);
        await page.getByRole("checkbox",{name:layerTitle}).uncheck();
        assert.equal(await markers.count(),0);
      } finally { await page.close(); }
    });
  }
  test("raster basemap switches painted layers and credits on " + profile, async () => {
    const page = await browser.newPage(options);
    try {
      const {metadata,tiles} = await syntheticTileServices(page);
      await page.locator('#map[aria-busy="false"]').waitFor();
      for (const [zoom,name,other,expected] of [
        [5,"regional","detail",[127,0,128]], [8,"detail","regional",[0,127,128]], [5,"regional","detail",[127,0,128]],
      ]) {
        await page.evaluate(zoom => { window.qualificationMap.setView([40,100],zoom,{animate:false}); }, zoom);
        const credit = page.locator(".leaflet-control-attribution");
        assert((await credit.innerText()).includes(name+" survey"));
        assert((await credit.innerText()).includes("reference survey"));
        assert(!(await credit.innerText()).includes(other+" survey"));
        const rows = 2 ** zoom;
        const col = Math.floor(280 / 360 * rows);
        const row = Math.floor((1-Math.asinh(Math.tan(40*Math.PI/180))/Math.PI)/2*rows);
        for (const layer of [name,"reference"]) {
          await page.locator('img.leaflet-tile-loaded[src$="/'+layer+'/MapServer/tile/'+zoom+'/'+row+'/'+col+'"]').waitFor();
          assert(tiles.has([layer,zoom,row,col].join("/")));
        }
        // Leaflet fades newly loaded tiles into the view.
        let rgb;
        for (let attempt = 0; attempt < 30; attempt++) {
          rgb = await paintedCenter(page, 18);
          if (rgb.every((v,i) => Math.abs(v-expected[i]) <= 2)) break;
        }
        assert(rgb.every((v,i) => Math.abs(v-expected[i]) <= 2), JSON.stringify({zoom,rgb,expected}));
        const markerRgb = await paintedCenter(page);
        assert(markerRgb.every((value, i) => Math.abs(value - [0, 40, 228][i]) <= 2),
          "Reference tile must paint over the marker: " + JSON.stringify(markerRgb));
      }
      const marker = page.locator('path[data-object-id="7"]');
      if (options.hasTouch) await marker.tap();
      else await marker.click();
      await page.getByRole("heading", {name: "Site"}).waitFor();
      assert.deepEqual(metadata.sort(), ["detail","reference","regional"]);
      assert.equal(await page.getByRole("alert").innerText(), "");
    } finally {
      await page.close();
    }
  });
  test("converted viewer preserves disjoint home and layer views on " + profile, async () => {
    const page = await browser.newPage(options);
    const response = Promise.withResolvers();
    const activate = (control) => options.hasTouch ? control.tap() : control.click();
    try {
      await page.exposeFunction("readSyntheticPage", () => response.promise);
      await observeLeafletMap(page);
      await page.goto(url);
      const reveal = page.getByRole("button", {name: "Zoom to show " + layerTitle});
      await reveal.waitFor();
      assert.equal(await page.locator("#map").getAttribute("aria-busy"), "true");
      response.resolve({objectIdFieldName: "OID", features: [{attributes: {OID: 7, NAME: "Site"}, geometry: {x: 0.35, y: -0.25}}]});
      await page.locator('#map[aria-busy="false"]').waitFor();
      const marker = page.locator('path[data-object-id="7"]');
      await marker.waitFor({state: "attached"});
      assert.equal(await marker.evaluate(markerAtScreenPosition), false);
      const expected = profile === "desktop" ? {center: [62, 70], zoom: 6.25, chrome: 62} : {center: [69, 78], zoom: 3, chrome: 52};
      const initial = await page.evaluate(center => {
        const map = window.qualificationMap;
        return {
          centerError: map.project(map.getCenter()).distanceTo(map.project(center)),
          zoom: map.getZoom(), chrome: innerHeight - map.getSize().y,
        };
      }, expected.center);
      assert(initial.centerError <= 1);
      assert.equal(initial.zoom, expected.zoom);
      assert.equal(initial.chrome, expected.chrome);
      const opening = await readLeafletCamera(page);
      assert.equal(cameraErrorPixels(opening, await readLeafletCamera(page)), 0);
      const layers = page.getByRole("button", {name: "Layers", exact: true});
      await activate(layers);
      await page.getByRole("checkbox", {name: layerTitle}).waitFor();
      assert.equal((await readLeafletCamera(page)).height, opening.height);
      assert(cameraErrorPixels(opening, await readLeafletCamera(page)) <= 2);
      await activate(layers);
      assert.equal(await layers.getAttribute("aria-expanded"), "false");
      await page.evaluate(() => window.qualificationMap.panBy([40, 0], {animate: false}));
      assert.equal(await marker.evaluate(markerAtScreenPosition), false);
      assert(Math.abs(cameraErrorPixels(opening, await readLeafletCamera(page)) - 40) < 1);
      await page.evaluate(() => window.qualificationMap.panBy([-40, 0], {animate: false}));
      await page.evaluate(() => window.qualificationMap.zoomIn(1, {animate: false}));
      assert.equal(await marker.evaluate(markerAtScreenPosition), false);
      assert(cameraErrorPixels(opening, await readLeafletCamera(page)) > 2);
      await page.evaluate(() => window.qualificationMap.zoomOut(1, {animate: false}));
      assert(cameraErrorPixels(opening, await readLeafletCamera(page)) <= 2);
      const viewport = await page.evaluate(() => {
        const map = window.qualificationMap, container = map.getContainer();
        const {x, y} = map.getSize();
        const originalStyle = container.style.cssText;
        container.style.width = x / 2 + "px";
        container.style.height = y / 2 + "px";
        map.invalidateSize({animate: false});
        map.zoomOut(1, {animate: false});
        return originalStyle;
      });
      assert(cameraErrorPixels(opening, await readLeafletCamera(page)) > 2);
      await page.evaluate(style => {
        const map = window.qualificationMap;
        map.getContainer().style.cssText = style;
        map.invalidateSize({animate: false});
        map.zoomIn(1, {animate: false});
      }, viewport);
      assert(cameraErrorPixels(opening, await readLeafletCamera(page)) <= 2);
      await activate(reveal);
      const offset = await marker.evaluate(element => {
        const map = window.qualificationMap;
        const area = map.getContainer().getBoundingClientRect();
        const marker = element.getBoundingClientRect();
        return {zoom: map.getZoom(), x: marker.x + marker.width / 2 - area.x - area.width / 2,
          y: marker.y + marker.height / 2 - area.y - area.height / 2};
      });
      assert(Number.isInteger(offset.zoom));
      const scale = 256 * 2 ** offset.zoom;
      assert(Math.abs(offset.x - scale * 0.35 / 360) <= 2);
      assert(Math.abs(offset.y + scale * Math.asinh(Math.tan(-0.25 * Math.PI / 180)) / (2 * Math.PI)) <= 2);
      await checkPaintedMarker(page, marker);
      await activate(marker);
      await page.getByRole("heading", {name: "Site"}).waitFor();
      await activate(page.locator(".leaflet-popup-close-button"));
      await activate(page.getByRole("button", {name: "Default extent"}));
      await page.waitForFunction(zoom => window.qualificationMap.getZoom() === zoom && !document.querySelector("#map").classList.contains("leaflet-zoom-anim"), expected.zoom, {timeout: 5000});
      const restored = await readLeafletCamera(page);
      assert(cameraErrorPixels(opening, restored) <= 2, JSON.stringify({opening, restored}));
      assert.equal(await marker.evaluate(markerAtScreenPosition), false);
    } finally {
      response.resolve({features: []});
      await page.close();
    }
  });
}
