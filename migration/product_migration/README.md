# Product Migration (RMS -> Lightspeed via Colab)

This folder contains the product-migration pipeline for the Hobby Corner RMS-to-Lightspeed cutover.

## Current notebook

- Notebook version: `2026-10-16-v42`
- Branch: `product-migration-colab`
- Authoritative RMS source: `/content/drive/MyDrive/Hobby Corner Migration/HCDB Test Items.csv`
- Legacy RMS candidate Google Sheet: emergency fallback only; disabled by default with `ALLOW_LEGACY_SOURCE_FALLBACK = False`.
- Operational mapping workbook: `LS: importer`
- Dedicated review workbook: `Flagged Migration Items`

## Ground rules

- RMS on-hand quantity is **never** imported as opening Lightspeed inventory.
- Opening inventory comes from the full physical inventory performed at cutover.
- RMS quantity is used only as a migration-selection signal.
- The notebook fails closed when the authoritative Drive CSV is missing unless legacy fallback is deliberately enabled.
- The current RMS bridge schema, required item ID/SKU/description values, and unique RMS Item IDs are validated before mapping analysis.
- Lightspeed supplier/category destinations come from the current `LS: importer` mappings/UUID data and retained supplier list, not from guessing raw RMS names.
- Conflicting duplicate category, supplier, brand, or UUID mapping rows stop setup instead of using a last-row-wins rule.
- Unmapped or ambiguous category, supplier, brand, identifier, or source-code values go to `REVIEW`; they are not allowed into a controlled write batch.
- `General > No Category` is a visible review label only. It does not count as an approved category mapping.
- Blank RMS primary suppliers remain unresolved/review even when a review row proposes `Other`.
- Named suppliers are mapped to `Other` only when that conversion is explicitly approved; stale blank-disposition `Other` rows are not trusted.
- Exact retained/current supplier names are preferred over stale `Other` mappings. Missing supplier UUIDs are resolved read-only from Lightspeed by exact name and cached when found.
- A nonblank RMS brand must resolve to `Brand ID Map` before the product becomes write-eligible.
- Inactive items with RMS quantity > 0 remain migration candidates, but reorder values are forced to 0.
- DoNotOrder items have reorder values forced to 0.
- Default reorder suppression starts after 12 months without a reliable sale.
- Games Workshop items receive special review because part numbers may be reused.
- Strong source-identity conflicts such as a valid barcode that conflicts with a GTIN-like item code are forced to review.
- Product-code collisions between migration candidates are detected across SKU, UPC and RMS aliases and forced to review before batch selection.
- The pipeline supports dry-run, controlled test batches, restart/resume, status logging, a permanent run history, and a failure review queue.
- Controlled product-write and reorder helpers enforce an absolute hard cap of 20 writes per invocation.
- Controlled product writes reject any payload containing outlet/on-hand inventory fields.
- Bulk processing will run in Google Colab Pro; GitHub remains the source of truth.

## Source validation

The current bridge export is expected to contain the full 38-column product schema produced by `rms_bridge/bridge.ps1`, including source IDs, RMS classification, primary supplier and SupplierList fields, cost/retail fields, activity/reorder fields, descriptions, brand, picture, weight, UPC and aliases.

Setup stops before mapping analysis when:

- the authoritative CSV is missing and legacy fallback is not explicitly enabled;
- required bridge columns are missing;
- RMS Item ID, SKU, or Description is blank;
- RMS Item ID is duplicated.

The fresh export reviewed on 2026-10-16 contains 54,255 product rows.

## Mapping behavior

### Category

`Mapping` is the RMS Department + RMS Category -> Lightspeed category-path source. `Cat ID` supplies the Lightspeed UUID for the exact resolved path.

A category is considered mapped only when there is an explicit nonblank RMS mapping **and** the resulting path has a `Cat ID` UUID. Missing category UUIDs are moved to review.

An unmapped source classification is shown as `General > No Category` for review visibility, but remains `Category_Mapped=False` and cannot be selected for a write batch.

Legacy/system classifications intentionally excluded from migration remain `EXCLUDE` rather than creating mapping work.

### Supplier

The primary RMS supplier is `Item.SupplierID`; secondary SupplierList relationships are not used to choose the primary supplier.

Supplier resolution order is:

1. explicit approved RMS -> Lightspeed supplier mapping;
2. exact current name in `Supplier ID Map`;
3. exact retained name in the `Supplier` template, followed by exact read-only Lightspeed UUID resolution;
4. otherwise `REVIEW`.

Blank source suppliers and unresolved named suppliers are never silently changed to `Other`.

For supplier cost, the payload uses the first **positive** value in this precedence:

1. `RMS_SupplierListCost` for the RMS primary supplier;
2. `LastCost`;
3. item `Cost`;
4. `ReplacementCost`;
5. compatible fallback cost fields.

Zero placeholders do not mask a later real cost. When RMS has no positive cost, supplier price is omitted and the controlled preview marks supply cost as missing.

### Brand

A blank RMS brand is allowed. A nonblank brand must resolve exactly in `Brand ID Map`; otherwise the row is `REVIEW`.

### Product identity and names

The migration uses `RMS_WebDescription` as the family name only when it can be corroborated against the RMS Description / ExtendedDescription. If a web title cannot be corroborated, it receives a non-blocking `web_description_untrusted` warning and the product name falls back to the RMS Description.

This avoids both failure modes seen during testing:

- blindly using stale NitroSell/PAM titles from another product; and
- blocking large numbers of legitimate products whose RMS descriptions are abbreviated.

Strong barcode identity conflicts remain blocking review conditions.

### Product codes

- RMS SKU is written as a `CUSTOM` product code.
- 12-digit numeric codes are typed as `UPC`.
- 8- and 13-digit numeric codes are typed as `EAN`.
- 14-digit numeric codes are typed as `ITF`.
- Other aliases remain `CUSTOM`.

Source-internal product-code collisions are detected before batch selection. The 2026-10-16 export audit found one duplicate SKU and six colliding code values among migration candidates; affected rows are routed to review.

## Controlled create verification

The exact-SKU pre-create duplicate lookup uses the current `/api/2026-10/products` endpoint.

After a controlled product-family create, the writer reads the created family/product back from Lightspeed and verifies:

- family name
- long description
- category UUID
- brand UUID
- SKU/UPC/EAN/ITF/alias codes
- supplier UUID
- supplier item code
- supplier price
- retail price
- weight and weight unit
- active flags
- family image when an image was requested

Any field mismatch changes the result to `ERROR` and records the mismatch rather than treating the create as verified.

A final-cutover preflight against **all existing Lightspeed product codes**, not only exact SKU, remains a required/recommended safeguard before the full catalog migration.

## Reorder behavior

Lightspeed reorder configuration uses `MIN_MAX`:

- proposed RMS reorder point -> Lightspeed minimum/reorder point
- proposed RMS restock level -> Lightspeed target maximum

The reorder helper reads current inventory immediately before and after the update and raises a safety failure if on-hand changes.

## Review outputs

The migration writes/maintains:

- `LS: importer / Migration Review` — compatibility review view.
- `LS: importer / Migration Unmapped Categories` — ranked category gaps.
- `LS: importer / Migration Unmapped Suppliers` — ranked supplier gaps.
- `LS: importer / Migration Unmapped Brands` — ranked brand UUID gaps.
- `LS: importer / Migration Failure Review` — failed controlled writes.
- `Flagged Migration Items / Flagged Items` — dedicated durable review queue with mapping/identity/code-collision reasons and manual review fields.

Manual review fields and the existing Review Status column position are preserved when the dedicated flagged workbook is synchronized.

## Planned flow

1. Load and validate the authoritative RMS Drive export.
2. Load current `LS: importer` category, supplier, brand and UUID data.
3. Normalize source fields and reject conflicting duplicate mappings.
4. Apply migration/reorder/source-identity/code-collision rules.
5. Resolve category/supplier/brand eligibility.
6. Send unresolved or ambiguous rows to `REVIEW`.
7. Build a varied, fully mapped dry-run preview.
8. Run a bounded controlled live batch of at most 20 products and perform full read-back verification.
9. Review test results, flagged items, images, and reorder behavior.
10. Delete controlled test products before final cutover when explicitly authorized.
11. Run the full migration with resumable batching after final approval.
12. Perform physical inventory in Lightspeed to establish on-hand quantities.

## Current policy decisions still open

- Inactive RMS items with quantity > 0 are migration candidates, but controlled payloads currently set `active.in_store=True`. Decide whether final cutover should preserve RMS inactive state in Lightspeed.
- Controlled payloads currently set `active.ecwid=False`. Online-channel activation is a separate cutover decision.
- Tags are not currently part of the RMS migration payload.
- `DEFAULT_RMS_WEIGHT_UNIT = 'LB'` remains the migration assumption because RMS does not export an explicit weight-unit field. Source values are consistent with that assumption, but it should remain documented as an assumption.
- Full existing-Lightspeed code-collision preflight beyond exact SKU must be completed before final catalog cutover.

## Notes

Category/supplier mappings can change while migration cleanup continues. The pipeline always reads the latest live mapping data at execution time.

No production Railway deployment is required for the Colab migration notebook.


## Current notebook configuration

As of 2026-10-16, the audited notebook version is `2026-10-19-v55`.

- Authoritative RMS source: `My Drive/Hobby Corner Migration/HCDB Test Items.csv`.
- Legacy RMS candidate Google Sheet is emergency-only and `ALLOW_LEGACY_SOURCE_FALLBACK` defaults to `False`; setup fails closed when the Drive CSV is missing.
- Operational mapping workbook: `LS: importer`.
- Dedicated review workbook: `Flagged Migration Items` / `Flagged Items`.
- Product test batch is controlled by `TEST_BATCH_SIZE`; `MAX_TEST_WRITES` follows that value, with no separate fixed product cap.
- Reorder test cap: 5.
- All live-write switches default to `False`.
- RMS item quantity is selection-only and opening inventory remains hard-coded to zero.

Supplier-cost precedence for the controlled payload is the primary-supplier `RMS_SupplierListCost` when available, followed by legacy item-level cost fields.


## Brand resolution

- RMS/source brand values are resolved through `LS: importer / Brands` before UUID lookup.
- `Clean Brand Name` is the canonical Lightspeed brand name.
- `Combine` is an RMS/source alias that maps to the canonical clean name.
- Exact canonical names are then resolved against the complete paginated Lightspeed brand list.
- `ENABLE_MISSING_BRAND_CREATE` follows `ENABLE_PRODUCT_CREATE_TEST`. Missing brands are created just-in-time only for products actually selected into the live write batch; brands with no selected migrating product are never created.
- Brand creation uses `POST /api/2026-04/brands`, then re-reads Lightspeed and writes the verified UUID into `Brand ID Map`.
- The workflow never renames, merges, or deletes existing Lightspeed brands automatically.


## Live product API compatibility

- The migration notebook keeps a product-family-shaped internal payload so field ownership remains explicit and migration logic is ready for the Lightspeed 2026-10 model.
- Hobby Corner's live retailer currently returns 404 for the 2026-10 product endpoints.
- Controlled writes therefore use a live legacy product API adapter: duplicate lookup and create/read-back use `/api/2.0/products`, with standard-product fields translated at write time.
- Image upload uses the supported legacy `/api/2.0/products/{product_id}/actions/image_upload` endpoint.
- Failed test rows with `Status=ERROR` are not treated as previously migrated SKUs and remain eligible for future batches.


## Supplier, category, Games Workshop, and aging-stock policy

- A named RMS supplier with no explicit migration mapping falls back to the canonical Lightspeed supplier `Other`. Blank RMS primary suppliers remain review-only.
- Exact retained/current supplier names still take precedence over `Other`.
- Games Workshop is no longer blanket-routed to REVIEW. Its products follow the same category/supplier/product rules as everything else; genuine barcode or source-code collisions still trigger REVIEW.
- Aging inventory with positive RMS quantity and no reliable sale within 12 months receives the migration tag `Aging Stock`. This is not itself a review flag.
- The `Aging Stock` Lightspeed tag is resolved/created only if a selected live-write product actually needs it, and its tag ID is sent in the product create payload.
- Added explicit category mappings for blank-category `Outdoor Toys -> Toys > Outdoor Toys` and `Other > Clothing -> General > Clothing`.


## Migration private flags and category recovery

- Migration annotations are stored in a hidden product custom field named `migration_flags`, not in Lightspeed item tags.
- The custom field is created as a hidden product string field and currently records values such as `Aging Stock`, `Missing Picture`, and `Picture Replacement Needed`.
- Aging/picture annotations do not by themselves block migration or move products to REVIEW.
- When an exact RMS Department + Category mapping is absent, the analyzer may recover by RMS category name against the Lightspeed category catalog only when that category resolves to one unique destination. Exact segment matches win; unique compact-prefix matches such as `3D -> 3D Puzzles` are permitted.
- The RMS bridge uses the connected RMS database's `Item`/Department/Category/Supplier/Alias data for core product fields, while `RMS_WebDescription` is sourced only from `HQcorp.dbo.nitroasl_pamtable.WebDescription`. The HQ PAM join uses the store Item's `HQID` (`PAM.ItemID = I.HQID`), not the store-local `Item.ID`. The product-web diagnostic shows both the incorrect store-ID lookup and the correct HQID lookup for known problem SKUs including `GW48-111`.


### HQ PAM export regression guard
- Notebook v52 hard-stops if the RMS CSV still contains the known bad `GW48-111` -> `Tenfold Dungeon` WebDescription produced by the old `PAM.ItemID = Item.ID` join.
- A freshly regenerated CSV from the corrected bridge should show a blank WebDescription for `GW48-111`, causing migration to use RMS Item.Description (`Space Marine Dice`) as the product name.


### v53 controlled-test and reorder fixes
- Default controlled product test batch is now 50, with `MAX_TEST_WRITES = TEST_BATCH_SIZE`; helper defaults are also 50 so there is no hidden 20-item fallback.
- Setup prints requested size, eligible READY/mapped count, eligible count after prior-success exclusions, and the number of prior successful SKUs excluded. If fewer than requested are selected, the notebook explains that eligibility/exclusion count rather than implying a hard cap.
- Reorder testing now allows a newly created zero-stock product to have no pre-existing outlet inventory record. Missing pre-write inventory is treated as zero on hand, the 2026-04 reorder-point upsert is applied, and the resulting inventory record is required to read back with unchanged quantity and the requested MIN_MAX values.


### v54 inventory-tracking and batch-size fixes
- New legacy product creates now send `has_inventory: true`, preserving the internal `track_inventory: true` setting so Lightspeed's Track inventory checkbox is enabled.
- Product read-back now verifies `has_inventory` is enabled.
- Reorder testing repairs older migration-test products that were created without inventory tracking by calling the legacy 2.1 product update with `common.track_inventory = true`, verifies `has_inventory`, then applies reorder settings.
- `MAX_REORDER_TEST_WRITES = TEST_BATCH_SIZE`. Helper functions no longer contain fixed numeric write limits; notebook batch controls are derived from the configured test batch size.


### v55 live category UUID reconciliation
- Setup now audits every intended Lightspeed path from the Mapping sheet against the live 2026-07 product-category hierarchy before product analysis.
- `Cat ID` is refreshed from live Lightspeed UUIDs after a successful audit/reconcile; it is a cache, not the authority.
- A `Category UUID Audit` tab records MATCH, MISSING_FROM_CAT_ID, UUID_MISMATCH, ALTERNATE_PATH, DUPLICATE_LIVE_PATH, MISSING_PARENT, MISSING_ROOT, CREATED_VERIFIED, and CREATE_NOT_VERIFIED outcomes.
- Safe creation is limited to a truly missing leaf beneath an already verified parent path. If the same leaf exists anywhere under another live hierarchy (including another Level 1), no category is created and the row is flagged ALTERNATE_PATH for review.
- Existing categories are never moved, renamed, deleted, or re-parented by this reconciliation.


### v60 category mapping source hardening
- The `Mapping` tab is now explicitly authoritative for RMS Department/Category -> Lightspeed category paths instead of relying on first-match sheet discovery.
- Setup prints the selected category mapping tab, entry count, and a regression probe requiring `Trains + HO Scale -> Classic Hobby > Trains > HO Scale`.


### v63 migration workspace centralization
- Operational migration tabs now live in the dedicated Flagged Migration workbook rather than `LS: importer`.
- `LS: importer` remains the authority for category/supplier/brand mapping and UUID reference data.
- Preserved in Flagged Migration: Migration Run Results, Migration Run History, Migration Failure Review, and Category UUID Audit.
- Current review/gap/test tabs are clean workspaces and are replaced by their owning notebook cells.
- Added a Migration Guide tab describing which tabs are current snapshots versus append-only history.


### v64 failure-prevention hardening
- Controlled product creates now immediately repair and verify inventory tracking through legacy `PUT /api/2.1/products/{id}` using `common.track_inventory=true` before final product verification.
- Product payload building rejects SKUs containing characters outside Lightspeed's accepted SKU pattern before any API write.
- Live Cat ID hierarchy is split into leaf and parent paths; mappings to parent categories are moved to REVIEW and parent UUIDs are excluded from the payload UUID map.
- Added `Category Leaf Audit` to the Flagged Migration workbook.
- Supplier UUID resolution now audits every mapped supplier against the full paginated live Lightspeed supplier catalog, corrects stale cached UUIDs on exact-name matches, and reports near-name suggestions for unresolved suppliers without auto-mapping them.
- Added `Supplier UUID Audit` to the Flagged Migration workbook.


### v65 parent-category fallback restoration
- If an RMS mapping has no explicit level-3 destination and its mapped Lightspeed path is a parent, setup now routes it to a verified fallback leaf named `Other <parent name>` under that exact parent.
- Example: `Games > Trading Card Games` becomes `Games > Trading Card Games > Other Trading Card Games`.
- Existing explicit level-3 mappings always win and are never replaced by this fallback.
- Missing fallback leaves are created only through the existing safe category reconciliation flow, then re-read and verified before the in-memory category map is changed.


### v66 pre-test migration hardening
- Blank or unmapped RMS primary suppliers now intentionally use the live Lightspeed supplier named `Other`; explicit mappings to `Other` are no longer overridden by names found only in the supplier template.
- Supplier UUIDs, including `Other`, are reconciled by exact normalized name against the full live supplier catalog before preview/write.
- Brand UUIDs are now reconciled for every used canonical brand, including stale cached UUID correction and near-name diagnostics; just-in-time brand creation remains limited to the selected controlled write batch.
- Known products that were created by an earlier migration run but recorded in `Migration Failure Review` can be safely re-verified/repaired instead of being immediately skipped as duplicates. Other pre-existing Lightspeed products remain untouched.
- Invalid Lightspeed SKU characters are routed to REVIEW before test selection.
- Category creation now treats the exact full hierarchy path as authoritative; the same leaf name under a different parent no longer blocks creation.
- Live category reads now paginate beyond 1,000 categories using the product-category ID cursor.
- The Mapping/RMS-D&C reference was extended for safe aliases and blank-category fallbacks without breaking the Mapping spill formula.
- After the cleanup, only five Department/Category combinations (15 candidate products) remain intentionally unresolved because one shared destination would be ambiguous.
- Status: implemented; runtime verification pending v66 setup and a controlled test batch.


### v67 supplier/category disposition cleanup
- Legacy `Horizon Hobby Rockets` now routes conditionally: in-stock Estes-branded items use live supplier `ESTES`; all other rows use `Other`.
- The stale cached `Horizon Hobby Rockets` supplier UUID was removed from Supplier ID Map; an explicit migration mapping documents the conditional rule.
- Added a setup regression probe that fails closed if Horizon Hobby Rockets routing deviates from the rule.
- The five previously ambiguous low-volume category combinations now have explicit fallback destinations:
  - Tools & Paints / blank -> General > Other
  - Other / blank -> General > Other
  - Media / blank -> General > Other
  - Media / Construction -> General > Other
  - Toystore / Telescopes & Accessories -> Toys > Other Toys
- `General > Other` is intentionally created/verified by the existing safe category reconciliation flow if missing.
- Future unmapped category pairs remain review-visible; these explicit fallbacks do not suppress newly emerging high-volume mapping gaps.
- Status: implemented; runtime verification pending v67 setup/test.


### v68 source freshness and new-dimension audit
- The RMS bridge product export now writes a matched `.manifest.json` sidecar containing the UTC export time, CSV SHA-256, exported row count, and direct RMS snapshot counts for Item, Supplier, Department, Category, Alias, SupplierList, distinct brands, and latest Item.LastUpdated.
- Notebook setup requires the manifest by default, verifies the CSV hash and row count, and fails closed when the authoritative export is older than `MAX_RMS_EXPORT_AGE_HOURS` (default 6 hours).
- Setup now produces a `Source Freshness Audit` identifying source departments, department/category pairs, suppliers, and manufacturers/brands that are present in the fresh RMS export but absent from current migration mappings/reference data.
- This audit intentionally reports new named suppliers even though v67 may otherwise fall them back to Lightspeed `Other`; newly-added real suppliers therefore cannot pass unnoticed.
- New SKUs/items and aliases are included by the fresh full-table RMS export and continue through existing identity/collision validation.
- Status: implemented in source; requires the next RMS export to copy the CSV and its manifest sidecar together. No production Lightspeed writes are performed by these checks.


### v69 — pre-analysis live supplier discovery and export-count gate (2026-12-03)

- Fetch the full paginated live supplier catalog once before candidate analysis, then reuse that exact catalog for destination UUID verification. Explicit aliases (including Other), canonical sheet names and the Horizon Hobby Rockets/ESTES rule retain precedence. A primary supplier absent from both reference tabs is routed by a unique exact normalized live name; no manual UUID entry or supplier creation is necessary. Only verified destination UUID corrections are cached.
- Multiple live UUIDs under an otherwise unmapped exact name hold affected non-EXCLUDE products in REVIEW; near names are diagnostic only. Truly unmatched named suppliers retain the v67 Other fallback (owner policy decision pending) and receive a visible discovery status, source freshness audit row and migration review flag. Blank primary suppliers retain existing fallback behavior. Explicit do-not-migrate source dispositions are not auto-discovered; secondary supplier relationships are not used.
- Source Freshness Audit now distinguishes newly discovered, ambiguous and unmatched suppliers; known canonical supplier references no longer generate false new-supplier alerts. An explicitly empty brand reference now reports every named source brand. Setup rejects a mismatch between direct RMS Item count, manifest export count and loaded rows, or an empty authoritative export.
- Category creation is OFF by default. Lightspeed setup is read-only with all write flags off, but existing Google Sheets cache/audit writes still occur. Existing authorized category reconciliation can be enabled explicitly.
- Offline regression tests: `python -m unittest discover -s migration/product_migration -p 'test_v69.py' -v` (pandas and requests required). No live calls are used by these tests.
- Limitations: the v68 bridge still exports and counts in separate SQL reads; this is a count gate, not a consistent snapshot or full prior-run delta, and unused master records still need a later dedicated export. Final cutover remains blocked pending source reconciliation and explicitly authorized controlled testing.


### v70 — verified export archives and optional baseline delta (2026-12-03)

- Default setup reads and rechecks the exact CSV bytes used for analysis against the freshness manifest. A validated full export is archived as a matched CSV/manifest pair in `Hobby Corner Migration/Catalog Snapshots/<manifest-hash>/HCDB Test Items.csv`; existing archives are never replaced. This is a product-only source observation, not a full RMS backup or cutover acceptance.
- `RMS_BASELINE_CSV` defaults blank. After reviewing a prior valid snapshot, explicitly set it to that archived CSV path. It must have a matching manifest, the same RMS source database, the same export schema and a timestamp no newer than the current export. Older baselines may be used only for comparison, not as current migration input. No baseline is silently accepted or advanced.
- Comparison uses stable RMS Item ID, tracks new/changed/removed records and changed field names, preserves leading zeros and shows previous/current SKU, supplier, department, category, brand, UPC and aliases. Quantity changes are recorded only as source selection changes; no inventory values are imported. Removed products are reported, never deleted. An audit-only CSV with current migration status and both source SHA256 hashes is saved under `Catalog Deltas`; affected status counts are printed in Colab. Blank baseline means NO BASELINE SELECTED, not "no changes".
- Missing parent fallback category leaves in read-only mode now continue to the existing missing-UUID REVIEW gate rather than stopping setup; explicitly authorized category creation still fails if verification fails.
- Offline tests: `python -m unittest discover -s migration/product_migration -p 'test_v*.py' -v`.
- Remaining limitation: this compares referenced product data only; unused supplier/department/category master records and orphaned alias/supplier-list records still need direct master-table export/reconciliation. v68 bridge reads are not a transactionally consistent snapshot. The owner must validate a fresh export and real Lightspeed read-only setup before any controlled writes.


### Migration Preflight M1 — local grouped review (2026-12-03)

Additive development milestone; v70 notebook and migration writer unchanged. This is a local browser report, **not deployed** and not a commit tool. A downloaded current LS: importer XLSX is required (the old attached workbook is historical only). Install Python 3.11+ and dependencies:

```powershell
python -m pip install pandas requests openpyxl
python migration/product_migration/preflight.py --csv "C:\path\HCDB Test Items.csv" --workbook "C:\path\LS importer.xlsx" --output rms-preflight.html
```

The matching manifest must be beside the CSV; existing v70 age/hash/count/schema checks and leading-zero preservation apply. Open the generated HTML locally. Use `--live` to read paginated supplier/brand/category references with authorized Lightspeed credentials (environment variables LIGHTSPEED_DOMAIN/LIGHTSPEED_TOKEN or hidden token prompt). No API write, Sheet write, inventory import, product create or deployment is performed. Use a read-only token where available. The live adapter uses existing supplier/category reads with category creation disabled; brand read follows existing endpoint and version cursor conventions. Workbook-only scans label known mappings CACHED rather than verified.

Default **Needs review** hides resolved and cached-consistent mappings and excluded-only discrepancies. Toggle them explicitly. The report groups supplier by source ID/name, brand by normalized name, category by source department/category IDs/names, and product code collisions by conflicting code. Inspect affected rows, search destinations, stage a mapping/create/exclude/hold proposal and download JSON with source/workbook hashes. No automatic changes, no live commit, no approved cutover. Creation and exclusion are proposals only. Local files contain product data; do not upload publicly. Report generation refuses overwrite. Decisions are lost on page reload unless exported.

Known limitations: no live existing-product-code sweep, image filesystem checks, direct unused master/orphan audit, customer review or provider commit integration yet; preliminary READY/REVIEW/EXCLUDE counts are from existing analysis, not full notebook UUID/write gates. Live mapping data may change after capture. Cached workbook formula values may be stale; verified latest mapping workbook must be used. Horizon Rockets v67 conditional policy retained and must be explicitly replaced in code/policy if the owner chooses a different rule. Product identity exceptions require ownership review; no blanket barcode reassignment. January P0 customer/Rewards continuity remains separate. Next M2: test real read-only report with fresh export, implement durable draft sessions and revalidated mapping-only commit plan, then separately authorized reference creation and final Colab recheck. Do not create a parallel foundation writer.

M1 browser acceptance uses a fictional HTML report and headless Chromium, covering review/resolved/excluded filters, verified destination filtering, staging, JSON download and unstage. No real catalog or credentials in CI. Credential-bearing live reference reads accept only a Lightspeed Retail store prefix or its retail.lightspeed.app HTTPS host. Dropdowns populate on demand to reduce browser work.


### M1.1 — Windows historical-test package

Use the Windows package from the branch-specific CI artifact or the source launcher `Run-Preflight.bat` in this directory. See `PREFLIGHT-QUICKSTART.txt`. No production service required. GUI defaults to historical test mode and cache-only reference lookup. Historical mode allows older matched manifest pairs or an absent manifest explicitly marked unverified; a present invalid manifest still fails closed. Decision-critical fields remain required, optional absent fields are warned, original code strings retained. Fresh default CLI and v70 notebook safety gates are unchanged. Local HTML supports export and restore of staged proposals only for identical source/workbook hashes, verification mode, issue identity, affected IDs and current destination. Resolved/cached mappings remain hidden by default but can be opened to propose changes. No changes to mapping sheets or Lightspeed. Windows package build and browser tests use synthetic data only. 

### 2026-12-16 — v71 full eligible test batch

Owner requested removal of the 50-product cap for the next test. `TEST_BATCH_SIZE = None` selects every unique nonblank fully mapped READY SKU not previously successful; avoids quadratic representative selection for full batches. Set a positive integer to restore bounded sampling. Product/reorder limits follow this setting; reorder filtering must not call `head(None)` (which would silently select five rows). All write switches still default FALSE. Fresh manifest/hash/count, mapping and source code conflict gates, per-product duplicate checks, zero opening inventory, category/brand policies and prior-success exclusions unchanged. Review actual selected count and supplier fallbacks before authorizing any writes. Large runs may exceed Colab/API/Sheets limits; history is appended after the batch, so interrupted runs need provider reconciliation before retry. No full live catalog collision sweep or durable per-product checkpoint added by this change.

### 2026-12-16 — v72 independent verification and fresh passes

Setup now reads the entire legacy Lightspeed product catalog (GET /api/2.0/products, version cursor until explicit empty page). It stops on incomplete/malformed reads; uses live primary SKU, product IDs, product-code owners, historical IDs, source READY gates and expected mapped fields. Only confirmed missing new/retry rows are eligible, so historical success alone cannot exclude a missing product. Existing products with field discrepancies or identity conflicts are held, not duplicated or silently updated. Reports in Drive / Import Verification cover all current source rows plus history-only SKUs; an independent post-import cell repeats the live read. New RMS items require a fresh CSV and manifest. Reports do not establish image/reorder/stock parity, and actual API shape and scope must be verified in read-only rehearsal. Catalog reads are not a transaction snapshot; single operator, no parallel catalog writes. Original history remains append-only except explicit optional archive/reset cell, disabled by default; reset saves and checks an archive before clearing only data rows, retains failure history, never deletes Lightspeed products. Next setup always checks live catalog even after reset. Empty second-pass preview is valid. Printout bounded to 20 payloads; preview Sheet writes resized/chunked. No actual Lightspeed or Sheets operations performed during development.

### 2026-12-16 v73 — rehearsal improvements
Grouped READY/REVIEW supplier and brand gaps, existing field mismatch CSV, authoritative tracking detail GET, explicit zero-stock migration-owned tracking repair, product intent/receipt checkpoint journal flushed before/after each product attempt, automatic obsolete open flag resolution only for source-present SKUs (manual dispositions/notes retained). Repair is disabled by default and requires explicit SKU list plus confirmation; no broad field update or auto-replay. Add new suppliers in Lightspeed and aliases in existing workbook, then rerun discovery. Actual detail, inventory query and Drive durability remain to be verified. No live mutations performed.

### 2026-12-17 v74 — Owner-approved unmatched reference handling
Use existing unique live exact/explicit references. Unmatched source suppliers continue to use existing Other; missing or ambiguous explicit supplier UUIDs remain held. Confirmed NAME_NOT_FOUND brands are intentionally unassigned, duplicate names held, and automatic brand creation disabled. Unmatched category and missing mapped destinations use General > Other only if it exists as a unique live leaf; otherwise remain REVIEW. Preserve existing exact/parent mappings, duplicate category gates, source conflicts, eligibility and zero stock. No automatic category creation required; last rehearsal found General > Other missing, so Owner may need to create it once. No provider mutations performed.

### v74.1 — Owner correction
Unmatched categories use the existing `General > No Category` leaf, not `General > Other`. No category creation is needed. Unique live leaf verification and all other v74 rules remain unchanged.

### v75 — 2026-12-17
One Google authorization entry point and cached Sheets client; Drive mount may require separate Google consent. Fixed 96-hour read-only / six-hour live limits, manifest and hash recheck before write operations. Tracking pilot FIRST_FIVE, explicit SKU list or ALL, count confirmation and existing zero-stock checks; detail verification requires boolean has_inventory. Grouped field discrepancy counts and identity conflict report. v74.1 regression passed and owner read-only rehearsal confirmed 10,861 missing eligible, 137 tracking repair candidates, empty grouped supplier/brand gaps. No live writes authorized or performed.

### v76 — 2026-12-18
Tracking ALL capped at 25 by default, dropdown mode, flushed per-stage progress and ETA, confirmation and journal initialization visibility, periodic source guard, disarm write switches on interruption. Main product batch now reports image lookup/write/result stages and periodically revalidates source. Existing 45-second request timeouts and no automatic tracking PUT retry retained. Reconcile live catalog and journal before resuming. Pilot five repaired; interrupted larger attempt had no new visible journal; exact cause unknown. No live writes performed by development.

### v77 (December 18, 2026): controlled 250-product creation rehearsal

Configuration defaults to 250 and requires an exact 250-item preview plus explicit `CREATE 250 LIGHTSPEED PRODUCTS` confirmation. Each product retains intent-before-write and receipt journaling. On first uncertain or unverified product stop; re-read the entire live catalog and inspect unfinished journal records before any new write. On all-success, save a durable CSV result snapshot, write Sheets workspace in 100-row chunks, append history in 100-row chunks with per-chunk re-read deduplication by Run ID/SKU. No automatic replay and no RMS on-hand stock migration. **Live 250-product create remains untested**, unlike tracking repair. Failures during Sheets output may leave partial Sheets results while Drive journal/snapshot remain authoritative for recovery.


### v78 (December 21, 2026): resumable product creation — TESTING, not production-approved

New `resumable_import.py` and standalone Colab cell isolate the full-import workflow from v77's 250-product rehearsal. `PREPARE_FULL_IMPORT_PREVIEW=True` selects all currently eligible missing products; `ENABLE_RESUMABLE_IMPORT=False` remains the default. First approval needs a <=6-hour validated RMS CSV and manifest (with exact RMS Item row counts), then writes a hash-protected, immutable snapshot of product previews and payloads into `Hobby Corner Migration/Migration Checkpoints/Full Import Plans/`. The approved snapshot is usable for **36 hours maximum** even after the initial six-hour freshness window; the source CSV/manifest hash must remain unchanged. New plans require a fresh source and new approval.

For each separately confirmed chunk (default 500, maximum 1,000), the runner first checks the complete live Lightspeed catalog, selects only pending SKUs from the approved immutable plan, journals each intent/receipt to a new fsynced Google Drive JSONL file and then saves a chunk results CSV and Sheets history. A completed, verified SKU is skipped on resume. Any SKU with no receipt or unverified result is **held for manual GET-only reconciliation**, not blindly retried. Cross-plan scanning preserves these holds even if an approval expires and a new plan is created. Each chunk also checks that category, brand, and supplier UUID destinations still match the approved preview. A crash after sending a write but before receiving/persisting the response can create an uncertain product; **never delete the journal or rerun that SKU**. Rerun setup with the same exact CSV/manifest and plan, verify live products and continue with other safe pending SKUs. The 36-hour window is a safeguard, not a guarantee that any Colab session stays alive.

The separate **resumable reorder/restock** cell now checks a product's verified creation receipt and live product identity, then checkpoints each reorder intent and verified read-back with unchanged on-hand inventory. Its own explicitly confirmed chunks can resume after Colab restarts; uncertain reorder operations are held, not automatically retried. Creation and reorder still require separate cell invocations. Richer partial-result recovery into Sheets, full-catalog performance testing, and independent live verification are still pending. The current RMS source reported 54,950 CSV rows versus 54,951 direct Item rows; setup correctly blocks until reconciled. Do not run production full import until these issues are resolved and approved. No RMS on-hand stock is imported. Existing 250-product results and history are preserved.


### v80 — December 27, 2026: preflight ahead of first live full-import chunk

The first-full-import path adds `full_import_preflight.py`, `test_v80_full_preflight.py`, and a notebook **Full-import readiness check (READ-ONLY)** cell immediately before the full-catalog create cell. All product-create switches stay off during preflight. The cell validates source hash and freshness or an unexpired approved plan, full candidate count/alignment, unique SKU and RMS Item IDs, verified category and supplier UUIDs, zero opening stock, current live missing-product eligibility, the December 25 RMS product-creation cutoff (post-cutoff products must be entered manually in Lightspeed), and holds from every prior checkpoint. It prints PASS/BLOCK details. No product writes occur in this cell.

**For the first run:** set `PREPARE_FULL_IMPORT_PREVIEW=True` in top configuration and leave write switches OFF, execute configuration and ONE-CLICK SETUP through 8/8, then execute the READ-ONLY preflight cell. Only a passing preflight sets a session-specific `FULL_IMPORT_PREFLIGHT_HASH` that unlocks the separate live create cell, which still needs its own write enable and explicit per-chunk typed confirmation. Every new setup clears that preflight authorization. For reconnects within a valid 36-hour approved plan, the same hash-locked snapshot can be checked after the original six-hour freshness limit. Reorder/restock operates separately using the plan and verified product receipts; it does not require creating a new product preview after products have been fully created.

**Do not start a full live write without an actual, recent Colab 8/8 setup, a passing preflight and Owner authorization.** The latest user log was a KeyboardInterrupt during the old slow 1,000-product selector, not evidence of a completed 8/8 setup. The new >=100 representative selection was optimized in commit `fb710865` and its source test suite passed by `bc59168`. The workbook's supplier mapping decisions were verified on December 27: 20 MAP, 5 DO NOT MIGRATE, zero blank dispositions. Additional full-import preflight tests are required to pass and a first bounded dry-run resume simulation is not yet verified on Colab; do not infer production readiness from unit tests.


### December 27 cutoff exceptions — full-import preflight

After the complete 10,571-item read-only preview passed mapping, source integrity and complete eligibility checks, the cutoff audit identified two RMS products first created **after December 25**. These are **not to be imported by the RMS migration**. On the next configuration+8/8 setup, the full-preview mode automatically creates an in-memory `full_import_cutoff_holds` table and displays each exact RMS SKU/Item ID/DateCreated for manual Lightspeed handling; it excludes them from the new immutable product-create preview without altering the CSV or deleting any SKU from RMS. The full-import preflight and write-cell coverage checks account for the same exceptions, enforce complete coverage of all **remaining** eligible missing products, and continue to block if either post-cutoff product appears in the selected plan. Source date formatting errors or duplicate eligible source SKUs fail closed. Expected safe preview under the same unchanged live catalog is **10,569**, but always use the current verified scan count. No live writes have occurred as part of this fix.


### v81 — Deferred migration errors for future PO Manager → Product Manager review

The `Flagged Migration` spreadsheet now contains a compact visible **Migration Errors** tab (**Item Name**, **SKU**, **Issue**, **Lightspeed Product ID**) and hidden **Migration Error Details** data archive. Existing 18 first-batch error receipts were copied into the hidden archive before simplifying the visible tab. In Colab, use the new **Refresh Migration Errors (SHEETS ONLY — no Lightspeed writes)** cell to enrich the archive with *every approved preview field*, full **Approved Payload JSON**, original import receipt/error, source/plan identifiers, and review status, and to fill names for all held items from the immutable full-import plan. This also runs after each import chunk; reporting is advisory and never changes checkpoint/receipt authority.

Archive entries are keyed by **Run ID + SKU**, never by item name, because distinct products legitimately share names. Existing records and manually adjusted review statuses are preserved across refreshes and later batches. Every unresolved error stays on manual hold, **never auto-retried**, even when other safe pending products proceed. Deferred records are a future intake source for PO Manager / Product Manager; that integration is **not implemented**. Neither hidden tab nor the refresh makes Lightspeed product writes. The approved plan and Drive checkpoints must also be retained.
