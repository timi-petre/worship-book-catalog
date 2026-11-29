#!/usr/bin/env python3
"""Fetches the songbook (carte) songs from the resursecrestine.ro CANTECE
section (lyrics-only hymnals like Cântările Harului / Evangheliei / Domnului /
Psalmilor / Harfa) and converts them to ChordPro with proper {soc}/{eoc}
chorus markers (the pages carry labeled stanzas).

Reads tool/out/cantece_index.jsonl (from scan_cantece_books.py), fetches every
song (the known book collections keep their "book" grouping; standalone
uploads come in without one), and appends to tool/out/cantece_songs.jsonl
(resumable). The merged catalog is produced by import_resursecrestine.py
finalize, which picks this file up when present.

Usage: python3 tool/fetch_book_songs.py [id ...]
With ids given, only those songs are fetched (targeted refresh).

Pages without labeled stanzas (29 nov 2026): 1.899 songs came back "without
stanzas" and never reached the app, yet each page carries the whole text as a
JavaScript string the browser draws from, `window.cantecContent` (25 of 25
pages checked, docs/investigatie-resursecrestine-2026-11-29.md). The stanzas
stay the first choice, they mark the chorus; the string is the fallback, kept
raw in the record (`text`) so a converter change needs no new request.
Which of those songs are published is decided at the one exit,
import_resursecrestine.HOLD_BACK, not here.

A content failure (`ok: false`) is asked again after RETRY_DAYS; new songs
go first, then the oldest failures.
"""

import html
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from import_resursecrestine import (  # noqa: E402
    OUT, _neutralize_brackets, fetch, gone_ids, is_due, latest_records, today)

INDEX = OUT / "cantece_index.jsonl"
SONGS = OUT / "cantece_songs.jsonl"

STROFA = re.compile(
    r'<div class="strofa"><div class="strofa-label">([^<]*)</div>'
    r'<div class="strofa-text">(.*?)</div></div>',
    re.S,
)
# A JavaScript string literal, escaped quotes included; json.loads reads it
# once the two escapes JSON lacks are turned into its own (_JS_ESCAPE).
CANTEC_CONTENT = re.compile(r'window\.cantecContent\s*=\s*("(?:[^"\\]|\\.)*")\s*;', re.S)
# A backslash pair first, so "\\x41" (a literal backslash, then x41) stays.
_JS_ESCAPE = re.compile(r"\\(\\|'|x([0-9a-fA-F]{2}))")
BR = re.compile(r"<br\s*/?>")
LINE_BREAK = re.compile(r"\r\n|\r|\n|<br\s*/?>", re.I)
TAG = re.compile(r"<[^>]+>")


def canonical_book(album: str):
    """Maps an album string to its canonical songbook name, or None."""
    a = (
        album.lower()
        .replace("î", "i").replace("â", "a").replace("ă", "a")
        .replace("ș", "s").replace("ş", "s").replace("ț", "t").replace("ţ", "t")
    )
    if "cantarile harului" in a or "cintarile harului" in a:
        return "Cântările Harului"
    if "cantarile domnului" in a or "cintarile domnului" in a:
        return "Cântările Domnului"
    if "evangheliei - 1913" in a or a in (
        "cintarile evangheliei", "cantarile evangheliei",
        "cantarile evangheliei 1968",
    ):
        return "Cântările Evangheliei"
    if "psalmilor" in a:
        return "Cântările Psalmilor"
    if "harfa" in a:
        return "Harfa Coriștilor"
    if "jubilate" in a:
        return "Jubilate"
    return None


def _clean(raw_line):
    return re.sub(r"\s+", " ", html.unescape(TAG.sub("", raw_line))).strip()


def _stanza_body(page_html):
    seen = set()
    body = []
    for label, text_html in STROFA.findall(page_html):
        # The page repeats the stanza list (carousel + scroll modes).
        key = (label, text_html)
        if key in seen:
            continue
        seen.add(key)
        lines = [c for c in (_clean(x) for x in BR.split(text_html)) if c]
        if not lines:
            continue
        label_l = label.strip().lower()
        if label_l.startswith("refren"):
            body.append("{soc}")
            body.extend(lines)
            body.append("{eoc}")
        else:
            body.extend(lines)
        body.append("")
    return body


def cantec_content(page_html):
    """The page's own text (window.cantecContent), or None."""
    m = CANTEC_CONTENT.search(page_html)
    if not m:
        return None
    def js_to_json(e):
        if e.group(1) == "'":
            return "'"
        if e.group(2):
            return "\\u00" + e.group(2)
        return e.group(0)  # an escaped backslash, as JSON writes it too
    try:
        text = json.loads(_JS_ESCAPE.sub(js_to_json, m.group(1)))
    except ValueError:
        return None
    return text if isinstance(text, str) and text.strip() else None


def _text_body(text):
    """Lines as the stanzas give them; a blank line between stanzas. A line
    break may be a <br> with no newline; a literal [ ] becomes ( ), as in the
    chord sheets, or the app would read it as a chord (_neutralize_brackets)."""
    body = []
    for raw_line in LINE_BREAK.split(text):
        line = _neutralize_brackets(_clean(raw_line))
        if line:
            body.append(line)
        elif body and body[-1] != "":
            body.append("")
    return body


def convert(page_html: str, meta: dict, book: str) -> dict:
    """A lyrics-only ChordPro doc, as record fields: `chordpro` and `ok`,
    plus `text_source` and the raw `text` when it came from cantecContent."""
    fields = {}
    body = _stanza_body(page_html)
    if not body:
        text = cantec_content(page_html)
        if text:
            body = _text_body(text)
            fields = {"text_source": "cantecContent", "text": text}
    while body and body[-1] == "":
        body.pop()
    if not body:
        return {"chordpro": "", "ok": False}

    doc = [f"{{title: {meta['title']}}}"]
    author = meta.get("author", "").strip()
    if author and author.lower() != "anonim":
        doc.append(f"{{artist: {author}}}")
    if book:
        doc.append(f"# Carte: {meta['album']}")
    doc.append(f"# Sursă: resursecrestine.ro — {meta['url']}")
    # The licence line is added by write_songs_file(), from LICENSES.
    doc.append("")
    doc.extend(body)
    return {"chordpro": "\n".join(doc), "ok": True, **fields}


def main() -> None:
    entries = []
    for line in INDEX.read_text().split("\n"):
        if not line.strip():
            continue
        rec = json.loads(line)
        # Songs outside the known hymnals (worship bands, standalone
        # uploads, ex. „Nobody"/BBSO) se importă și ele, doar fără carte.
        rec["book"] = canonical_book(rec.get("album", "")) or ""
        entries.append(rec)

    # The last record per id ("c" + index id): a re-probe appends one.
    records = latest_records(SONGS)
    gone = gone_ids()
    new = [e for e in entries if "c" + e["id"] not in records
           and "c" + e["id"] not in gone]
    due = sorted((e for e in entries if "c" + e["id"] in records
                  and "c" + e["id"] not in gone and is_due(records["c" + e["id"]])),
                 key=lambda e: records["c" + e["id"]].get("probed", ""))
    todo = new + due
    only = set(sys.argv[1:])
    if only:
        todo = [e for e in todo if e["id"] in only]
    print(f"{len(entries)} cantece songs, {len(records)} fetched, {len(new)} new, "
          f"{len(due)} to re-probe, {len(todo)} to go", flush=True)

    failed = 0
    with SONGS.open("a", encoding="utf-8") as out:
        for n, meta in enumerate(todo, 1):
            try:
                page = fetch(meta["url"])
            except RuntimeError as e:
                print(f"  !! {meta['url']}: {e}", flush=True)
                failed += 1
                continue
            rec = {
                "id": "c" + meta["id"],  # avoid id collisions with acorduri
                "title": meta["title"],
                "author": meta.get("author", ""),
                "theme": meta.get("theme", ""),
                "url": meta["url"],
                "book": meta["book"],
                "album": meta.get("album", ""),
                **convert(page, meta, meta["book"]),
                "probed": today(),
            }
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            if n % 50 == 0 or n == len(todo):
                print(f"fetched {n}/{len(todo)} (failed: {failed})", flush=True)
    print("BOOKS FETCH COMPLETE", flush=True)


if __name__ == "__main__":
    main()
