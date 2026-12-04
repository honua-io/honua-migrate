interface OpeningView {
  center: [number, number];
  zoom: number;
  viewportWidth: number;
  chromeHeight: number;
}

export interface ViewerObservation {
  url: string;
  views: OpeningView[];
}

interface SourceMap {
  ready: boolean;
  stationary: boolean;
  updating: boolean;
  width: number;
  height: number;
  resolution: number;
  rotation: number;
  spatialReference: { wkid: number };
  map: { layers: { length: number; getItemAt(index: number): { loaded: boolean; url: string; layerId: number } } };
  toMap(point: { x: number; y: number }): { longitude: number; latitude: number };
}

export async function observeViewerCamera(viewer: { url: string; layer: string }): Promise<ViewerObservation> {
  const { chromium, devices } = await import("playwright-core");
  const browser = await chromium.launch();
  try {
    const views: OpeningView[] = [];
    for (const options of [{ viewport: { width: 1200, height: 800 } }, devices["Pixel 7"]]) {
      const page = await browser.newPage({ ...options, serviceWorkers: "block" });
      try {
        await page.goto(viewer.url, { waitUntil: "domcontentloaded" });
        const handle = await page.waitForFunction(
          () => {
            const element = document.querySelector<HTMLElement & { view?: SourceMap }>("arcgis-map");
            const view = element?.view;
            return view?.ready &&
              view.stationary &&
              !view.updating &&
              view.map.layers.length === 1 &&
              view.map.layers.getItemAt(0).loaded
              ? view
              : undefined;
          },
          undefined,
          { timeout: 60000 },
        );
        const opening = await handle.evaluate((view, expectedLayer) => {
          if (!view) return;
          const source = view.map.layers.getItemAt(0);
          const layerUrl = source.url.replace(/\/$/, "") + "/" + source.layerId;
          if (
            layerUrl !== expectedLayer ||
            view.rotation !== 0 ||
            ![3857, 102100, 102113].includes(view.spatialReference.wkid) ||
            view.width !== innerWidth ||
            view.height <= 0 ||
            view.height > innerHeight
          )
            return;
          const center = view.toMap({ x: view.width / 2, y: view.height / 2 });
          const zoom = Math.log2((2 * Math.PI * 6378137) / (256 * view.resolution));
          if (
            !Number.isFinite(zoom) ||
            zoom < -1e-7 ||
            zoom > 22.0000001 ||
            !Number.isFinite(center.latitude) ||
            Math.abs(center.latitude) > 85.051129 ||
            !Number.isFinite(center.longitude)
          )
            return;
          return {
            center: [center.latitude, center.longitude] as [number, number],
            zoom: Math.abs(zoom - Math.round(zoom)) < 1e-7 ? Math.round(zoom) : zoom,
            viewportWidth: innerWidth,
            chromeHeight: innerHeight - view.height,
          };
        }, viewer.layer);
        if (!opening || opening.viewportWidth !== options.viewport!.width) throw new Error("Unsupported source view");
        views.push(opening);
      } finally {
        await page.close();
      }
    }
    return { url: viewer.url, views };
  } finally {
    await browser.close();
  }
}
