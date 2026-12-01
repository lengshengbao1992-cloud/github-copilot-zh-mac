# GitHub Copilot for Mac — Chinese Localization Patch

Translates the UI of **GitHub Copilot.app (macOS)** into Simplified Chinese.

> An independent community project, not affiliated with GitHub.
> GitHub and Copilot are trademarks of GitHub, Inc.
> This repository distributes only our own translation dictionary and
> patch script — **no original or modified GitHub files**.

## Supported version

- **GitHub Copilot.app 1.5.0, macOS arm64 (Apple Silicon)**
- Other versions may work: the patcher locates the asset table dynamically
  instead of relying on hard-coded offsets. Every official update replaces
  the binary with a fresh English build, so re-run the patch after updating.

## How it works

Copilot.app is a Tauri 2 app. Its web UI is embedded in the main executable
(`Contents/MacOS/github`) as brotli-compressed JS bundles, indexed by a
32-byte-per-entry asset table:

```
name_ptr u64, name_len u64, data_ptr u64, data_len u64
```

The patcher:

1. Locates the asset table dynamically from the Mach-O headers
   (1,564 entries, including 1,283 JS bundles);
2. Decompresses each JS bundle and replaces UI strings per
   `dict/zh-CN.json`;
3. Replaces **whole string literals only** (`` `en` `` / `"en"` / `'en'`),
   never substrings or code identifiers;
4. Recompresses with brotli; the new blob must fit in the original length
   plus the gap to the next blob, otherwise the bundle is **skipped**
   (left in English, and reported);
5. Backs up the original binary first, and can restore it with one command.

## Translation coverage

- 386,297 candidate literals were extracted from the 1,283 JS bundles;
  the dictionary holds **1,483 entries** after filtering;
- It covers the most common strings of the main UI (sessions, pull
  requests, settings, sandbox, automations, canvas/charts, …);
- Measured (dry run against the official 1.5.0 build): **285 of the 1,283
  JS bundles change, 9,718 replacements in total**; another **7 bundles
  are skipped because their recompressed form is still 2–19 bytes larger
  than the original** (they stay English; 15 replacements not covered),
  and all 1,483 entries match at least once;
- Product names (GitHub, Copilot, MCP, Power BI, …), shortcuts, file
  paths, code identifiers and `${...}` placeholders are intentionally
  **left untranslated**;
- Ambiguous words (e.g. `Line`, `Bar`, which are also code enum values
  inside the chart library) are only replaced in the app's own code;
  they are skipped in third-party library bundles (see `protected.json`).

## Usage

Requires Python 3 with the brotli module (`pip install brotli`) and macOS's
built-in `codesign`. Test on a **copy** of the app first; patch the copy in
`/Applications` only once you are happy with the result.

```bash
# 1. Dry run first (writes nothing): shows how many bundles change and
#    how many are skipped because they no longer fit
python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run

# 2. Apply the patch (backs up the original binary to
#    ~/.github-copilot-zh/backup/ first)
python3 patch.py --app "/Applications/GitHub Copilot.app" --apply

# 3. Re-sign (required, otherwise macOS may refuse to launch it)
codesign --force --deep --sign - "/Applications/GitHub Copilot.app"

# 4. Launch and check
open "/Applications/GitHub Copilot.app"
```

Restore English:

```bash
python3 patch.py --app "/Applications/GitHub Copilot.app" --restore ~/.github-copilot-zh/backup/github.1.5.0.bak
codesign --force --deep --sign - "/Applications/GitHub Copilot.app"
```

Other options:

```bash
# Validate every patched bundle with node --check (slower)
python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run --validate

# Write the report as JSON
python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run --report report.json
```

## Caveats (read before patching)

1. **Re-signing drops entitlements.** The app ships an embedded
   provisioning profile and entitlements; ad-hoc re-signing
   (`codesign --sign -`) drops them, which may disable some features.
   **Whether a patched binary launches correctly has not been tested
   yet** — try it on a copy first.
2. **Some text cannot be localized.** Server-delivered strings (model
   responses, some remote content) are not in the local bundles.
3. **Some bundles may be skipped for size.** Blobs and their name strings
   are packed tightly in `__TEXT.__const` with essentially no slack;
   Chinese is usually slightly longer than English in bytes, so only
   bundles whose recompressed form is no larger than the original can be
   patched. In 1.5.0, 7 bundles are skipped for this reason (they stay
   English; the dry-run report lists them).
4. **Ambiguous single words.** A bare English word (e.g. `Line`, `State`,
   `Sort`) can be both a UI label and a value compared in code; the
   patcher only replaces whole literals, but a small risk remains.
   `protected.json` already excludes known chart/code words from library
   bundles. If a feature misbehaves after patching, restore and report it.
5. **Re-patch after every official update.** Updates replace the whole
   binary, wiping the patch; just run the tool again (it re-locates the
   table in the new version).
6. **Back up first.** `--apply` automatically backs up the original binary
   to `~/.github-copilot-zh/backup/github.<version>.bak`; keeping a spare
   copy of the `.app` does not hurt either.

## Repository contents

| File | Description |
|---|---|
| `patch.py` | The patcher (locates the table, decompresses/replaces/recompresses, backs up, restores) |
| `dict/zh-CN.json` | Chinese–English dictionary (1,483 entries) |
| `protected.json` | Ambiguous words skipped in library bundles |
| `README.md` / `README.zh-CN.md` | Documentation (English / Chinese) |
| `LICENSE` | MIT |

## Contributing

- Add or fix translations: edit `dict/zh-CN.json` (`entries` are
  `[english, chinese]` pairs, sorted by English length descending;
  `${...}` placeholders must be kept verbatim).
- If a translation breaks a feature: add the English source to
  `global_skip` or `tier2_skip` in `protected.json`, and describe where
  it broke.
- To support a new version: bump `target_version` in `dict/zh-CN.json`,
  run a dry run, and attach the report to an issue.

## Verification status (tested on a Linux VM against the official 1.5.0 build)

Verified:

- The asset table is located dynamically (1,564 entries at file offset
  0x2263bb00), matching the prior analysis;
- Dry run: 285 bundles change, 9,718 replacements, 7 bundles skipped for
  size, all 1,483 dictionary entries match;
- `--apply` was run for real on a downloaded copy of the official build:
  the backup's MD5 matches the original binary; the patched binary
  re-parses to the complete 1,564-entry table, all 1,564 name strings are
  byte-identical to the original, and every blob still decompresses with
  brotli;
- Spot checks on the 5 most-changed bundles (App, catalog,
  useWebSocketTransport, WorkspacePrFeedbackDrawer, gemoji): Chinese
  strings are present and `node --check` passes;
- Idempotency: a second dry run on the patched copy reports 0 changes;
- Restore: `--restore` returns the binary to the original MD5 (verified
  twice).

**Not yet verified (needs a Mac): whether the patched, re-signed app
launches, renders Chinese correctly, and keeps working.** Test on a copy
of the app first. One real lesson from testing: the first version of the
patch estimated growth room from the gaps *between blobs* and overwrote
72 asset name strings (fixed: room is now computed to the next occupied
object, counting name strings as occupied; re-tested, all names intact).

## Disclaimer

Provided "as is", without warranty of any kind. Modifying an official
application binary may violate GitHub's terms of use; assess the risk
yourself. Back up before patching.
