import assert from "node:assert/strict";
import { townCheckpoints } from "./real-app-evidence.mjs";

async function rows(locator) {
  await locator.first().waitFor();
  return locator.evaluateAll(items => items.map(e => [e.label, e.description]));
}

async function finder(page, { boundary = false } = {}) {
  const items = page.locator(".result-panel");
  const venues = await rows(items);
  assert(venues.every(([name]) => name));
  const first = items.first();
  const venue = venues[0][0];
  const cluster = await first.evaluate(e => e.metadata);
  const search = page.getByPlaceholder(/Filter .*results/);
  await search.fill(venue);
  await first.click();
  const panel = page.locator("#detail-panel");
  await panel.waitFor();
  assert.equal(await panel.evaluate(e => e.heading), venue);
  const sports = await panel.evaluate(e => e.description);
  assert(sports && cluster);
  const details = await panel.locator("calcite-chip").allTextContents();
  assert(details.some(t => t.trim() === cluster));
  if (!boundary) assert(details.some(t => /^Lat:/.test(t.trim())) && details.some(t => /^Lon:/.test(t.trim())));
  await panel.getByRole("button", { name: /back/i }).click();
  await search.fill("__honua_no_such_venue__");
  await first.waitFor({ state: "hidden" });
  return { venue, sports, cluster, venues, details };
}

async function dashboard(page) {
  const metrics = page.locator(".metric-value");
  await page.waitForFunction(() => Number(document.querySelector(".metric-value")?.textContent.replaceAll(",", "")) > 0);
  const all = await metrics.allTextContents();
  assert.equal(all.length, 3);
  await page.locator(".charts-row").locator("canvas, svg").first().waitFor();
  const radio = name => page.locator("calcite-label").filter({ hasText: name }).locator("calcite-radio-button");
  await radio(/^\s*Solar\s*$/).click();
  await page.waitForFunction(expected => {
    const n = Number(document.querySelector(".metric-value")?.textContent.replaceAll(",", ""));
    return n > 0 && n < Number(expected.replaceAll(",", ""));
  }, all[0]);
  const solar = await metrics.allTextContents();
  await radio(/^\s*All\s*$/).click();
  await page.waitForFunction(expected => document.querySelector(".metric-value")?.textContent === expected, all[0]);
  const restored = await metrics.allTextContents();
  assert.deepEqual(restored, all);
  const toggle = label => page.locator("calcite-label").filter({ hasText: label }).locator("calcite-checkbox");
  const charts = page.locator(".charts-row");
  await toggle(/show pie chart/i).click();
  await charts.locator("arcgis-chart").waitFor({ state: "detached" });
  await toggle(/show box plot/i).click();
  await charts.locator("canvas, svg").first().waitFor();
  return { all, solar, restored };
}

// Sample the map interior, away from the controls, so the control's own focus
// or selection styling cannot satisfy a rendering check.
const mapImage = page => page.screenshot({ clip: { x: 400, y: 200, width: 580, height: 420 } });

async function assertMapChanged(page, before) {
  const until = Date.now() + 12000;
  while (Date.now() < until) {
    if (!before.equals(await mapImage(page))) return;
    await page.waitForTimeout(250);
  }
  assert.fail("Map interior did not redraw after the interaction");
}

async function interactive(page) {
  const items = page.locator("#trail-list calcite-list-item");
  await page.waitForFunction(() => !document.querySelector("#controls-panel")?.hasAttribute("loading") &&
    document.querySelector("#trail-list calcite-list-item")?.selected);
  const selected = () => items.evaluateAll(list => list.filter(e => e.selected).map(e => e.label));
  const before = await selected();
  const view = await mapImage(page);
  await items.first().click();
  await page.waitForFunction(() => !document.querySelector("#trail-list calcite-list-item").selected);
  const after = await selected();
  assert.equal(after.length, before.length - 1);
  await assertMapChanged(page, view);
  const filtered = await mapImage(page);
  await page.locator("#panoramic-switch").click();
  await page.waitForFunction(() => document.querySelector("#panoramic-switch").checked);
  await assertMapChanged(page, filtered);
  return { before, after, panoramic: true };
}

async function pagedQuery(page) {
  const items = page.locator("#incomeList calcite-list-item");
  const first = await rows(items);
  assert.equal(first.length, 20);
  await page.locator("#tablePager").getByRole("button", { name: /next/i }).click();
  await page.waitForFunction(label => document.querySelector("#incomeList calcite-list-item")?.label !== label, first[0][0]);
  const second = await rows(items);
  assert.equal(second.length, 20);
  assert(first.every(([name, income]) => name && /\d/.test(income)));
  const total = Number(await page.locator("#tablePager").getAttribute("total-items"));
  assert(total >= first.length + second.length);
  const incomes = [...first, ...second].map(([, text]) => Number(text.replace("median income: ", "")));
  assert(incomes.every((n, i) => Number.isFinite(n) && (!i || n <= incomes[i - 1])));
  return { total, first, second };
}

// Locate the feature in the original app. Replay the same screen coordinates in the migration.
async function clickFeature(page, interaction) {
  if (!interaction.point) {
    await page.waitForFunction(() => {
      const view = document.querySelector("arcgis-map")?.view;
      return view?.ready && !view.updating && view.map.layers.length > 0;
    });
    interaction.point = await page.locator("arcgis-map").evaluate(async el => {
      const view = el.view;
      const layer = view.map.layers.at(0);
      await layer.load();
      await view.whenLayerView(layer);
      const query = layer.createQuery();
      query.geometry = view.extent;
      query.outSpatialReference = view.spatialReference;
      query.returnGeometry = true;
      query.num = 128;
      query.orderByFields = [layer.objectIdField + " ASC"];
      const { features } = await layer.queryFeatures(query);
      const rect = el.getBoundingClientRect();
      for (const { geometry } of features) {
        const point = geometry?.type === "polyline"
          ? geometry.getPoint(0, Math.floor(geometry.paths[0].length / 2))
          : geometry?.centroid || geometry?.extent?.center;
        if (!point) continue;
        const pos = view.toScreen(point);
        if (!pos || pos.x < 30 || pos.y < 30 || pos.x >= view.width - 30 || pos.y >= view.height - 30) continue;
        const hit = await view.hitTest(pos, { include: [layer] });
        if (hit.results.some(r => r.graphic?.layer === layer)) {
          return { x: Math.round(pos.x + rect.left), y: Math.round(pos.y + rect.top) };
        }
      }
    });
  }
  assert(interaction.point, "No clickable feature in the original viewport");
  await page.mouse.click(interaction.point.x, interaction.point.y);
}

async function related(page, interaction) {
  await clickFeature(page, interaction);
  const cells = page.locator("#block calcite-table-cell");
  await cells.first().waitFor();
  const headers = await page.locator("#block calcite-table-header").evaluateAll(items => items.map(e => e.heading));
  const name = headers.indexOf("NAME"), population = headers.indexOf("SUM_POPULATION");
  assert(name >= 0 && population >= 0);
  const records = await page.locator("#block calcite-table-row:not([slot])").evaluateAll((rows, columns) =>
    rows.map(row => columns.map(i => row.children[i].textContent)), [name, population]);
  assert(records.length > 0 && records.every(([city, pop]) => city && Number.isFinite(Number(pop))));
  await page.locator("#clear-button").click();
  await cells.first().waitFor({ state: "detached" });
  return { records };
}

async function popup(page, interaction) {
  await clickFeature(page, interaction);
  await page.getByText("Trail run", { exact: true }).first().waitFor();
  let action = page.getByRole("button", { name: /Measure Length/i });
  if (!(await action.isVisible())) {
    const menu = page.getByRole("button", { name: /actions|menu/i });
    if (await menu.first().isVisible()) await menu.first().click();
    action = page.getByText("Measure Length", { exact: true }).or(action).first();
  }
  await action.click();
  const result = page.getByText(/Distance:\s*\d+\.\d+ miles/i).first();
  await result.waitFor();
  const distance = await result.textContent();
  assert(Number(distance.match(/\d+\.\d+/)[0]) > 0);
  return { distance };
}

async function sizeSlider(page) {
  await page.waitForFunction(() => document.querySelector("#title")?.textContent.trim());
  const thumb = page.locator("#containerDiv").getByRole("slider").first();
  const value = () => thumb.evaluate(el => el.getAttribute("aria-valuenow") ?? el.value);
  const before = await value();
  assert(before != null && Number.isFinite(Number(before)));
  await thumb.focus();
  const map = await mapImage(page);
  for (let i = 0; i < 8; i++) await thumb.press("ArrowRight");
  const after = await value();
  assert.notEqual(after, before);
  await assertMapChanged(page, map);
  return { title: await page.locator("#title").textContent(), before, after };
}

async function imagery(page, interaction) {
  const slider = page.locator("calcite-slider");
  const label = () => slider.evaluate(el => el.labelText);
  await page.waitForFunction(() => document.querySelector("calcite-slider")?.labelText?.includes("37 °C"));
  const initial = await label();
  await page.getByRole("button", { name: /close/i }).first().click();
  if (!interaction.point) {
    const map = page.locator("arcgis-map");
    const box = await map.boundingBox();
    interaction.point = { x: Math.floor(box.x + box.width / 2), y: Math.floor(box.y + box.height / 2) };
    interaction.lonLat = await map.evaluate((el, click) => {
      const rect = el.getBoundingClientRect();
      const point = el.view.toMap({ x: click.x - rect.left, y: click.y - rect.top });
      return [point.longitude, point.latitude];
    }, interaction.point);
    assert(interaction.lonLat.every(Number.isFinite));
  }
  await page.mouse.click(interaction.point.x, interaction.point.y);
  const readout = page.getByText(/^-?\d+(?:\.\d+)?\s*° Celsius$/).first();
  await readout.waitFor();
  const temperature = Number.parseFloat(await readout.textContent());
  assert(Number.isFinite(temperature) && temperature >= -3 && temperature <= 37);
  await page.getByRole("button", { name: /close/i }).first().click();
  const before = await mapImage(page);
  const low = slider.getByRole("slider").first();
  await low.focus();
  for (let i = 0; i < 32; i++) await low.press("ArrowRight");
  const filtered = await label();
  assert.notEqual(initial, filtered);
  await assertMapChanged(page, before);
  return { temperature, initial, filtered };
}

async function cityCount(page) {
  await page.waitForFunction(() => /^\d+$/.test(document.querySelector("output")?.textContent || ""));
  const count = Number(await page.locator("output").textContent());
  assert.equal(count, 1);
  return { count };
}

async function cityFilter(page) {
  const { count } = await cityCount(page);
  const counts = [];
  for (const [predicate, expected] of [["1=0", 0], ["1=1", count]]) {
    await page.locator("select").selectOption(predicate);
    await page.waitForFunction(n => document.querySelector("output")?.textContent === String(n), expected);
    counts.push(Number(await page.locator("output").textContent()));
  }
  return { count, counts };
}

async function heritageChart(page) {
  await page.waitForFunction(() => window.chart?.data.datasets[0].data.length > 1 &&
    !window.treesFeatureLayer?._activeRequests);
  const dataset = () => page.evaluate(() => chart.data.datasets[0].data
    .map(d => [Number(d.featureId), d.x, d.y]).sort((a, b) => a[0] - b[0]));
  const initial = await dataset();
  const point = await page.evaluate(() => {
    const rect = chart.canvas.getBoundingClientRect();
    const points = chart.getDatasetMeta(0).data.map((e, i) => ({
      ...e.getCenterPoint(), id: Number(chart.data.datasets[0].data[i].featureId)
    })).sort((a, b) => a.id - b.id);
    const area = chart.chartArea;
    for (const p of points) {
      if (!Number.isFinite(p.x) || !Number.isFinite(p.y) || !Number.isSafeInteger(p.id)) continue;
      if (p.x < area.left + 4 || p.x > area.right - 4 || p.y < area.top + 4 || p.y > area.bottom - 4) continue;
      if (points.some(q => q !== p && Math.hypot(q.x - p.x, q.y - p.y) < 9)) continue;
      return { id: p.id, x: rect.left + p.x, y: rect.top + p.y };
    }
  });
  assert(point, "Expected a distinct visible scatter point");
  await page.mouse.move(point.x, point.y);
  await page.waitForFunction(id => {
    const layers = [];
    map.eachLayer(e => { if (e.feature && e._icon) layers.push(e); });
    const selected = layers.find(e => Number(e.feature.id) === id);
    return selected?.options.zIndexOffset === 10000 && Number(selected._icon.style.opacity || 1) === 1 &&
      layers.some(e => Number(e._icon.style.opacity) === 0.1);
  }, point.id);
  const chartBox = await page.locator("#chartCanvas").boundingBox();
  await page.mouse.move(chartBox.x + 1, chartBox.y + 1);
  await page.waitForFunction(() => {
    const layers = [];
    map.eachLayer(e => { if (e.feature && e._icon) layers.push(e); });
    return layers.length > 1 && layers.every(e => Number(e._icon.style.opacity || 1) === 1 && !e.options.zIndexOffset);
  });
  return { initial, highlighted: point.id };
}

async function townsPan(page, _interaction, deliveredReadCount) {
  await page.waitForFunction(() => window.map?._loaded);
  const checkpoints = [];
  // A buffered load can be triggered partway through the keyboard pan and still cover its end.
  const camera = await page.evaluateHandle(() => {
    const buffered = [];
    function record() {
      const area = window.map.getBounds().pad(0.5);
      const bounds = [area.getWest(), area.getSouth(), area.getEast(), area.getNorth()];
      if (!bounds.every((v, i) => v === buffered.at(-1)?.[i])) buffered.push(bounds);
    }
    record();
    window.map.on("move moveend", record);
    return { take: () => buffered.splice(0), stop: () => window.map.off("move moveend", record) };
  });
  const settle = async () => {
    let last, since;
    for (let i = 0; i < 100; i++) {
      const snapshot = await page.evaluate(() => {
        const ids = new Set();
        const area = window.map.getBounds();
        window.map.eachLayer(layer => {
          if (!(layer instanceof L.Polygon) || !layer.getElement()?.getAttribute("d") ||
              !layer.getBounds().intersects(area)) return;
          const id = Object.entries(layer.feature?.properties || {}).find(([k]) => k.toUpperCase() === "GEOID10")?.[1];
          if (id != null) ids.add(String(id));
        });
        return { ids: [...ids].sort(), viewport: [area.getWest(), area.getSouth(), area.getEast(), area.getNorth()] };
      });
      const value = JSON.stringify(snapshot);
      if (snapshot.ids.length && value === last) {
        const readEnd = deliveredReadCount?.();
        if (Date.now() - since >= 1600 && (!deliveredReadCount || readEnd > (checkpoints.at(-1)?.readEnd ?? 0))) {
          const buffered = await camera.evaluate(tracker => tracker.take());
          checkpoints.push({ readEnd, buffered, viewport: snapshot.viewport });
          return snapshot.ids;
        }
      } else {
        since = Date.now();
        last = value;
      }
      await page.waitForTimeout(200);
    }
    assert.fail("Town polygons did not settle");
  };
  const map = page.locator("#map");
  async function pan(key) {
    for (let i = 0; i < 12; i++) {
      await map.press(key);
      await page.waitForTimeout(300);
    }
    return settle();
  }
  try {
    const initial = await settle();
    await map.focus();
    const east = await pan("ArrowRight");
    assert.notDeepEqual(east, initial);
    const restored = await pan("ArrowLeft");
    assert.deepEqual(restored, initial);
    return { initial, east, restored, [townCheckpoints]: checkpoints };
  } finally {
    await camera.evaluate(tracker => { tracker.stop(); });
    await camera.dispose();
  }
}

export const scenarios = { "towns-pan": townsPan, "heritage-chart": heritageChart, finder, "finder-boundary": page => finder(page, { boundary: true }), "city-count": cityCount, "city-filter": cityFilter, dashboard, "interactive-filter": interactive,
  "featurelayer-query": pagedQuery, "query-related-features": related,
  "layers-imagery-pixelvalues": imagery, "popup-actions": popup, "visualization-sm-size": sizeSlider };
