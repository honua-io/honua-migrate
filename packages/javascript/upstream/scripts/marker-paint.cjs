const assert = require("node:assert/strict");

async function checkPaintedMarker(page, marker, paintSource = marker) {
  const capture = async () => (await marker.screenshot({ animations: "disabled" })).toString("base64");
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
  const paintedFraction = await page.evaluate(async (screenshots) => {
    const [before, withoutLayer, after] = await Promise.all(screenshots.map(async (png) => {
      const img = new Image();
      img.src = "data:image/png;base64," + png;
      await img.decode();
      const canvas = document.createElement("canvas");
      canvas.width = img.width;
      canvas.height = img.height;
      const context = canvas.getContext("2d");
      context.drawImage(img, 0, 0);
      return context.getImageData(0, 0, img.width, img.height).data;
    }));
    if (before.length !== withoutLayer.length || before.length !== after.length) return 0;
    function distance(a, b, i) {
      return Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2]));
    }
    let painted = 0;
    for (let i = 0; i < before.length; i += 4) {
      // A marker changes the same pixels twice. Allow small rasterization differences.
      if (distance(before, withoutLayer, i) > 24 && distance(after, withoutLayer, i) > 24 && distance(before, after, i) <= 12) {
        painted++;
      }
    }
    return painted / (before.length / 4);
  }, [shown, hidden, restored]);
  assert.ok(paintedFraction >= 0.15, "The layer must visibly paint the sampled marker");
}

module.exports = { checkPaintedMarker };
