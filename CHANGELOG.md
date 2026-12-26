# Changelog

## [0.11.0](https://github.com/honua-io/honua-migrate/compare/honua-migrate-v0.10.1...honua-migrate-v0.11.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* **javascript:** the codemod entry point, result and options types are renamed with no aliases, and migrated apps depend on @honua/sdk-client-compat instead of the deprecated compat package.

### Features

* **geoserver:** emit durable MigrationRun and portable reconciliation snapshots ([#274](https://github.com/honua-io/honua-migrate/issues/274)) ([6c5f0e3](https://github.com/honua-io/honua-migrate/commit/6c5f0e3751406860b1dc514005ae1ee1e6c345e5))


### Bug Fixes

* **deps:** bump actions/setup-node from 7.1.0 to 7.2.0 in the github-actions group ([#294](https://github.com/honua-io/honua-migrate/issues/294)) ([216fed8](https://github.com/honua-io/honua-migrate/commit/216fed82456c9000a775f42fca2dcb15f2e6a551))
* **deps:** bump filelock from 4.2.12 to 4.3.0 in /requirements ([#296](https://github.com/honua-io/honua-migrate/issues/296)) ([dce7ed6](https://github.com/honua-io/honua-migrate/commit/dce7ed64ef9de363c4cec9f8d9c8eb994fbe3df0))
* **deps:** bump honua-io/.github/.github/workflows/repo-hygiene.yml from a1e43b6e72c716f33a61aeaf6674fd9cac09d17c to fe9517f40a39eaea9caee394ba867522d9ef0d7f ([#268](https://github.com/honua-io/honua-migrate/issues/268)) ([7f30d67](https://github.com/honua-io/honua-migrate/commit/7f30d67369e2a660aacc94c8f1141b98dec1060a))
* **deps:** bump honua-io/.github/.github/workflows/repo-hygiene.yml from ad47af2702c4064695f6a1fd35aac5298b5b65fa to 3818ed9f9287df73993caac150ea1bcf5259ad95 ([#289](https://github.com/honua-io/honua-migrate/issues/289)) ([abdfa64](https://github.com/honua-io/honua-migrate/commit/abdfa6405cc828892dcccaf8bf487afae23f3a6f))
* **deps:** bump honua-io/.github/.github/workflows/repo-hygiene.yml from f4bdc749161f1a037a0a9c55b6995aa5295ba2c7 to a1e43b6e72c716f33a61aeaf6674fd9cac09d17c ([#258](https://github.com/honua-io/honua-migrate/issues/258)) ([e3c3125](https://github.com/honua-io/honua-migrate/commit/e3c31251c24497845ee76c82016c9ad799f5806f))
* **deps:** bump honua-io/.github/.github/workflows/repo-hygiene.yml from fe9517f40a39eaea9caee394ba867522d9ef0d7f to ac1810ad6ef51b72204898a44c0cbeee90e57914 ([#281](https://github.com/honua-io/honua-migrate/issues/281)) ([ac5dab1](https://github.com/honua-io/honua-migrate/commit/ac5dab1e43b3ba682647e1f5951fb703ac904e2a))
* **deps:** bump ruff from 0.17.5 to 0.17.6 in the pip group ([#284](https://github.com/honua-io/honua-migrate/issues/284)) ([29e4a29](https://github.com/honua-io/honua-migrate/commit/29e4a29a1c88c154dbb81fdc28a5cb008b9b474c))
* **deps:** bump the pip group across 1 directory with 3 updates ([#291](https://github.com/honua-io/honua-migrate/issues/291)) ([ae90bd2](https://github.com/honua-io/honua-migrate/commit/ae90bd2c75dbbb5b0601f7d7280c824dea318647))
* **deps:** bump the pip group with 2 updates ([#269](https://github.com/honua-io/honua-migrate/issues/269)) ([910bcf9](https://github.com/honua-io/honua-migrate/commit/910bcf9d62f16c9d331d11005986efb555d02c69))
* **deps:** bump the pip group with 3 updates ([#259](https://github.com/honua-io/honua-migrate/issues/259)) ([53c1132](https://github.com/honua-io/honua-migrate/commit/53c113276c1e6bf7242ae46451aa175582826387))
* **deps:** bump typer from 0.29.1 to 0.29.2 in the pip group ([#279](https://github.com/honua-io/honua-migrate/issues/279)) ([f52f9a4](https://github.com/honua-io/honua-migrate/commit/f52f9a4f0ff902939d89e823d1af91eb2c6e7edd))
* harden migration parsing, SQL/query escaping, CRS, and path safety ([#314](https://github.com/honua-io/honua-migrate/issues/314)) ([172f080](https://github.com/honua-io/honua-migrate/commit/172f0804d35122dbc210ffc6b1c7a67529b813a8))
* honest outcomes for verdict, imports, apply and the JS widget kit ([#304](https://github.com/honua-io/honua-migrate/issues/304)) ([a399c17](https://github.com/honua-io/honua-migrate/commit/a399c17f5f1759f051656ae7718d9d9140ab7f40)), closes [#298](https://github.com/honua-io/honua-migrate/issues/298)
* **js-migration:** fail reconcile when a service does not answer for its layer ([7fa7472](https://github.com/honua-io/honua-migrate/commit/7fa74724c4d9d5e85c0036900a1a940fde458c1a))
* **security:** scope scan and migration credentials to safe transports ([7cde7e4](https://github.com/honua-io/honua-migrate/commit/7cde7e45dd87c08cf9be3090b7999695506011f5))
* **security:** scope scan and migration credentials to safe transports ([aa74458](https://github.com/honua-io/honua-migrate/commit/aa744586543aa65268d262c94a743bfaee7f7873)), closes [#266](https://github.com/honua-io/honua-migrate/issues/266)


### Dependencies

* update hash-locked release tools for Dependabot advisories ([#273](https://github.com/honua-io/honua-migrate/issues/273)) ([70a7f55](https://github.com/honua-io/honua-migrate/commit/70a7f552aca5f3350db6eca794ce8502dac609cd))


### Documentation

* clarify outside contribution policy ([#265](https://github.com/honua-io/honua-migrate/issues/265)) ([4da5eda](https://github.com/honua-io/honua-migrate/commit/4da5eda963efb8aa49df4cfe7537c1c3ccc2cf38))
* fix broken README anchors, stale version text and licence quote ([#263](https://github.com/honua-io/honua-migrate/issues/263)) ([157e592](https://github.com/honua-io/honua-migrate/commit/157e59294441de1c256a00a0dbbeea2b7b00a73f))
* fix RBAC scan roadmap note, JS fixture path, and [#2893](https://github.com/honua-io/honua-migrate/issues/2893) crosswalk wording ([#282](https://github.com/honua-io/honua-migrate/issues/282)) ([2c9e67e](https://github.com/honua-io/honua-migrate/commit/2c9e67eb9c5f69d46f352db9e722eb571b90a2af))
* refresh the generated fleet rules ([1283085](https://github.com/honua-io/honua-migrate/commit/1283085da5870b5c5b3203cad098a5167e352092))


### Code Refactoring

* **javascript:** move the codemod to @honua/sdk-client-compat ([#295](https://github.com/honua-io/honua-migrate/issues/295)) ([0965563](https://github.com/honua-io/honua-migrate/commit/096556396d384ef0fea4405765bd402bf4959251))

## [0.10.1](https://github.com/honua-io/honua-migrate/compare/honua-migrate-v0.10.0...honua-migrate-v0.10.1) (2026-11-10)


### Bug Fixes

* **deps:** bump the github-actions group across 1 directory with 4 updates ([#247](https://github.com/honua-io/honua-migrate/issues/247)) ([58ce47d](https://github.com/honua-io/honua-migrate/commit/58ce47de2af8ce6cc86cccd8ea4e38ba785e7949))

## [0.10.0](https://github.com/honua-io/honua-migrate/compare/honua-migrate-v0.9.1...honua-migrate-v0.10.0) (2026-11-10)


### ⚠ BREAKING CHANGES

* consolidate assessment under neutral migration commands ([#254](https://github.com/honua-io/honua-migrate/issues/254))
* use services geoservices-rest instead of services arcgis. The old route has no alias.

### Bug Fixes

* **deps:** bump the pip group across 1 directory with 5 updates ([#233](https://github.com/honua-io/honua-migrate/issues/233)) ([ecbfaa6](https://github.com/honua-io/honua-migrate/commit/ecbfaa648394aa533b9b235b4be69343b7a9ba58))
* rename the service migration command to GeoServices REST ([#252](https://github.com/honua-io/honua-migrate/issues/252)) ([61487f0](https://github.com/honua-io/honua-migrate/commit/61487f04d0d1d074504d50ee74a9fe49fe49b9de))


### Documentation

* describe the ArcGIS JS fidelity checks directly ([#248](https://github.com/honua-io/honua-migrate/issues/248)) ([c3397d5](https://github.com/honua-io/honua-migrate/commit/c3397d576f085b14da9aa44b009e7e558bb7191d))
* the server this CLI calls is FCL-1.0-ALv2, not ELv2 ([#234](https://github.com/honua-io/honua-migrate/issues/234)) ([323c5f8](https://github.com/honua-io/honua-migrate/commit/323c5f87286d965e7028c4b36221ed32418878bd))
* use canonical GeoServices REST handoff command ([#255](https://github.com/honua-io/honua-migrate/issues/255)) ([0dec6ca](https://github.com/honua-io/honua-migrate/commit/0dec6ca10c23f288da335452a0d85aaab36ac7b2))


### Code Refactoring

* consolidate assessment under neutral migration commands ([#254](https://github.com/honua-io/honua-migrate/issues/254)) ([3af8098](https://github.com/honua-io/honua-migrate/commit/3af8098ce080bb93259e6af78a18f84cdf88bcfe))

## [0.9.1](https://github.com/honua-io/honua-migrate/compare/honua-migrate-v0.9.0...honua-migrate-v0.9.1) (2026-10-30)


### Bug Fixes

* **migrate:** keep a partial apply receipt and stop sending the API key in the clear ([#228](https://github.com/honua-io/honua-migrate/issues/228)) ([6e82a72](https://github.com/honua-io/honua-migrate/commit/6e82a729c176118cded4ed046ce8ed040ad0a0ec))
* **migrate:** run literal geometry.buffer jobs on the server ([#230](https://github.com/honua-io/honua-migrate/issues/230)) ([68fb735](https://github.com/honua-io/honua-migrate/commit/68fb735a74cadf46e3aa944fe0de8ed54c48a6e2)), closes [#229](https://github.com/honua-io/honua-migrate/issues/229)
* resolve release dispatch repository without checkout ([#219](https://github.com/honua-io/honua-migrate/issues/219)) ([3619d16](https://github.com/honua-io/honua-migrate/commit/3619d16d9a6338b06cadff38419c2d4b27b0c214))


### Dependencies

* **python:** remove unused retry and Hatch CLI dependencies ([#216](https://github.com/honua-io/honua-migrate/issues/216)) ([fe47b13](https://github.com/honua-io/honua-migrate/commit/fe47b131848af8709e7675f1f15ed01035e882bf))


### Documentation

* **agents:** replace shared dev-environment rules with generated fleet block ([#224](https://github.com/honua-io/honua-migrate/issues/224)) ([e36d4d0](https://github.com/honua-io/honua-migrate/commit/e36d4d0d5bbfc4190049e3077e1134a9e70bc29e))
* **agents:** trim AGENTS.md to a 75-line digest ([#225](https://github.com/honua-io/honua-migrate/issues/225)) ([e916568](https://github.com/honua-io/honua-migrate/commit/e9165688b150292e25373c4843628013e30d2029))

## [0.9.0](https://github.com/honua-io/honua-migrate/compare/honua-migrate-v0.8.0...honua-migrate-v0.9.0) (2026-10-24)


### ⚠ BREAKING CHANGES

* **javascript:** align migration with SDK 0.2.3

### Features

* **arcgis:** preflight target readiness before import ([e271197](https://github.com/honua-io/honua-migrate/commit/e2711974e62fa7fcb8729eb70f48fd0e64f5f87c))
* **arcgis:** preflight target readiness before import ([fa44121](https://github.com/honua-io/honua-migrate/commit/fa4412175fdec8a25cc5060b4c6e1eda7e8200f6)), closes [#155](https://github.com/honua-io/honua-migrate/issues/155)


### Bug Fixes

* **arcgis:** reject an invalid license when the entitlement is active ([09f657a](https://github.com/honua-io/honua-migrate/commit/09f657ac0797ffbbc23571e2d1493086940f48b6))
* **javascript:** align migration with SDK 0.2.3 ([bba9754](https://github.com/honua-io/honua-migrate/commit/bba975460266af0227cc851a0ac8f0d146997e3f))
* **js-migration:** depend on compat 0.1.11 and emit a typed shell ([da4f3b2](https://github.com/honua-io/honua-migrate/commit/da4f3b20bda012f72855f3fb0ba2f4e1dbf739a5))
* **js-migration:** depend on compat 0.1.11 and emit a typed shell ([2fd7f76](https://github.com/honua-io/honua-migrate/commit/2fd7f7684100839af1caeb93ce51af3e82774708))
* **js-migration:** stop codemod writes that should keep ArcGIS ([4dd5bed](https://github.com/honua-io/honua-migrate/commit/4dd5bed092d3be195fc5f23d712d4a86f9fdf2e8))
* **js-migration:** stop codemod writes that should keep ArcGIS ([7d2a377](https://github.com/honua-io/honua-migrate/commit/7d2a3778de048b864cba01b864e2b74d7b0cd408))
* **js-migration:** write a compat range that selects 0.1.11 ([dea0608](https://github.com/honua-io/honua-migrate/commit/dea0608d88e38b897c5323319c300de5e05c8bc9))
* **js-migration:** write a compat range that selects 0.1.11 ([84b7aa2](https://github.com/honua-io/honua-migrate/commit/84b7aa2437ce87100c9872a1004c3d3b11553593))
* **python:** fail closed on incomplete GP migration runs ([f1d5dbd](https://github.com/honua-io/honua-migrate/commit/f1d5dbdc608d8e57275b496006a2399ea45ae1a6))
* **python:** fail closed on incomplete GP migration runs ([7bab34c](https://github.com/honua-io/honua-migrate/commit/7bab34ca597fd6639ad26caf666faf156656b0f3)), closes [#210](https://github.com/honua-io/honua-migrate/issues/210)
* **python:** honor GP aliases and keep failed job ids ([a117cb0](https://github.com/honua-io/honua-migrate/commit/a117cb0fe1f6392ec5939079ba823170d06fe2e5))

## [0.8.0](https://github.com/honua-io/honua-migrate/compare/honua-migrate-v0.7.1...honua-migrate-v0.8.0) (2026-09-29)


### Features

* **js-migration:** define the 2026.1 cohort and count surviving imports as unhandled ([#162](https://github.com/honua-io/honua-migrate/issues/162)) ([8a8d635](https://github.com/honua-io/honua-migrate/commit/8a8d6351fc8b8c437ed3966ccac28f955ecabb2f))
* **js-migration:** per-file diagnostics and conversion modes in the JS report ([#164](https://github.com/honua-io/honua-migrate/issues/164)) ([4866847](https://github.com/honua-io/honua-migrate/commit/4866847d28f46f8dcc20d832a7d813396120aeae)), closes [#142](https://github.com/honua-io/honua-migrate/issues/142)
* **js-migration:** reviewed migrate pipeline from plan to browser validation ([#165](https://github.com/honua-io/honua-migrate/issues/165)) ([ce271ee](https://github.com/honua-io/honua-migrate/commit/ce271ee949f2fb59a0e985ab4be907b97e41f346)), closes [#142](https://github.com/honua-io/honua-migrate/issues/142)
* **migration:** export ArcGIS existing-app handoff with verified target IDs ([#146](https://github.com/honua-io/honua-migrate/issues/146)) ([1763d4b](https://github.com/honua-io/honua-migrate/commit/1763d4b04b394ce8dca6d2e7d8a4b4944be94f8d))


### Bug Fixes

* **js-migration:** depend on compat 0.1.10-beta.0 ([#176](https://github.com/honua-io/honua-migrate/issues/176)) ([f2b59c4](https://github.com/honua-io/honua-migrate/commit/f2b59c4084447addb0139bd55fe2d94b52c68ef3))
* **js-migration:** rewrite a 2D ArcGIS app onto the compat client ([#172](https://github.com/honua-io/honua-migrate/issues/172)) ([a640f01](https://github.com/honua-io/honua-migrate/commit/a640f01472d8359743cc2dc5d4faa78c82e67e19))
* **release:** keep component package commits out of the Python release ([#181](https://github.com/honua-io/honua-migrate/issues/181)) ([f18109e](https://github.com/honua-io/honua-migrate/commit/f18109e39a0f1b72a27d3886e460a6263b0fa6c0))
* **release:** mark fallback versions for release-please ([#178](https://github.com/honua-io/honua-migrate/issues/178)) ([89cfa94](https://github.com/honua-io/honua-migrate/commit/89cfa94545a3f4d49da9262d7c636682fd950d2c))


### Documentation

* **esri:** scope server compatibility claim ([#140](https://github.com/honua-io/honua-migrate/issues/140)) ([76c4ace](https://github.com/honua-io/honua-migrate/commit/76c4acef9ade01517b1b7243a514383d2cd67d52))
* fix signposting, and stop describing a closed product that does not exist ([#167](https://github.com/honua-io/honua-migrate/issues/167)) ([829dc82](https://github.com/honua-io/honua-migrate/commit/829dc82c414f96ae193fb7179382e194c9d3ce38))
* **okf:** bring honua-migrate into the OKF bundle, and give it a front door ([#148](https://github.com/honua-io/honua-migrate/issues/148)) ([08d9e36](https://github.com/honua-io/honua-migrate/commit/08d9e3612c8abf6f01fdea3462e690b39da45512))
* **okf:** give the pages a resource, so the bundle is a graph ([#151](https://github.com/honua-io/honua-migrate/issues/151)) ([2fcde9b](https://github.com/honua-io/honua-migrate/commit/2fcde9bbcf208afb0c03d81ee7e8c26d8c5ee707))
* **okf:** take the generator's examples-section revision ([#150](https://github.com/honua-io/honua-migrate/issues/150)) ([a75a426](https://github.com/honua-io/honua-migrate/commit/a75a42664e50b3666da252ba00dcf364a6fdd4e0))

## [0.7.1](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.7.0...honua-esri-assess-v0.7.1) (2026-06-10)


### Documentation

* add OpenSSF Scorecard badge ([#65](https://github.com/honua-io/honua-esri-assess/issues/65)) ([406e4df](https://github.com/honua-io/honua-esri-assess/commit/406e4dffaa0c95e3ab93b024b819b2de5f56e848))

## [0.7.0](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.6.0...honua-esri-assess-v0.7.0) (2026-06-01)


### Features

* **verdict:** consume usage, service-type and federation signals ([#61](https://github.com/honua-io/honua-esri-assess/issues/61)) ([#62](https://github.com/honua-io/honua-esri-assess/issues/62)) ([454bd1a](https://github.com/honua-io/honua-esri-assess/commit/454bd1ae9aa5280ef75b8537a047c2432d3176df))

## [0.6.0](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.5.0...honua-esri-assess-v0.6.0) (2026-06-01)


### Features

* **cli:** add scan rbac command writing EsriAccessFootprint.json ([#30](https://github.com/honua-io/honua-esri-assess/issues/30)) ([#55](https://github.com/honua-io/honua-esri-assess/issues/55)) ([7993086](https://github.com/honua-io/honua-esri-assess/commit/7993086e631b847b60a10bfa49fbc6d17d71e08f))
* **footprint:** persist usage ranking and datastore binding-mode ([#31](https://github.com/honua-io/honua-esri-assess/issues/31)) ([#57](https://github.com/honua-io/honua-esri-assess/issues/57)) ([d1bc6a3](https://github.com/honua-io/honua-esri-assess/commit/d1bc6a3e0247e57e10431e0e3bb64489291ddaf7))
* **footprint:** record federation topology and advanced server roles ([#54](https://github.com/honua-io/honua-esri-assess/issues/54)) ([#58](https://github.com/honua-io/honua-esri-assess/issues/58)) ([f1fff24](https://github.com/honua-io/honua-esri-assess/commit/f1fff2429bf90bfd8971c84393b085d3c9eba9e2))
* **rbac:** per-service ACE crawl and effective-permission resolution ([#30](https://github.com/honua-io/honua-esri-assess/issues/30)) ([#59](https://github.com/honua-io/honua-esri-assess/issues/59)) ([d818ad9](https://github.com/honua-io/honua-esri-assess/commit/d818ad9d9cc849578bc9849771a2d1eb82dd8cda))
* **server:** capture layer versioning and attribute-rule presence ([#44](https://github.com/honua-io/honua-esri-assess/issues/44)) ([#60](https://github.com/honua-io/honua-esri-assess/issues/60)) ([e926708](https://github.com/honua-io/honua-esri-assess/commit/e926708303eb33c22e16448f65d43f7be897f20e))

## [0.5.0](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.4.0...honua-esri-assess-v0.5.0) (2026-06-01)


### Features

* **portal:** classify items by functional content type ([#45](https://github.com/honua-io/honua-esri-assess/issues/45)) ([#50](https://github.com/honua-io/honua-esri-assess/issues/50)) ([ae56058](https://github.com/honua-io/honua-esri-assess/commit/ae56058fd9b06444fd551296a064038af875f600))
* **server:** capture layer schema and behavior detail ([#44](https://github.com/honua-io/honua-esri-assess/issues/44)) ([#51](https://github.com/honua-io/honua-esri-assess/issues/51)) ([62e0507](https://github.com/honua-io/honua-esri-assess/commit/62e0507e819b2c168348d6b9ae46b5f251761f18))
* **server:** classify non-feature/map service types ([#43](https://github.com/honua-io/honua-esri-assess/issues/43)) ([#49](https://github.com/honua-io/honua-esri-assess/issues/49)) ([82ad72e](https://github.com/honua-io/honua-esri-assess/commit/82ad72eb214418356cc0994f5940fdcd5efeed34))
* **verdict:** enumerate hard lock-in extent (utility network, parcel fabric, lrs) ([#46](https://github.com/honua-io/honua-esri-assess/issues/46)) ([#52](https://github.com/honua-io/honua-esri-assess/issues/52)) ([a3efdda](https://github.com/honua-io/honua-esri-assess/commit/a3efdda67361368e00f6212c821193af24259ae2))


### Documentation

* **operators:** add prerequisites and least-privilege access guide ([#41](https://github.com/honua-io/honua-esri-assess/issues/41)) ([5ced163](https://github.com/honua-io/honua-esri-assess/commit/5ced163a222fa142adb1ee322e9069d71f7c177f))

## [0.4.0](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.3.0...honua-esri-assess-v0.4.0) (2026-06-01)


### Features

* **footprint:** v0.2 dependency edges (webmap-&gt;service-&gt;layer) ([#32](https://github.com/honua-io/honua-esri-assess/issues/32)) ([#40](https://github.com/honua-io/honua-esri-assess/issues/40)) ([d1830cc](https://github.com/honua-io/honua-esri-assess/commit/d1830cc049a95cbb4ab5102f073f5ccaf058df29))
* **rbac:** authorized Admin-API RBAC/access export slice ([#30](https://github.com/honua-io/honua-esri-assess/issues/30)) ([#39](https://github.com/honua-io/honua-esri-assess/issues/39)) ([0eaa961](https://github.com/honua-io/honua-esri-assess/commit/0eaa96180e9f33dc45d108a8fc85b77f2ef3d5c4))
* **scan:** usage-ranked services + datastore binding-mode routing ([#31](https://github.com/honua-io/honua-esri-assess/issues/31)) ([#37](https://github.com/honua-io/honua-esri-assess/issues/37)) ([7dd9d7a](https://github.com/honua-io/honua-esri-assess/commit/7dd9d7a9d81eb9a5fa583a23deb65e6ab1a36e49))
* **verdict:** migratability verdict by shop profile ([#28](https://github.com/honua-io/honua-esri-assess/issues/28)) ([#36](https://github.com/honua-io/honua-esri-assess/issues/36)) ([cd2797b](https://github.com/honua-io/honua-esri-assess/commit/cd2797b4588b3c067c678a5f2c480dc22e835f72))


### Documentation

* **compliance:** add Esri IP and licensing clean-room guardrails ([#33](https://github.com/honua-io/honua-esri-assess/issues/33)) ([#35](https://github.com/honua-io/honua-esri-assess/issues/35)) ([90eab25](https://github.com/honua-io/honua-esri-assess/commit/90eab25a2a1f4a017770445f7715842e739a228e))

## [0.3.0](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.2.0...honua-esri-assess-v0.3.0) (2026-06-01)


### Features

* **cli:** wire pyogrio FileGDB workspace scanner to a scan filegdb-workspace command ([#26](https://github.com/honua-io/honua-esri-assess/issues/26)) ([9497864](https://github.com/honua-io/honua-esri-assess/commit/94978644d52f88f400321ac31d7e761b2862f2dd))


### Bug Fixes

* **build:** drop redundant schema force-include that breaks wheel build ([#34](https://github.com/honua-io/honua-esri-assess/issues/34)) ([87c4690](https://github.com/honua-io/honua-esri-assess/commit/87c469044fa7b957479c3ede6b950d98c427f205))
* declare click as an explicit runtime dependency ([0db51ec](https://github.com/honua-io/honua-esri-assess/commit/0db51ec36873cc33f17950f88c46052ce4812dfe))
* map Typer-vendored Click exceptions to exit codes ([b969985](https://github.com/honua-io/honua-esri-assess/commit/b9699858d2c99ccb61b100ef5c053dd82fb67ab9))

## [0.2.0](https://github.com/honua-io/honua-esri-assess/compare/honua-esri-assess-v0.1.0...honua-esri-assess-v0.2.0) (2026-05-23)


### Features

* E10: Add fixture-backed CI smoke test (#honua-esri-assess-10) ([d71ef0a](https://github.com/honua-io/honua-esri-assess/commit/d71ef0a9518e1888eb6ec39a76352a8d71eecbdf))
* E2: Publish EsriFootprint.json v0.1 schema and reference doc (#honua-esri-assess-2) ([f87920a](https://github.com/honua-io/honua-esri-assess/commit/f87920a8a8a13bbc2f1653d51ad78a76a7c07f48))
* E3: Document schema versioning and closed-product handoff contract (#honua-esri-assess-3) ([f6cba57](https://github.com/honua-io/honua-esri-assess/commit/f6cba574211f75bae501b9cba9086cb51b1b2ecf))
* E4: Implement read-only ArcGIS Online Portal scanner (#honua-esri-assess-4) ([c248705](https://github.com/honua-io/honua-esri-assess/commit/c2487053ce5f1568be27e6ca27a3511f294dd910))
* E5: Implement read-only ArcGIS Server REST scanner (#honua-esri-assess-5) ([acd49a1](https://github.com/honua-io/honua-esri-assess/commit/acd49a1df915517192ed2489334bb60be826a332))
* E6: Add license entitlement enumeration (#honua-esri-assess-6) ([74bfcdd](https://github.com/honua-io/honua-esri-assess/commit/74bfcdd11da5b036fd6dc893032871522fff1412))
* E7: Add FileGDB inventory path using license-compatible dependencies (#honua-esri-assess-7) ([12d339a](https://github.com/honua-io/honua-esri-assess/commit/12d339ace57e4fb80b7e80a8257c958c4e7876ab))
* E8: Generate Markdown readiness report and sample output (#honua-esri-assess-8) ([f1de24d](https://github.com/honua-io/honua-esri-assess/commit/f1de24d7ec6c11a41a58ba488872c3f07f506fd8))
* E9: Build scan CLI and package release path (#honua-esri-assess-9) ([4d9ead1](https://github.com/honua-io/honua-esri-assess/commit/4d9ead11f3201f14c0c9bf58da490919dccce325))

## 0.1.0 (Unreleased)

- Initial Typer command framework for `scan`, `schema`, `report`, and `version`.
- Package release path through release-please and PyPI Trusted Publishing.
- Bundled EsriFootprint v0.1 schema access for CLI validation.
