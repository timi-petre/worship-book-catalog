#!/usr/bin/env python3
"""Splits the bundled catalog into one downloadable package per songbook.

Reads assets/catalog/catalog.json and writes tool/out/books/<id>.json, one
file per distinct `book` value, plus diverse.json with every bookless song
(they land in the Library's "Diverse" tail, so their `book` stays ""). Songs
are copied verbatim, so each package shows up in the app exactly like the
bundled catalog does today.

The manifest books.json mirrors collections.json (same schema, top-level key
"collections", parsed by CollectionsStore.parseManifest unchanged) and lists
the books in the Library's order (lib/utils/book_order.dart: priority books
first by prefix, the rest alphabetically, Diverse last).

Each entry carries `sha256`, the fingerprint of its published file, and a
`generated` that moves only when the book's content does (write_package()).
Both come from the PREVIOUS manifest, read from tool/out/books/books.json:
the weekly workflow downloads the published one there before this runs, and
a manual run must do the same, or every book gets today's date.

Output: tool/out/books/*.json
Upload, the books first and books.json last (it vouches for their sha256),
with -R timi-petre/worship-book-catalog from outside that repo:
  gh release upload books <every tool/out/books/*.json but books.json> --clobber
  gh release upload books tool/out/books/books.json --clobber
"""

import gzip
import json
import pathlib
import sys
import unicodedata

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from import_resursecrestine import (  # noqa: E402
    REMOVED_SONGS, _icam_text_song, write_package)

ROOT = pathlib.Path(__file__).parent.parent
OUT = ROOT / "tool" / "out" / "books"
RELEASE_URL = (
    "https://github.com/timi-petre/worship-book-catalog"
    "/releases/download/books"
)

# Mirrors _priorityBooks in lib/utils/book_order.dart (prefix match).
PRIORITY = ["Laudele Domnului", "Pe Drumul Credinței", "Cântările Evangheliei"]

# Book ids the app must hide and delete from the phone (ADR 0016, decision
# 8): written into books.json as "withdrawn", read by every app that fetches
# the manifest (welcome, manage books, "Actualizează biblioteca"). Ids only,
# never text. HERE and not in a hand-edited books.json, because the weekly
# workflow rebuilds the manifest from this script and would drop the edit.
# To withdraw the 2024 edition: WITHDRAWN = ["laudele-domnului-2024"]; the
# 2005 one (ADR 0028) is "laudele-domnului-2005", each edition on its own.
WITHDRAWN: list[str] = []

# The line under a book's name in "Gestionează cărțile" (books.json
# `description`, CollectionInfo; lib/screens/manage_books_screen.dart shows it
# above the count and size, three lines in all). One short sentence, written
# from what the data and docs/juridic.md say, nothing more: no years, editors
# or rights. A book missing here gets "", which the app shows as before.
#
# In the MANIFEST only, never in the package (its `description` stays ""):
# the package's bytes are its sha256 and its `generated` (write_package()),
# so a description there would date every book again and send every phone
# to download them all for a sentence the app reads from the manifest
# anyway. It would also come before `generated` in the file's first 512
# bytes, where CollectionsStore.generatedOf() looks for it.
_CC = "Versurile cântărilor, cu numerele din carte, de pe cantaricrestine.ro."
_RC = "Versurile cântărilor, de pe resursecrestine.ro."
_MOLDOVEANU = "Cântări de Nicolae Moldoveanu"
DESCRIPTIONS = {
    "Pe Drumul Credinței": ("Cartea de cântări a Uniunii BCEV, cu numerele "
                            "din carte."),
    "Cântările Evangheliei (Carte Roșie)": _CC,
    "Cântările Evangheliei (Carte Neagră)": _CC,
    "Cântările Evangheliei (Carte Albastră)": _CC,
    "Imnuri Creștine": _CC,
    "Imnuri Creștine (AZSMR)": _CC,
    "Imnurile Harului": _CC,
    "Lăudați pe Domnul": _CC,
    "Lăudați pe Domnul (Groza)": _CC,
    "Cântecele Bucuriei": _CC,
    "Carte de cântări": _CC,
    "Cântările Harului": f"{_MOLDOVEANU}, pe volume, de pe resursecrestine.ro.",
    "Cântările Domnului": f"{_MOLDOVEANU}, de pe resursecrestine.ro.",
    "Cântările Psalmilor": f"{_MOLDOVEANU}, de pe resursecrestine.ro.",
    "Cântările Evangheliei": _RC,
    "Harfa Coriștilor": _RC,
    "Jubilate": _RC,
    "Diverse": ("Cântări care nu fac parte dintr-o carte, de pe "
                "resursecrestine.ro."),
}


def book_rank(book: str) -> int:
    for i, p in enumerate(PRIORITY):
        if book.startswith(p):
            return i
    return len(PRIORITY)


def slug(name: str) -> str:
    ascii_name = (
        unicodedata.normalize("NFKD", name)
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    return "-".join("".join(c if c.isalnum() else " " for c in ascii_name).split())


def main() -> None:
    catalog = json.loads((ROOT / "assets/catalog/catalog.json").read_text())
    songs = catalog["songs"]
    date = catalog["generated"]

    by_book: dict[str, list] = {}
    for s in songs:
        by_book.setdefault(s.get("book", ""), []).append(s)
    diverse = by_book.pop("", [])

    # Library order: priority prefixes, rest alphabetical (Dart compareTo ==
    # code-point order here, every char is BMP), Diverse appended last.
    ordered = sorted(by_book, key=lambda b: (book_rank(b), b))

    OUT.mkdir(parents=True, exist_ok=True)
    manifest_file = OUT / "books.json"
    previous = {}
    if manifest_file.exists():
        previous = {
            c.get("id"): c
            for c in json.loads(manifest_file.read_text()).get("collections", [])
        }
    print(f"previous books.json: {len(previous)} books, "
          f"{sum('sha256' in c for c in previous.values())} with sha256")
    entries = []
    total = 0
    for name in ordered + ["Diverse"]:
        book_songs = diverse if name == "Diverse" else by_book[name]
        cid = slug(name)
        payload = {
            "collection": cid,
            "name": name,
            "description": "",  # see DESCRIPTIONS
            # `source` and `license`: write_songs_file(), from the songs.
            "generated": date,
            "count": len(book_songs),
            "songs": book_songs,
        }
        f = OUT / f"{cid}.json"
        generated, sha = write_package(f, payload, previous.get(cid))
        size = f.stat().st_size
        total += len(book_songs)
        entries.append(
            {
                "id": cid,
                "name": name,
                "description": DESCRIPTIONS.get(name, ""),
                "count": len(book_songs),
                "bytes": size,
                "url": f"{RELEASE_URL}/{cid}.json",
                "generated": generated,
                "sha256": sha,
            }
        )
        gz = len(gzip.compress(f.read_bytes()))
        print(f"{cid}.json: {len(book_songs)} songs, "
              f"{size / 1e6:.2f} MB ({gz / 1e6:.2f} MB gzip), {generated}")

    # write_songs_file() drops REMOVED_SONGS and the ICAM text signs (F15)
    # from the lists, in place.
    removed = sum(str(s["id"]) in REMOVED_SONGS or _icam_text_song(s)
                  for s in songs)
    assert total == len(songs) - removed, (
        f"{total} packaged != {len(songs)} in catalog - {removed} removed")
    manifest = {"collections": entries, "generated": date, "withdrawn": WITHDRAWN}
    manifest_file.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    dated = sum(e["generated"] == date for e in entries)
    print(f"books.json: {len(entries)} packages ({dated} dated {date}), "
          f"{total} songs total")


if __name__ == "__main__":
    main()
