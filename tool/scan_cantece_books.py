#!/usr/bin/env python3
"""Scans the resursecrestine.ro CANTECE (lyrics) section and indexes every
song with its album/songbook. Used to locate the classic hymnals (Laudele
Domnului, Pe Drumul Credinței, Cântările Evangheliei, ...) which exist on the
site only as per-song "album" links.

Output: tool/out/cantece_index.jsonl (one JSON per song: id, url, title,
author, album, album_slug, theme) + a per-album summary printed at the end.

The walk over the site's listing is import_resursecrestine.walk_listing(),
the same as for the chord sheets: the first pages for what is new, then a
slice of the rotating full pass, resumed from tool/out/cantece_sweep.json.
Until 29 nov 2026 this scan went letter by letter from A every week and its
budget ran out around I: 186 songs uploaded under J..Z since July were never
indexed (docs/investigatie-resursecrestine-2026-11-29.md).

Usage: python3 tool/scan_cantece_books.py [--sweep-pages N]
Politeness: same regime as the chords importer (fetch()).
"""

import html
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import import_resursecrestine as imp  # noqa: E402
from import_resursecrestine import OUT, SWEEP_PAGES, walk_listing  # noqa: E402

INDEX = OUT / "cantece_index.jsonl"

ENTRY = re.compile(
    r'<a href="(?:https://www\.resursecrestine\.ro)?(/cantece/(\d+)/([^"]+))"'
    r'\s+class="listingTitleLink">([^<]+)</a>(.*?)(?=<a href="[^"]*/cantece/\d+/|$)',
    re.S,
)
AUTHOR = re.compile(r'index-autori/([^/"]+)"[^>]*>\s*([^<]+?)\s*</a>', re.S)
ALBUM = re.compile(r'album/([^/"]+)"[^>]*>\s*([^<]+?)\s*</a>', re.S)
THEME = re.compile(r'index-tematic/[^"]*"[^>]*>\s*([^<]+?)\s*</a>', re.S)


def _record(path, sid, title, tail):
    author = AUTHOR.search(tail)
    album = ALBUM.search(tail)
    theme = THEME.search(tail)
    return {
        "id": sid,
        "url": imp.BASE + path,
        "title": html.unescape(title).strip(),
        "author": html.unescape(author.group(2)).strip() if author else "",
        "album": html.unescape(album.group(2)).strip() if album else "",
        "album_slug": album.group(1) if album else "",
        "theme": html.unescape(theme.group(1)).strip() if theme else "",
    }


def main() -> None:
    pages = SWEEP_PAGES
    if "--sweep-pages" in sys.argv:
        pages = int(sys.argv[sys.argv.index("--sweep-pages") + 1])
    report = walk_listing("cantece", ENTRY, INDEX, _record, pages)

    # Summary: songs per album (top + the books we care about).
    from collections import Counter

    albums = Counter()
    for line in INDEX.read_text().split("\n"):
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec["album"]:
            albums[rec["album"]] += 1
    print(f"\nTOTAL songs indexed: {report['index']}; distinct albums: {len(albums)}")
    print("\nTop 25 albums:")
    for name, n in albums.most_common(25):
        print(f"  {n:5}  {name}")
    print("\nBooks of interest (matching name):")
    for key in ("evanghel", "laudele", "drumul credin"):
        for name, n in albums.items():
            if key in name.lower():
                print(f"  {n:5}  {name}")
    print("SCAN COMPLETE", flush=True)


if __name__ == "__main__":
    main()
