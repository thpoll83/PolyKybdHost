# The font pack (host side)

Extracted from `CLAUDE.md` 2026-09-14. The prose is unchanged; only heading levels
and relative links were adjusted to suit a standalone file.

## The font pack

- **Font-pack bundles (protocol 6+)**: the external-flash font pack ships as **N
  per-family bundles** (`polyhost/res/fontpack/<id>.plyf` + `bundles.json`), not one
  blob. `query_id()` parses the per-bundle `content_version` block the firmware
  appends to the `GET_ID` reply (binary, **after** the string's NUL — parsed from the
  RAW bytes before `.decode()`) into `keeb.fontpack_bundle_versions`. On a fresh
  connect, `PolyCore._fontpack_autocheck_job` flashes only the bundles the device is
  missing/behind on (`hid_fontpack.decide_stale_bundles` vs `bundles.json`), each to
  its slot via `flash_fontpack(..., bundle_id=)`. The guard is
  **`_fontpack_flash_in_progress`** (re-entrancy only — cleared on completion), so a
  physical reconnect after a wipe re-checks; do **NOT** reintroduce a once-per-process
  guard (that broke re-flash after wipe). `polyctl fontpack status|sync|flash <id>|wipe [id]`
  is the manual path; the tray surfaces flash progress (`_on_fontpack_progress/done`).
  - **The transport.** BEGIN and COMMIT go over HID. The chunks go over the bulk pipe
    as `FW_CHUNK` frames when `PolyCore.pipe_port_for_update()` names a port (the
    probe found the keyboard's CDC port and the developer setting `dev_force_hid_link`
    is off), else over 56-byte `FONTPACK_CHUNK` reports. The firmware writes a pipe
    frame into whatever target BEGIN selected, so the pipe needs no command of its
    own for a resource; `hid_fontpack._stream_slot` calls `hid_fw_up.stream_over_pipe`
    and its HID loop continues from the keyboard's cursor when the pipe stops
    (`docs/architecture.md` → *Transport probe*). The game data and the engine pack
    (`flash_doomwad`, `flash_doompack`) take the same `pipe_port`. The ten shipped
    bundles are about 746 KB together, which the HID path sends in about a minute
    and the pipe in about a quarter of that; the slot erases are unchanged.
  Firmware-side architecture (slots, layout header, GET_ID block) is in the qmk repo's
  CLAUDE.md "Font pack" section.
  - ⚠️ **A bundle can report a FAILED flash and still read as UP TO DATE, so the version
    comparison alone must never decide what to re-flash.** The FONTPACK target writes **in
    place** at the slot, so the pack (header first, carrying `content_version`) is in flash
    as the chunks land; COMMIT only verifies the transport CRC and reloads. A flash whose
    COMMIT *acknowledgement* is lost therefore leaves a complete, CRC-valid slot — the
    firmware's `fontpack_bundle_version()` only answers for a slot that passed
    `fontpack_load()`'s full CRC32, so the next `GET_ID` advertises the new version and
    `decide_stale_bundles` says "nothing to do". Field 2026-08-17: `symbol` reported
    *"COMMIT failed — CRC mismatch or the font pack was rejected"*, was then **skipped on
    every later connect and on the manual sync**, and the glyphs were in fact fine all
    along. Two consequences that are easy to get wrong:
    - **The core remembers failures** (`_fontpack_failed`, slot → message) and re-flashes
      them regardless of version; `fontpack_bundle_status()` exposes `retry`/`last_error`
      per bundle plus a top-level `failed`, and the tray row relabels to *"Retry keyboard
      fonts (N failed)…"*. Without that the UI renders *"Keyboard fonts: up to date"*
      (disabled) over a bundle that never took — no route back from the GUI at all.
    - **A failed COMMIT is VERIFIED before being believed** (`_verify_flashed_bundle`):
      re-read `GET_ID` and, if the slot now advertises the shipped version, treat it as
      stored-with-a-caveat instead of re-sending tens of KB. ⚠️ The version block is the
      lower of the two halves only once the master has read the slave's versions
      (protocol v20+), and the master's alone before that, so it cannot always prove the
      *slave* got the bundle — on a `slave-unconfirmed` status say so in the note rather
      than claiming plain success.
      A `rejected` status is deliberately **not** verified (the keyboard told us it refused
      the data).
  - **One bundle's failure must not abort the pass.** `_fontpack_flash_bundles_job` flashes
    every target, collects the outcomes and emits **one** terminal event naming what landed
    and what failed. The old `return`-on-first-failure cost six perfectly good bundles a
    flash because `symbol` (slot 0, first in order) failed; they only got flashed minutes
    later because a firmware update happened to force a reconnect.
  - **`sync_fontpack(force=True)`** (`M_FONTPACK_SYNC {"force": true}`, `polyctl fontpack
    sync --force`, Developer → Font Pack → "Re-flash ALL bundles") re-sends every shipped
    bundle ignoring the comparison — the only recovery for a bundle the keyboard reports as
    current but renders wrong. Note the tray's "Update keyboard fonts" row and the menu's
    "Sync" both submit the *same* job as the on-connect auto-check, so before this existed
    pressing them could not re-flash such a bundle (the log line is identical either way,
    which is also why auto and manual runs are indistinguishable in `daemon_log.txt`).
  - **The COMMIT status is now three-valued** — `hid_fontpack.classify_commit_reply` maps
    the firmware's `.`/`R`/`L` (+ legacy `!` and no-reply) to `COMMIT_OK` /
    `COMMIT_REJECTED` / `COMMIT_NO_SLAVE` / `COMMIT_UNSPEC` / `COMMIT_NO_REPLY`, and
    `flash_fontpack`/`flash_doomwad`/`flash_doompack` return `(ok, msg, status)`. A
    non-`rejected` failure is **retried in place** (`_COMMIT_ATTEMPTS` 3) rather than
    re-streamed: re-running the firmware's finalize is free (the staged CRC and write
    cursor are untouched, and the slave's handler is idempotent), so a dropped bridge ACK
    on a busy split link — the observed failure, with `giveup=44` in that window — usually
    clears for the cost of one report. `rejected` is **not** retried; asking again cannot
    change what is in flash.
    - ⚠️ **These host tests pin the contract from ONE side only, and it is the less
      useful side.** `tests/device/hid_fontpack_test.py` encodes the firmware's reply
      bytes as **fixtures** (`_commit_status_reply`), so it catches the *host*
      misreading a status — the opposite direction from the bug that actually shipped,
      which was the firmware *emitting* `!` for a dropped link ack. A fixture is not
      the firmware. The firmware end is now pinned too (qmk
      `make test:fw_up_verdict` → `FontpackCommitStatusTest`), so a change to either
      side that breaks the mapping fails a test somewhere. **When you touch these
      status values, update BOTH suites** — and prefer adding the firmware-side
      assertion first, since that is the end a host fixture can never police.

- **The font-pack INSPECT and EXTEND dialogs are
  [`docs/fontpack-tools.md`](fontpack-tools.md)** — a viewer for every bundle
  glyph as the keycap draws it, and a builder for new glyphs from a TTF/OTF with
  pure-Python `fontconvert` parity. Both are reached from the tray's **Debugging**
  submenu, so they are developer-mode only; unlike the other Debugging entries they
  work in client mode too, since they need no device. Three things the pointer has
  to carry, because they are the ones that mislead from outside:
  - **The two dialogs split accumulate from build.** The *extend* dialog builds ONE
    glyph and previews it (OK / Cancel, nothing saved); the *inspector* owns the
    working copies, the pending-edit list and Save as…. Looking for a save in the
    editor finds nothing.
  - ⚠️ **A `.plyf` carries no bundle NAME** — the PlyF header has abi /
    `content_version` / `font_count` and a per-font global ALL_FONTS index, and the
    id lives in `bundles.json` and the filename. So an opened file is named after
    itself, and a glyph out of one is `<stem>#<gidx>`.
  - ⚠️ **Editing a glyph needs the render options the `.plyf` does not carry**, which
    is what `polyhost/res/fontpack/fontpack_render_settings.json` and
    `lang_flags.json` are for — both mirrored byte-identically from the firmware's
    generated copies. Keep them in sync (`cmp`); the editor silently pre-fills the
    wrong controls otherwise.

- **The font-pack flash events carry a `kind` — label UIs from it, not the event name.**
  The doom easter egg's game data (`.whx`) and executable engine pack (`.plyx`) ride the
  **font-pack transport**, so `PolyCore.install_doomwad`/`install_doompack` emit the same
  `fontpack_flash_progress`/`fontpack_flash_done` events as a real bundle flash. Both
  payloads now carry `"kind"` (`fontpack`/`doomwad`/`doompack`, `polyhost/core/events.py`
  `FLASH_KIND_*` + `flash_kind_label()`), and `polyctl` + the tray render their wording from
  it — a hardcoded "fontpack"/"updating keyboard fonts" reported a `.plyx` install as a font
  pack (field 2026-08). A missing `kind` means font pack (older cores), so the fallback is
  the previous wording.
  - ⚠️ **`install_doompack` sends UNSIGNED EXECUTABLE CODE, and nothing on either side
    checks a signature for it.** The `.sig` handling in `hid_fw_up` covers the *firmware*
    image only; the font-pack transport has no equivalent, and the firmware's
    `fw_staging_check_signature()` is reached only on the `FW_TARGET_FIRMWARE` target. The
    keyboard then *branches into* a `.plyx` it validated with a CRC32 (no MPU on the M0+),
    so anything that can talk raw HID can flash a crafted pack, select `IDLE_STYLE_IDDQD`
    over cmd 28, and get code execution on the next idle. Do **not** describe the keyboard
    as "signed firmware, so a malicious flash is covered" — it is not. Tracked as **FW-9** in
    `polykybd-ctnd/docs/SECURITY_AUDIT.md`. ✅ **FIXED in qmk #243**: the `.plyx` now
    carries an Ed25519 signature the firmware verifies at load time. The `.whx` and
    `.plyf` on the same transport are still unchecked (data, so the exposure is parser
    bugs).

## Slot 10: the dead-key table

From protocol 52 the keyboard composes dead keys itself when it types the characters (`´`
then `e` types `é`; firmware: qmk
`keyboards/polykybd/docs/features/user-languages.md`). It reads the pairs of accent and
letter from slot 10 (8 KB, layout v7). `compose.plyc` is a data-only `PlyF` (kind `compose`
in `bundles.json`) and is flashed like a font bundle. An older keyboard does not list the
slot, so `device_has_slot()` skips it. Build it with
`keyboards/polykybd/features/compose/compose_table.py build --revision <n> -o compose.plyc`
in the firmware repo, one revision higher than before, and update `content_version`, `size`
and `sha256` in `bundles.json` (`tests/services/compose_bundle_test.py` compares them).

## Slot 9: the emoji search dictionary

The emoji layer's keyword search reads a dictionary from slot 9 (128 KB, font-pack
layout v4 and later; firmware: qmk `keyboards/polykybd/docs/features/emoji-search.md`). The host
ships all 79 dictionaries in `res/emojidict/` (gzipped, `manifest.json` from
`emoji_dict.py build-all`, imported with `scripts/import_emojidict.py`).
`services/emojidict.py` adds the chosen one to the bundle list
(`PolyCore._bundle_manifest()`), so the connect pass, status, forced re-flash and
wipe treat it like any other bundle.

- A dictionary's `content_version` is `(number << 8) | revision`. `number` is its
  line in qmk `dict_src/dictionaries.tsv`, so GET_ID's `V` block names the
  dictionary on the keyboard. No HID command and no protocol version of its own.
- ⚠️ **Slot 9 is stale on any version mismatch, not only a lower version**
  (`hid_fontpack.bundle_is_stale()`). Another dictionary can have a lower number.
- Slot 9 is never assumed. Firmware before layout v4 reports fewer slots, and
  choosing a dictionary there flashes nothing: `_has_emojidict_slot()` gates it,
  because the shared pass would flash only the other stale bundles.
- Settings: `emoji_search_dict` (shipped id, default `en`) and
  `emoji_search_dict_file` (a user's `.plyd`, built with `emoji_dict.py build <id>
  --user`, revision 255). The file takes priority. An unusable file flashes nothing
  to slot 9, so the user's dictionary on the keyboard is not replaced.
  `PolyCore.emoji_search_choose()` sets either; choosing the file in use again
  forces a flash, because a rebuilt file keeps its version.
- Surfaces: Settings → Keyboard → Emoji search,
  `polyctl emoji-dict [status|list|set ID|file PATH|file --clear]`, control methods
  `emojidict.status` and `emojidict.choose`.

## The font pack (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


The external-flash font pack ships as **N per-family bundles**
(`polyhost/res/fontpack/<id>.plyf` + `bundles.json`), flashed per slot on a fresh
connect for whatever the device is missing or behind on. The slot layout, the
autocheck job, the retry/verify logic and `polyctl fontpack` are in
[`docs/fontpack.md`](fontpack.md); firmware-side architecture is in the qmk repo's
`keyboards/polykybd/docs/display/font-pack.md`.

- Font-pack layout v5 (firmware protocol 43) gives the `asia` slot 256 KB instead of
  128 KB and moves the `flags`, `emoji`, `fantasy`, `latinbig` and emoji-dictionary
  slots after it. After a firmware update to v5 the keyboard finds no valid bundle at
  the moved addresses and reports those slots as missing, so the next connect flashes
  them again. No host change is needed for that. Older firmware refuses an `asia`
  bundle over 128 KB at BEGIN, so `_bundle_fits_device` sends one only to protocol 43
  or later (gate `asia_slot_256k`); the keyboard keeps its old asia bundle until its
  firmware is updated. The tier 3b bundle is 166,196 B.
- Firmware holds a limited number of fonts from all packs together: 255 up to version
  1.29.11, 384 since 1.29.12. The packs have 276 (host 1.44.9). An older firmware refuses
  the bundle that passes its limit, after BEGIN has erased the slot. In slot order that is
  `latinbig`, and the host would flash it again at every connect. So
  `_font_count_fits_device` holds back every font bundle until the firmware is 1.29.12 or
  later, and the keyboard keeps the packs it has.
- ⚠️ **A bundle can report a FAILED flash and still read as UP TO DATE, so the version
  comparison alone must never decide what to re-flash.** FONTPACK writes **in place**,
  so a stream whose COMMIT *acknowledgement* was lost leaves a complete, CRC-valid slot
  advertising the new version. The core therefore remembers failures and re-flashes them
  regardless of version, and verifies a failed COMMIT before believing it.
- **One bundle's failure must not abort the pass** — the old return-on-first-failure
  cost six good bundles a flash because slot 0 failed.
- ⚠️ **The GET_ID version block is min(master, slave) per bundle since protocol v20**
  (`fw_up_reported_bundle_version()` in the firmware), but only once the master has read
  the slave's versions. Until then (after boot or a link drop, a slave too old to answer
  the query, firmware before v20) it is the master's alone. So a current version does
  not prove the slave got the bundle; say `slave-unconfirmed` rather than claiming
  success, and keep such a bundle queued for a re-flash. Firmware after 1.11.4 reports
  the lower version minus one when the halves DIFFER, so a slave that is newer than
  the master also reads as out of date.
- **The check runs again when the block changes during a session**
  (`PolyCore._recheck_fontpack_on_generation`, from the 1 s probe). The connect-time
  check reads the block once, possibly before the master has read the slave. Each
  change of the block increments GET_ID's `G` counter; a steady probe whose counter
  moved compares the block with the one the last check was queued for and checks
  again only when it differs, so a keymap edit (which also moves the counter) starts
  nothing.
- ⚠️ **Bundle 8 is the overlay ICON library (`icons.plyi`, magic `PlyI`, cmd 42,
  protocol v20), not a font.** It is built by `scripts/build_icon_library.py` from the
  templates (`--check` is a test), its ids are frozen in `res/fontpack/icon_ids.yaml`
  (append-only: the id IS the glyph index), and the send path fills a pool slot only
  when an image's packed bytes EXACTLY match a glyph (`services/icon_library.py`) and
  the keyboard reports exactly the shipped bundle version. A bundle whose slot the
  device's `V` block does not list is never flashed (`device_has_slot`), or a v19
  keyboard would refuse `icons.plyi` on every connect.
  ⚠️ **Rebuild it in BATCHES, never per overlay change** (maintainer's rule,
  2026-10-02). Each rebuild bumps `content_version`, and every keyboard re-flashes
  the slot on its next connect. An icon missing from the library is simply uploaded
  as a bitmap like any other overlay image (`poly_kybd.py`, the `upload()` branch),
  so `--check` lists new eligible icons as **pending** and fails only when the
  shipped files disagree with `icon_ids.yaml`. Rebuild when the pending list is
  worth a re-flash, for example before a release.
  ⚠️ **A generator change that redraws many templates needs a rebuild of its own,
  and the library only grows.** #710 (box filter for vector icons) changed 1068
  templates. 1165 of the 2520 library icons then matched no shipped template, and
  1007 new frames were pending. The rebuild (#713) appended the 1007 as new ids,
  because a retired id keeps its glyph, so the bundle grew from 262,068 to
  356,896 B. Over 256 KB, firmware below protocol 27 (before 1.10.2) refuses the
  bundle at BEGIN and keeps its old library (`PolyCore._bundle_fits_device`).
  Check the new size against both slot sizes before you rebuild.
  **`--renumber-by-usage` is a ONE-TIME renumbering, run for content v8
  (2026-11-10); every later rebuild runs without it.** It gives the icons most apps draw the lowest ids, so cmd 42 fits
  more (slot, id) pairs per report: 27 at 9 bits against 20 at 12. Measured on the
  shipped templates (2026-11-09): 6,868 fill reports over 2,861 overlay entries with
  the append-only ids, 5,666 ranked (-17.5 %, about 0.4 report per switch). It breaks
  the append-only rule once. Retired icons follow the live ones with their own pixels,
  and the builder stops if a shipped frame does not match its key in `icon_ids.yaml`.
  Run it once, then rebuild without it again.
  **Content v9 (2026-11-30) renumbered once more, with `--drop-retired`**
  (maintainer's decision). It left out the 1,192 retired icons: 4,619 → 3,427 icons,
  496,296 → 384,872 B. Over 7,214 overlay entries, ranking the same icon set saved
  1.5 % of fill reports (5,165 → 5,088), because v8 had already ranked the common
  icons; with the retired icons dropped as well it is 5,084 (-1.6 %). 51
  template images that matched a retired icon travel as bitmap uploads again. Every
  later rebuild runs without both flags. The firmware requirement below applies again.
  **Content v11 (2026-12-17) renumbered and dropped retired icons again** (maintainer's
  decision), because every Fluent / Material icon was redrawn and no old frame
  matched a template any more. The generator now draws such an icon from its SVG at
  the design size that fits the region, 1:1 (`res/overlay_sources/vector_icons.py`,
  `icon_catalog.choose_size`); a Material icon at a height Material has no SVG for
  is drawn from the variable font's design for that height (`opsz`). Three rules make one icon one cell across apps: one
  height per icon (the largest any app needs), the drawing aligned to the region's
  anchor corner, and one mode/threshold per PNG file. `build_icon_library.py
  --near-duplicates` lists icon pairs within 6 px of each other; accepted pairs are in
  `res/fontpack/icon_near_duplicates.yaml`. Look-alike icons the maintainer combined
  (131, 2026-12-18) are replaced by pixel key (`res/overlay_sources/cell_aliases.py`);
  drawings whose names carry different numbers are never combined.
  ⚠️ **It needs firmware 1.11.5 (`PolyKybd-fw-v1.11.5`) or later on the keyboards
  that matter.** Each half draws a cmd 42 fill from its OWN library, and the version
  GET_ID reports is the master's alone until the master has read the slave's. With
  append-only ids a slave on the old library only misses a new id; with renumbered
  ids it draws the WRONG icon for an old one. Since 1.11.4 the master refuses a fill
  until it has read the slave's icon-library version and it equals its own (qmk#423),
  and since 1.11.5 halves with different versions read as out of date, so the host
  flashes both (qmk#426). A keyboard on older firmware keeps the window: up to about
  a second after link-up, and only when a library flash missed the slave.
  **An icon enters the library only if more than one app uses it** (maintainer's
  rule, 2026-10-09), and the library never decides what a key shows. The send
  path's hit test is the image BYTES, whatever made them (a template, a generic
  icon, a plyi glyph); the plyi only changes how a miss travels, as a cmd 42 fill
  instead of an upload.
- ⚠️ **One switch shows at most 600 distinct images, and that is the ONE limit**
  (the module constant `OVERLAY_POOL_CAPACITY` in `device/device_settings.py`, which
  the `DeviceSettings.OVERLAY_MAPPING_CAPACITY` property returns, = the firmware's
  `NUM_OVERLAY_SLOTS`, #344). It counts IMAGES, not keys: keys sharing an image share a slot, so the
  shortcut planner has no cap of its own, and the forwarder relay reuses the value
  only as its network bound. The send path enforces it: a switch never evicts its own
  slots, so past 600 the extra keys stay BLANK and a warning is logged. Before that
  guard, 650 images in one switch drew 600 right keys and 50 WRONG ones while the send
  reported success. An MRU hit counts toward the 600 too, since a hit re-stamps its
  slot with the current batch.
  ⚠️ **The claim pass and the send loop must agree on which image a key ENDS UP
  showing** (#346). `send_overlays_mru` claims the switch's pool hits before
  allocating, so a new image can only evict a slot the switch does not want. Both
  passes apply the same rules: a later source wins a key, a synthetic source skips a
  key a template already draws, and a content-key hit counts only if the bytes match
  (`OverlayMRUCache._key_hit`). The two CodeRabbit findings on #346 were both the
  passes disagreeing: a claimed image a later source replaced left a new image's key
  blank, and an edited file under the same name kept its old pixels. Change one pass,
  change the other, and run `tests/device/mru_claim_test.py`.
- **The flash events carry a `kind`** (`fontpack` / `doomwad` / `doompack`) — label UIs
  from it, not from the event name; the doom `.whx` and `.plyx` ride the same transport.
- ⚠️ **`install_doompack` sends EXECUTABLE CODE over that transport.** The `.sig`
  handling in `hid_fw_up` covers the *firmware image only*. The `.plyx` is signed and
  verified firmware-side since qmk #243 (FW-9); `.whx`/`.plyf` are not.
- ⚠️ **`tests/device/hid_fontpack_test.py` pins the COMMIT status contract from the HOST
  side only**, which is the less useful side — the bug that shipped was the firmware
  *emitting* `!` for a dropped link ack. When you touch these values, update the
  firmware suite (`make test:fw_up_verdict`) too.

