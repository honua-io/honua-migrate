const assert = require("node:assert/strict");

async function measurePaint(page, images, boxes) {
  return page.evaluate(async ({images, boxes}) => {
    const contexts = await Promise.all(images.map(async png => {
      const img = new Image();
      img.src = "data:image/png;base64," + png;
      await img.decode();
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height;
      const context = canvas.getContext("2d", {willReadFrequently:true});
      context.drawImage(img, 0, 0);
      return context;
    }));
    const {width, height} = contexts[0].canvas;
    if (!contexts.every(ctx => ctx.canvas.width === width && ctx.canvas.height === height)) {
      throw new Error("Screenshots must have matching dimensions");
    }
    const regions = boxes ?? [{left:0, top:0, right:width, bottom:height}];
    const distance = (a,b,i) => Math.max(Math.abs(a[i]-b[i]), Math.abs(a[i+1]-b[i+1]), Math.abs(a[i+2]-b[i+2]));
    return regions.map(({left,top,right,bottom}) => {
      if (left < 0 || top < 0 || right > width || bottom > height || right <= left || bottom <= top) return null;
      const [a,b,c] = contexts.map(ctx => ctx.getImageData(left, top, right-left, bottom-top).data);
      let painted = 0;
      for (let i = 0; i < a.length; i += 4) {
        if (distance(a,b,i) > 24 && distance(c,b,i) > 24 && distance(a,c,i) <= 12) painted++;
      }
      return painted / (a.length / 4);
    });
  }, {images, boxes});
}

async function visiblePaintFraction(page, region, paintSource) {
  const capture = async () => (await region.screenshot({ animations: "disabled", scale: "css" })).toString("base64");
  const shown = await capture();
  const restore = await paintSource.evaluateHandle(element => {
    const hadStyle = element.hasAttribute("style");
    const value = element.style.getPropertyValue("opacity");
    const priority = element.style.getPropertyPriority("opacity");
    element.style.setProperty("opacity", "0", "important");
    return () => {
      if (value) element.style.setProperty("opacity", value, priority);
      else element.style.removeProperty("opacity");
      if (!hadStyle && !element.style.length) element.removeAttribute("style");
    };
  });
  let hidden;
  try {
    hidden = await capture();
  } finally {
    await restore.evaluate(restoreOpacity => restoreOpacity());
    await restore.dispose();
  }
  const restored = await capture();
  const [fraction] = await measurePaint(page, [shown, hidden, restored]);
  return fraction;
}

async function checkPaintedMarker(page, marker, paintSource = marker) {
  const fraction = await visiblePaintFraction(page, marker, paintSource);
  assert(fraction >= 0.15, "The layer must visibly paint the sampled marker");
}

// A screenshot covers every disjoint marker in a group. Mask competing markers in
// the other groups so even two features at identical coordinates must each paint.
async function checkPaintedMarkers(page, paths, visibleIndices, observe = () => {}) {
  const boxes = await paths.evaluateAll(nodes => nodes.map(node => {
    const {left, top, right, bottom} = node.getBoundingClientRect();
    return {left:Math.max(0, Math.floor(left)), top:Math.max(0, Math.floor(top)),
      right:Math.min(innerWidth, Math.ceil(right)), bottom:Math.min(innerHeight, Math.ceil(bottom))};
  }));
  assert(boxes.length > 0);
  const groups = [];
  for (const index of visibleIndices) {
    const box = boxes[index];
    let group = groups.find(group => group.every(other =>
      box.right + 2 < other.left || other.right + 2 < box.left ||
      box.bottom + 2 < other.top || other.bottom + 2 < box.top));
    if (!group) { group = []; groups.push(group); }
    group.push({...box, index});
  }
  await paths.evaluateAll((nodes, groups) => {
    nodes.forEach(node => node.setAttribute("data-proof-group", "outside"));
    for (const [i, group] of groups.entries()) {
      for (const {index} of group) nodes[index].setAttribute("data-proof-group", String(i));
    }
  }, groups);
  const capture = async () => (await page.screenshot({scale:"css", animations:"disabled"})).toString("base64");
  try {
    for (const [i, group] of groups.entries()) {
      const isolated = await page.addStyleTag({content:
        '[data-proof-group]:not([data-proof-group="' + i + '"]) {opacity:0 !important}'});
      try {
        const before = await capture();
        const mask = await page.addStyleTag({content:"[data-proof-group] {opacity:0 !important}"});
        let hidden;
        try { hidden = await capture(); } finally { await mask.evaluate(el => el.remove()); }
        const restored = await capture();
        const fractions = await measurePaint(page, [before, hidden, restored], group);
        const failed = group.filter((_, i) => !(fractions[i] >= 0.15));
        if (failed.length) {
          const coverage = await page.evaluate(boxes => {
            const counts = {controls:0, leafletControls:0, credit:0, status:0, map:0, other:0};
            for (const {left, top, right, bottom} of boxes) {
              const topElement = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
              const key = ["controls","credit","status"].find(id => topElement?.closest("#" + id));
              if (key) counts[key]++;
              else if (topElement?.closest(".leaflet-control")) counts.leafletControls++;
              else if (topElement?.closest("#map")) counts.map++;
              else counts.other++;
            }
            return counts;
          }, failed);
          observe({failed:failed.length, sampled:group.length, invalidRegions:fractions.filter(f => f === null).length,
            lowestPercent:Math.floor(Math.min(...fractions) * 100), coverage});
          assert.fail("Every publisher marker must visibly paint its projected location");
        }
      } finally { await isolated.evaluate(el => el.remove()); }
    }
  } finally {
    await paths.evaluateAll(nodes => nodes.forEach(node => node.removeAttribute("data-proof-group")));
  }
}

module.exports = { checkPaintedMarker, checkPaintedMarkers, visiblePaintFraction };
