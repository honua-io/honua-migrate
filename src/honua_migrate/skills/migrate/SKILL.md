---
name: migrate
description: Migrate an ArcGIS app and its services to Honua, test conversion against a deployed open-data service, or produce a static geospatial snapshot.
---

# Migrate to Honua

Use matching preview builds of `honua-migrate` and `honua-js-migrate`. The Python CLI calls the JavaScript codemod and exports this skill with `honua-migrate skill export migrate`.

## Migrate an app

Supply a checkout, a GitHub repository or pinned tree URL, or a standalone HTML app URL. For a deployed app with local dependencies, supply its checkout with `--source ./app`. A Portal item URL or a Map Viewer link with `?layers=` discovers services. Supply the app checkout to convert its JavaScript. For an Enterprise item ID, also set `--portal`. Choose the target and a new workspace outside the checkout.

For a city page containing one ArcGIS Embed viewer, start with the public page. Native mode can generate the embedded map from a Web Map with simple point symbols and field popups. Import a shared service once and verify each overlay’s filter, membership and popup separately. Replay zoom, reset and layer controls. Report the scope of the converted viewer and any outstanding basemap, labels or search settings.

For an authorized service import, install the bundled `honua-migrate-import` helper using the CLI’s GeoServices import setup. The app workflow uses the Honua .NET Admin SDK to submit and poll import jobs. Set the target credential in `HONUA_API_KEY` and run the workflow once. Use a trusted npm browser script from the app that exercises a user interaction and checks its data response. Replace `test:browser` with its actual name.

```sh
honua-migrate app ./app --target https://honua.example --output ./migration \
  --yes --browser-script test:browser --compare-browser
```

If the app has no browser script, use `--browser-probe /path/to/proof.mjs` with a trusted external Node probe. With `--compare-browser`, the CLI runs the same trusted probe on the original and converted builds. Have the probe write a JSON object to `HONUA_MIGRATION_EVIDENCE`. Its `behaviorDigest` is a lowercase SHA-256 hex digest of the observed user-visible results. Its `verifiedQueries` is the number of target reads the probe decoded and checked. Block upstream operational reads in the converted app. Exercise meaningful changes and resets. Supply `--repair-model MODEL` to allow one source-only repair when the baseline and import pass and the converted interaction fails. The CLI rebuilds and replays the repaired app against the same import.

The default `honua-native` mode converts recognized count, object-ID and attributes-only queries with a literal layer URL to the Honua JS SDK and gRPC-Web. A supported query can take its filter from the UI at runtime. Replay each distinct selection and check its predicate and result. Verify widgets, authentication and edits separately when the app uses them. Choose `--mode honua-compat` for GeoServices REST. For a plan-only review, omit `--yes` and `--browser-script`. Review the discovered layers and holds in `plan.json`. On approval use a new output directory and add `--reviewed-plan ./migration/plan.json`.

For a classic Esri Leaflet page with a literal feature-layer URL, try the native codemod first. It can preserve a load handler, visible-feature iteration and supported basemaps while querying the current viewport through the Honua SDK. Verify feature IDs, attribute case and map behavior. For a chart, compare every point, hover and reset. For a polygon map, pan outside the first viewport and return, compare visible IDs at all three positions and decode the spatial filters. Record external basemaps separately.

Read `app-metrics.json` for stage times, model calls, and provider-reported input, cached input and output tokens. Cached input is included in input. A missing provider count is unknown. Read `app-verification.json` for the build, browser and outstanding holds, and `app-published-metadata.json` for source-to-target differences. Exit 10 means partial. Report which interaction and transport the browser verified. After an interruption inspect uncertain jobs on the target, then use `apply resume` with the original plan and run. Use `code migrate` with those same artifacts to retry a patch or browser check against verified imports.

## Repair an unresolved app interaction

Preserve the public interface consumed by the caller, including globals and event timing. Match feature identities and attribute names as the original app sees them. Distinguish null from zero. Keep geometry, map bounds, selections and reset behavior consistent with the original. Use only the verified binding and the Honua SDK. Return a source-only change that reads the actual response.

## Diagnose a partial result

Resolve a held import before spending a model call. Look up its folder-qualified public layer in the catalog and inspect the JSON for an embedded error. Check the logical gRPC service ID, the published object ID field name and the source ID values. For a passing import, compare a decoded query and response with the original interaction. For a pan interaction, compare the identities of the polygons drawn in each viewport and again after returning. Check the requested coordinate system when a map is empty or shifted. A decoded feature response alone cannot establish what appeared on the map. Replay is the acceptance test for a repair. Read back the published metadata independently. Promote a repeated repair to a codemod only after a different app exercises it.

## Choose data delivery

Keep edits and dynamic queries on a service. For read-only uses, choose COG for raster access, PMTiles for tiled maps, or GeoParquet for analysis. Use `content convert` for a local file. Use the published layer URL for vector snapshots.

For a self-contained GeoTIFF that the app already reads, pass `--cog-asset public/grid.tif` to `app`. The converted checkout keeps the same path. Read the selected paths from `HONUA_MIGRATION_COG_ASSETS` in the trusted browser probe. Exercise the pixel lookup and compare its displayed values. For each selected path, record the number of distinct HTTP 206 byte-range start offsets in `verifiedAssetRanges`. Each file needs at least two. For a mixed app, also decode its service response and report it in `verifiedQueries`.

```sh
honua-migrate content snapshot "$LAYER_URL" --format geoparquet --output ./snapshot
```

The CLI tries an advertised same-origin GeoJSON download first. Supply `--download-url` to select a publisher-provided GeoJSON file yourself. The CLI checks the file against the layer and falls back to service queries. Compare the download’s IDs and coordinate system with the service. Record which source supplied the rows. Service and layer metadata come from the published endpoints. Verify the converted app actually reads the chosen format before reporting that delivery path as working.

For a layer with attachments, check which assets the service importer copies. To qualify just the catalog, take a feature snapshot, compare the selected attributes and locations, and request attachment counts. Qualify media and dashboard interactions separately.

Check the reviewed plan’s `targetSrid` against the layer’s published coordinate system. Compare the live source and imported feature bounds in that system, then replay the map in its display coordinates. A stale advertised extent can trigger a warning even when the live bounds match. Preserve it for metadata review. Keep the import on hold if the live bounds check fails. Distinguish missing or null metadata from changed values. For a `layer.fields` gap, use `fieldDifferences` to identify case changes, missing fields and schema properties that differ. An explicitly empty display field must read back as an empty string. Keep the migration partial while a fidelity gap remains.

## Test the converter

In the migration repo, follow `tests/real_apps/README.md`. Run City Count and City Filter on fresh deployments with model repair disabled. City Count checks a single query. City Filter checks the initial count, an empty result and the restored count against decoded gRPC-Web traffic. Record consecutive successes and failures for each control. A passing interaction can still have a partial migration verdict when published metadata differs. For another deployment, check the publisher’s reuse terms for each dataset. Reusing a third-party app also requires rights to its code and assets. Use the disposable harness to compare the original interaction, migrated response and published metadata. Keep source downloads, imported data, converted apps, patches and browser captures in scratch. Tear down the deployment and its volumes on every outcome. Save only content-free measurements.

Compare repeated runs of the same interaction with the same model. Record the harness revision and running server image ID alongside every outcome, including failures before import. Include failed attempts in the record. Compare a new codemod with the most recent passing repair on the same app, then replay on fresh deployments without the model. Track published metadata differences and verified interactions separately. Report the median and range across fresh runs. Compare repair tokens and model time separately from dependency install, build and deployment times. Two apps against the same layer count as one dataset when judging coverage.

Checked 1 December 2026 against the native City Count, City Filter, Heritage Trees, Connecticut towns, Seattle P-Patch, Raleigh municipal art and Cambridge community gardens qualification summaries.
