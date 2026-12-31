---
type: concept
title: "IP and licensing guardrails"
description: "The engineering policy that keeps assessment and migration clear of the source vendor's intellectual property and license terms. Not legal advice, but the rules the tooling is built to."
resource: "https://github.com/honua-io/honua-migrate/blob/trunk/docs/compliance/ip-and-licensing-guardrails.md"
tags: [compliance, licensing, policy]
---
# IP & Licensing Clean-Room Guardrails

> **Not legal advice.** This document is engineering policy guidance for
> contributors. It records the project's standing posture so that routine
> changes stay defensible by default. It is **not** a legal opinion and does not
> substitute for counsel. Legal determinations — including any close call on
> fair use, licensing, trademark, or comparative-claims publishing — are owned
> by legal counsel, not by this repository or its maintainers. When in doubt,
> stop and escalate rather than guess.

This is the documentation deliverable of the coordination epic
[#33](https://github.com/honua-io/honua-migrate/issues/33).
The epic itself stays open as a living coordination surface for per-ticket
constraint review and counsel sign-offs; this doc captures the durable policy
those activities apply.

## TL;DR

- **API reimplementation is not constrained here.** Reimplementing the source
  platform's documented web APIs (GeoServices REST, portal and sharing REST, `generateToken`,
  the JavaScript map API compatibility shim) is fair use of functional interfaces
  under *Google LLC v. Oracle America, Inc.*, 593 U.S. 1 (2021). We do not gate
  this work.
- **The real exposure is elsewhere.** Guard proprietary **file formats**,
  vendor-licensed **data/content**, proprietary creative **assets** (symbols,
  fonts), software **EULA** terms, and **benchmark/comparison** publishing.
- **Clean-room provenance is mandatory** for format and protocol work: build
  from published specs or independent community readers only. Never decompile,
  disassemble, or run licensed vendor software to learn internals.
- **Per-ticket checklist** (below) applies whenever a change touches formats,
  data, assets, or benchmarks. Benchmark/comparison publishing is gated on
  counsel sign-off.

## Scope

This repo's read-only assessment (`honua-migrate assess`) reads source metadata. The guardrails below are written for the broader Honua
migration backlog (the tickets listed under "Applies to") and apply to any
contribution in this repo that touches the exposure areas. Use them as the
default posture; counsel decisions override them.

## 1. API reimplementation is fair use — not constrained

Reimplementing the **functional interface** of a vendor's documented web APIs is
treated as fair use of an API, consistent with *Google v. Oracle* (2021), where
the Supreme Court held that reuse of a software interface's declaring
code/structure to build new, interoperable functionality was fair use.

Concretely, the following are **not** gated by this policy:

- **GeoServices REST API** request/response shapes, query/edit operations, and
  endpoint paths.
- **Portal / Sharing REST API** endpoints and item/group/user models needed for
  interoperability.
- **`generateToken`** and equivalent auth-flow endpoints.
- A **JavaScript map API compatibility shim** that exposes a compatible
  client-facing surface.

What this permits: independently implementing those interfaces so existing
clients and content interoperate with Honua. What it does **not** permit: copying
the vendor's *implementation* source, copying non-functional creative material, or
ignoring the format/data/asset/EULA guardrails below just because an API is
involved. "It's an API" is not a blanket waiver — it scopes only the
interface-reimplementation question.

## 2. Real exposure areas to guard

### 2.1 Proprietary file formats (clean-room)

Some source formats are proprietary and/or read through licensed vendor SDKs. Build
support **clean-room**:

- **Allowed sources:** publicly published format specifications, open standards
  (e.g. OGC), and independent open-source community readers/writers with
  compatible licenses (e.g. GDAL/OGR `OpenFileGDB`).
- **Forbidden sources:** decompiling, disassembling, or reverse-engineering
  licensed vendor binaries; running licensed vendor software (desktop products,
  the closed FileGDB SDK, etc.) for the purpose of learning a format's internal
  structure; copying layout details from vendor SDK headers or sample code whose
  license forbids it.
- **File GDB specifically:** read via **GDAL `OpenFileGDB`**, not the closed
  FileGDB SDK. This repo already follows that rule: `scan filegdb-workspace`
  reads through `pyogrio`/GDAL (see the [README commands](../../README.md#commands)),
  and no closed-product code is vendored.
- **Other formats in the backlog:** I3S/SLPK, tile cache packages (`.tpk`/
  `.tpkx`), web map / web scene JSON, mobile map packages, and similar — same
  rule: published spec or community reader; never decompile/run-to-learn.

### 2.2 Vendor-licensed data and content (no rehosting)

- Do **not** rehost, redistribute, or bundle vendor-licensed datasets, basemaps,
  imagery, geocoding/routing reference data, or other content delivered under a
  vendor subscription/EULA.
- Scanning or referencing a customer's *own* content in place (read-only, as this
  tool does) is fine; copying that content into Honua-operated storage or
  fixtures is not.
- Test fixtures must use synthetic or clearly-licensed sample data — never a
  copy of vendor-provided content.

### 2.3 Proprietary creative assets (no embedding)

- Do **not** embed or redistribute a vendor's proprietary **symbol sets**, **icon/
  marker libraries**, **fonts/glyphs**, **color ramps as creative works**, or
  **cartographic styles** that are protected creative material.
- Symbology *translation* (mapping a source symbol definition to a Honua
  equivalent at runtime, server-side) is an interface/data-shape activity and is
  generally fine — but the **artwork** itself (the actual glyph/font/marker bytes)
  must come from an appropriately licensed or original source, not from a vendor's
  proprietary asset libraries.

### 2.4 Software EULA terms

- Respect the terms of any vendor software a contributor has licensed. In
  particular, do not use licensed vendor software in ways its EULA prohibits
  (notably reverse engineering / benchmark-publishing clauses) as an input to
  this project.
- Do not vendor code from licensed vendor SDKs into this repo.

### 2.5 Benchmark / comparison publishing (counsel-gated)

- Any **published** vendor-vs-Honua benchmark, performance-parity claim, or
  feature/accuracy comparison must be **gated behind legal counsel sign-off**
  before publication. Commercial software EULAs commonly restrict benchmark
  publication, and comparative claims carry trademark/advertising-law exposure.
- Internal measurements used only to guide engineering are fine; the gate is on
  *external publication* of comparative claims.

### 2.6 Trademarks

- Do not use another vendor's marks in user-facing material. Describe the source
  by its role or by the open specification it serves (GeoServices REST, hosted
  portal, file geodatabase).
- Exact identifiers that the specification, a file format, or the source code
  being migrated requires stay as they are, in code formatting.

## 3. Per-ticket compliance checklist

Apply this when a change touches **formats, data, assets, or benchmarks**. For
backlog tickets, mirror the relevant items into the ticket's
**Compliance Constraints** section so the constraint travels with the work.

- [ ] **Does this touch a proprietary file format?** If yes, confirm the
      implementation is built from a published spec or an independent community
      reader (e.g. GDAL `OpenFileGDB`) — and that no licensed vendor binary was
      decompiled or run to learn the format. Record the provenance (see §4).
- [ ] **Does this read/move vendor-licensed data or content?** If yes, confirm it
      is read-only/in-place and that no licensed data/content is rehosted,
      bundled, or copied into fixtures.
- [ ] **Does this embed creative assets?** If yes, confirm no proprietary vendor
      symbols, fonts/glyphs, markers, or styles are embedded; assets are
      original or appropriately licensed.
- [ ] **Is licensed vendor software involved as an input?** If yes, confirm the use
      does not violate that software's EULA (especially reverse-engineering and
      benchmark clauses).
- [ ] **Does this publish a benchmark or comparative claim?** If yes, **stop and
      route to legal counsel for sign-off before publication.** Do not merge the
      publishing artifact until sign-off is recorded.
- [ ] **Do another vendor's marks appear in user-facing output?** If yes, reword
      by role or specification unless the mark is a required identifier.
- [ ] **Unsure on any item?** Escalate to maintainers/counsel rather than
      guessing. Default to the more conservative interpretation.

## 4. Clean-room provenance expectations

For format and protocol work, capture provenance so the clean-room posture is
auditable:

- **Cite the source** of every format/protocol detail: link the published spec,
  standard, or the upstream community reader/writer used. Prefer durable links
  and pin versions where practical.
- **State what was NOT used:** the implementation did not rely on decompiling,
  disassembling, or running licensed vendor software to learn internals.
- **Keep a paper trail:** a short provenance note in the PR description (or the
  ticket's Compliance Constraints section) is sufficient — e.g. "File GDB reads
  use GDAL `OpenFileGDB`; format understanding from the GDAL driver docs and the
  published specification; no closed FileGDB SDK or licensed desktop software used."
- **Separation of concerns:** where feasible, keep interface/spec study separate
  from implementation so the lineage is clear.

## 5. Relationship to epic #33

Epic #33 coordinates these guardrails across the migration backlog. Per its
scope:

- **In scope for the epic:** per-ticket constraint coordination, maintaining the
  clean-room provenance posture, and the counsel-review gate for
  benchmark/comparison publishing.
- **Out of scope for the epic:** legal advice / final legal determinations
  (counsel owns those) and direct implementation in the parent epic.

This document is the epic's durable policy artifact. The epic remains open for
ongoing per-ticket coordination and counsel sign-offs.
