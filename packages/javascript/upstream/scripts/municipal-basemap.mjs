// Only publisher-declared basemap resources may leave the native browser probe.
export function vectorBasemapReads(layers, publisher) {
  const services = new Set(layers.map(({url}) => url).filter(Boolean));
  const styles = new Map(layers.map(({url, styleUrl}) => [styleUrl, url]));
  const sprites = new Set(), fonts = new Set();
  const styleLayers = new Map();
  return {
    styleLayers,
    classify(request, method) {
      if (method !== "GET" || request.protocol !== "https:" || request.username || request.password || request.hash) return;
      const path = request.origin + request.pathname;
      if (services.has(path) && request.search === "?f=json") return "service";
      if (request.search) return;
      if (styles.has(path)) return "style";
      if (sprites.has(path)) return "sprite";
      const tile = /^(.*)\/tile\/\d+\/\d+\/\d+\.pbf$/.exec(path);
      if (tile && services.has(tile[1])) return "tile";
      const glyph = /^(.*\/)([^/]+)\/\d+-\d+\.pbf$/.exec(path);
      if (glyph && fonts.has(glyph[1]) && /^[\w ,.\-]+$/.test(decodeURIComponent(glyph[2]))) return "glyph";
    },
    addStyle(styleUrl, style) {
      if (!styles.has(styleUrl)) throw Error("Unknown basemap style");
      const sources = Object.values(style.sources);
      if (sources.length !== 1 || sources[0].type !== "vector") throw Error("Unexpected basemap source");
      const source = new URL(sources[0].url, styleUrl);
      const service = source.href.replace(/\/$/,"");
      const expected = styles.get(styleUrl);
      if (expected ? expected !== service : source.origin !== "https://tiles.arcgis.com" ||
          !source.pathname.startsWith("/tiles/" + publisher + "/arcgis/rest/services/") ||
          !/^\/tiles\/[a-z0-9]+\/arcgis\/rest\/services\/[a-z0-9_-]+\/VectorTileServer$/i.test(source.pathname) ||
          source.username || source.password || source.search || source.hash) throw Error("Unexpected basemap service");
      services.add(service);
      styleLayers.set(styleUrl, style.layers.map(layer => layer.id));
      const asset = value => {
        const u = new URL(value, styleUrl);
        if (![new URL(service).origin, new URL(styleUrl).origin].includes(u.origin) ||
            u.username || u.password || u.search || u.hash) throw Error("Unexpected basemap resource");
        return u.href;
      };
      if (style.sprite) {
        const prefix = asset(style.sprite);
        for (const suffix of [".json", ".png", "@2x.json", "@2x.png"]) sprites.add(prefix + suffix);
      }
      if (style.glyphs) {
        const template = asset(style.glyphs);
        const match = /^(.*\/)%7Bfontstack%7D\/%7Brange%7D\.pbf$/i.exec(template);
        if (!match) throw Error("Unexpected basemap glyph template");
        fonts.add(match[1]);
      }
    },
  };
}
