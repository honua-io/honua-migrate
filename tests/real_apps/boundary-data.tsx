// Test-only replacement for Finder's web-map input. Retain the original list,
// filter and detail components. Query the city's reusable layer directly.
import { useEffect } from "react";
import FeatureLayer from "@arcgis/core/layers/FeatureLayer.js";
import type { VenueFeature } from "../types";

type QueryItems = (view: { layer: {
  createQuery: () => object;
  queryFeatures: () => Promise<{features: VenueFeature[]}>;
}}) => Promise<void>;

async function readBoundary() {
  const rows = (await new FeatureLayer({url: "CITY_LAYER_URL"}).queryFeatures({
    where: "1=1", outFields: ["*"], returnGeometry: false,
  })).features.map(feature => feature.attributes);
  return rows.map(row => {
    const fields = Object.fromEntries(Object.entries(row).map(([k, v]) => [k.toLowerCase(), v]));
    return { attributes: { OBJECTID: Number(fields.objectid), Venue: "Boundary " + fields.city,
      Sports: "Object ID " + fields.objectid, Cluster: String(fields.city) } };
  });
}

export default function Boundary({queryItems}: {queryItems: QueryItems; itemId: string; mapViewRef: unknown; layerViewRef: unknown}) {
  useEffect(() => {
    let active = true;
    readBoundary().then(features => {
      if (active) void queryItems({layer: {createQuery: () => ({}), queryFeatures: async () => ({features})}});
    });
    return () => { active = false; };
  }, []);
  return <p>CITY_LAYER_CREDIT</p>;
}
