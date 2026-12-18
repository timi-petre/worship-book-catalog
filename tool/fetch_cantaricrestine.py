#!/usr/bin/env python3
"""Fetches songbook texts from the cantaricrestine.ro public API.

The site (lyrics for projection, PowerPoint) exposes a documented JSON API
(https://www.cantaricrestine.ro/documentatie-api.php; the `token` parameter
is any random value). Terms of use permit free viewing/copying/distribution,
like our free app. Hymn numbers come inside `denumire` ("001 Lui Dumnezeu
să-I cânți"), the full text in `descriere`.

Asked as who we are (UA below, from CATALOG_UA), never disguised as a browser. A refusal
(401/403) stops the run at once, with a non-zero exit and a message that says
so: nothing is retried and nothing is written, so the resumable state keeps
the last good texts and the weekly workflow publishes the books from it.

Output: tool/out/cantaricrestine_songs.jsonl, one record per song:
{id, book_code, book, number, title, text, url}. Resumable per category
page. finalize() in import_resursecrestine.py merges them into the catalog.

Run: python3 tool/fetch_cantaricrestine.py
"""
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OUT = Path(__file__).parent / "out"
RESULT = OUT / "cantaricrestine_songs.jsonl"

# Who is asking (audit 1.15.0, S12). Until 26 oct 2026 this was a browser's
# UA, because the site's filter had once answered 403 to non-browser agents:
# a filter we went around on purpose, against the rule of
# tool/build_partitura_links.py ("nu ocolim nimic"). On 26 oct 2026 one
# request with our own UA and a contact got 200 and JSON. If the site refuses
# it, we ask the site for access; we do not put the disguise back.
#
# The contact address is not written here (29 nov 2026): the whole UA comes
# from CATALOG_UA, the Actions variable of worship-book-catalog that
# import_resursecrestine.py reads too; without it, the tool's name alone.
UA = (os.environ.get("CATALOG_UA")
      or "CantariDeLaudaImport/1.0 (catalog for the free app Cantari de Lauda)")
SLEEP = 1.0
LIMIT = 200  # results per page, few requests per book

# Category code -> canonical book name (site menus skip diacritics).
#
# "ld" (Laudele Domnului) is gone on purpose and must not come back: the app
# ships the 2024 edition from Editura ICAM inside the app, under a license
# that forbids the public catalog (docs/adr/0016-laudele-domnului-2024.md).
# This dict is also the whitelist finalize() keeps from the resumable state,
# whose old pages still hold "ld" records. The old text comes back only as
# the 2005 edition INSIDE the app, with ICAM's agreement (ADR 0028), through
# tool/ld2005/fetch_ld2005.py, which passes the book name itself.
BOOKS = {
    "cr": "Cântările Evangheliei (Carte Roșie)",
    "cn": "Cântările Evangheliei (Carte Neagră)",
    "ca": "Cântările Evangheliei (Carte Albastră)",
    "ic": "Imnuri Creștine (AZSMR)",
    "ic2": "Imnuri Creștine",
    "pdc": "Pe Drumul Credinței",
    "ih": "Imnurile Harului",
    "lpd": "Lăudați pe Domnul",
    "lpdag": "Lăudați pe Domnul (Groza)",
    "cb": "Cântecele Bucuriei",
    "cc": "Carte de cântări",
}

# "001 Lui Dumnezeu sa-I canti" -> (1, "Lui Dumnezeu sa-I canti").
NUMBERED = re.compile(r"^\s*(\d{1,4})\s+(.*\S)\s*$")
# Site-side dedup suffixes: "Doamne mare Te slavim_2", "..._lpd", "..._ca".
SUFFIX = re.compile(r"_[a-z0-9]{1,6}$")
# "595 - Aleluia": a few `denumire` put a dash between the number and the
# title, which NUMBERED left on the title ("- Aleluia", 18 dec 2026: six in
# the red Cântările Evangheliei, two in the black one). Only "- " right at the
# start: a dash inside a title ("Aduceti-i ... - Mergeti pe drumuri") stays.
LEAD_DASH = re.compile(r"^-\s+")


def fetch_page(code, page):
    token = random.randint(10**9, 10**10 - 1)
    url = (f"https://www.cantaricrestine.ro/api.php?token={token}"
           f"&categorie={code}&limita={LIMIT}&pagina={page}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            # SystemExit, not an Exception: main()'s retry loop lets it pass.
            sys.exit(f"cantaricrestine.ro a REFUZAT cererea ({e.code}) pentru "
                     f"[{code}] p{page}, cu User-Agent-ul nostru. Nu ocolim "
                     "filtrul: cartile raman pe textele din starea salvata. "
                     "De cerut acces site-ului (audit 1.15.0, S12).")
        raise
    # Dincolo de ultima pagina API-ul raspunde cu un sir ("Nu sunt
    # rezultate"), nu cu un obiect. La reluare, paginile deja facute sunt
    # sarite fara sa se citeasca total_pagini, deci se ajunge acolo.
    return data if isinstance(data, dict) else {}


def parse_song(code, raw, book=None):
    """One API record as a song, None without text or title. [book] names a
    category that is NOT in BOOKS: "ld", read only by
    tool/ld2005/fetch_ld2005.py for the 2005 edition kept inside the app
    (ADR 0028), never by main() here."""
    denumire = (raw.get("denumire") or "").strip()
    text = (raw.get("descriere") or "").replace("\r\n", "\n").strip()
    if not text:
        return None  # a handful of entries carry only the .pptx, no text
    match = NUMBERED.match(denumire)
    number = int(match.group(1)) if match else None
    title = clean_title(match.group(2) if match else denumire, text)
    if not title:
        return None
    return {
        "id": f"k{raw['id']}",
        "book_code": code,
        "book": book or BOOKS[code],
        "number": number,
        "title": title,
        "text": text,
        "url": (raw.get("url") or "").strip(),
    }


def clean_title(title, text):
    """The display title of a record: no leading "- " (LEAD_DASH), no site
    suffix (SUFFIX), and the text's spelling when its first line is the same
    phrase (the title field lacks diacritics, the text has them). Idempotent.

    Called by parse_song() AND by finalize() in import_resursecrestine.py on
    every stored record: the resumable state keeps a record as it was parsed
    the day it was fetched and never asks for it again, so a fix made here
    alone would reach only songs added after it."""
    title = SUFFIX.sub("", LEAD_DASH.sub("", title.strip())).strip()
    first_line = text.split("\n", 1)[0].strip().rstrip(".,;:!?")
    if title and first_line and _fold(first_line) == _fold(title):
        title = first_line
    return title


def _fold(s):
    table = str.maketrans("ăâîșşțţĂÂÎȘŞȚŢ", "aaisstt" "AAISSTT")
    return re.sub(r"[^a-z0-9]+", " ", s.translate(table).lower()).strip()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    done_pages = set()
    seen_ids = set()
    if RESULT.exists():
        for line in RESULT.read_text().split("\n"):
            if line.strip():
                rec = json.loads(line)
                if "page_done" in rec:
                    done_pages.add((rec["book_code"], rec["page_done"]))
                else:
                    seen_ids.add(rec["id"])
        print(f"resuming: {len(seen_ids)} songs, "
              f"{len(done_pages)} pages done", flush=True)

    total_new = skipped = 0
    with RESULT.open("a", encoding="utf-8") as out:
        for code in BOOKS:
            page = 1
            while True:
                if (code, page) in done_pages:
                    page += 1
                    continue
                try:
                    data = fetch_page(code, page)
                except Exception as e:  # noqa: BLE001, log and move on
                    print(f"  !! {code} p{page}: {e}", flush=True)
                    time.sleep(SLEEP * 5)
                    continue
                results = data.get("rezultate") or {}
                for raw in results.values():
                    song = parse_song(code, raw)
                    if song is None:
                        skipped += 1
                        continue
                    if song["id"] in seen_ids:
                        continue
                    seen_ids.add(song["id"])
                    out.write(json.dumps(song, ensure_ascii=False) + "\n")
                    total_new += 1
                out.write(json.dumps(
                    {"book_code": code, "page_done": page}) + "\n")
                out.flush()
                pages = int(data.get("paginatie", {}).get("total_pagini", 1))
                print(f"[{code}] p{page}/{pages} (+{total_new} total)",
                      flush=True)
                if page >= pages or not results:
                    break
                page += 1
                time.sleep(SLEEP)
            time.sleep(SLEEP)

    print(f"CANTARICRESTINE FETCH COMPLETE: {total_new} new songs "
          f"({skipped} without text skipped)", flush=True)


if __name__ == "__main__":
    sys.exit(main())
