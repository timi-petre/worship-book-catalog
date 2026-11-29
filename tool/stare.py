#!/usr/bin/env python3
"""The importer's state, saved and restored by the weekly workflow.

STATE_FILES is the one list of what must survive between runs, relative to
tool/out. Until 29 nov 2026 the workflow kept two lists of its own in YAML,
and the song scan's progress file was in neither, so every run started that
scan from A and never got past I (docs/investigatie-resursecrestine-2026-11-29.md).

In the `state` release the files sit flat, as <name>.gz, the names they
always had there: a state saved before this script restores unchanged.

Usage (the workflow downloads and uploads, this script only maps):
  python3 tool/stare.py restore <dir with the downloaded *.gz>
  python3 tool/stare.py save <empty dir for the *.gz to upload>
"""

import gzip
import pathlib
import shutil
import sys

OUT = pathlib.Path(__file__).parent / "out"

STATE_FILES = (
    "index.jsonl",                 # acorduri: the listing
    "songs.jsonl",                 # acorduri: pages, raw HTML included
    "cantece_index.jsonl",         # cântece: the listing
    "cantece_songs.jsonl",         # cântece: pages
    "cantaricrestine_songs.jsonl",
    "chord_lyrics.jsonl",
    "book_numbers.jsonl",
    "acorduri_sweep.json",         # the rotating full pass: cursor ...
    "acorduri_sweep_seen.txt",     # ... and what it has seen so far
    "cantece_sweep.json",
    "cantece_sweep_seen.txt",
    "gone.jsonl",                  # songs the site deleted, verified
    "raport_liste.json",           # last run: site vs index
    "collections/cantari-internet.songs.jsonl",
    "collections/cantari-internet.no-stanzas.txt",
    "collections/cantarile-bibliei.songs.jsonl",
)


# The files every saved state has carried since the first weekly runs. A
# download that brought some .gz but not one of these is a broken restore,
# not a first run: going on would index and fetch everything again, or
# publish books from half a state, so restore() stops (review, 29 nov 2026).
REQUIRED = (
    "index.jsonl", "songs.jsonl", "cantece_index.jsonl", "cantece_songs.jsonl",
    "cantaricrestine_songs.jsonl", "chord_lyrics.jsonl", "book_numbers.jsonl",
    "collections/cantari-internet.songs.jsonl",
    "collections/cantari-internet.no-stanzas.txt",
    "collections/cantarile-bibliei.songs.jsonl",
)
assert set(REQUIRED) <= set(STATE_FILES)


def _flat(rel):
    return pathlib.PurePosixPath(rel).name + ".gz"


def restore(src):
    if any(src.glob("*.gz")):
        missing = [rel for rel in REQUIRED if not (src / _flat(rel)).exists()]
        if missing:
            sys.exit(f"::error title=Stare incompleta::lipsesc {missing}; nu restaurez "
                     "nimic, altfel rularea ar lua totul de la zero")
    for rel in STATE_FILES:
        gz = src / _flat(rel)
        if not gz.exists():
            print(f"  (lipsește din stare: {rel})")
            continue
        dst = OUT / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(gz, "rb") as f, dst.open("wb") as g:
            shutil.copyfileobj(f, g)
        print(f"  {rel}: {sum(1 for _ in dst.open('rb'))} linii")


def save(dst):
    dst.mkdir(parents=True, exist_ok=True)
    for rel in STATE_FILES:
        src = OUT / rel
        if src.exists():
            with src.open("rb") as f, gzip.open(dst / _flat(rel), "wb") as g:
                shutil.copyfileobj(f, g)
            print(f"  {_flat(rel)}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("restore", "save"):
        sys.exit(__doc__)
    {"restore": restore, "save": save}[sys.argv[1]](pathlib.Path(sys.argv[2]))
