#!/usr/bin/env python3
"""Build the overlay icon library, polyhost/res/fontpack/icons.plyi (cmd 42, v20).

    python scripts/build_icon_library.py            # rebuild, bump content_version if bytes change
    python scripts/build_icon_library.py --check    # fail if the shipped files disagree with the id table
    python scripts/build_icon_library.py --renumber-by-usage   # ONE-TIME, see renumber_by_usage()
    python scripts/build_icon_library.py --renumber-by-usage --drop-retired   # ONE-TIME, content v9

REBUILD IN BATCHES, not per overlay change. Every rebuild bumps content_version,
and every keyboard re-flashes the 256 KiB slot on its next connect. A new icon
missing from the library costs nothing in correctness: the send path uses the
library only on an exact pixel match and otherwise uploads the bitmap. So
``--check`` (a test) does NOT fail on new eligible icons. It lists them as
pending and fails only when the shipped files no longer match the frozen id
table. Rebuild when the pending list is worth a re-flash, for example before a
release.

SELECTION (keyboards/polykybd/docs/design/overlay-icon-library.md §2.1). An icon is in the library when
its rendered 72x40 cell appears in two or more apps (sublime and sublime_mac
count as one) and is a Fluent or Material Symbols icon, a cell drawn by the
shared concept renderer (``concept:``), or a custom drawing. An icon only one app
draws gains nothing from the library: that app uploads it either way. Text labels
and the ESC program marks stay bitmap uploads.

Only cells whose exact bytes also occur in a SHIPPED template are kept: the send
path fills an image only on an exact pixel match (services/icon_library.py), so a
cell the templates never carry would be dead weight in flash.

IDS are frozen and append-only (res/fontpack/icon_ids.yaml, like the ISO index
table): an existing icon keeps its id, a new one takes the next free id, and a
retired one keeps its id and glyph. The id is the glyph index in the bundle.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import json
import multiprocessing
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402
import yaml  # noqa: E402

from polyhost.services import icon_library  # noqa: E402

RES = ROOT / "polyhost" / "res"
SOURCES = RES / "overlay_sources"
FONTPACK = RES / "fontpack"
IDS_FILE = FONTPACK / "icon_ids.yaml"
PLYI_FILE = FONTPACK / "icons.plyi"
MANIFEST = FONTPACK / "bundles.json"
SLOT_OFFSET, SLOT_SIZE = 0x180000, 0x80000      # fontpack_layout.h, layout v3 (protocol 27)
LIB_KINDS = {"fluent", "material", "lexicon"}


def _family(name: str) -> str:
    return "sublime" if name.startswith("sublime") else name


def _specs():
    import generate_app_overlays as g
    for y in sorted(SOURCES.glob("*/*.yaml")):
        spec = g.load_spec(y)
        if isinstance(spec, dict) and "bindings" in spec:
            name = str(y.relative_to(SOURCES)).replace("/bindings.yaml", "").replace(".yaml", "")
            yield name, y, spec


def _platform_results(g, spec: dict, base: Path):
    """Every artwork set the generator writes for this spec, not only Windows.

    A binding scoped `only: [macos]` (or to Linux, or one desktop) appears in
    that platform's set alone, so rendering only the default set left its icon
    out of the library selection entirely."""
    yield g.generate(spec, base)
    if g.spec_needs_macos_set(spec):
        yield g.generate(spec, base, platform=g.PLAT_MACOS)
    if g.spec_needs_linux_set(spec):
        yield g.generate(spec, base, platform=g.PLAT_LINUX)
    for member in g.LINUX_MEMBERS:
        if g.spec_needs_member_set(spec, member):
            yield g.generate(spec, base, platform=member)


def _spec_cells(y: Path, spec: dict):
    """[(kind, name, packed 360-byte frame)] for every cell the generator draws,
    on every platform it writes a set for."""
    import generate_app_overlays as g
    base = y.parent
    fmap = {}
    fp = base / "fetch_icons.py"
    if fp.exists():
        for k, v in re.findall(r'"([\w\-.]+)"\s*:\s*"([^"]+)"', fp.read_text(encoding="utf-8")):
            fmap[k.replace(".png", "")] = v
    kind_of = {}
    for b in spec["bindings"]:
        ic = b.get("icon") or ""
        stem = os.path.splitext(os.path.basename(ic))[0]
        src = str(b.get("source", ""))
        if stem in fmap or src.startswith("ms-fluent"):
            kind_of[ic] = "fluent"
        elif src.startswith("material"):
            kind_of[ic] = "material"
        else:
            kind_of[ic] = "custom"
    out = []
    for res in _platform_results(g, spec, base):
        for p in res["placed"]:
            if p["mod"] not in g.Modifier.__members__:
                continue                                  # the ESC program mark
            mod = g.Modifier[p["mod"]]
            arr = next(res[t] for t, chmap in (("primary", g.PRIMARY_CH), ("combo", g.COMBO_CH),
                                                ("extra", g.EXTRA_CH), ("gui", g.GUI_CH))
                       if mod in chmap)
            src = str(p["src"])
            if src.startswith("concept:"):
                kind = "lexicon"
            elif src.startswith("label:"):
                kind = "label"
            else:
                kind = kind_of.get(p["src"], "custom")
            r, c = p["cell"]
            m = arr[r * g.SLOT_H:(r + 1) * g.SLOT_H, c * g.SLOT_W:(c + 1) * g.SLOT_W,
                    g.CH[p["ch"]]] > 0
            if m.any():
                out.append((kind, src, np.packbits(m).tobytes()))
    return out


def _cells_of(y: Path):
    """`_spec_cells` of one spec file, for a worker process."""
    import generate_app_overlays as g
    return _spec_cells(y, g.load_spec(y))


def _shipped_frames() -> set[bytes]:
    """Packed bytes of every image the shipped templates upload."""
    from polyhost.device.device_settings import DeviceSettings
    from polyhost.device.im_converter import ImageConverter
    from polyhost.device.keys import Modifier
    import logging
    logging.getLogger("PolyHost").setLevel(logging.ERROR)
    mapping = yaml.safe_load((RES / "overlay-mapping.poly.yaml").read_text(encoding="utf-8"))
    files = set()

    def walk(node):
        if isinstance(node, dict):
            ov = node.get("overlay")
            if ov:
                files.update([ov] if isinstance(ov, str) else ov)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(mapping)
    seen = set()
    for f in sorted(files):
        conv = ImageConverter(DeviceSettings())
        if conv.open(str(RES / "overlays" / f)) is False:
            continue
        for mod in Modifier:
            for ov in (conv.extract_overlays(mod) or {}).values():
                seen.add(bytes(ov.all_bytes))
    return seen


def select() -> dict[bytes, str]:
    """{packed frame: name} of every icon the rule puts in the library."""
    return select_with_usage()[0]


def select_with_usage() -> tuple[dict[bytes, str], dict[bytes, int]]:
    """``select()`` plus {packed frame: number of app families that draw it}."""
    kinds = collections.defaultdict(set)
    apps = collections.defaultdict(set)
    names = {}
    # One process per core: on one core this takes about three minutes. "spawn", because
    # the tests call it from a process with Qt threads, and a fork of that can hang.
    with concurrent.futures.ProcessPoolExecutor(
            mp_context=multiprocessing.get_context("spawn")) as pool:
        shipped = pool.submit(_shipped_frames)
        specs = [(name, y) for name, y, _ in _specs()]
        cells = pool.map(_cells_of, [y for _, y in specs], chunksize=4)
        for (name, _), found in zip(specs, cells, strict=True):
            for kind, src, frame in found:
                kinds[frame].add(kind)
                apps[frame].add(_family(name))
                names.setdefault(frame, src)
        shipped = shipped.result()
    out = {}
    for frame, ks in kinds.items():
        if frame not in shipped:
            continue
        if (ks & LIB_KINDS or "custom" in ks) and len(apps[frame]) >= 2:
            out[frame] = names[frame]
    return out, {f: len(apps[f]) for f in out}


# The comment at the top of icon_ids.yaml. --check compares the whole file, so
# a test fixture that writes one must use this text too.
IDS_HEADER = (
    "# Overlay icon ids (HID cmd 42). Written by scripts/build_icon_library.py.\n"
    "# APPEND-ONLY: an id never changes and a retired icon keeps its entry. Three\n"
    "# exceptions: content v8 (2026-11-10) renumbered every id by usage\n"
    "# (--renumber-by-usage), content v9 (2026-11-30) did it again and dropped\n"
    "# the retired icons (--drop-retired), and content v11 (2026-12-17) did both\n"
    "# after every Fluent/Material icon was redrawn at its design size. See\n"
    "# docs/fontpack.md. Never pass either flag again without the maintainer's\n"
    "# decision.\n")


def _key(frame: bytes) -> str:
    return hashlib.sha256(frame).hexdigest()[:20]


def _retired_frame(entry: dict, previous: list[bytes]) -> bytes:
    """The shipped pixels of a retired icon, checked against its frozen key.

    An icon_ids.yaml out of step with icons.plyi would otherwise give the entry
    another icon's pixels and write that into the library."""
    if entry["id"] >= len(previous):
        sys.exit(f"icon id {entry['id']} is retired but not in the shipped icons.plyi")
    frame = previous[entry["id"]]
    if _key(frame) != entry["key"]:
        sys.exit(f"icon id {entry['id']} ({entry['name']}): the shipped icons.plyi frame "
                 f"does not match its key in icon_ids.yaml; the two files are out of step")
    return frame


def assign_ids(selected: dict[bytes, str], ids_doc: list,
               previous: list[bytes]) -> tuple[list, list[bytes]]:
    """Append new icons to the frozen id table. Returns (table, frames by id).

    ``previous`` is the frame list of the shipped icons.plyi: a retired icon's
    pixels come from there, so the table itself stays small."""
    by_key = {e["key"]: e for e in ids_doc}
    frames_by_key = {_key(f): f for f in selected}
    table = [dict(e) for e in ids_doc]
    for frame, name in sorted(selected.items(), key=lambda kv: (kv[1], _key(kv[0]))):
        if _key(frame) not in by_key:
            table.append({"id": len(table), "key": _key(frame), "name": name})
    frames = []
    for e in table:
        f = frames_by_key.get(e["key"])
        if f is None:
            # Retired: the template no longer carries it, but the id and glyph
            # stay, so the bundle must still carry the pixels.
            f = _retired_frame(e, previous)
        frames.append(f)
    return table, frames


def renumber_by_usage(selected: dict[bytes, str], usage: dict[bytes, int],
                      ids_doc: list, previous: list[bytes],
                      drop_retired: bool = False) -> tuple[list, list[bytes]]:
    """A ONE-TIME renumbering: ids in order of how many apps draw the icon.

    A cmd 42 report packs every (pool slot, icon id) pair at the width its
    largest value needs, so low ids for the common icons fit more pairs in a
    report (27 at 9 bits, 20 at 12). Measured on the shipped templates
    (2026-11-09): 6,868 fill reports over 2,861 overlay entries with the
    append-only ids, 5,666 with ranked ids (-17.5 %).

    Run it only as part of a library rebuild: the host fills from the library
    only when the keyboard reports exactly the shipped content_version
    (PolyKybd._icon_fill_index). ⚠️ That version is the master's alone until
    the master has read the slave's (after boot, after a link drop), and the
    slave draws a fill from its OWN library. A slave still holding the old
    library then draws the wrong icon for a renumbered id, where append-only
    ids only ever miss. Firmware 1.11.4+ refuses such fills; docs/fontpack.md
    names the firmware the renumbering needs. Live icons get ids 0..n-1 by (-apps, name, key); retired icons
    keep their entries and follow, in their old order, unless ``drop_retired``
    removes them (content v9: 1192 retired icons, 111 KB). After this, new icons
    are appended as before."""
    frames_by_key = {_key(f): f for f in selected}
    live = sorted(selected, key=lambda f: (-usage.get(f, 0), selected[f], _key(f)))
    table = [{"id": i, "key": _key(f), "name": selected[f]} for i, f in enumerate(live)]
    frames = list(live)
    for e in ids_doc:
        if e["key"] in frames_by_key or drop_retired:
            continue
        frame = _retired_frame(e, previous)
        table.append({"id": len(table), "key": e["key"], "name": e["name"]})
        frames.append(frame)
    return table, frames


NEAR_PX = 6                      # the maintainer's limit (2026-12-17): up to 6 px is one icon
NEAR_SHIFT = 2                   # px the second icon may be moved to line up
NEAR_ALLOWED = FONTPACK / "icon_near_duplicates.yaml"


def near_duplicates(frames: list[bytes], limit: int = NEAR_PX,
                    shift: int = NEAR_SHIFT) -> list[tuple[int, int, int]]:
    """[(pixels different, id a, id b)] of icon pairs that differ by at most
    `limit` pixels once the second is moved by up to `shift` px.

    Such a pair is one icon drawn twice (a different source of the same
    picture, or the same source at another position), and costs a library slot
    and a fill miss. The generator makes one icon one cell (vector_icons, the
    shared concept renderer); this finds what still slips through."""
    imgs = np.array([np.unpackbits(np.frombuffer(f, np.uint8))[:icon_library.FRAME_W
                     * icon_library.FRAME_H].reshape(icon_library.FRAME_H, icon_library.FRAME_W)
                     for f in frames], dtype=bool)
    ink = imgs.reshape(len(frames), -1).sum(1)
    order = np.argsort(ink, kind="stable")
    out = []
    for a in range(len(order)):
        i = order[a]
        for b in range(a + 1, len(order)):
            j = order[b]
            if ink[j] - ink[i] > limit:
                break
            best = limit + 1
            for dy in range(-shift, shift + 1):
                rolled = np.roll(imgs[j], dy, 0)
                for dx in range(-shift, shift + 1):
                    best = min(best, int((imgs[i] ^ np.roll(rolled, dx, 1)).sum()))
            if best <= limit:
                out.append((best, int(min(i, j)), int(max(i, j))))
    return sorted(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true",
                    help="fail if the shipped files disagree with the frozen id table; "
                         "new eligible icons are only reported as pending")
    ap.add_argument("--renumber-by-usage", action="store_true",
                    help="ONE-TIME: renumber every id by how many apps use the icon "
                         "(renumber_by_usage); only with a planned library rebuild")
    ap.add_argument("--drop-retired", action="store_true",
                    help="ONE-TIME, only with --renumber-by-usage: leave out the retired icons")
    ap.add_argument("--near-duplicates", action="store_true",
                    help=f"list icon pairs within {NEAR_PX} px of each other and fail on one "
                         f"that icon_near_duplicates.yaml does not accept")
    args = ap.parse_args(argv)
    if args.near_duplicates:
        return check_near_duplicates()
    if args.check and args.renumber_by_usage:
        ap.error("--renumber-by-usage rebuilds the library; it cannot run with --check")
    if args.drop_retired and not args.renumber_by_usage:
        ap.error("--drop-retired removes ids, so it needs --renumber-by-usage")

    ids_doc = []
    if IDS_FILE.exists():
        ids_doc = yaml.safe_load(IDS_FILE.read_text(encoding="utf-8")) or []
    usage = {}
    if args.renumber_by_usage:
        selected, usage = select_with_usage()
    else:
        selected = select()
    known = {e["key"] for e in ids_doc}
    pending = sorted(n for f, n in selected.items() if _key(f) not in known)
    if args.check:
        # Rebuild from the frozen table alone: the shipped files must match it,
        # but a new icon waits for the next deliberate rebuild.
        selected = {f: n for f, n in selected.items() if _key(f) in known}
    previous = icon_library.parse(PLYI_FILE.read_bytes())[1] if PLYI_FILE.exists() else []
    if args.renumber_by_usage:
        table, frames = renumber_by_usage(selected, usage, ids_doc, previous,
                                          drop_retired=args.drop_retired)
    else:
        table, frames = assign_ids(selected, ids_doc, previous)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    entry = next((b for b in manifest["bundles"] if b["id"] == "icons"), None)
    version = entry["content_version"] if entry else 0
    data = icon_library.build(frames, version)
    old = PLYI_FILE.read_bytes() if PLYI_FILE.exists() else b""
    if data != old:
        version += 1
        data = icon_library.build(frames, version)
    if len(data) > SLOT_SIZE:
        sys.exit(f"icons.plyi is {len(data)} B, over its {SLOT_SIZE} B slot")

    ids_text = IDS_HEADER + yaml.safe_dump(table, sort_keys=False, width=200)
    new_entry = {"id": "icons", "index": icon_library.BUNDLE_ID, "file": "icons.plyi",
                 "kind": "icons", "content_version": version, "size": len(data),
                 "slot_offset": SLOT_OFFSET, "slot_size": SLOT_SIZE,
                 "sha256": hashlib.sha256(data).hexdigest()[:16]}
    # In its place: reship_bundles.py adds a new font bundle after it.
    bundles = [new_entry if b["id"] == "icons" else b for b in manifest["bundles"]]
    if entry is None:
        bundles.append(new_entry)
    # The layout version belongs to the firmware's fonts.yaml; keep what the file says.
    manifest = {**manifest, "bundle_count": len(bundles), "bundles": bundles}
    manifest_text = json.dumps(manifest, indent=2) + "\n"

    if args.check:
        stale = [p.name for p, want in ((PLYI_FILE, data), (IDS_FILE, ids_text.encode()),
                                        (MANIFEST, manifest_text.encode()))
                 if not p.exists() or p.read_bytes() != want]
        if data != old:
            stale.append("icons.plyi (content)")
        if stale:
            print("stale:", ", ".join(sorted(set(stale))))
            return 1
        print(f"OK: {len(frames)} icons, {len(data)} B, content v{version}")
        if pending:
            print(f"pending: {len(pending)} new icon(s) ride as bitmap uploads until the "
                  f"next rebuild: {', '.join(pending)}")
        return 0
    PLYI_FILE.write_bytes(data)
    IDS_FILE.write_text(ids_text, encoding="utf-8")
    MANIFEST.write_text(manifest_text, encoding="utf-8")
    kinds = collections.Counter(n.split(":")[0] if ":" in n else "custom" for n in selected.values())
    print(f"icons.plyi: {len(frames)} icons ({dict(kinds)}), {len(data):,} B of {SLOT_SIZE:,}, "
          f"content v{version}")
    return 0


def check_near_duplicates() -> int:
    """`--near-duplicates`: report, and fail on a pair nobody has accepted.

    An accepted pair is two icons that look alike but mean different things;
    it is listed by the two icon KEYS (icon_ids.yaml), which survive a
    renumbering."""
    ids_doc = yaml.safe_load(IDS_FILE.read_text(encoding="utf-8")) or []
    frames = icon_library.parse(PLYI_FILE.read_bytes())[1]
    allowed = set()
    if NEAR_ALLOWED.exists():
        for pair in yaml.safe_load(NEAR_ALLOWED.read_text(encoding="utf-8")) or []:
            allowed.add(frozenset(pair["keys"]))
    bad = 0
    for px, a, b in near_duplicates(frames):
        ka, kb = ids_doc[a], ids_doc[b]
        ok = frozenset((ka["key"], kb["key"])) in allowed
        bad += not ok
        print(f"{'accepted' if ok else 'NEAR DUPLICATE'}: {px} px  #{a} {ka['name']}  #{b} {kb['name']}")
    print(f"{bad} near-duplicate pair(s) to merge or accept")
    # Look-alike merges are keyed by the replaced drawing's pixels: one no
    # template draws any more (a renderer change moved it) does nothing.
    from polyhost.res.overlay_sources import cell_aliases
    if cell_aliases.table():
        for name, y, spec in _specs():
            _spec_cells(y, spec)
        stale = sorted(set(cell_aliases.table()) - cell_aliases.HITS)
        for k in stale:
            print(f"STALE ALIAS: {k} (no template draws it; re-pick that look-alike)")
        bad += len(stale)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
