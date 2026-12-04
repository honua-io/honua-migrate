# Qualifying app migrations against deployed open data

The routine app test runs City Count, a Honua-authored app, against the City of Los Angeles Bureau of Engineering’s deployed City Boundary layer (CC BY 4.0). Run it in native mode to check conversion of an ArcGIS REST count helper into a Honua JS SDK gRPC-Web query. Compatibility mode exercises an ArcGIS FeatureLayer count through Honua’s GeoServices REST endpoint. Both runs compare the browser interaction and read the published metadata back from Honua. [City Boundary dataset](https://geohub.lacity.org/datasets/lahub::city-boundary/about)

The independent GeoParquet checks also cover the City of Ottawa’s hosted 2022–2026 ward boundaries. Contains information licensed under the Open Government Licence – City of Ottawa. The checks use the deployed services in temporary directories. Adding a third-party app requires separately reviewing the reuse terms for its code, assets and each dataset. [Ottawa wards item](https://www.arcgis.com/home/item.html?id=8973061e1b0c4cd09b4495088c04c310) · [Ottawa open data licence](https://ottawa.ca/en/city-hall/open-transparent-and-accountable-government/open-data/open-data-licence-version-20)

## Kentucky portal candidates

These 18 entries come from the Kentucky DGI account’s Web Mapping Application listings. The catalog also publishes web maps and datasets as separate item types. A public listing establishes discoverability. Check reuse rights for the application, data and media independently. [Kentucky Open GIS Data](https://opengisdata.ky.gov/) · [Publisher application listings](https://www.arcgis.com/sharing/rest/search?f=pjson&q=owner%3AKentucky_DGI%20AND%20type%3A%22Web%20Mapping%20Application%22&num=100)

| App family | Publisher items | Qualification scope |
| --- | --- | --- |
| Map Tour | [State Park Lodges](https://www.arcgis.com/home/item.html?id=6a135cbe279145ab9e689317c39f2c40), [Physiographic Regions](https://www.arcgis.com/home/item.html?id=7fd70fdbee03483799b115488d2dc626), [State Forests](https://www.arcgis.com/home/item.html?id=101fa6eaa67449f8a08a6945a55132a3), [Bourbon Trail Craft Tour](https://www.arcgis.com/home/item.html?id=ad2bac28c99e44cbbd78dbe34da543e7), [Tourism Regions](https://www.arcgis.com/home/item.html?id=9eea658939714ad49ece41160486c1ab) | Service-backed stops. The offline map renders numbered stops and accepts a local polygon basemap. Check published stop order, captions, coordinates and marker selection. |
| Map Tour | [Frontier Trails](https://www.arcgis.com/home/item.html?id=065a97f77e964c66b0bcae1fc5a1d1bd) | The web map embeds its point layer in Web Mercator. Supply an ordered WGS84 stop export. The preview checks IDs, text and reprojected coordinates against the embedded layer. |
| Map Series | [KyFromAbove Elevation](https://www.arcgis.com/home/item.html?id=57c751fc499c4adfb8598717459446ba), [KyFromAbove Imagery](https://www.arcgis.com/home/item.html?id=362729de6b93443bab8318daeec2cf6f) | Each opens with an image. The planners discover eight and seven subsequent web maps respectively, in published order. Rendering and media fidelity need browser checks. |
| Experience Builder | [Incorporated Cities](https://www.arcgis.com/home/item.html?id=1e83d73efbf949a29e1bab3e3155f365), [Hunting & Fishing Sites](https://www.arcgis.com/home/item.html?id=13a3425c4ebb4239aa00c49753dbcf5d), [Wastewater Mapping](https://www.arcgis.com/home/item.html?id=176eb140550a457399be2e4d5f1cb1e7), [Soils Data Viewer](https://www.arcgis.com/home/item.html?id=b2655d5f23354df68090ea1526087fed), [Adventure Tourism](https://www.arcgis.com/home/item.html?id=ddd2e7ecfb7249daabf186dcd405e1b9) | Each config declares one web map and binds it to its map widget. Inspect the widget-generated and other sources before selecting a workflow to port. |
| Experience Builder | [KyFromAbove Explorer](https://www.arcgis.com/home/item.html?id=50d5ecb703f448ec8459e4b40062ad72), [KyFromAbove Before & After](https://www.arcgis.com/home/item.html?id=5b66d1d8020445e091bdd24783e56b81), [Webster County Parcel Data Viewer](https://www.arcgis.com/home/item.html?id=bead2ef5b0754871941a540d638ab949) | These configs declare two, two and three web maps respectively. Each has one directly bound map. Runtime switching, comparisons and parcel queries need browser checks. |
| Swipe | [Kentucky Before & After](https://www.arcgis.com/home/item.html?id=3572db76348143eea8ca88364a1d2bf0) | The deployed page selects one web map. Check its configured layer and swipe behavior when porting this app. |
| Custom lookup | [County Clerk Web Mapping Application](https://www.arcgis.com/home/item.html?id=cd698d5c98b640a3b1569818ed1b6936) | The config references eight lookup IDs. The web map has ten operational layer entries. Trace an actual lookup through the UI and its data before migrating it. |

Fetch only the selected entry page and configuration, serialize requests, and stop on HTTP 429 or a publisher outage. Keep cached inputs and converted output in disposable scratch outside the checkout. Run retries locally and remove scratch after the run. Esri publishes source for the two classic story templates. [Map Tour source and license](https://github.com/Esri/storymap-tour) · [Map Series source and license](https://github.com/Esri/storymap-series)

To exercise a Map Tour with cached inputs, use its published web map ID, stop-layer ID, title, introduction flag and field names. The runner creates its own synthetic stops, invokes the conversion CLI and drives the generated controls in offline Chromium. It reports conversion and browser milliseconds, verified states, external request count and model token counts. The navigation test checks map markers and stop controls. Verify the published records, full map layers, media and Honua service delivery separately.

```sh
npm ci --prefix tests/real_apps/readers
(cd tests/real_apps/readers && npx playwright-core install chromium)
node tests/real_apps/readers/map-tour.cjs --synthetic
node tests/real_apps/readers/map-tour.cjs "$PAGE" "$MAP" "$ITEM" "$LAYER" "$TITLE" "$INTRO" "$NAME" "$CAPTION"
```

Use `--synthetic` to generate the source page, web map and stops locally. Both forms sample the same marker with its layer shown, hidden and restored at desktop and phone widths. At phone width the runner also clicks every marker and compares the selected record with the source. Screenshots stay in memory.

Other Kentucky listings cover distinct app and service cases.

| Catalog entry | Qualification scope |
| --- | --- |
| [Kentucky river boundary polygons](https://opengisdata.ky.gov/datasets/mississippi-river-and-ohio-river-polygon-kentucky-border/about) | CC0 polygons. Read back GeoParquet with an independent reader and compare every ID, attribute and polygon footprint. A live service import needs a separate check. |
| [Kentucky topographic web map](https://opengisdata.ky.gov/maps/799053a02d3b4c9286b3f26033e24407/about) | Four basemap layers, zero operational features. Review the tile services before fetching assets. |
| [Kentucky landslides listing](https://opengisdata.ky.gov/maps/446f2e3c3b7140f18f11ba946c8290fb/about) | The item points to a MapServer with five leaf layers covering point, line and polygon geometry. Check the publisher’s terms before importing records. |
| [Kentucky Natural Color Imagery Tile Index web map](https://www.arcgis.com/home/item.html?id=ba05e691cf3a4acd9583b12ccf09856e) | The web map and its [Aerial Tile Index feature service](https://www.arcgis.com/home/item.html?id=d367afe4832844faa219859e47525967) both declare CC0. The map configures a popup on layer 0 of that service. On desktop and mobile, select the same tile footprint and compare the popup with the published map. Check other layers’ terms individually. |
| [KyFromAbove Phase 2 Image Dates app](https://www.arcgis.com/home/item.html?id=05914a261f8a4101a64db58a082aa8f3) | The [Sidebar web map](https://www.arcgis.com/home/item.html?id=ca20341a32b6445aaee8a0e52d462a28) uses Kentucky-hosted MapServer layers. DGI lists CC0 ArcGIS Online feature services for the [image frames](https://www.arcgis.com/home/item.html?id=750b5531b7214fa6828ddc175d393820) and [centroids](https://www.arcgis.com/home/item.html?id=81d87f90c8494c788ee34c8977e6a7ce). Using either as a backing source requires comparing it with the service the map actually uses. The app item lists no reuse terms. |
| [Kentucky’s Libraries web map](https://www.arcgis.com/home/item.html?id=25955f3c24924155b6b3cc23af00bd21) | Held-out candidate. The map and its single [operational feature layer](https://www.arcgis.com/home/item.html?id=74a6e8a2b7b44ba2973a28ad51e9bdcb) declare CC0. Use the published map as the browser baseline. Compare the opening extent, visible library locations, layer toggle and a library popup on desktop and phone. Independently verify service metadata and every object ID across page boundaries. The basemap references four separate resources with their own terms. Preserve remote references and check the visible background at the opening extent. |

Kentucky’s Libraries combines two vector styles with Kentucky imagery and hillshade tile services. The World Topographic style lists the Esri Master License Agreement. The Commonwealth vector style’s item has an empty terms field. KyFromAbove publishes its acquired imagery and elevation data in the public domain. The end-to-end case remains pending until the converted client can display the applicable styles under their terms, at the source scales and with the required credits. Inspect catalog metadata before requesting tiles. [World Topographic style](https://www.arcgis.com/home/item.html?id=18d32a699af64bfba4e78eba5a4dd705) · [Commonwealth style](https://www.arcgis.com/home/item.html?id=251735c1c7b7484dafd85610ba715b5f) · [Phase 3 imagery service](https://www.arcgis.com/home/item.html?id=bafbfee24cf740b4a735fbd498469fe4) · [KyFromAbove distribution policy](https://kygeonet.ky.gov/kyfromabove/pdfs/KyFromAboveDistributionPolicy.pdf)

The pinned Portland chart, Connecticut towns map and Philadelphia Wi-Fi finder below provide source-available app candidates with links to code and data provenance.

## Run deployed municipal apps

Give the runner a case name. It tries the public app page first and records which entry point identified the reviewed service. Cambridge, Kentucky, Philadelphia and Seattle require a disposable Honua deployment and the pinned .NET import helper `honua-migrate-import` on `PATH` for the service import. Raleigh requires GDAL with Parquet support for the catalog snapshot. Pass `--output` to save a content-free summary.

When the published field schema differs, the summary counts case changes in field names, missing or additional fields, ambiguous matches and differences in schema properties. The metadata verdict checks exact field names. Field names and values stay in scratch.

The paging check sends the same ordered, ID-only query to the publisher and Honua. It compares `displayFieldName` on each page, including whether the publisher omits it or returns an empty string. The layer's `displayField` is checked separately on the layer resource. The summary records the paging verdict and counts.

For published extents and coordinate systems, the summary identifies which standard properties are missing or have different values. When the published WKID differs, `targetWkidMatchesSourceLatest` records whether it matches the publisher’s numeric `latestWkid`. This helps explain a legacy alias while the exact metadata comparison still flags the difference. Coordinates and coordinate system definitions stay in scratch.

```sh
python tests/real_apps/municipal.py cambridge-gardens --compose ../honua-server/docker-compose.yml
python tests/real_apps/municipal.py kentucky-libraries --compose ../honua-server/docker-compose.yml
python tests/real_apps/municipal.py philly-wifi --compose ../honua-server/docker-compose.yml
python tests/real_apps/municipal.py seattle-p-patch --compose ../honua-server/docker-compose.yml
python tests/real_apps/municipal.py raleigh-art
```

Cambridge’s Map Viewer link identifies the Community Gardens layer. Compare the publisher download’s IDs with the service, check the imported bounds against a fresh extent query, and read back the explicitly empty display field. [City GIS dataset and reuse terms](https://www.cambridgema.gov/gis/gisdatadictionary/recreation/recreation_communitygardens) · [City GIS Map Viewer](https://cambridgegis.maps.arcgis.com/apps/mapviewer/index.html?layers=56333c503f3c401a99716ab045f74a63)

Kentucky’s Libraries uses the same service checks. Its popup combines text and a field list. Browser qualification requires the generated app to reproduce both, along with the layer controls and opening map described in the candidate list above. [Published web map](https://www.arcgis.com/home/item.html?id=25955f3c24924155b6b3cc23af00bd21) · [Library service](https://www.arcgis.com/home/item.html?id=74a6e8a2b7b44ba2973a28ad51e9bdcb)

Philadelphia’s Vue app specifies its Wi-Fi layer with a literal query URL. Try the public page first, then the pinned app source. Check the download IDs, the import and published field definitions. Report UI verification separately. [Public finder](https://www.phila.gov/wifi/) · [Pinned app source and license](https://github.com/CityOfPhiladelphia/wifi-finder/tree/eb8ff2add456d38e56b8d9878781acb748593d21) · [Wi-Fi dataset and terms](https://opendataphilly.org/datasets/free-wifi/)

Seattle’s embedded web map shows two filtered overlays of one service. Compare the download with the service, import the shared layer once, and read the published feature IDs across page boundaries. Project the publisher’s coordinates independently and check that every marker in each overlay paints at its expected position, including colocated markers. Check overlay membership, popups, zoom and layer controls with desktop clicks and mobile taps. [Public garden map](https://www.seattle.gov/neighborhoods/p-patch-gardening/map-of-gardens) · [City web map](https://www.arcgis.com/home/item.html?id=73a5e4bb473440e28778c4915851d7ed) · [P-Patch dataset and terms](https://data-seattlecitygis.opendata.arcgis.com/datasets/SeattleCityGIS::p-patch-1)

The city’s two visible basemap styles share one vector tile service URL. Preserve both style references. Verify the background below the operational layers, the labels above them, and the city attribution. Deduplicating by service URL would discard one of the two styles. [Seattle background style](https://www.arcgis.com/home/item.html?id=93abd599ff7e4fae9ae6bdbff8656760) · [Seattle reference labels](https://www.arcgis.com/home/item.html?id=e4a4a43bcd294fda873d4c00fb71fd19)

Raleigh’s published web map identifies the municipal art inventory. Compare the publisher’s GeoJSON with service IDs and coordinates, read back the GeoParquet snapshot and its service metadata, and request attachment counts only. [City collection](https://raleighnc.gov/arts/services/municipal-art-collection) · [Published web map](https://www.arcgis.com/home/item.html?id=7bfb2fd16afc4fbbae5ce4ca39c7a89d) · [City inventory and terms](https://www.arcgis.com/home/item.html?id=4d4e7ef8231743c58d7823d481cc7b6c)

## Run City Count

Install the [local prerequisites](#local-prerequisites-and-optional-upstream-runs) and start Docker. Use the server Compose file at revision `e4371c9003212247e6fd7e6e563317f195243939` and set `HONUA_SERVER_IMAGE` to the digest-pinned release image. Run City Count from the migration repository root.

```sh
python tests/real_apps/boundary.py city-count --mode honua-native \
  --compose ../honua-server/docker-compose.yml
```

Repeat with `--mode honua-compat` for a fresh deployment. Each run prints the verdict and removes the source copy, converted app, data and disposable server. Exit 10 means a partial migration. The verdict includes the verified query count and the names of metadata properties that differ. Add `--output` when you want to retain the summary.

## Run City Filter

City Filter is a Honua-authored app that uses the same municipal layer. Its initial count uses a literal query. A second module takes a filter chosen in the UI. Run on a fresh deployment without model repair. The codemod handles the runtime filter and the browser verifies each selection.

```sh
python tests/real_apps/boundary.py city-filter --mode honua-native \
  --compose ../honua-server/docker-compose.yml
```

The test checks all three selections against decoded gRPC-Web predicates and counts, including the empty result. For apps that need one repair, pass `--repair-model MODEL` with a signed-in Codex CLI. The app CLI runs the importer and codemod first, then selects one eligible source block with a verified binding. It rebuilds the candidate and replays the original interaction against the same import before accepting the patch.

The summary gives the original CLI stages and hold count, any repair stages, stage durations in seconds, and model invocations, submitted prompt bytes and provider-reported tokens. Cached input is included in input. A null counter after an invocation means the provider did not report usage. The overall verdict preserves outstanding CLI holds, including published metadata differences. The top-level migration time includes its nested steps. Elapsed time also includes setup and teardown.

For comparisons across runs, group by sample, mode, harness Git commit, server image ID and repair model. The harness records whether tracked files differed from its commit. The image ID comes from the running Honua container. Older summaries lack these build identifiers. Compare public metadata differences, verified interactions and conversion tokens separately from deployment, dependency installation and build times.

## Run the Portland Heritage Tree chart

The Esri Leaflet chart example uses Portland Parks & Recreation's Heritage Trees layer. Its original browser scenario hovers over a chart point, checks that the corresponding map marker stays visible, and moves away to restore the other markers. The runner renders the pinned example in scratch and uses the app CLI to discover the service. [Example source](https://github.com/Esri/esri-leaflet-doc/blob/af5e9a233255603aab925e3f87be3b4908050a0e/src/pages/examples/dynamic-chart.hbs) · [Code license](https://github.com/Esri/esri-leaflet-doc/blob/af5e9a233255603aab925e3f87be3b4908050a0e/LICENSE) · [Published layer](https://www.portlandmaps.com/metadata/index.cfm?ServerLayerID=516444&action=DisplayServiceLayer) · [PortlandMaps data terms](https://www.portlandmaps.com/bps/arpa/tos.pdf#page=3)

```sh
python tests/real_apps/boundary.py heritage-chart --mode honua-native \
  --compose ../honua-server/docker-compose.yml
```

Set `HONUA_SERVER_IMAGE` to the server build under test. Check the queried extent in the source coordinate system, verify that the import preserves source object IDs, and compare every point and marker on hover and reset.

## Run the Connecticut towns map

Jack Dougherty’s MIT-licensed Leaflet example displays Connecticut town polygons using a published feature service. The runner supplies its pinned HTML URL directly to the app CLI and provides an external browser probe. The probe compares visible town IDs on initial load, an eastward keyboard pan and the return pan. It also checks the IDs and polygon geometry in the decoded Honua gRPC-Web response. [App source](https://github.com/JackDougherty/leaflet-esri/blob/204773d909674eacf10e9489d24120003ef67516/towns.html) · [Code license](https://github.com/JackDougherty/leaflet-esri/blob/204773d909674eacf10e9489d24120003ef67516/LICENSE) · [Published dataset](https://www.arcgis.com/home/item.html?id=27646b2cc27d4baea4f965591833b14c)

```sh
python tests/real_apps/boundary.py towns-pan --mode honua-native \
  --compose ../honua-server/docker-compose.yml
```

Use a server build that preserves the source object ID when its field is named `FID`. Compare polygon identities on the initial viewport, the pan and the return.

## Optional upstream compatibility cases

These cases exercise more complex interactions. The optional `finder-boundary` control uses the pinned Esri Finder list, filter and detail components with the attributed Los Angeles dataset. Finder’s original map and venue services are a separate test. A full pass requires the migrated patch to build, reproduce the original user interaction and read operational data through the selected delivery path.

| App or demo | Expected operational layers | Browser scenario |
| --- | ---: | --- |
| Finder | 3 | Filter venues, open a result, check sports, cluster and coordinates, then search for a missing venue. |
| Dashboard | 1 | Check initial totals and fuel percentages, select solar, switch chart views and restore all plants. Run a separate native case with PMTiles and GeoParquet. |
| Interactive Filter | 5 | Deselect a trail and toggle panoramic views. Verify the selections and map redraws. |
| FeatureLayer query | 1 | Read 20 rows, advance one page and compare the names and incomes on both pages. |
| Query related features | 1 | Click a feature, read its related records and clear the results. |
| Popup actions | 1 | Click a trail, invoke the length action and compare the displayed distance. |
| Size visualization | 1 | Move a slider with the keyboard, verify its value and observe the map redraw. |
| Imagery pixel values | 0 (1 ImageServer) | Identify sea temperature at a point, change the displayed temperature range and replay the click against a COG. |

The three layouts come from a pinned Git commit. The four standalone HTML demos use the repository's existing source fixtures with content digests and a versioned SDK URL. The imagery demo fetches the complete published HTML at run time and checks its SHA-256 before building. Each layout has a test-owned npm lock. The live basemap, datasets and CDN remain external dependencies. Each live job captures its own original-app baseline immediately before migration. A data update between observations can cause a difference worth investigating. [Sample manifest](samples.json) · [Esri layout sources](https://github.com/Esri/jsapi-resources/tree/e9d4aa0d42c1f84ba29d6780188bb94a8a34bc0c/layouts) · [Esri demo sources and provenance](../../packages/javascript/upstream/test/fixtures/esri-current-samples) · [Esri imagery demo](https://developers.arcgis.com/javascript/latest/sample-code/layers-imagery-pixelvalues/)

## Local prerequisites and optional upstream runs

Use Python 3.12, Node 22.12 or later in the Node 22 line, Git, and Chromium. From the repository root, install the two tools and the browser.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
(cd packages/javascript && npm ci && npm run build && npx playwright-core install --with-deps --only-shell chromium)
```

Discovery reads source metadata and checks that the plan includes every layer URL registered for the sample. The target URL names the intended destination. It can be offline for this step. Baseline mode builds and drives the original app against its upstream services.

```sh
python tests/real_apps/run.py finder --target http://127.0.0.1:8080 --plan-only --output /tmp/finder-plan
python tests/real_apps/run.py finder --baseline-only --output /tmp/finder-original
```

For a full upstream run, use the same Compose file and server image as City Count. The runner creates a local server and database with fresh credentials. Use the sample manifest to identify the source layer URLs. Supply a JSON object mapping each import or snapshot URL, including ImageServer URLs, to its applicable data reuse grant. The runner passes its scratch plan to the CLI with `--reviewed-plan`. A changed discovery digest stops the run before import.

```json
{
  "https://gis.example.org/arcgis/rest/services/Places/FeatureServer/0": "Dataset owner authorization for this test, record 123"
}
```

```sh
python tests/real_apps/run.py finder --mode honua-native --compose ../honua-server/docker-compose.yml \
  --source-rights /path/to/rights.json --allow-test-reads --output /tmp/finder-native
```

Newly imported services require authentication. On a disposable server bound to loopback, `--allow-test-reads` configures each verified service for anonymous reads with anonymous writes disabled. The browser then exercises the app without credentials. Omit the flag when the test deployment already provides the intended reader access.

Run `honua-compat` against a fresh deployment to test the GeoServices REST route. Repeat native Finder and Dashboard once each on a second fresh deployment to catch accidental dependence on existing data or previously assigned IDs. Omit `--output` to print the verdict without saving a file. The layout runner also accepts `--git-mirror /path/to/checkout` when the pinned commit is already available locally.

## Read a result

`result.json` gives the last stage, status, counts, and available source and lock digests. A successful discovery or baseline has status `plan-only` or `baseline-only`. Only a complete migration receives `passed`. For upstream samples a missing grant, missing required output asset or outstanding manual-work hold returns `blocked` and exit 10. A broken build, incorrect response or behavior mismatch returns `failed` and exit 1. Each run deletes its temporary sources, datasets, converted apps, patches and browser output on exit. Live imports use isolated Compose volumes that the runner removes during teardown. The optional `--output` directory retains only `result.json`.

The live runner applies the migration CLI's generated patch to a fresh copy of the original. Every planned import needs a verified publication. Native mode checks the patched source for Honua SDK use and legacy ArcGIS SDK references and decodes binary gRPC-Web requests and successful responses. Compatibility mode checks returned GeoServices REST query JSON. Both modes require productive reads from published bindings and block fallback requests to operational Esri services. The browser repeats the same scenario and compares the observed results. The related-record and popup demos replay the original click coordinates. The two-step harness clears pending verification only for stages it actually performed. Any outstanding manual-work hold fails full qualification.

Finder, Dashboard and the imagery demo still need recorded reuse grants for their hosted datasets before a live import. The hosted Dashboard item credits the Global Power Plant Database and lists the Esri Master License Agreement in its terms of use. [Hosted Dashboard dataset](https://www.arcgis.com/home/item.html?id=848d61af726f40d890219042253bedd7)

Native qualification of the related-record demo requires a relationship response that the test can decode. The pinned Honua feature service client exposes feature queries. The harness currently recognizes relationship responses on the REST path.

## Distribution formats and fixture drift

`python tests/real_apps/formats.py` exercises `honua-migrate content convert` on generated, known data. Use GDAL with COG, PMTiles and Parquet support. The workflow pins the conda-forge GDAL and Arrow/Parquet builds. The checks reopen the raster to compare pixels, georeferencing, tiling and overviews. They read both vector outputs back to GeoJSON and check coordinates and attributes, allowing for tile quantization. For the browser check, run `npm ci --ignore-scripts` and `npx playwright-core install --only-shell chromium` in `tests/real_apps/readers`, then add `--browser` to the format command. Chromium reads known COG pixels over distinct HTTP byte ranges. The GeoParquet check compares a filtered count and sum against the source. These checks qualify the converter independently. With the matching JavaScript migration engine built locally or on PATH, `python tests/real_apps/formats.py --app-browser` also runs the public app command on a disposable pixel picker. It checks the three displayed values on both builds, byte-range traffic, and the converted TIFF layout. To qualify snapshot delivery in an app, pass `--delivery vector-snapshots` for Dashboard or `--delivery cog` for the imagery sample. This option sets the test expectation. The runner applies the public CLI patch and serves the resulting build as generated. For Dashboard, Chromium must read both operational files, including a byte range in the PMTiles tile data, and display fuel totals that agree with an independent GeoParquet query. For imagery, Chromium must read distinct COG ranges and show the independently decoded temperature at the original coordinates. Both cases block feature-service fallback. A format candidate in a plan alone earns discovery credit. [PMTiles v3 header](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md#3-header)

Use `python tests/real_apps/formats.py --published` to snapshot the Los Angeles MapServer layer and the Ottawa and Cambridge FeatureServer layers. The check reopens each GeoParquet file with GDAL, compares its feature count with the deployed service and verifies the sidecar against published fields, renderer, extent, attribution, item information and available authored XML. For Cambridge it also reads every point and compares its ID, coordinates and three catalog attributes. As with any live check, a publisher update during the run can affect the comparison. For a publisher-provided GeoJSON file, `content snapshot --download-url` can source the rows from the file while reading metadata from the deployed service.

`python tests/real_apps/drift.py` compares upstream layout trees, HTML demo code and CDN versions with the recorded pins. Exit 1 means drift and exit 2 means an input could not be checked. To update a layout, review the new source, select its commit, regenerate its npm lock with `npm install --package-lock-only --ignore-scripts` if dependencies changed, and rerun discovery and the browser baseline. For a changed HTML demo, review its provenance, update the local fixture, its SHA-256 and the SDK pin as applicable, then rerun the same checks. [Workflow](../../.github/workflows/real-app-migrations.yml)

The workflow runs generated-data format checks on covered pull requests. On a private repository, same-repository pull requests also run native City Count. Scheduled and default manual runs on the private default branch exercise City Count on two fresh deployments, one per mode, and check all three published municipal snapshots. Select `suite=upstream` on manual dispatch to run the full 23-job app matrix and upstream drift check. That matrix includes both controls, eight upstream samples, repeat native Finder and Dashboard runs, and a native Dashboard snapshot case. Set `MIGRATION_SERVER_IMAGE` to a digest-pinned Honua GHCR image for live app runs. For upstream datasets, supply the reviewed grant mapping in `MIGRATION_SAMPLE_RIGHTS`. If the workflow token cannot read the server repository, provide `MIGRATION_SERVER_READ_TOKEN` for checkout. The workflow retains the result summary and removes the disposable stack and volumes at job exit.
