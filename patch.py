#!/usr/bin/env python3
"""Chinese localization patcher for GitHub Copilot.app (macOS, Tauri 2).

The app's web UI is embedded in the main Mach-O executable as brotli-
compressed JS bundles, indexed by a Tauri 2 asset table of 32-byte entries::

    name_ptr u64, name_len u64, data_ptr u64, data_len u64

Pointers are Mach-O virtual addresses into __TEXT.__const. This tool:

  * locates the asset table dynamically from the Mach-O headers
    (no hard-coded offsets, so it can adapt to new versions),
  * decompresses each JS bundle, replaces UI strings per dict/zh-CN.json
    (anchored to whole string literals only: `en` / "en" / 'en'),
  * recompresses with brotli and writes the new blob back at the same
    file offset, as long as it fits in the original length plus the true
    free space after the blob (blobs and their name strings share
    __TEXT.__const and are packed with essentially no slack -- see
    compute_max_extend -- so in practice only bundles whose patched form
    is no larger than the original can be patched; the rest are skipped
    and stay English),
  * backs the original binary up first and can restore it with one
    command.

Only our own dictionary and this script are distributed. Never the
app's original or patched files.

Usage:
  Dry run (no writes, full report):
    python3 patch.py --app "/Applications/GitHub Copilot.app" --dry-run

  Apply the patch (backs up first):
    python3 patch.py --app "/Applications/GitHub Copilot.app" --apply

  Restore the original binary from a backup:
    python3 patch.py --app "/Applications/GitHub Copilot.app" \\
        --restore ~/.github-copilot-zh/backup/github.1.5.0.bak

  Operate on an extracted bundle directory instead of the binary
  (for testing / measuring coverage without touching any app):
    python3 patch.py --bundles research/bundles \\
        --manifest research/bundles_manifest.json --dry-run

After patching, the app must be re-signed ad hoc, otherwise macOS
Gatekeeper may refuse to launch it (the app ships an embedded
provisioning profile and entitlements; ad-hoc re-signing drops them,
which may disable some features -- see README.md):

    codesign --force --deep --sign - "/Applications/GitHub Copilot.app"

Re-patch after every official update: updates replace the binary with a
new English build, so run this tool again (it keeps a versioned backup).
"""
import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

try:
    import brotli
except ImportError:  # pragma: no cover
    print("error: the 'brotli' Python package is required (pip install brotli)",
          file=sys.stderr)
    sys.exit(2)

DICT_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "dict", "zh-CN.json")
PROTECTED_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "protected.json")
BACKUP_DIR_DEFAULT = os.path.expanduser("~/.github-copilot-zh/backup")

# Qualities tried when recompressing a bundle. Quality 6 first as the fast
# path (it fits in the great majority of cases); 11 is the smallest output
# and is tried when 6 does not fit. Brotli output size is not strictly
# monotonic in quality, so a lower quality can occasionally produce a
# smaller blob, hence the spread.
BROTLI_QUALITIES = (6, 11, 9, 3, 1)


# ---------------------------------------------------------------- Mach-O

def parse_segments(path):
    """Return a list of (segname, vmaddr, vmsize, fileoff, filesize)."""
    with open(path, "rb") as f:
        hdr = f.read(32)
        magic, _cputype, _cpusub, _ftype, ncmds, _sizeofcmds, _flags, _res = \
            struct.unpack("<8I", hdr)
        if magic not in (0xFEEDFACF, 0xCFFAEDFE):
            raise ValueError(f"not a 64-bit Mach-O binary (magic {magic:#x})")
        segs = []
        off = 32
        for _ in range(ncmds):
            f.seek(off)
            cmd, cmdsize = struct.unpack("<2I", f.read(8))
            if cmd == 0x19:  # LC_SEGMENT_64
                f.seek(off)
                data = f.read(72)
                segname = data[8:24].rstrip(b"\x00").decode()
                vmaddr, vmsize, fileoff, filesize = struct.unpack("<4Q", data[24:56])
                segs.append((segname, vmaddr, vmsize, fileoff, filesize))
            off += cmdsize
    return segs


def va_to_off(segs, va):
    for _name, vmaddr, vmsize, fileoff, _filesize in segs:
        if vmaddr <= va < vmaddr + vmsize:
            return fileoff + (va - vmaddr)
    return None


def const_va_range(path, segs):
    """VA range of __TEXT.__const, where asset names and data live."""
    with open(path, "rb") as f:
        hdr = f.read(32)
        _magic, _c, _s, _t, ncmds, _sc, _fl, _r = struct.unpack("<8I", hdr)
        off = 32
        for _ in range(ncmds):
            f.seek(off)
            cmd, cmdsize = struct.unpack("<2I", f.read(8))
            if cmd == 0x19:
                f.seek(off)
                data = f.read(72)
                segname = data[8:24].rstrip(b"\x00").decode()
                nsects = struct.unpack("<I", data[64:68])[0]
                sec_off = off + 72
                for _s in range(nsects):
                    f.seek(sec_off)
                    sdata = f.read(80)
                    sectname = sdata[0:16].rstrip(b"\x00").decode()
                    addr, size = struct.unpack("<2Q", sdata[32:48])
                    if segname == "__TEXT" and sectname == "__const":
                        return addr, addr + size
                    sec_off += 80
            off += cmdsize
    return None


def find_asset_table(data, segs, const_lo, const_hi):
    """Scan for the Tauri asset table: the longest run of valid entries.

    An entry is valid when both pointers land in __TEXT.__const, the
    name length is sane, and the name at name_ptr is a printable asset
    path (starts with '/' or 'index'). Returns (table_off, entries)
    where each entry is a dict with name, name_len, data_off, data_len
    and table_off (file offset of the entry itself).
    """
    def valid(o):
        if o < 0 or o + 0x20 > len(data):
            return None
        np_, nl_, dp_, dl_ = struct.unpack_from("<QQQQ", data, o)
        if not (const_lo <= np_ < const_hi) or not (const_lo <= dp_ < const_hi):
            return None
        if nl_ == 0 or nl_ > 500 or dl_ == 0:
            return None
        noff = va_to_off(segs, np_)
        if noff is None or noff + nl_ > len(data):
            return None
        try:
            nm = data[noff:noff + nl_].decode()
        except UnicodeDecodeError:
            return None
        if not nm or not all(32 <= ord(c) < 127 for c in nm):
            return None
        if not (nm.startswith("/") or nm.startswith("index")):
            return None
        doff = va_to_off(segs, dp_)
        if doff is None or doff + dl_ > len(data):
            return None
        return {"name": nm, "name_len": nl_, "name_ptr": np_,
                "name_off": noff, "data_off": doff,
                "data_len": dl_, "table_off": o}

    # Candidate entry starts: the high 4 bytes of a __const VA appear at
    # offset+0 (name_ptr) and offset+16 (data_ptr) of every entry.
    hiword = struct.pack("<I", const_lo >> 32)
    hitset = set()
    pos = 0
    while True:
        i = data.find(hiword, pos)
        if i < 0:
            break
        hitset.add(i)
        pos = i + 1

    best = None  # (start, length)
    for i in sorted(hitset):
        o = i - 4
        if (i + 0x10) not in hitset:
            continue
        if valid(o) is None:
            continue
        s = o
        while valid(s - 0x20) is not None:
            s -= 0x20
        n = 0
        p = s
        while valid(p) is not None:
            n += 1
            p += 0x20
        if best is None or n > best[1]:
            best = (s, n)
    if best is None:
        return None, []
    start, n = best
    entries = []
    for k in range(n):
        entries.append(valid(start + k * 0x20))
    return start, entries


# ---------------------------------------------------------------- tiers

def bundle_tier(name):
    """1 = app's own UI code, 2 = vendor libraries, 3 = monaco grammars."""
    low = name.lower()
    if any(k in low for k in ("vendor-", "univer", "monaco", "worker", "wasm")):
        return 2
    langs = ("fish", "scala", "gdscript", "llvm", "emacs-lisp", "cpp", "zig",
             "solr", "surrealql", "common-lisp", "rm-", "z80", "odin",
             "shellscript", "sh-cyrl", "hu-", "mn-cyrl", "dark-plus", "vue",
             "jssm")
    base = name.split("/")[-1]
    stem = base
    if stem.endswith(".js"):
        stem = stem[:-3]
        # strip the content hash suffix: name-<hash>
        if "-" in stem:
            stem = stem.rsplit("-", 1)[0]
    if stem in langs:
        return 3
    return 1


# ---------------------------------------------------------------- dict

def load_dict(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    # Drop no-op entries (chinese == english): they change nothing but
    # would make a second run report the bundle as "changed" again.
    entries = [(e, z) for e, z in d["entries"] if e != z]
    # Longest English first so longer literals win over their substrings.
    entries.sort(key=lambda p: (-len(p[0]), p[0]))
    return d, entries


def load_protected(path):
    """Entries that must NOT be replaced in tier-2/3 (library) bundles.

    These are words that are UI labels in the app itself but code values
    (enum members, chart-type identifiers) inside vendor libraries.
    Format: {"tier2_skip": ["Line", "Bar", ...], "global_skip": [...]}.
    Missing file = no restrictions.
    """
    if not os.path.exists(path):
        return {"tier2_skip": [], "global_skip": []}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def anchored_patterns(en, zh):
    """Whole-literal replacement patterns for one dictionary entry.

    Only exact whole string literals are replaced -- never substrings --
    so a UI word inside a longer sentence or a code identifier is left
    alone. Backtick form first (template literals dominate the UI),
    then double- and single-quoted forms when the entry contains no
    conflicting quote character. Entries with ${...} are template
    literals, so only the backtick form applies.
    """
    out = []
    if "${" in en:
        out.append((f"`{en}`", f"`{zh}`"))
        return out
    out.append((f"`{en}`", f"`{zh}`"))
    if '"' not in en and '"' not in zh:
        out.append((f'"{en}"', f'"{zh}"'))
    if "'" not in en and "'" not in zh:
        out.append((f"'{en}'", f"'{zh}'"))
    return out


def apply_entries(text, entries, tier, protected):
    """Replace dictionary entries in one bundle's decompressed text.

    Returns (new_text, counts) where counts maps english -> replacements.
    """
    tier2_skip = set(protected.get("tier2_skip", []))
    global_skip = set(protected.get("global_skip", []))
    counts = {}
    for en, zh in entries:
        if en in global_skip:
            continue
        if tier in (2, 3) and en in tier2_skip:
            continue
        # Fast pre-check: one substring scan; only then test the anchored
        # quote forms (the common case -- no match at all -- costs 1 scan
        # instead of 3).
        if en not in text:
            continue
        n = 0
        for pat, rep in anchored_patterns(en, zh):
            c = text.count(pat)
            if c:
                text = text.replace(pat, rep)
                n += c
        if n:
            counts[en] = n
    return text, counts


# ---------------------------------------------------------------- brotli

def compress_to_fit(raw, max_len):
    """Compress raw bytes so they fit in max_len. Returns (blob, quality)
    or (None, None) when no tried quality fits."""
    for q in BROTLI_QUALITIES:
        blob = brotli.compress(raw, quality=q)
        if len(blob) <= max_len:
            return blob, q
    return None, None


SAFETY_GAP = 4  # bytes of slack kept before the next object (as in the
# Windows tool): a blob never grows right up to the next object.


def compute_max_extend(entries):
    """True growth room per blob, accounting for asset name strings.

    Blobs and their name strings share __TEXT.__const, packed together:
    the space between two blobs is usually occupied by name strings, so
    it is NOT free space. A blob may only grow up to the next occupied
    object (the next blob or the next name string), minus a safety
    margin. Blobs with no occupied object after them get room 0 (they
    must not grow past the end of their section).

    Returns {id(entry): max_extra_bytes}.
    """
    intervals = []  # (start, end)
    for e in entries:
        intervals.append((e["data_off"], e["data_off"] + e["data_len"]))
        if e.get("name_off") is not None:
            intervals.append((e["name_off"],
                              e["name_off"] + e["name_len"]))
    intervals.sort()
    starts = [s for s, _ in intervals]
    import bisect
    result = {}
    for e in entries:
        end = e["data_off"] + e["data_len"]
        i = bisect.bisect_left(starts, end)
        if i >= len(starts):
            room = 0
        else:
            room = starts[i] - end - SAFETY_GAP
        result[id(e)] = max(0, room)
    return result


# ---------------------------------------------------------------- modes

def run_on_bundles(bundles, entries, protected, validate_js=False):
    """Patch a list of bundle dicts: {name, raw (bytes), orig_len, gap}.

    raw is the decompressed content for JS bundles; non-JS bundles are
    passed through untouched. Returns a report dict and a list of
    (bundle, new_blob, quality) for changed bundles that fit.
    """
    report = {"bundles_total": len(bundles), "js_bundles": 0,
              "changed": 0, "skipped_fit": [], "unchanged": 0,
              "entry_hits": {}, "total_replacements": 0,
              "per_bundle": []}
    results = []
    for b in bundles:
        if not b["name"].endswith(".js"):
            continue
        report["js_bundles"] += 1
        try:
            text = b["raw"].decode("utf-8")
        except UnicodeDecodeError:
            report["unchanged"] += 1
            continue
        tier = bundle_tier(b["name"])
        new_text, counts = apply_entries(text, entries, tier, protected)
        if not counts:
            report["unchanged"] += 1
            continue
        nrep = sum(counts.values())
        new_raw = new_text.encode("utf-8")
        max_len = b["orig_len"] + b["gap"]
        blob, q = compress_to_fit(new_raw, max_len)
        if blob is None:
            report["skipped_fit"].append({
                "name": b["name"], "orig_len": b["orig_len"],
                "gap": b["gap"], "new_raw_len": len(new_raw),
                "best_compressed": len(brotli.compress(new_raw, quality=11)),
                "replacements": nrep})
            report["skipped_replacements"] = \
                report.get("skipped_replacements", 0) + nrep
            continue
        # Only count replacements that are actually applied.
        report["total_replacements"] += nrep
        for en, c in counts.items():
            report["entry_hits"][en] = report["entry_hits"].get(en, 0) + c
        if validate_js:
            with tempfile.NamedTemporaryFile("w", suffix=".js",
                                           delete=False) as tf:
                tf.write(new_text)
                tmp = tf.name
            try:
                r = subprocess.run(["node", "--check", tmp],
                                   capture_output=True, text=True, timeout=120)
            finally:
                os.unlink(tmp)
            if r.returncode != 0:
                report["skipped_fit"].append({
                    "name": b["name"], "reason": "node --check failed",
                    "detail": r.stderr.strip()[:500]})
                continue
        report["changed"] += 1
        report["per_bundle"].append({
            "name": b["name"], "tier": tier, "replacements": nrep,
            "distinct_entries": len(counts),
            "orig_len": b["orig_len"], "new_len": len(blob), "quality": q})
        results.append((b, blob, q))
    return report, results


def print_report(report, entries_total):
    print(f"bundles total:      {report['bundles_total']}")
    print(f"JS bundles:         {report['js_bundles']}")
    print(f"bundles changed:    {report['changed']}")
    print(f"bundles unchanged:  {report['unchanged']}")
    print(f"bundles skipped (no fit / invalid): {len(report['skipped_fit'])}")
    if report.get("skipped_replacements"):
        print(f"replacements lost to skipped bundles: "
              f"{report['skipped_replacements']}")
    print(f"dictionary entries: {entries_total}")
    print(f"entries matched:    {len(report['entry_hits'])}")
    print(f"total replacements: {report['total_replacements']}")
    if report["skipped_fit"]:
        print("\nskipped bundles:")
        for s in report["skipped_fit"][:20]:
            print(f"  {s['name']}: orig={s.get('orig_len')} gap={s.get('gap')} "
                  f"new_raw={s.get('new_raw_len')} best_q11={s.get('best_compressed')} "
                  f"replacements={s.get('replacements')}"
                  f"{' reason=' + s['reason'] if 'reason' in s else ''}")
        if len(report["skipped_fit"]) > 20:
            print(f"  ... and {len(report['skipped_fit']) - 20} more")
    top = sorted(report["per_bundle"], key=lambda x: -x["replacements"])[:10]
    if top:
        print("\nmost-replaced bundles:")
        for b in top:
            print(f"  {b['name']}: {b['replacements']} replacements, "
                  f"{b['distinct_entries']} entries, "
                  f"{b['orig_len']} -> {b['new_len']} bytes (q{b['quality']})")


def mode_binary(args, d, entries, protected):
    app = args.app
    binary = os.path.join(app, "Contents", "MacOS", "github")
    if not os.path.isfile(binary):
        print(f"error: binary not found at {binary}", file=sys.stderr)
        return 2
    with open(binary, "rb") as f:
        data = f.read()
    print(f"binary: {binary} ({len(data):,} bytes)")
    segs = parse_segments(binary)
    cr = const_va_range(binary, segs)
    if cr is None:
        print("error: __TEXT.__const not found", file=sys.stderr)
        return 2
    const_lo, const_hi = cr
    table_off, table = find_asset_table(data, segs, const_lo, const_hi)
    if not table:
        print("error: asset table not found -- unsupported app version?",
              file=sys.stderr)
        return 2
    print(f"asset table: {len(table)} entries at file offset {table_off:#x}")
    gaps = compute_max_extend(table)

    bundles = []
    for e in table:
        if not e["name"].endswith(".js"):
            continue
        raw = data[e["data_off"]:e["data_off"] + e["data_len"]]
        try:
            dec = brotli.decompress(raw)
        except Exception as ex:
            print(f"  warning: cannot decompress {e['name']}: {ex}")
            continue
        bundles.append({"name": e["name"], "raw": dec,
                        "orig_len": e["data_len"], "gap": gaps[id(e)],
                        "entry": e})
    print(f"JS bundles decompressed: {len(bundles)}")

    report, results = run_on_bundles(bundles, entries, protected,
                                     validate_js=args.validate)
    print_report(report, len(entries))

    if args.dry_run:
        print("\ndry run: nothing was written.")
        if args.report:
            with open(args.report, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=1)
            print(f"report saved to {args.report}")
        return 0

    if not args.apply:
        print("\nuse --apply to write the patch (a backup is made first).")
        return 0

    # --- apply: backup first ---
    os.makedirs(args.backup_dir, exist_ok=True)
    version = d.get("target_version", "unknown")
    backup = os.path.join(args.backup_dir, f"github.{version}.bak")
    if os.path.exists(backup) and not args.force_backup:
        print(f"error: backup already exists at {backup} "
              f"(pass --force-backup to overwrite)", file=sys.stderr)
        return 2
    print(f"\nbacking up original binary to {backup} ...")
    shutil.copy2(binary, backup)

    new_data = bytearray(data)
    changed_entries = 0
    for b, blob, _q in results:
        e = b["entry"]
        new_data[e["data_off"]:e["data_off"] + len(blob)] = blob
        # update data_len in the table entry (name_ptr/name_len unchanged)
        struct.pack_into("<Q", new_data, e["table_off"] + 24, len(blob))
        changed_entries += 1
    print(f"writing patched binary ({changed_entries} bundles) ...")
    with open(binary, "wb") as f:
        f.write(new_data)
    print("done.")
    print("\nIMPORTANT: the patched binary must be re-signed, or macOS may "
          "refuse to launch the app:")
    print(f'  codesign --force --deep --sign - "{app}"')
    print("Note: ad-hoc re-signing drops the app's entitlements, which may "
          "disable some features (see README.md).")
    print(f"To restore the original binary:\n"
          f"  python3 patch.py --app \"{app}\" --restore {backup}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        print(f"report saved to {args.report}")
    return 0


def mode_bundles_dir(args, _d, entries, protected):
    """Test mode: patch extracted bundles from a directory + manifest."""
    with open(args.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    # True growth room per blob, accounting for asset name strings (see
    # compute_max_extend): the manifest carries name_off/name_len.
    mentries = [{"data_off": m["data_off"],
                 "data_len": m["compressed_len"],
                 "name_off": m.get("name_off"),
                 "name_len": m.get("name_len", 0)} for m in manifest]
    gaps = compute_max_extend(mentries)
    gap_by_name = {}
    for m, me in zip(manifest, mentries):
        gap_by_name[m["name"]] = gaps[id(me)]
    bundles = []
    for m in manifest:
        if not m["name"].endswith(".js"):
            continue
        p = os.path.join(args.bundles, m["file"])
        if not os.path.isfile(p):
            continue
        with open(p, "rb") as f:
            raw = f.read()
        # extracted bundles are already decompressed on disk
        bundles.append({"name": m["name"], "raw": raw,
                        "orig_len": m["compressed_len"],
                        "gap": gap_by_name[m["name"]]})
    print(f"extracted JS bundles: {len(bundles)}")
    report, _results = run_on_bundles(bundles, entries, protected,
                                      validate_js=args.validate)
    print_report(report, len(entries))
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        print(f"report saved to {args.report}")
    return 0


def mode_restore(args):
    app = args.app
    binary = os.path.join(app, "Contents", "MacOS", "github")
    if not os.path.isfile(args.restore):
        print(f"error: backup not found: {args.restore}", file=sys.stderr)
        return 2
    if not os.path.isfile(binary):
        print(f"error: binary not found at {binary}", file=sys.stderr)
        return 2
    print(f"restoring {binary} from {args.restore} ...")
    shutil.copy2(args.restore, binary)
    print("restored. Re-sign the app to launch it:")
    print(f'  codesign --force --deep --sign - "{app}"')
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--app", help="path to GitHub Copilot.app")
    ap.add_argument("--dict", default=DICT_DEFAULT, help="dictionary JSON")
    ap.add_argument("--protected", default=PROTECTED_DEFAULT,
                    help="protected-entries JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="analyse only, write nothing")
    ap.add_argument("--apply", action="store_true",
                    help="write the patch (backs up first)")
    ap.add_argument("--restore", metavar="BACKUP",
                    help="restore the binary from a backup file")
    ap.add_argument("--backup-dir", default=BACKUP_DIR_DEFAULT,
                    help="where to store the versioned backup")
    ap.add_argument("--force-backup", action="store_true",
                    help="overwrite an existing backup file")
    ap.add_argument("--bundles", help="extracted-bundles dir (test mode)")
    ap.add_argument("--manifest", help="bundles manifest JSON (test mode)")
    ap.add_argument("--validate", action="store_true",
                    help="run node --check on every patched bundle (slow)")
    ap.add_argument("--report", help="write the JSON report to this path")
    args = ap.parse_args()

    if args.restore:
        if not args.app:
            ap.error("--restore needs --app")
        return mode_restore(args)

    d, entries = load_dict(args.dict)
    protected = load_protected(args.protected)
    print(f"dictionary: {args.dict} "
          f"({len(entries)} entries, target {d.get('target_app')} "
          f"{d.get('target_version')})")
    if protected.get("tier2_skip"):
        print(f"protected: {len(protected['tier2_skip'])} entries skipped "
              f"in library bundles")
    if args.bundles:
        if not args.manifest:
            ap.error("--bundles needs --manifest")
        return mode_bundles_dir(args, d, entries, protected)
    if not args.app:
        ap.error("need --app or --bundles")
    if not args.dry_run and not args.apply:
        ap.error("need --dry-run or --apply")
    return mode_binary(args, d, entries, protected)


if __name__ == "__main__":
    sys.exit(main())
