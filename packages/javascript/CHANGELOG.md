# Changelog

## [0.5.0-beta.0](https://github.com/honua-io/honua-migrate/compare/javascript-v0.4.0-beta.0...javascript-v0.5.0-beta.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* **javascript:** the codemod entry point, result and options types are renamed with no aliases, and migrated apps depend on @honua/sdk-client-compat instead of the deprecated compat package.

### Bug Fixes

* **deps:** bump the javascript group across 1 directory with 10 updates ([#297](https://github.com/honua-io/honua-migrate/issues/297)) ([b6eac38](https://github.com/honua-io/honua-migrate/commit/b6eac38eef31f79dcc3d2d4339f9b27f3877576f))
* harden migration parsing, SQL/query escaping, CRS, and path safety ([#314](https://github.com/honua-io/honua-migrate/issues/314)) ([172f080](https://github.com/honua-io/honua-migrate/commit/172f0804d35122dbc210ffc6b1c7a67529b813a8))
* honest outcomes for verdict, imports, apply and the JS widget kit ([#304](https://github.com/honua-io/honua-migrate/issues/304)) ([a399c17](https://github.com/honua-io/honua-migrate/commit/a399c17f5f1759f051656ae7718d9d9140ab7f40)), closes [#298](https://github.com/honua-io/honua-migrate/issues/298)
* **js-migration:** fail reconcile when a service does not answer for its layer ([7fa7472](https://github.com/honua-io/honua-migrate/commit/7fa74724c4d9d5e85c0036900a1a940fde458c1a))
* **js-migration:** fail reconcile when a service does not answer for its layer ([#311](https://github.com/honua-io/honua-migrate/issues/311)) ([85aa0c5](https://github.com/honua-io/honua-migrate/commit/85aa0c5795af193bede58688bb9cfec44a3d55e6))


### Code Refactoring

* **javascript:** move the codemod to @honua/sdk-client-compat ([#295](https://github.com/honua-io/honua-migrate/issues/295)) ([0965563](https://github.com/honua-io/honua-migrate/commit/096556396d384ef0fea4405765bd402bf4959251))

## [0.4.0-beta.0](https://github.com/honua-io/honua-migrate/compare/javascript-v0.3.0-beta.0...javascript-v0.4.0-beta.0) (2026-11-10)


### ⚠ BREAKING CHANGES

* use services geoservices-rest instead of services arcgis. The old route has no alias.

### Bug Fixes

* **deps-dev:** bump vitest from 4.1.11 to 5.0.5 in /packages/javascript ([#214](https://github.com/honua-io/honua-migrate/issues/214)) ([634b34b](https://github.com/honua-io/honua-migrate/commit/634b34bf0aae3b1d10fa74296bf36dd7bd816923))
* **js-migration:** restore non-ASCII characters lost in the engine import ([#208](https://github.com/honua-io/honua-migrate/issues/208)) ([beba9a8](https://github.com/honua-io/honua-migrate/commit/beba9a845c5461e70fe98ed4553be99629293643))
* rename the service migration command to GeoServices REST ([#252](https://github.com/honua-io/honua-migrate/issues/252)) ([61487f0](https://github.com/honua-io/honua-migrate/commit/61487f04d0d1d074504d50ee74a9fe49fe49b9de))

## [0.3.0-beta.0](https://github.com/honua-io/honua-migrate/compare/javascript-v0.2.0-beta.0...javascript-v0.3.0-beta.0) (2026-10-18)


### ⚠ BREAKING CHANGES

* **javascript:** align migration with SDK 0.2.3

### Bug Fixes

* **javascript:** align migration with SDK 0.2.3 ([bba9754](https://github.com/honua-io/honua-migrate/commit/bba975460266af0227cc851a0ac8f0d146997e3f))

## [0.2.0-beta.0](https://github.com/honua-io/honua-migrate/compare/javascript-v0.1.7-beta.0...javascript-v0.2.0-beta.0) (2026-10-11)


### Features

* **js-migration:** emit one widget-kit registration before hosted widgets ([#188](https://github.com/honua-io/honua-migrate/issues/188)) ([2c97093](https://github.com/honua-io/honua-migrate/commit/2c9709300bb4dc939708777a74017191a89a1a87))


### Bug Fixes

* **javascript:** align migration runtime with stable SDK releases ([#198](https://github.com/honua-io/honua-migrate/issues/198)) ([27d6d44](https://github.com/honua-io/honua-migrate/commit/27d6d443e1048fb250f6e60dcabe548e9c35c9d9))
