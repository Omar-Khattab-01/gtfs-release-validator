# Edit GTFS export

Launch the application normally with `start_windows.bat`. Choose **Edit GTFS export** in the header. Choose a destination ZIP and, optionally, a second source ZIP for importing. Neither input archive is written to.

## Edit the calendar

1. Open the export. **Calendar** opens first; each day shows its service IDs, route count and trip count. Opening reads the export and prepares its editing index and reference inventory. It does not run the GTFS validators. ZIP rebuilding starts with **Refresh preview** or **Create ZIP**.
2. Click a day to open its editing window. To edit several days, tick their date checkboxes and choose **Edit selected dates**.
3. Use **Remove from this day** to turn off a service ID on that date. To use a different schedule, choose it from **Available service IDs** and click **Add to selected dates**. The picker includes every defined service ID in the export and can be searched by service ID, route number or name.
4. The window updates automatically and shows original versus resulting trip counts. These are staged changes; edit and archive verification runs when you create the ZIP. Removed services have an **Add back** button. **Use underlying calendar** deletes the dated exception, which can restore or remove service according to the weekly calendar.
5. **Apply to** controls whether an action affects the whole service ID or only one route. Selecting a route in the month view sets that route as the editing scope; the scope remains visible in the day window.
6. Close the day window to return to the same calendar, or choose **Review all changes**.

## Remove routes or service IDs from the export

Open **Routes & service IDs**, choose **Routes** or **Service IDs**, search, then tick exact IDs. **Review removal** shows trip counts and the routes that will be deleted or retained. Choose **Stage removal** to update the editing view. This stages the removal without rebuilding the ZIP.

Removing a service ID deletes its trips, calendars and registered dependent records. It deletes a route only if that route loses all its trips through this removal. Other schedules on a shared route remain, and unrelated pre-existing empty routes remain. A booking-notice calendar required by other trips must be resolved before deleting its service ID.

Route and service removal look up the affected records through their reference indexes. Shared stops and shapes are checked without loading every unrelated stop-time row or geometry point. Progress identifies dependency removal and shared-record checks. Output verification still compares the edited records, unchanged data and ZIP metadata across the complete export, so its duration depends on feed size.

## Review and save

Use **Undo last change** to reverse the last action. **Change list** lets you remove, reorder or edit staged operations. **More tools** retains route consolidation, imports, date ranges and advanced conflict resolution.

Progress shows the current file and row count while reading, the current change while applying edits, and elapsed time. Steps with no measurable percentage use a moving indicator. Status responses belong to the current request, so a delayed earlier response cannot overwrite it. Adding changes retains earlier verified work; editing, removing or reordering earlier changes rebuilds from the original. Calendar actions and operations in Routes & service IDs and More tools update the staged database without rebuilding or validating the ZIP after every click. The review labels these changes **not yet verified**. **Refresh preview** explicitly performs the full checks. **Create ZIP** also performs them automatically for pending staged changes before generating any downloadable output. Further edits reuse the staged operation prefix; undo/reorder rebuild from the original. Reference, row/field, content and packaging checks remain required before a ZIP is offered.

Choose **Review & download** to inspect file counts, expandable field changes, edit verification and the downloadable change report. **Create ZIP** performs only edit and archive verification. Failed operations remain in the change list; generation stays disabled until conflicts are resolved.

**Create ZIP** immediately shows its current step in the output panel. For unverified staged changes, it first builds and verifies the complete preview. It then checks the original exports and verified preview, copies the ZIP and verifies the completed file. It does not run core GTFS validation, OC Transpo checks or MobilityData, even when those engines are enabled in Settings. Copying and checksum steps show actual bytes processed; other checks use an indeterminate indicator. The controls prevent duplicate generation and edits while the job is running. Completion shows the exact filename, download button and edit-verification result. A failure is shown in the same panel and preserves staged edits and the last verified result.

### Validation of the edited export

Validation is optional and separate from creation. After downloading or creating the ZIP, choose **Validate corrected export** only when you want a full audit. It uses the same validation path as the main interface and the selected Settings: validation date, OC Transpo checks for a final export, and MobilityData when enabled. Opening an export already validated in the application retains its feed role and profile. No validator runs during opening, staging, preview verification or ZIP generation.

**View full edited export log** opens the completed output audit. **Download full validation log** saves all local findings and OC Transpo evidence, including results beyond the preview's former 100-finding display limit. MobilityData's own report provides complete occurrence counts with sampled record evidence; the log states when samples are fewer than occurrences. Each log identifies the output filename, SHA-256, edit revision, profile settings and engine resources. Audits are run afresh, even for identical output bytes. Changing edits invalidates the current log until the new ZIP has been created and you explicitly request validation again.

Removing a route clears findings that no longer apply to its output records; unrelated, shared and newly introduced findings remain. HASTUS `error_warning.txt` remains byte-identical. Recognized route messages proven resolved by removal or corrected color values move into **Resolved source messages**, with their original text and assessment evidence. Shared-stop and unrecognized messages stay active. This reassesses the edited GTFS, not the underlying HASTUS database. The original export and its audit remain unchanged and can be reopened separately.

An engine failure is shown as **Validation incomplete**, with its error and no clean verdict. A verified ZIP remains downloadable when its content validation finds issues or an engine is unavailable; review the log before use.

The output filename is optional. Custom names can contain spaces, underscores, hyphens, dots and parentheses; `.zip` is added when omitted. Folder paths, reserved Windows names and overly long names show validation feedback beside the filename field. Changing only the filename keeps the reviewed GTFS changes valid. Returning to a previously generated name reuses it only after its bytes match the verified preview; a different existing file is preserved and requires another name.

Workspace data and generated files are temporary for the running application. Download the ZIP and report before closing the application. Closing an editing workspace frees its staged database; a generated ZIP already opened in the validator remains available for the rest of the application session.

## Supported operations

- **Remove routes:** Removes their trips, stop times and dependent rows in registered GTFS files. Supporting records are candidates for cleanup only when reached from the requested removals. Surviving references protect shared shapes, services, stations, platforms and other supporting records. Pre-existing unrelated unused records remain.
- **Remove service IDs:** Deletes selected schedules and their trips, removes routes left empty by this deletion, and preserves routes with other schedules and shared supporting records.
- **Consolidate route IDs:** Uses explicit redundant-to-retained mappings. It updates registered reference fields and retains all trips and schedules. Choose which complete route attribute record is retained. Resulting optional-table duplicates are reported for resolution.
- **Change service dates:** Adds or removes service on individual dates or inclusive weekday-filtered ranges, with explicit exclusions. A route/trip-specific edit isolates a shared service definition before changing it. Trip times, stop sequences and trip IDs remain unchanged.
- **Import selected service:** Imports only selected routes, schedules and their actual operating dates, plus their required dependencies. Weekly calendars and exceptions are evaluated together. Partial selections receive scoped service definitions; complete selections can retain identical existing definitions. Source dates without operation are reported rather than invented.
- **Adjust declared feed dates:** Explicitly changes `feed_info.txt` coverage. If the file is absent, explicit publisher name, publisher URL and language are required to create it.
- **Resolve a flagged record:** Uses the file and stable staging record ID shown in evidence. Explicitly update fields or delete that record. The next preview checks the resulting references and changes.

## Calendar and exception controls

In **Calendar**, click a day or select several dates to inspect and edit the service IDs operating on those dates. The day window shows original and resulting trip counts, the affected routes with their colors, and current exceptions. Closing it returns to the month view.
In **Dated exceptions**, search by date, service ID, route ID or name. Entries show their routes, trip count and provenance: original destination, imported source or current edit. **Modify** opens a calendar operation with the original date retained for review. **Delete exception** restores the underlying weekly-calendar behavior; it does not mean "remove service." Deleting a removal can restore service, while deleting an addition can remove service. Duplicate exception records can be resolved individually by their staging record IDs.

GTFS service-day times such as `25:00:00` are copied unchanged. No frequency or time interpolation is performed by the editor. Changes outside declared feed coverage require a separate explicit feed-date operation. Opposing staged date actions are reported with their application order; the later operation determines the resulting exception.

## IDs and imports

Matching route numbers or matching IDs never trigger an automatic route merge. Explicit route attachment retains destination route attributes. Separate route entries receive unique IDs when necessary.

Dependencies with compatible identical definitions can be reused. Conflicting records receive unique IDs and a crosswalk. Trip reuse checks the complete trip record and its stop times/frequencies; grouping IDs also require compatible context. Parallel trips are retained. Repeated staged selections are reported, and equivalent schedules on overlapping dates are reported as potential duplicates.

The advanced ID-mapping control accepts namespace-to-ID maps, for example:

```json
{"stop":{"source-stop":"destination-stop"}}
```

If those definitions conflict, the preview stops. For dependencies such as stops, an explicit decision to retain an existing destination record can use:

```json
{"stop":{"source-stop":{"id":"destination-stop","reuse_existing":true}}}
```

Incompatible trip, shape, service or location-group schedules cannot be joined by that override. Choose a new ID instead. Namespaces include `route`, `trip`, `stop`, `service`, `shape`, `agency`, `block`, `zone`, `network`, `level`, `area`, `fare`, `fare_product`, `fare_media`, `rider_category`, `timeframe_group`, `leg_group`, `location_group`, `location`, `booking_rule`, `pathway`, and `attribution`.

The downloadable CSV crosswalk records imported, reused, remapped and attached IDs. The complete JSON report includes every staged row/field change, conflict, operation notice, input fingerprint and output fingerprint.

## Coverage and safeguards

The registered relationships cover the core GTFS tables and frequencies, transfers, pathways, levels, station parents, networks, areas, legacy fares, current fare-reference fields, timeframes, booking rules, location groups, GeoJSON locations, translations and attributions. See the [GTFS Schedule reference](https://gtfs.org/documentation/schedule/reference/).

Unknown files remain byte-identical in the destination and are listed as relationship-coverage limitations. Unknown ID-like columns are retained without guessing what they reference. They are not a claim of complete dependency cleanup. Unknown source members cannot be imported automatically.

Ambiguous wildcard fare rules, incompatible network representations, conflicting license records, or implicit multi-agency identities can require explicit resolution. A preview identifies the source row or destination records involved. Where appropriate, a reviewed source optional row can be excluded explicitly, for example `{"fare_leg_rules.txt":[2]}`; that choice is recorded in the report. Required trip dependencies cannot be skipped this way.

Preview verification checks registered references, duplicate exceptions, the complete edit ledger and archive preservation. New unresolved references, duplicate records and inconsistent output block generation; pre-existing unrelated feed defects remain for optional validation. Core GTFS/specification checks, OC Transpo and MobilityData run only after an explicit validation request.

For every preview, the editor verifies the complete row-change ledger, checks unrelated rows, compares unmodified member bytes, and reads every serialized changed field back against the staging database. The generated ZIP must have the same SHA-256 as the preview. Original input hashes are checked again before output.

The editor preserves each unchanged destination CSV record byte for byte, including quotation marks, whitespace, encoding, line endings and order. Updates preserve the spelling of unchanged fields and retain quotation style for changed quoted fields. New records use the destination's encoding and line-ending style. Appending to a file without a final newline adds a required record separator; the verification report identifies that boundary change explicitly. Adding a column necessarily adds that field to existing records; existing field spellings remain intact. Untouched GeoJSON feature literals and surrounding document properties are preserved.

Original ZIP entry order, timestamps, compression methods, comments, extra fields, platform identifiers and stored attributes are retained. Untouched entries are copied with their original compressed data. Modified entries change their content and necessary CRC, sizes and offsets, while retaining the original header and descriptor style. The editor does not introduce ZIP64 headers or normalize DOS attributes to Unix modes. New members inherit the destination's packaging style. If a change would require ZIP64 where the original layout cannot represent it, generation stops with an explicit conflict.

Verification checks ZIP CRC integrity, member names/order, original metadata, raw unchanged compressed entries, every resulting field, unchanged CSV record bytes, and unchanged field spellings in updated records. `zipinfo -l` is run when available. Temporary extraction verifies explicitly stored original Unix modes on POSIX systems; DOS entries retain their stored DOS attributes and the report records the host's extraction mode separately. Windows cannot provide a meaningful POSIX extraction-mode comparison. Original archives are never overwritten.
