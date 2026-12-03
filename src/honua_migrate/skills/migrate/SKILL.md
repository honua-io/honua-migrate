---
name: migrate
description: Migrate an ArcGIS app and its services to Honua, test conversion against a deployed open-data service, or produce a static geospatial snapshot.
---

# Migrate to Honua

Use matching preview builds of `honua-migrate` and `honua-js-migrate`. The Python CLI calls the JavaScript codemod and exports this skill with `honua-migrate skill export migrate`.

## Migrate an app

Supply a checkout, a GitHub repository or pinned tree URL, or a standalone HTML app URL. For a deployed app with local dependencies, supply its checkout with `--source ./app`. A Portal item URL, a Map Viewer link with `?layers=`, or an ArcGIS Hub link containing `/maps/<item-id>`, `/apps/<item-id>` or `/datasets/<item-id>` discovers services. A custom Hub hostname uses ArcGIS Online for item lookup by default. Supply `--portal` for an Enterprise item. Supply the app checkout to convert its JavaScript. Choose the target and a new workspace outside the checkout.

When a classic Map Tour has an empty portal configuration, check the deployed page for a literal web map and stop-layer settings. Cache the page and web map outside the checkout. Identify the published title and caption fields, including their case. Supply ordered WGS84 EsriJSON points with unique object IDs. For an offline basemap, pass local WGS84 GeoJSON polygons with `--boundaries` and credit the data sources with `--attribution`. Use `--synthetic-stops` only for synthetic records.

```sh
honua-migrate code map-tour-preview "$PAGE" --web-map "$MAP" --web-map-id "$ITEM" \
  --layer-id "$LAYER" --points "$POINTS" --name-field "$NAME" --caption-field "$CAPTION" \
  --synthetic-stops --output "$SCRATCH/tour.html"
```

Open the generated HTML in the delivery browser. Check the visible map, click a numbered marker, verify its caption and use the controls to return. For real stops, check data rights, export completeness, order, projection and IDs against the published layer. Exercise the full map and media before reporting app parity. For a Map Series, inspect `mapSeriesEntries` in the app plan for the order and active media of each view. The plan’s `portalDocumentDigests` and `serviceMetadataDigests` bind the portal and service metadata actually fetched during discovery to that review.

To check the Map Tour converter offline, run `node tests/real_apps/readers/map-tour.cjs --synthetic` from the migration repo. Install the browser dependencies as described in `tests/real_apps/README.md`.

For an Experience Builder deployment, resolve its published `config.json` against the page’s declared document base. Run `honua-migrate plan experience "$CONFIG"` on the cached file. Match each portal and item ID to its direct map widgets. Review unbound web maps, widget-generated sources and unresolved bindings before choosing a source to import. Verify each widget interaction separately in the browser.

For a city page containing one ArcGIS Embed viewer, start with the public page. Native mode can generate the embedded map from a Web Map with simple point symbols and field popups. Import a shared service once and verify each overlay’s filter, membership and popup separately. Replay zoom, reset and layer controls. Report the scope of the converted viewer and any outstanding basemap, labels or search settings.

For an authorized service import, install the bundled `honua-migrate-import` helper using the CLI’s GeoServices import setup. The app workflow uses the Honua .NET Admin SDK to submit and poll import jobs. Set the target credential in `HONUA_API_KEY` and run the workflow once. Use a trusted npm browser script from the app that exercises a user interaction and checks its data response. Replace `test:browser` with its actual name.

```sh
honua-migrate app ./app --target https://honua.example --output ./migration \
  --yes --browser-script test:browser --compare-browser
```

If the app has no browser script, use `--browser-probe /path/to/proof.mjs` with a trusted external Node probe. With `--compare-browser`, the CLI runs the same trusted probe on the original and converted builds. Have the probe write a JSON object to `HONUA_MIGRATION_EVIDENCE`. Its `behaviorDigest` is a lowercase SHA-256 hex digest of the observed user-visible results. Its `verifiedQueries` is the number of target reads the probe decoded and checked. Block upstream operational reads in the converted app. Exercise meaningful changes and resets. Supply `--repair-model MODEL` to allow one source-only repair when the baseline and import pass and the converted interaction fails. The CLI rebuilds and replays the repaired app against the same import.

The default `honua-native` mode converts recognized count, object-ID and attributes-only queries with a literal layer URL to the Honua JS SDK and gRPC-Web. A supported query can take its filter from the UI at runtime. Replay each distinct selection and check its predicate and result. Verify widgets, authentication and edits separately when the app uses them. Choose `--mode honua-compat` for GeoServices REST. For a plan-only review, omit `--yes` and `--browser-script`. Review the discovered layers and holds in `plan.json`. On approval use a new output directory and add `--reviewed-plan ./migration/plan.json`.

For a classic Esri Leaflet page with a literal feature-layer URL, try the native codemod first. It can preserve a load handler, visible-feature iteration and supported basemaps while querying the current viewport through the Honua SDK. Preserve literal layer filters. Hold a layer for review if its options or filter expression cannot be translated. Verify feature IDs, attribute case and map behavior. For a chart, compare every point, hover and reset. For a polygon map, pan outside the first viewport and return, compare visible IDs at all three positions. Match each position to a newly delivered response and its requested viewport. Record external basemaps separately.

Read `app-metrics.json` for stage times, model calls, and provider-reported input, cached input and output tokens. Cached input is included in input. A missing provider count is unknown. Read `app-verification.json` for the build, browser and outstanding holds, and `app-published-metadata.json` for source-to-target differences. Exit 10 means partial. Report which interaction and transport the browser verified. After an interruption inspect uncertain jobs on the target, then use `apply resume` with the original plan and run. Use `code migrate` with those same artifacts to retry a patch or browser check against verified imports.

## Repair an unresolved app interaction

Preserve the public interface consumed by the caller, including globals and event timing. Match feature identities and attribute names as the original app sees them. Distinguish null from zero. Keep geometry, map bounds, selections and reset behavior consistent with the original. Use only the verified binding and the Honua SDK. Return a source-only change that reads the actual response.

## Diagnose a partial result

Resolve a held import before spending a model call. Look up its folder-qualified public layer in the catalog and inspect the JSON for an embedded error. Check the logical gRPC service ID, the published object ID field name and the source ID values. For a passing import, compare a decoded query and response with the original interaction. For a pan interaction, compare the identities of the polygons drawn in each viewport and again after returning. Check the requested coordinate system when a map is empty or shifted. A decoded feature response alone cannot establish what appeared on the map. Replay is the acceptance test for a repair. Read back the published metadata independently. Promote a repeated repair to a codemod only after a different app exercises it.

When an app links records by object ID, take the target layer ID from the completed import. Run a read-only comparison against that exact binding. Strict mode compares the complete ID inventories and the requested sample of feature values and geometry. Choose the full feature count as the sample size when every row must match. Read the published service and layer metadata report as a separate acceptance gate.

```sh
honua-js-migrate reconcile --source-service-url https://source.example/rest/services/maps/roads/MapServer/7 \
  --target-base-url https://honua.example --target-service-id roads --target-layer-id 2 \
  --verify-object-ids --sample-size 100
```

## Choose data delivery

Use `--profile-delivery` on `app` or `plan create` when a count query per vector layer is appropriate. Read `formatCandidates[].byWorkload` from the plan. Its read-only map guide switches at 50,000 points or 10,000 multi-vertex features. A missing count leaves the map choice open. Prefer gRPC for small interactive vector layers. Weigh feature count, encoded bytes, geometry complexity, update frequency and query requirements before selecting a delivery format. Keep edits and dynamic queries on a service. For large read-only vectors, use PMTiles for tiled display or GeoParquet for analytical scans, including DuckDB queries. Prefer COG for GeoTIFF raster access across sizes. Use `content convert` for a local file. Use the published layer URL for vector snapshots.

For a self-contained GeoTIFF that the app already reads, pass `--cog-asset public/grid.tif` to `app`. The converted checkout keeps the same path. Read the selected paths from `HONUA_MIGRATION_COG_ASSETS` in the trusted browser probe. Exercise the pixel lookup and compare its displayed values. For each selected path, record the number of distinct HTTP 206 byte-range start offsets in `verifiedAssetRanges`. Each file needs at least two. For a mixed app, also decode its service response and report it in `verifiedQueries`.

```sh
honua-migrate content snapshot "$LAYER_URL" --format geoparquet --output ./snapshot
```

The CLI tries an advertised same-origin GeoJSON download first. Supply `--download-url` to select a publisher-provided GeoJSON file yourself. The CLI checks the file against the layer and falls back to service queries. The snapshot checks the published count against the ID inventory and compares every paged row’s geometry and attributes with the download by ID. Budget for both reads. For a bounded rehearsal or a busy public portal, use a reusable local source or synthetic data when that cost is inappropriate. The snapshot command accepts up to 50,000 features and 64 MiB. Use a local file with `content convert` for larger exports and verify its coverage independently. Record which source supplied the rows. Service and layer metadata come from the published endpoints. Verify any service name, layer number or object ID that clients persist, including sparse IDs. Reopen the output independently and compare the published service and layer metadata before declaring parity. Verify the converted app actually reads the chosen format before reporting that delivery path as working.

For a layer with attachments, check which assets the service importer copies. To qualify just the catalog, take a feature snapshot, compare the selected attributes and locations, and request attachment counts. Qualify media and dashboard interactions separately.

Check the reviewed plan’s `targetSrid` against the layer’s published coordinate system. Compare the live source and imported feature bounds in that system, then replay the map in its display coordinates. A stale advertised extent can trigger a warning even when the live bounds match. Preserve it for metadata review. Keep the import on hold if the live bounds check fails. Distinguish missing or null metadata from changed values. For a `layer.fields` gap, use `fieldDifferences` to identify case changes, missing fields and schema properties that differ. An explicitly empty display field must read back as an empty string. Keep the migration partial while a fidelity gap remains.

## Test the converter

In the migration repo, follow `tests/real_apps/README.md`. Run City Count and City Filter on fresh deployments with model repair disabled. City Count checks a single query. City Filter checks the initial count, an empty result and the restored count against decoded gRPC-Web traffic. Record consecutive successes and failures for each control. A passing interaction can still have a partial migration verdict when published metadata differs. For another deployment, check the publisher’s reuse terms for each dataset. Reusing a third-party app also requires rights to its code and assets. Use the disposable harness to compare the original interaction, migrated response and published metadata. Keep source downloads, imported data, converted apps, patches and browser captures in scratch. Tear down the deployment and its volumes on every outcome. Save only content-free measurements.

Compare repeated runs of the same interaction with the same model. Record the harness revision and running server image ID alongside every outcome, including failures before import. Include failed attempts in the record. Compare a new codemod with the most recent passing repair on the same app, then replay on fresh deployments without the model. Track published metadata differences and verified interactions separately. Report the median and range across fresh runs. Compare repair tokens and model time separately from dependency install, build and deployment times. Two apps against the same layer count as one dataset when judging coverage.

The real-app qualification guide lists the city app fixtures, Kentucky portal entries and browser checks for each supported interaction.
