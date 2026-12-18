#!/usr/bin/env python3
"""Importer: resursecrestine.ro chord sheets -> ChordPro catalog.

Enumerates all songs in the "acorduri" (chords) section via the site's
unfiltered listing (walk_listing(), below), fetches each song page, converts
the chords-over-lyrics HTML into ChordPro, and writes
assets/catalog/catalog.json for the app.

The listing (29 nov 2026, docs/investigatie-resursecrestine-2026-11-29.md).
Until then both sections were enumerated letter by letter, A..Z without Q and
X: 12 chord sheets and 70 songs whose title starts with a digit, a quote, a
dot, Cyrillic or "[unnamed]" sit under no letter and were never seen. The
song scan also restarted at A every week and ran out of budget around I, so
186 songs uploaded since July under J..Z never came in. The unfiltered list
(`index-alfabetic/0`) has every song, newest first in strict id order
(checked on all 33.257 entries), so a weekly look at its first pages finds
every new upload; a rotating full pass, resumed from a saved cursor, finds
what sits deep in it and what the site deleted.

Content license: the site's terms license user-submitted content under
CC BY-NC-SA 3.0 (attribution + non-commercial + share-alike). Every song
entry records its source URL and author for attribution, and the app that
ships this catalog must remain free.

Politeness: single-threaded, ~1 req/sec with jitter, identifying User-Agent,
retries with backoff. Resumable: progress is stored in tool/out/*.jsonl and
already-fetched songs are skipped on re-run.

Usage:
  python3 tool/import_resursecrestine.py enumerate [--sweep-pages N]
                                                     # build the song index
  python3 tool/import_resursecrestine.py fetch       # fetch + convert songs
  python3 tool/import_resursecrestine.py finalize    # write catalog.json
  python3 tool/import_resursecrestine.py all         # all three phases
  python3 tool/import_resursecrestine.py reconvert   # redo HTML->ChordPro
                                                     # from tool/out cache,
                                                     # no network; follow
                                                     # with 'finalize'

NOTE (aug 2026): the chord-row recognition was widened (trailing "."/",",
capital M major, "(F)", loose text chords on rows that also carry nice-acord
anchors). The app still repairs old copies at parse time
(lib/services/text_to_chordpro.dart, inlineLooseChordLines).

finalize() rebuilds every song's ChordPro from the raw HTML stored at fetch
time (oct 2026). Before, it copied the conversion frozen at download, and the
weekly CI never ran 'reconvert', so every song fetched before a converter fix
kept the old output forever (1.632 of 4.753 songs, ex. 318533: the chord row
above "R1:" floated as text). The stored chordpro is only the fallback.

Manual corrections: tool/curated/<id>.cho holds a full ChordPro document that
replaces the song's `chordpro` in EVERY published file. They are applied in
write_songs_file(), the one function catalog.json, the book packages and the
collections are written through.
"""

import collections
import datetime
import hashlib
import html
import http.client
import json
import os
import pathlib
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent))
# All three must sit next to this file in EVERY copy of tool/, the public
# repo's included: a missing one stops the run instead of publishing unguarded.
from b3_autori import B3_AUTHORS  # noqa: E402
from fetch_cantaricrestine import BOOKS as CC_BOOKS  # noqa: E402
from fetch_cantaricrestine import clean_title as cc_clean_title  # noqa: E402
from icam_ids import ICAM_ID_PREFIXES, ICAM_IDS, ICAM_URL_MARKERS  # noqa: E402

BASE = "https://www.resursecrestine.ro"
# The requests say what makes them and never pose as a browser (audit
# 1.15.0, S12). The contact address is not written here: the weekly run
# takes the whole User-Agent from CATALOG_UA, an Actions variable of
# worship-book-catalog that its owner sets; without it, the tool name alone.
UA = os.environ.get("CATALOG_UA") or "CantariDeLaudaImport/1.0 (catalog import)"
OUT = pathlib.Path(__file__).parent / "out"
INDEX_FILE = OUT / "index.jsonl"
SONGS_FILE = OUT / "songs.jsonl"
CATALOG_FILE = pathlib.Path(__file__).parent.parent / "assets" / "catalog" / "catalog.json"

# Base delay between requests: with the jitter and the response time, never
# more than one request a second.
DELAY_S = 1.0


class NotFound(RuntimeError):
    """404 or 410: the page is gone, asking 3 more times would not bring it
    back. A RuntimeError, so every caller that skips a failed page still does."""


def fetch(url: str, tries: int = 4, with_url: bool = False):
    """GET a URL politely, with retries and backoff. Returns the decoded body,
    or (body, final URL after redirects) with `with_url`."""
    for attempt in range(tries):
        time.sleep(DELAY_S + random.uniform(0.0, 0.4))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return (body, resp.geturl()) if with_url else body
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                http.client.IncompleteRead, http.client.HTTPException) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in (404, 410):
                raise NotFound(f"{e.code}: {url}") from e
            wait = 5 * (attempt + 1)
            print(f"  ! {e} -> retry in {wait}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"failed after {tries} tries: {url}")


def today() -> str:
    return datetime.date.today().isoformat()


# A page that answered without usable content is asked again after this many
# days (29 nov 2026). Until then such a record was final: 75569 and 301148
# stayed "without stanzas" although the site has 8 stanzas on each today, and
# c253275 was blocked for good. Transport failures are never recorded at all.
RETRY_DAYS = 30


def is_due(rec) -> bool:
    """A content failure whose last probe is older than RETRY_DAYS (records
    from before 29 nov 2026 carry no date: due)."""
    if rec.get("ok"):
        return False
    probed = rec.get("probed")
    if not probed:
        return True
    age = datetime.date.today() - datetime.date.fromisoformat(probed)
    return age.days >= RETRY_DAYS


def latest_records(path):
    """id -> the LAST record of an append-only .jsonl state file: a re-probe
    appends a new record for the same id instead of rewriting the file."""
    return {rec["id"]: rec for rec in _read_jsonl(path)}


# ------------------------------------------------------------ the listing

ANNOUNCED = re.compile(r"<strong>\s*([\d.]+)\s+rezultate\s*</strong>")
QUIET_PAGES = 2  # "noutăți": stop after this many pages without a new id
# Pages of the rotating full pass per run: the chord list (241 pages) is done
# every week, the song list (1.423) every third week, at ~2 s a page in CI.
SWEEP_PAGES = 500
# A candidate whose page does not answer moves to the back of its queue; after
# this many runs it leaves the check, not deleted. This many unreachable in a
# row and the check stops for the run: the site went down.
GIVE_UP_RUNS = 3
UNREACHABLE_STREAK = 3


def _listing_url(section, page):
    url = f"{BASE}/{section}/index-alfabetic/0"
    return url if page == 1 else f"{url}/pagina/{page}"


def _gone_file():
    return OUT / "gone.jsonl"


def gone_ids():
    """Catalog ids (acorduri: "123", cantece: "c123") of the songs the site
    deleted, as verified by walk_listing(): write_songs_file() drops them."""
    return {rec["id"] for rec in _read_jsonl(_gone_file())}


def _save_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _save_gone(gone):
    """gone.jsonl rewritten whole, through a temp file: a run cut in the
    middle leaves the old list or the new one, never half of it."""
    tmp = _gone_file().with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                           for r in gone.values()), encoding="utf-8")
    tmp.replace(_gone_file())


def _page_state(section, sid, url):
    """What the song's own page says (narrowed by the review of 29 nov 2026):
    "deleted"     a redirect exactly onto the section's front page, which is
                  where the site sends a deleted song (seen that day);
    "404"         404 or 410: deleted only when a LATER run says so again;
    "alive"       the song's own page answered;
    "unknown"     any other redirect (another song, a login, a notice);
    "unreachable" 5xx, timeout, network: the site is not answering now.
    Only the first two ever delete anything."""
    try:
        _, final = fetch(url, with_url=True)
    except NotFound:
        return "404"
    except RuntimeError:
        return "unreachable"
    f, b = urllib.parse.urlsplit(final), urllib.parse.urlsplit(BASE)
    if f"/{section}/{sid}/" in f.path:
        return "alive"
    if f.netloc == b.netloc and f.path.rstrip("/") == f"{b.path}/{section}":
        return "deleted"
    return "unknown"


def _seen_ids(seen_file, pass_no):
    """Ids the pass `pass_no` has seen. The file keeps "<pass>TAB<id>" lines,
    so a new pass starts the moment the cursor says so, with no second write
    that a cut run could leave undone."""
    if not seen_file.exists():
        return set()
    tag = f"{pass_no}\t"
    return {line[len(tag):] for line in seen_file.read_text(encoding="utf-8").split("\n")
            if line.startswith(tag)}


def _mark_gone(gone, prefix, sid, rec):
    gone[prefix + sid] = {"id": prefix + sid, "url": rec.get("url", ""),
                          "title": rec.get("title", ""), "date": today()}
    _save_gone(gone)


def walk_listing(section, entry_re, index_file, make_record, sweep_pages=SWEEP_PAGES):
    """Brings index_file up to the site's listing; returns the run's report.

    1. "noutăți": pages from the first one, until QUIET_PAGES in a row bring
       no new id. The list is newest first, so this finds every new upload.
    2. The rotating full pass: at most `sweep_pages` pages from the saved
       cursor (<section>_sweep.json, written through a temp file after each
       page), starting after the pages the "noutăți" just read; every page
       read goes to <section>_sweep_seen.txt with the pass number. A run cut
       by its time budget loses nothing. New ids found deep in the list
       (titles under no letter) are indexed like any other.
    3. The pass ends only when its last page was read in this pass AND it saw
       nearly as many songs as the site announces; a short pass starts again
       instead. Then the indexed songs it did not see are candidates, unless
       there are more than max(200, 2% of the index): that is a site in
       trouble, not deletions, so a ::warning and nothing deleted.
    4. Each candidate's own page decides (_page_state), after a canary
       (_canary): a song listed in this very run must come out alive, or the
       run stops. A redirect onto the section's front page deletes at once; a
       404 must be seen again by a later run; any other redirect deletes
       nothing and is named in a ::warning and in the report; a page that
       does not answer goes to the back of the queue and, after GIVE_UP_RUNS
       runs, leaves it undeleted. Deleted ones go to gone.jsonl; a song seen
       in the list again leaves it.

    Stops the run (exit 1), so nothing gets published: a first page without
    songs or without "N rezultate" while we hold an index (maintenance, a
    consent wall, a new paginator), and an empty page inside the announced
    range. A transport failure only ends this walk with a warning.
    """
    OUT.mkdir(parents=True, exist_ok=True)
    prefix = "" if section == "acorduri" else "c"
    index = latest_records(index_file)
    gone = {rec["id"]: rec for rec in _read_jsonl(_gone_file())}
    cursor_file = OUT / f"{section}_sweep.json"
    seen_file = OUT / f"{section}_sweep_seen.txt"
    cursor = {"pass": 1, "page": 1, "reached_last": False, "pending": [], "recheck": []}
    if cursor_file.exists():
        cursor.update(json.loads(cursor_file.read_text(encoding="utf-8")))
    back, listed_now, added, over_cap = set(), [], 0, []
    announced = last = None

    def stop(why):
        sys.exit(f"::error title=Lista {section}::{why} Nu scriu nimic mai departe.")

    def read_page(page):
        """Entries of a listing page; [] means the list ended."""
        nonlocal announced, last
        body = fetch(_listing_url(section, page))
        entries = entry_re.findall(body)
        if page == 1:
            m = ANNOUNCED.search(body)
            if (not entries or not m) and index:
                stop(f"prima pagina vine fara cantari sau fara „N rezultate” "
                     f"(intrari: {len(entries)}), desi avem {len(index)} in index; "
                     "mentenanta, consimtamant sau alta paginare?")
            announced = int(m.group(1).replace(".", "")) if m else 0
            nums = [int(x) for x in re.findall(
                rf"/{section}/index-alfabetic/0/pagina/(\d+)", body)]
            last = max(nums, default=1)
        if not entries and page < last:
            stop(f"pagina {page} din {last} n-are nicio cantare, desi site-ul "
                 f"anunta {announced}; structura s-a schimbat?")
        return entries

    def take(entries, out, seen):
        nonlocal added
        new = 0
        for path, sid, _slug, title, tail in entries:
            listed_now.append(sid)
            if prefix + sid in gone:
                back.add(prefix + sid)
            if sid in index:
                continue
            rec = make_record(path, sid, title, tail)
            index[sid] = rec
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            new += 1
        out.flush()
        seen.write("".join(f"{cursor['pass']}\t{e[1]}\n" for e in entries))
        seen.flush()
        added += new
        return new

    with index_file.open("a", encoding="utf-8") as out, \
            seen_file.open("a", encoding="utf-8") as seen:
        try:
            page, quiet, n_read = 1, 0, 0
            while quiet < QUIET_PAGES:
                entries = read_page(page)
                if not entries:
                    break  # past the last page (or the last one, emptied)
                quiet = 0 if take(entries, out, seen) else quiet + 1
                n_read = page
                if page >= last:
                    cursor["reached_last"] = True
                page += 1
            print(f"[{section}] noutati: {n_read} pagini, +{added}", flush=True)
            page = max(cursor["page"], n_read + 1)  # those pages are read already
            todo = 0 if (cursor["pending"] or cursor["recheck"]) else sweep_pages
            while todo > 0 and not cursor["reached_last"]:
                entries = read_page(page)
                if entries:
                    take(entries, out, seen)
                if page >= last or not entries:
                    cursor["reached_last"] = True
                page += 1
                todo -= 1
                cursor["page"] = page
                _save_json(cursor_file, cursor)
            _save_json(cursor_file, cursor)
            if cursor["reached_last"] and not cursor["pending"] and not cursor["recheck"]:
                seen_ids = _seen_ids(seen_file, cursor["pass"])
                short = announced - len(seen_ids)
                fresh = {"pass": cursor["pass"] + 1, "page": 1, "reached_last": False,
                         "pending": [], "recheck": []}
                if short > max(25, announced // 100):
                    print(f"::warning title=Trecere {section} incompleta::a vazut "
                          f"{len(seen_ids)} din {announced}; o iau de la capat, "
                          "fara sa sterg nimic", flush=True)
                else:
                    cand = sorted((sid for sid in index if sid not in seen_ids
                                   and prefix + sid not in gone), key=int)
                    cap = max(200, len(index) // 50)
                    if len(cand) > cap:
                        # All of them in raport_liste.json, for the check by
                        # hand (docs/runbook.md, §2): none is deleted.
                        over_cap = cand
                        print(f"::warning title=Prea multe nevazute in {section}::"
                              f"{len(cand)} peste pragul de {cap}; nu sterg nimic, "
                              f"de verificat de mana (primele: {cand[:10]})", flush=True)
                    else:
                        fresh["pending"] = cand
                    print(f"[{section}] trecere completa ({len(seen_ids)} vazute); "
                          f"{len(fresh['pending'])} nevazute de verificat", flush=True)
                cursor = fresh
                _save_json(cursor_file, cursor)
                seen.truncate(0)  # the old pass's lines; the cursor already moved on
        except RuntimeError as e:
            _save_json(cursor_file, cursor)
            print(f"::warning title=Lista {section} intrerupta::{e}. "
                  "Reiau de aici la rularea urmatoare.", flush=True)

    verified, unknown, gave_up = 0, [], []
    if (cursor["pending"] or cursor["recheck"]) and listed_now:
        if _canary(section, index, listed_now, stop) == "unreachable":
            print(f"::warning title=Verificare {section} amanata::site-ul nu "
                  "raspunde la canar; reiau la rularea urmatoare", flush=True)
        else:
            tries = cursor.setdefault("tries", {})
            streak = 0  # unreachable in a row: the site went down, stop for now

            def defer(queue, sid):
                """An unreachable candidate goes to the back of its queue; after
                GIVE_UP_RUNS runs it leaves, NOT deleted, named in a warning,
                so one page that always answers 5xx or 403 cannot hold the
                full pass back forever (review, 29 nov 2026)."""
                tries[sid] = tries.get(sid, 0) + 1
                queue.remove(sid)
                if tries[sid] >= GIVE_UP_RUNS:
                    tries.pop(sid)
                    gave_up.append(sid)
                else:
                    queue.append(sid)
                _save_json(cursor_file, cursor)

            # 404s from an EARLIER run first: the second one that says so
            # deletes; alive or anything else, it stays. A snapshot, so the
            # 404s found below wait for the next run. Each candidate is asked
            # at most once a run.
            for queue in (cursor["recheck"], cursor["pending"]):
                for sid in list(queue):
                    if streak >= UNREACHABLE_STREAK:
                        break
                    rec = index.get(sid, {})
                    state = _page_state(section, sid, rec.get("url", ""))
                    if state == "unreachable":
                        streak += 1
                        defer(queue, sid)
                        continue
                    streak = 0
                    if state == "deleted" or (state == "404" and queue is cursor["recheck"]):
                        _mark_gone(gone, prefix, sid, rec)
                        verified += 1
                    elif state == "404":
                        cursor["recheck"].append(sid)
                    elif state == "unknown":
                        unknown.append(sid)
                    queue.remove(sid)
                    tries.pop(sid, None)
                    _save_json(cursor_file, cursor)
            if gave_up:
                print(f"::warning title=Nu raspund in {section}::{gave_up} n-au raspuns "
                      f"la {GIVE_UP_RUNS} rulari; ies din verificare, NEsterse", flush=True)
            if unknown:
                print(f"::warning title=Redirect necunoscut in {section}::{unknown} "
                      "trimit altundeva decat la ele sau la prima pagina; nesterse, "
                      "de vazut de mana", flush=True)
    if back:
        for gid in back:
            gone.pop(gid, None)
        _save_gone(gone)
        print(f"[{section}] {len(back)} inapoi pe site, scoase din gone.jsonl")

    in_gone = sum(1 for g in gone if g.startswith("c") == bool(prefix))
    report = {"announced": announced, "index": len(index), "gone": in_gone,
              "new": added, "newly_gone": verified, "sweep_page": cursor["page"],
              "pass": cursor["pass"], "last_page": last,
              "pending": len(cursor["pending"]), "recheck": len(cursor["recheck"]),
              "unknown": unknown, "gave_up": gave_up, "over_cap": over_cap,
              "date": today()}
    _report(section, report)
    return report


def _canary(section, index, listed_now, stop):
    """"alive" or "unreachable"; stops the run otherwise. The last song read
    in the listing must come out alive; when it looks deleted (it may have
    been, just now), a second listed song decides before the run stops."""
    picks = [listed_now[-1]] + [s for s in reversed(listed_now) if s != listed_now[-1]][:1]
    seen = []
    for sid in picks:
        state = _page_state(section, sid, index[sid].get("url", ""))
        if state in ("alive", "unreachable"):
            return state
        seen.append(f"{sid}: {state}")
    stop(f"canarii {seen}, listati chiar acum, nu ies vii la verificare; "
         "verificarea nu mai e de incredere.")


def _report(section, report):
    """Announced vs indexed, in the log, the run summary and raport_liste.json.
    A gap past the threshold is a ::warning, not silence."""
    rf = OUT / "raport_liste.json"
    allr = json.loads(rf.read_text(encoding="utf-8")) if rf.exists() else {}
    allr[section] = report
    _save_json(rf, allr)
    if report["announced"] is None:
        return  # page 1 never answered: the warning above says why
    gap = report["announced"] - (report["index"] - report["gone"])
    line = (f"{section}: site {report['announced']}, index {report['index']}, "
            f"sterse {report['gone']}, noi {report['new']}, trecerea la pagina "
            f"{report['sweep_page']} din {report['last_page']}")
    print(line, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"- {line}\n")
    if gap > max(25, report["announced"] // 200):
        print(f"::warning title=Index {section} in urma site-ului::lipsesc {gap} "
              "fata de cat anunta site-ul; trecerea completa le aduce", flush=True)


# ---------------------------------------------------------------- enumerate

LISTING_ENTRY = re.compile(
    r'<a href="(?:https://www\.resursecrestine\.ro)?(/acorduri/(\d+)/([^"]+))"'
    r'\s+class="listingTitleLink">([^<]+)</a>(.*?)(?=<a href="[^"]*/acorduri/\d+/|$)',
    re.S,
)
AUTHOR_IN_ENTRY = re.compile(r'index-autori/[^"]*"[^>]*>\s*([^<]+?)\s*</a>', re.S)
THEME_IN_ENTRY = re.compile(r'index-tematic/[^"]*"[^>]*>\s*([^<]+?)\s*</a>', re.S)


def _acorduri_record(path, sid, title, tail):
    author_m = AUTHOR_IN_ENTRY.search(tail)
    theme_m = THEME_IN_ENTRY.search(tail)
    return {
        "id": sid,
        "url": BASE + path,
        "title": html.unescape(title).strip(),
        "author": html.unescape(author_m.group(1)).strip() if author_m else "",
        "theme": html.unescape(theme_m.group(1)).strip() if theme_m else "",
    }


def enumerate_songs(sweep_pages=SWEEP_PAGES) -> None:
    r = walk_listing("acorduri", LISTING_ENTRY, INDEX_FILE, _acorduri_record,
                     sweep_pages)
    print(f"enumeration done: {r['index']} songs indexed")


# ---------------------------------------------------------------- conversion

BR = re.compile(r"<br\s*\\?/?\s*>")
CHORD_ANCHOR = re.compile(
    r'<a[^>]*class="nice-acord"[^>]*>(.*?)</a>', re.S
)
TAG = re.compile(r"<[^>]+>")
WRAPPER = re.compile(
    r'class="stil-acorduri"+[^>]*>(.*?)</span>', re.S
)
TITLE_TAG = re.compile(r"<title>\s*(.*?)\s*</title>", re.S)
# Cloudflare hides e-mail addresses in the page as
# <a ... data-cfemail="HEX">[email&#160;protected]</a>; the browser decodes them
# with JavaScript, we never run it, so "[email protected]" reached the catalog
# (35 songs) and the app showed it as a chord chip.
CF_EMAIL = re.compile(r'<a[^>]*\bdata-cfemail="([0-9a-fA-F]*)"[^>]*>(.*?)</a>', re.S)
# A bracket pair, for telling "[Am]" (a chord a contributor typed inline,
# song 234) from literal brackets in the lyric ("[ E glorios, ... ]", 63699).
BRACKET_PAIR = re.compile(r"\[([^\[\]]*)\]")

# Strict chord token for detecting PLAIN-TEXT chord lines (some contributors
# write chords without the nice-acord markup). Root A-G + optional accidental
# + a restricted quality alphabet + optional slash bass. Deliberately strict:
# quality letters outside (m, maj, min, dim, aug, sus, add) are rejected so
# Romanian words like "Da"/"Ce"/"Fa" don't false-positive; the truly ambiguous
# survivors ("E", "A", "Am") only count on lines where EVERY token is a chord.
# Capital M major ("DM", "GM7", "A#Maj9") and mid-quality accidentals
# ("Am7b5", "Ebadd#11") are accepted, both frequent on contributor rows.
# A dangling slash ("Bb/") is a chord whose bass sits in a nice-acord anchor
# right after it ("Bb/[F]"): accepting it lets the row refold as "Bb/F".
CHORD_TOKEN = re.compile(
    r"^[A-G][#b]?"
    r"(?:m(?!aj)|maj|min|dim|aug|sus|add|M(?!aj)|Maj|[0-9#b+°])*"
    r"(?:/[A-G][#b]?|/)?$"
)

# Romanian solfège notation (Sol, Re/Fa#, mim7, lam...), mapped to letters so
# the songs transpose like everything else. Bare note names double as
# Romanian words ("la", "si", "mi"), so a line only counts as solfège when
# at least one UNAMBIGUOUS token (accidental/minor/quality/slash) anchors it.
SOLFEGE_PART = re.compile(
    r"^(do|re|mi|fa|sol|la|si)([#b]?)(m(?!aj))?"
    r"((?:maj|min|dim|aug|sus|add|[0-9]|\+|°)*)$",
    re.I,
)
NOTE_MAP = {"do": "C", "re": "D", "mi": "E", "fa": "F",
            "sol": "G", "la": "A", "si": "B"}
MARKER = re.compile(r"^(?:/+:?|:/+|x\d+|\||,|-|\.|[0-9])+$")


def _solfege_part_to_letter(part):
    m = SOLFEGE_PART.match(part)
    if not m:
        return None
    return (NOTE_MAP[m.group(1).lower()] + (m.group(2) or "")
            + ("m" if m.group(3) else "") + (m.group(4) or ""))


def _solfege_to_letter(token):
    parts = token.split("/")
    if not parts or len(parts) > 2:
        return None
    root = _solfege_part_to_letter(parts[0])
    if root is None:
        return None
    if len(parts) == 1 or parts[1] == "":
        return root
    bass = _solfege_part_to_letter(parts[1])
    return None if bass is None else root + "/" + bass


def _is_unambiguous_solfege(token):
    if "/" in token:
        return _solfege_to_letter(token) is not None
    m = SOLFEGE_PART.match(token)
    return bool(m and (m.group(2) or m.group(3) or m.group(4)))


def _is_bare_cap_solfege(token):
    m = SOLFEGE_PART.match(token)
    if not m or m.group(2) or m.group(3) or m.group(4):
        return False
    return token[:1].isupper()


def _clean_token(token):
    """Wrapping parens/brackets and riding punctuation off a loose chord
    token: "(F)", "Bbm.", "Eb).", because contributors write chord runs
    as "C. F. G. C"."""
    token = re.sub(r"^[(\[]+", "", token)
    return re.sub(r"[)\],;:.]+$", "", token)


def _is_chordish(token):
    # "Amin" fits the letter grammar (A + min) but is the sung word Amen.
    if token.lower() == "amin":
        return False
    if CHORD_TOKEN.match(token) or _is_unambiguous_solfege(token):
        return True
    if "-" in token:
        parts = [p for p in token.split("-") if p]
        return bool(parts) and all(
            CHORD_TOKEN.match(p) or _is_unambiguous_solfege(p)
            or _is_bare_cap_solfege(p) for p in parts)
    return False


def _is_plain_chord_line(text):
    """True when a no-anchor line consists solely of chord tokens/markers."""
    tokens = text.split()
    if not tokens or len(tokens) > 12:
        return False
    has_chord = has_solfege_anchor = False
    bare_solfege = 0
    for t in tokens:
        if len(t) > 20:
            return False
        t = _clean_token(t)
        if not t:
            continue
        if _is_chordish(t):
            has_chord = True
            if _is_unambiguous_solfege(t) or "-" in t:
                has_solfege_anchor = True
            continue
        if _is_bare_cap_solfege(t):
            bare_solfege += 1
            continue
        if MARKER.match(t):
            continue
        return False
    return has_chord or (bare_solfege > 0 and has_solfege_anchor)


def _to_letter_chord(token):
    """Solfège → letter notation; dash-joined runs convert piecewise."""
    mapped = _solfege_to_letter(token)
    if mapped is not None:
        return mapped
    if "-" in token:
        return "-".join(
            (_solfege_to_letter(p) or p) if p else "" for p in token.split("-"))
    return token


def _plain_chords(text):
    """(column, chord) pairs from a plain-text chord line: standalone digit
    qualities attach to the previous chord ("mim 7" → "mim7"), solfège maps
    to letters, and pure markers are dropped."""
    toks = []
    for m in re.finditer(r"\S+", text):
        t = m.group(0)
        if re.match(r"^[0-9]+$", t) and toks:
            toks[-1] = (toks[-1][0], toks[-1][1] + t)
        else:
            toks.append((m.start(), t))
    out = []
    for col, t in toks:
        t = _clean_token(t)
        if not t:
            continue
        if (_is_chordish(t) or _is_bare_cap_solfege(t)
                or re.match(r"^[0-9]+$", t) is None and not MARKER.match(t)):
            out.append((col, _to_letter_chord(t)))
    return out


def _decode_cf_email(m):
    """data-cfemail is hex: the first byte is the key, every other byte is a
    character XOR-ed with it. Undecodable -> the link text without brackets,
    so it can't turn into a chord chip either."""
    try:
        raw = bytes.fromhex(m.group(1))
        key = raw[0]  # IndexError on an empty attribute
        return html.escape(bytes(b ^ key for b in raw[1:]).decode("utf-8"))
    except (ValueError, IndexError, UnicodeDecodeError):
        return m.group(2).replace("[", "").replace("]", "")


def _neutralize_brackets(text):
    """Literal [ and ] in lyric text become ( and ).

    In ChordPro a bracket IS a chord. Once chords merge into a line that
    starts with "[ E glorios," the app pairs that "[" with the "]" of the
    first chord and swallows the lyric into one chip (63699). A pair whose
    content is a chord ("[Am]", typed inline by the contributor) is kept.
    """
    out, pos = [], 0
    for m in BRACKET_PAIR.finditer(text):
        if _is_chordish(m.group(1).strip()):
            out.append(text[pos:m.start()].replace("[", "(").replace("]", ")"))
            out.append(m.group(0))
            pos = m.end()
    out.append(text[pos:].replace("[", "(").replace("]", ")"))
    return "".join(out)


def _visible(fragment: str) -> str:
    """Strip tags and decode entities; nbsp becomes a regular space."""
    text = TAG.sub("", fragment)
    text = html.unescape(text)
    return text.replace(" ", " ")


def _line_parts(line: str):
    """Split one HTML line into (column, chord) anchors + the plain visible text.

    Returns (chords, text, vis) where chords is a list of (col, chord) with
    col being the visible-column where the chord starts, text is the line's
    visible text with the chord names removed (spacing preserved), and vis is
    the full visible line WITH the (unmapped) chord names in place, so
    columns in vis are the same visible columns the chords report.
    """
    # Mimic browser whitespace handling BEFORE measuring columns: literal
    # newlines/tabs/spaces from HTML source formatting collapse to nothing at
    # the line edges and to a single space inside. Positioning on these pages
    # is done exclusively with &nbsp; entities, which are untouched here
    # because they are still entity-encoded at this point.
    line = re.sub(r"[\r\n\t ]+", " ", line).strip()
    chords = []
    plain = []
    vis = []
    col = 0  # VISIBLE column: includes the width of chord names already seen,
    #          because the lyric line underneath is aligned against what the
    #          browser renders (chords occupy columns there).
    pos = 0
    for m in CHORD_ANCHOR.finditer(line):
        before = _visible(line[pos : m.start()])
        plain.append(before)
        vis.append(before)
        col += len(before)
        chord = _visible(m.group(1)).strip()
        if chord:
            # Map solfège to letters, but advance the visible column by the
            # ORIGINAL width, that's what the browser rendered above lyrics.
            chords.append((col, _to_letter_chord(chord)))
            vis.append(chord)
            col += len(chord)
        pos = m.end()
    rest = _visible(line[pos:])
    plain.append(rest)
    vis.append(rest)
    return chords, "".join(plain), "".join(vis)


def to_chordpro(body_html: str) -> str:
    """Convert a stil-acorduri HTML block to a ChordPro body."""
    # Unicode line/paragraph separators (U+2028/U+2029/NEL) occasionally appear
    # in contributor-pasted content. json.dumps leaves them unescaped, and both
    # Python's splitlines() and some editors treat them as newlines; flatten
    # them to spaces before they can leak into the output.
    for ch in (" ", " ", "\x85"):
        body_html = body_html.replace(ch, " ")
    body_html = CF_EMAIL.sub(_decode_cf_email, body_html)
    lines = BR.split(body_html)
    parsed = []  # (chords, text) per line
    for raw_line in lines:
        chords, text, vis = _line_parts(raw_line)
        text = _neutralize_brackets(text.rstrip())
        # Recognize chord lines written as plain text (no nice-acord markup).
        if not chords and _is_plain_chord_line(text):
            chords = _plain_chords(text)
            text = ""
        elif chords and text.strip() and _is_plain_chord_line(text):
            # Anchor chords AND loose text chords on one row ("[Fm7]  Bbm. Ab"
            # in the old output): refold the whole visible row so every chord
            # merges into the lyric below instead of leaving the loose ones
            # behind as lyric text.
            chords = _plain_chords(vis)
            text = ""
        parsed.append((chords, text))

    out = []
    i = 0
    while i < len(parsed):
        chords, text = parsed[i]
        if not chords:
            out.append(text)
            i += 1
            continue

        # Chord line. Pair it with the next line when that one is lyrics.
        next_is_lyric = (
            i + 1 < len(parsed)
            and not parsed[i + 1][0]
            and parsed[i + 1][1].strip() != ""
        )
        annotation = text.strip()
        if next_is_lyric and not annotation:
            lyric = parsed[i + 1][1]
            merged = []
            last = 0
            for col, chord in chords:
                col = min(col, max(len(lyric), col))
                if col > len(lyric):
                    lyric = lyric.ljust(col)
                merged.append(lyric[last:col])
                merged.append(f"[{chord}]")
                last = col
            merged.append(lyric[last:])
            out.append("".join(merged))
            i += 2
        else:
            # Chord-only line (intros, turnarounds) or chord line carrying
            # annotation text: emit it standalone, chords inline in place.
            # `text` holds the annotation with chord names removed, while the
            # chord columns are visible columns; track both cursors.
            merged = []
            cursor = 0  # visible column emitted so far
            consumed = 0  # prefix of `text` already emitted
            for col, chord in chords:
                gap = col - cursor
                if gap > 0:
                    piece = text[consumed : consumed + gap]
                    merged.append(piece.ljust(gap))
                    consumed += len(piece)
                merged.append(f"[{chord}]")
                cursor = col + len(chord)
            merged.append(text[consumed:])
            out.append("".join(merged).rstrip())
            i += 1

    # Collapse >2 consecutive blank lines and trim edges.
    result = []
    blanks = 0
    for line in out:
        if line.strip() == "":
            blanks += 1
            if blanks > 1:
                continue
            result.append("")
        else:
            blanks = 0
            result.append(line)
    while result and result[0] == "":
        result.pop(0)
    while result and result[-1] == "":
        result.pop()
    return "\n".join(result)


def extract_parts(page_html):
    """Pull the chords block + page title out of a full song page."""
    m = WRAPPER.search(page_html)
    wrapper = m.group(1) if m else None
    page_title = ""
    t = TITLE_TAG.search(page_html)
    if t:
        page_title = html.unescape(TAG.sub("", t.group(1))).strip()
        page_title = re.sub(
            r"\s*-\s*Resurse Cre[șs]tine\s*$", "", page_title
        ).strip()
    return wrapper, page_title


def build_doc(wrapper_html, page_title, meta):
    """Chords-block HTML -> ChordPro document (metadata + attribution)."""
    if wrapper_html is None:
        return None
    body = to_chordpro(wrapper_html)
    if not body.strip():
        return None

    title = page_title or meta.get("title", "")

    doc = [f"{{title: {title}}}"]
    author = meta.get("author", "").strip()
    if author and author.lower() != "anonim":
        doc.append(f"{{artist: {author}}}")
    doc.append(f"# Sursă: resursecrestine.ro — {meta['url']}")
    # The licence line is added by write_songs_file(), from LICENSES.
    doc.append("")
    doc.append(body)
    return "\n".join(doc)


# ---------------------------------------------------------------- fetch

def fetch_songs() -> None:
    if not INDEX_FILE.exists():
        sys.exit("run the 'enumerate' phase first")
    index = [json.loads(l) for l in INDEX_FILE.read_text().split("\n") if l.strip()]
    records = latest_records(SONGS_FILE)
    gone = gone_ids()
    # Never fetched first, then the content failures past RETRY_DAYS, the
    # oldest probe first; songs the site deleted are not asked for.
    new = [e for e in index if e["id"] not in records and e["id"] not in gone]
    due = sorted((e for e in index if e["id"] in records and e["id"] not in gone
                  and is_due(records[e["id"]])),
                 key=lambda e: records[e["id"]].get("probed", ""))
    todo = new + due
    print(f"{len(index)} indexed, {len(records)} fetched, {len(new)} new, "
          f"{len(due)} to re-probe")

    failed = 0
    with SONGS_FILE.open("a", encoding="utf-8") as out:
        for n, meta in enumerate(todo, 1):
            try:
                page = fetch(meta["url"])
                wrapper, page_title = extract_parts(page)
                chordpro = build_doc(wrapper, page_title, meta)
            except RuntimeError as e:
                print(f"  !! giving up on {meta['url']}: {e}", flush=True)
                failed += 1
                continue
            record = dict(meta)
            record["chordpro"] = chordpro or ""
            record["ok"] = chordpro is not None
            # Keep the raw HTML so the converter can be improved and re-run
            # later (phase 'reconvert') without hitting the site again.
            record["html"] = wrapper or ""
            record["page_title"] = page_title
            record["probed"] = today()
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            if n % 25 == 0 or n == len(todo):
                print(f"fetched {n}/{len(todo)} (failed: {failed})", flush=True)
    print("fetch phase done")


def reconvert() -> None:
    """Re-run HTML->ChordPro conversion over stored raw HTML (no network)."""
    if not SONGS_FILE.exists():
        sys.exit("nothing to reconvert")
    records = [json.loads(l) for l in SONGS_FILE.read_text().split("\n") if l.strip()]
    changed = 0
    for rec in records:
        wrapper = rec.get("html") or None
        chordpro = build_doc(wrapper, rec.get("page_title", ""), rec)
        new_ok = chordpro is not None
        if rec.get("chordpro") != (chordpro or "") or rec.get("ok") != new_ok:
            changed += 1
        rec["chordpro"] = chordpro or ""
        rec["ok"] = new_ok
    with SONGS_FILE.open("w", encoding="utf-8") as out:
        for rec in records:
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"reconverted {len(records)} songs ({changed} changed)")


# ---------------------------------------------------------------- finalize

def _char_trigrams(text):
    t = re.sub(r"[^a-z0-9]+", "", _fold_search(text))
    return {t[i:i + 3] for i in range(len(t) - 2)} if len(t) > 2 else set()


def _fold_search(text):
    import unicodedata
    t = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _strip_chordpro(chordpro):
    """Lyric text of a ChordPro doc: no [chords], {directives}, # comments,
    and no chord-noise lines (plain chord runs, Intro:/Capo lines): those
    would drag down the similarity score of a genuine same-song pairing."""
    out = []
    for line in chordpro.split("\n"):
        s = line.strip()
        if not s or s.startswith("#") or (s.startswith("{") and s.endswith("}")):
            continue
        bare = re.sub(r"\[[^\]]*\]", "", line)
        b = bare.strip()
        if not b or _is_plain_chord_line(b):
            continue
        if re.match(r"^(intro|capo|outro|bridge|interlud)", b, re.I) and len(b) < 60:
            continue
        out.append(bare)
    return "\n".join(out)


def _lyrics_match(lyrics, chordpro):
    """Same-title pairing can hit a DIFFERENT song, so clean lyrics ship only
    past this gate: character-trigram Jaccard between them and the chord
    version's stripped text (trigrams shrug off the alignment gaps that break
    whole words). Threshold chosen loose enough for variant verses, tight
    enough to reject different songs."""
    a = _char_trigrams(lyrics)
    b = _char_trigrams(_strip_chordpro(chordpro))
    union = len(a | b)
    return union > 0 and len(a & b) / union >= 0.45


def _load_clean_lyrics():
    """chord_id -> clean lyrics body, when tool/fetch_lyrics_for_chords.py ran.
    Candidates only: write_songs_file() runs _lyrics_match on them.

    Never a text taken from window.cantecContent (29 nov 2026): it would ship
    as the chord sheet's "Doar versuri" version and walk past HOLD_BACK.
    fetch_lyrics_for_chords.py no longer seeds them; this drops any pairing
    made before, by the url of the song it came from."""
    held = {rec["url"] for rec in latest_records(OUT / "cantece_songs.jsonl").values()
            if rec.get("text_source")}
    return {
        rec["chord_id"]: rec["lyrics"]
        for rec in _read_jsonl(OUT / "chord_lyrics.jsonl")
        if rec.get("url") not in held
    }


def _load_book_numbers():
    """song id -> hymn number, when tool/fetch_book_numbers.py ran."""
    return {
        rec["id"]: rec["number"]
        for rec in _read_jsonl(OUT / "book_numbers.jsonl")
        if rec.get("number") is not None
    }


def _read_jsonl(path):
    """Records from a .jsonl file; a partial trailing line (a fetcher may
    still be appending) is skipped instead of crashing finalize()."""
    if not path.exists():
        return
    for line in path.read_text().split("\n"):
        if not line.strip():
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


CURATED_DIR = pathlib.Path(__file__).parent / "curated"


ICAM_BOOK = "Laudele Domnului"


def _is_icam(song_id, text="", book="", album=""):
    """Whether a song (or a correction) belongs to "Laudele Domnului", whose
    2024 and 2005 editions from Editura ICAM are licensed for the app ONLY
    (ADR 0016, ADR 0028): its ids (tool/icam_ids.py: the list and the
    prefixes `ld24-`, `ld05-`), its source markers (`ld2024/`, `ld2005/`)
    and its book name, "Laudele Domnului" or "Laudele Domnului (2005)",
    which the public catalog no longer carries under any source. The old
    cantaricrestine.ro text of the same book is out too, so the name alone
    is enough to refuse. Each sign refuses on its own: a hand-built input
    may carry only one of them. A `null` book, text or album is an empty
    one, not a traceback in the public workflow.

    The album too (29 nov 2026): a song uploaded on resursecrestine.ro with
    the album "Laudele Domnului" gets no `book` (canonical_book() does not
    know the name) and would pass every check above. None on the site that
    day, but the full listing pass brings in whatever appears. Written the
    way people write it: any case, with or without diacritics or hyphens,
    and "LD 2024" or "LD 2005"."""
    sid, book = str(song_id), book or ""
    folded = re.sub(r"[^a-z0-9]+", " ", _fold_search(album or ""))
    return (sid in ICAM_IDS or sid.startswith(ICAM_ID_PREFIXES)
            or _icam_text(text)
            or book.startswith(ICAM_BOOK)
            or "laudele domnului" in folded
            or re.search(r"\bld ?20(?:24|05)\b", folded) is not None)


def _icam_text(text):
    """The signs of _is_icam() that live only in a song's TEXT: the source
    markers (`ld2024/`, `ld2005/`) and the `# Carte: Laudele Domnului` line.
    Apart because write_songs_file() treats them apart (F15, audit of
    14 dec 2026; ADR 0028): anyone with an account on resursecrestine.ro can
    type them into a song, so they drop that song, while the identity signs
    (id, book, album) still stop the run."""
    text = text or ""
    return (any(m in text for m in ICAM_URL_MARKERS)
            or f"# Carte: {ICAM_BOOK}" in text)


def _icam_text_song(song):
    """_icam_text() over every published field that carries a song's text."""
    return _icam_text(song.get("chordpro")) or _icam_text(song.get("lyrics"))


# Songs taken out of EVERY published file, by id. The sources keep serving
# them and the weekly run rebuilds everything from the sources, so a song
# deleted by hand from a package would be back the next Monday: the rule lives
# HERE and write_songs_file(), the one exit, drops them. Ids only, never text;
# the same idea as WITHDRAWN in build_book_packages.py, but per song.
REMOVED_SONGS = {
    # Songs withdrawn by the maintainer (27 Nov 2026); reasons in the app
    # repo's docs/juridic.md.
    "c5935",
    "c324953",
}


# Songs whose text the site serves only as a JavaScript string
# (window.cantecContent, pages without labeled stanzas; fetch_book_songs.py),
# 1.899 on 29 nov 2026. Most are international songs in English (Steven
# Curtis Chapman, Michael W. Smith, Hillsong, Petra): the B3 risk of audit
# 1.15.0 (docs/juridic.md, row B3; the rule in docs/audit-1.15.0-b3-autori.md,
# copied in tool/b3_autori.py), which the 1.052 already published carry.
#
# Timi decided on 29 nov 2026, told it may more than double that risk: they
# ALL come in (docs/juridic.md, §8). The tuple stays as the lever: a notice
# from a rights holder is answered by putting "B3" and/or "limba" back, and
# what it names is held back HERE, at the one exit, so neither the catalog
# nor a collection can carry it; the text stays in the state, so no request
# to the site is needed either way. The songs with labeled stanzas never
# come here: theirs is the risk taken on 25 oct 2026.
HOLD_BACK = ()
_B3 = re.compile(r"\b(?:" + "|".join(B3_AUTHORS) + ")")
_RO_WORDS = frozenset(
    "si și de la pe cu ce sa să ma mă mi te tu eu el ea ne noi voi lor meu mea "
    "tau tău ta tale mele sunt este e nu un o care cum am ai al din pentru "
    "doamne domnul isus isuse dumnezeu dumnezeul tatal tatăl cer slava slavă".split())
# English first, then the other languages seen among those pages or close
# to Romanian (Italian, Spanish, Portuguese, French, German, Hungarian), whose
# "e", "te", "tu" would count as Romanian. None of them is also a Romanian
# word that songs use ("le", "eu", "meu", "el", "mi" stay out).
_FOREIGN_WORDS = frozenset(
    "the you your my me i is of and to are we will for with his he thy thee "
    "oh how lord god jesus love all be it that this "
    "il che per io mio tuo dio sono con nelle signor signore gesu gesù "
    "y que los las por señor dios yo para es eres está jesús "
    "não você uma com deus senhor é em minha nós "
    "je vous les des est dans pour nous et mon notre qui dieu seigneur jésus "
    "ich und der die das ist nicht mein dich gott herr "
    "és az hogy nem isten jézus uram".split())
_RO_CHARS = re.compile("[ăâîșşțţ]")


def _b3(author):
    folded = unicodedata.normalize("NFKD", author).encode("ascii", "ignore")
    return bool(_B3.search(folded.decode("ascii").lower()))


def _is_romanian(text):
    """ponytail: counts Romanian and foreign function words plus the letters
    ăâîșț; a short Romanian text written without diacritics and with few
    function words can come out "not Romanian" and wait with the held-back
    ones, and a language missing from _FOREIGN_WORDS could pass as Romanian.
    Checked on 29 nov 2026: 400 of 400 from Cântările Harului and 392 of 400
    bookless songs judged Romanian (the 8 others are in English), 0 of 27
    pages without stanzas misjudged. Upgrade: character n-gram profiles, if
    Timi keeps the language rule."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    if not words:
        return False
    ro = sum(w in _RO_WORDS for w in words) + len(_RO_CHARS.findall(text.lower()))
    foreign = sum(w in _FOREIGN_WORDS for w in words)
    return ro >= max(3, len(words) // 8) and ro > 2 * foreign


def _held_back(song):
    """Why a song stays out of every published file (HOLD_BACK), or None."""
    if song.get("text_source") != "cantecContent":
        return None
    if "B3" in HOLD_BACK and _b3(song.get("author", "")):
        return "B3"
    if "limba" in HOLD_BACK and not _is_romanian(_strip_chordpro(song["chordpro"])):
        return "limba"
    return None


PDC_BOOK = "Pe Drumul Credinței"  # the BCEV Union's book
CC_URL = "https://creativecommons.org/licenses/by-nc-sa/3.0/"

# The licence of every published song, by its SOURCE (audit 1.15.0, B5 and S5,
# 26 oct 2026). Until then every package said "CC BY-NC-SA 3.0", so the
# project itself granted a CC licence on books nobody had licensed to it:
#   - resursecrestine.ro: the site's terms license the uploads under CC
#     BY-NC-SA 3.0. §4(a) wants the licence's address with every copy,
#     §4(d)(iv) a note that the work was adapted (the conversion to ChordPro, the
#     corrections in tool/curated/, clean lyrics from another page).
#   - "Pe Drumul Credinței": the BCEV Union allowed it in the app, nothing
#     more. Keyed by BOOK, ahead of the sources: the permission covers the
#     book whatever site its text came from, and a CC label on it is exactly
#     the claim B5 is about.
#   - cantaricrestine.ro, every other book: the source is named and the
#     rights stay with their holders. The site's terms allow free copying,
#     but that is not a licence the project can pass on, so none is claimed.
# Laudele Domnului 2024 never gets here: write_songs_file() refuses it first
# (ADR 0016). A source missing from this table stops the run instead of
# falling back to CC. The labels are part of the content hash, so a change
# here republishes every package at the next weekly run.
LICENSES = {
    PDC_BOOK: ("Cu permisiunea Uniunii BCEV, doar în aplicația Cântări de "
               "Laudă; fără drept de redistribuire"),
    "resursecrestine.ro": f"CC BY-NC-SA 3.0, {CC_URL}; adaptat: format ChordPro",
    "cantaricrestine.ro": "Drepturile aparțin titularilor",
}
LICENSE_PREFIX = "# Licență conținut: "
SOURCE_LINE = re.compile(r"^# Sursă: (\S+).*$", re.M)
LICENSE_LINE = re.compile(r"^# Licență conținut:.*\n?", re.M)


def _licensed(song):
    """(source, LICENSES key, chordpro with exactly one licence line, right
    under `# Sursă:`). The song's source is the site its `# Sursă:` names:
    the attribution every published song carries (finalize, curated/)."""
    text = LICENSE_LINE.sub("", song["chordpro"])
    m = SOURCE_LINE.search(text)
    if m is None:
        sys.exit(f"cantarea {song['id']}: fara randul '# Sursă: ...' "
                 "(atribuirea ceruta de licenta)")
    source = m.group(1)
    key = PDC_BOOK if song.get("book") == PDC_BOOK else source
    if key not in LICENSES:
        sys.exit(f"cantarea {song['id']}: sursa {source!r} n-are licenta "
                 "hotarata in LICENSES; nu se publica fara ea")
    line = LICENSE_PREFIX + LICENSES[key]
    return source, key, f"{text[:m.end()]}\n{line}{text[m.end():]}"


def _attribution(found_sources, found_keys):
    """The file header's `source` and `license`, from what its songs carry.
    One licence: that label. Several (catalog.json): each one named, in
    LICENSES order, never one of them stretched over the others."""
    keys = [k for k in LICENSES if k in found_keys]
    license_ = (LICENSES[keys[0]] if len(keys) == 1
                else " | ".join(f"{k}: {LICENSES[k]}" for k in keys))
    return " · ".join(sorted(found_sources)), license_


def _curated():
    """id -> manual correction, tool/curated/<id>.cho (full ChordPro doc)."""
    docs = {}
    for f in sorted(CURATED_DIR.glob("*.cho")):
        doc = f.read_text(encoding="utf-8").rstrip("\n")
        # The license (CC BY-NC-SA) requires attribution on every song.
        if "# Sursă:" not in doc:
            sys.exit(f"{f}: lipseste randul '# Sursă: ...' (atribuirea ceruta de licenta)")
        # tool/curated/ lives in the PUBLIC repo too (runbook §2): a fix to a
        # 2024 ICAM song kept here would publish the licensed text. Those
        # songs are not corrected by us at all; the text stays as ICAM sent
        # it and a fix goes to ICAM (ADR 0016).
        if _is_icam(f.stem, doc):
            sys.exit(f"{f}: corectura pentru o cantare din Laudele Domnului (ICAM); "
                     "textul nu se publica si nu se corecteaza aici, ADR 0016")
        docs[f.stem] = doc
    return docs


# Cedilla -> comma-below (ADR 0027): s/t with cedilla (U+015F U+0163 U+015E
# U+0162) become s/t with comma (U+0219 U+021B U+0218 U+021A). Written as
# escapes on purpose: the two spellings look the same in an editor.
COMMA_BELOW = str.maketrans("\u015f\u0163\u015e\u0162", "\u0219\u021b\u0218\u021a")
TEXT_FIELDS = ("title", "author", "theme", "album", "chordpro", "lyrics")


def write_songs_file(path, payload):
    """The one exit for every published song file: catalog.json (finalize),
    the book packages incl. Diverse (build_book_packages.py) and the
    collections (build_collection.py).

    The songs of REMOVED_SONGS are dropped HERE, so no output carries them.

    Manual corrections replace `chordpro` HERE, so no output can skip them,
    and drop `lyrics`: the corrected text is the only one that ships. The
    site's clean lyrics feed the app's synthetic "Doar versuri" version, so a
    typo reported there (`<id>-versuri`, ADR 0012) would survive a correction
    that passes the similarity gate, i.e. any small one. Without `lyrics` the
    version goes away and hiding chords shows the corrected text. The
    clean-lyrics gate judges the uncorrected songs. Both are idempotent: the
    book packages are cut from an already corrected catalog.json and come out
    the same.

    The licence is decided HERE too, from LICENSES: one `# Licență conținut:`
    line per song, under its `# Sursă:`, and the file's `source` and
    `license` header from what its songs carry. Callers pass neither: a
    package can no longer state a licence its songs do not have. The header
    goes right before `songs`, after `name` and `generated`, which the app
    reads from a file's first 512 bytes (CollectionsStore._headOf); a long
    label in front would push them out.

    Sources mix s/t with cedilla and with comma; here the cedilla ones become
    comma-below in the text fields (COMMA_BELOW, TEXT_FIELDS; ADR 0027).
    Idempotent, like the rest.
    """
    curated = _curated()
    # The last door before a file goes public: whatever path brought an
    # ICAM song here (a stale state, "ld" back in BOOKS, a hand-built input),
    # nothing is written (ADR 0016). Only the identity signs (id, book,
    # album): they come from our own pipeline, so one of them is a bug.
    icam = [s["id"] for s in payload["songs"]
            if _is_icam(s["id"], "", s.get("book", ""), s.get("album", ""))]
    if icam:
        sys.exit(f"{path.name}: {len(icam)} cantari din Laudele Domnului (ICAM), "
                 f"ex. {icam[:3]}; textul e licentiat doar pentru aplicatie, ADR 0016")
    # Dropped, not refused like ICAM: the sources bring them back every week
    # (REMOVED_SONGS), the state keeps the ones the site deleted (gone_ids(),
    # verified by walk_listing()) and the held-back ones (HOLD_BACK). In
    # place, so a caller holding the list (the book packages) counts what was
    # written; `count` follows. `text_source` is a state marker, never shipped.
    # The ICAM text signs too (F15, ADR 0028): a text typed by a site user
    # must not stop every publication; the song goes, named in the log.
    songs = payload["songs"]
    gone = gone_ids()
    out_of = collections.Counter()
    kept, named, icam_text = [], [], []
    for s in songs:
        sid = str(s["id"])
        why = ("REMOVED_SONGS" if sid in REMOVED_SONGS
               else "sterse de pe site" if sid in gone
               else "ICAM in text" if _icam_text_song(s)
               else _held_back(s))
        if why:
            out_of[why] += 1
            if why == "ICAM in text":
                icam_text.append(f"{sid} {s.get('title', '')}")
            continue
        if s.pop("text_source", None):
            named.append(f"{sid} {s['title']}")
        kept.append(s)
    # Each song from cantecContent that HOLD_BACK lets in, by name, in the log
    # and the run summary, for whatever file it goes into: nobody has read
    # them yet. Once: the marker is gone after this pass (write_package()
    # writes a file twice; the book packages are cut from catalog.json).
    # The ICAM text drops the same way, by name, for a human to look at.
    for what, ids in (("din cantecContent, publicate", named),
                      ("scoase, semne ICAM in text (ADR 0028, F15)", icam_text)):
        if not ids:
            continue
        print(f"{path.name}: {what} {len(ids)}:", *ids, sep="\n  ")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(f"\n{path.name}, {what} ({len(ids)}):\n")
                f.write("".join(f"- {x}\n" for x in ids))
    if len(kept) != len(songs):
        for why, n in sorted(out_of.items()):
            print(f"{path.name}: {n} scoase ({why})")
        songs[:] = kept
        payload["count"] = len(kept)
    applied = rejected = 0
    for song in payload["songs"]:
        doc = curated.get(str(song["id"]))
        if doc is not None:
            song["chordpro"] = doc
            song.pop("lyrics", None)
            applied += 1
        if "lyrics" in song and not _lyrics_match(song["lyrics"], song["chordpro"]):
            del song["lyrics"]
            rejected += 1
    sources, keys = set(), set()
    for song in payload["songs"]:
        source, key, song["chordpro"] = _licensed(song)
        sources.add(source)
        keys.add(key)
        # Cedilla -> comma-below (ADR 0027). After the clean-lyrics gate
        # (_lyrics_match) and _licensed, so it is only a spelling change: no
        # song gains or loses "Doar versuri" because of it. Text fields only:
        # id, url, book and number are keys (the app's copies are recognised
        # by url, and _licensed picks the PDC licence with == on the book
        # name). Titles and lyrics with no diacritics are not "repaired":
        # that would be a guess; the guard protects the shape of the data,
        # not the spelling. Laudele Domnului never passes here: 2024 stays
        # exactly as ICAM sent it (ADR 0016, decision 9), and the 2005 text
        # gets this same table once, at its own import (ADR 0028).
        for field in TEXT_FIELDS:
            if isinstance(song.get(field), str):
                song[field] = song[field].translate(COMMA_BELOW)
    songs = payload.pop("songs")
    payload.pop("source", None)
    payload.pop("license", None)
    payload["source"], payload["license"] = _attribution(sources, keys)
    payload["songs"] = songs
    path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    attached = sum("lyrics" in s for s in payload["songs"])
    if applied or attached or rejected:
        print(f"{path.name}: {applied} curated; clean lyrics: {attached} "
              f"attached, {rejected} rejected by similarity gate")


def write_package(path, payload, previous):
    """Writes a package a manifest lists (a book, a collection) through
    write_songs_file() and returns its manifest `generated` and `sha256`.

    `generated` moves only with the content (5 nov 2026). Until then every
    package took the date of the run, so "Actualizează biblioteca", which
    compares the manifest's date with the downloaded file's, fetched every
    book again whenever anything at all had changed (Diverse alone is
    30 MB). Now the file is first written with the date of `previous`, the
    same id's entry in the manifest published before; when its sha256 is the
    one `previous` carries, nothing changed: the date stays and so does the
    file, byte for byte. Otherwise it is written again with today's date,
    `payload["generated"]` as the caller set it. Writing twice is safe:
    write_songs_file() is idempotent on its own output.

    `sha256` is the published file's, so the app can tell a changed or a
    damaged download apart without trusting a date.

    A `previous` without sha256 (the manifests published before 5 nov 2026)
    gives the package today's date, like every run before. The transition is
    therefore a one-time manual step, not code: before the first run with
    this function, the published manifests go back up with each entry's
    sha256 taken from the digest GitHub keeps for its release asset and the
    dates unchanged (docs/runbook.md §2), so the first run moves only the
    books that really changed. In the workflow it would be a second source of
    truth for a single run.
    """
    today = payload["generated"]
    old = previous or {}
    if old.get("sha256") and old.get("generated"):
        payload["generated"] = old["generated"]
    write_songs_file(path, payload)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if sha == old.get("sha256") or payload["generated"] == today:
        return payload["generated"], sha
    payload["generated"] = today
    write_songs_file(path, payload)
    return today, hashlib.sha256(path.read_bytes()).hexdigest()


def _content_hash(songs):
    """Fingerprint of everything that decides the published songs: the
    uncorrected songs (clean lyrics candidates included), the corrections,
    the licence labels and REMOVED_SONGS. The weekly workflow publishes when it changes, not
    only when `count` does, so a reconversion, a correction or a new label
    reaches people at the same song count.

    The comma-below table and its fields are in too (ADR 0027). The workflow
    gate (count + content_hash) is computed in finalize() on the entries
    BEFORE write_songs_file(), so without it the conversion would be
    invisible to the gate: it would wait hidden and leave with the first
    unrelated change, on 17 books at once. With it, it leaves at the first run
    after tool/ reaches worship-book-catalog, on a date chosen.

    `addedAt` is NOT in it (finalize() stamps after hashing): a published song
    keeps its date, so the field never changes on its own; but the songs that
    write_songs_file() drops (REMOVED_SONGS, deleted, held back) are never in
    the published catalog, get today's date at every run, and would publish
    an unchanged catalog every week (ADR-0056)."""
    h = hashlib.sha256(
        json.dumps(songs, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    h.update(json.dumps(LICENSES, ensure_ascii=False).encode("utf-8"))
    h.update(json.dumps([TEXT_FIELDS, sorted(COMMA_BELOW.items())]).encode("utf-8"))
    h.update(json.dumps(sorted(REMOVED_SONGS)).encode("utf-8"))
    # The other two drops of write_songs_file(), for the same reason.
    h.update(json.dumps([sorted(gone_ids()), HOLD_BACK, B3_AUTHORS]).encode("utf-8"))
    for f in sorted(CURATED_DIR.glob("*.cho")):
        h.update(f.name.encode("utf-8") + b"\0" + f.read_bytes())
    return h.hexdigest()


def _published_file():
    """The catalog.json published before this run, the `dev` channel's: the
    weekly workflow downloads it here before 'finalize' (ADR-0056)."""
    return OUT / "published_catalog.json"


def _published_dates():
    """id -> `addedAt` ("" without one) of every song in the catalog published
    before this run, or None when there is no such file or it is not a
    catalog with songs (missing, cut short, another file)."""
    try:
        songs = json.loads(_published_file().read_text(encoding="utf-8"))["songs"]
        dates = {str(s["id"]): s.get("addedAt") for s in songs}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {k: v if isinstance(v, str) else "" for k, v in dates.items()} or None


def stamp_added(songs, published, day):
    """`addedAt`, the day a song first appeared in the published catalog, read
    by the app's "Nou" sticker (ADR-0056). The state that survives between
    runs is the published catalog itself, no file of its own.

    A song the published catalog has keeps its date, or stays without one.
    That is the seed: at the first run with the field no published song has
    one, so the 36.000 already out stay "old" and only those new since then
    get `day`. Without a published catalog (`published` None) nothing gets a
    date: every song would look new on every phone for a week."""
    if published is None:
        print("::warning title=Fara catalogul publicat::tool/out/"
              "published_catalog.json lipseste sau nu e un catalog; nicio "
              "cantare nu primeste addedAt la rularea asta", flush=True)
        return
    new = 0
    for s in songs:
        old = published.get(str(s["id"]))
        if old is None:
            s["addedAt"] = day
            new += 1
        elif old:
            s["addedAt"] = old
    print(f"addedAt: {new} cantari care nu sunt in catalogul publicat, cu {day}")


def finalize() -> None:
    if not SONGS_FILE.exists():
        sys.exit("run the 'fetch' phase first")
    clean_lyrics = _load_clean_lyrics()
    songs = []
    # The last record per id: a re-probe appends (is_due).
    for rec in latest_records(SONGS_FILE).values():
        if not rec.get("ok"):
            continue
        entry = {
            "id": rec["id"],
            "title": rec["title"],
            "author": rec.get("author", ""),
            "theme": rec.get("theme", ""),
            "url": rec["url"],
            # Today's converter over the stored HTML; the conversion frozen at
            # download is only the fallback (see the module docstring).
            "chordpro": build_doc(rec.get("html") or None,
                                  rec.get("page_title", ""), rec)
            or rec["chordpro"],
        }
        lyrics = clean_lyrics.get(rec["id"])
        if lyrics:
            entry["lyrics"] = lyrics
        songs.append(entry)

    # Songbook (carte) songs from the lyrics section, when fetched
    # (tool/fetch_book_songs.py). They carry a "book" field the app groups by.
    books_file = OUT / "cantece_songs.jsonl"
    if books_file.exists():
        numbers = _load_book_numbers()
        n_books = n_numbered = 0
        for rec in latest_records(books_file).values():
            # Same book name as the editions bundled in the app (ADR 0016,
            # ADR 0028): from any public source it would merge into one of
            # them in the Library. Dropped here, silently; write_songs_file()
            # refuses (_is_icam).
            if not rec.get("ok") or _is_icam("", "", rec.get("book", ""),
                                             rec.get("album", "")):
                continue
            entry = {
                "id": rec["id"],
                "title": rec["title"],
                "author": rec.get("author", ""),
                "theme": rec.get("theme", ""),
                "url": rec["url"],
                "book": rec.get("book", ""),
                "album": rec.get("album", ""),
                "chordpro": rec["chordpro"],
            }
            if rec.get("text_source"):
                entry["text_source"] = rec["text_source"]  # HOLD_BACK decides
            # Hymn number within the book ("cântarea nr. N"), when fetched
            # (tool/fetch_book_numbers.py). Shown and searchable in the app.
            number = numbers.get(rec["id"])
            if number is not None:
                entry["number"] = number
                n_numbered += 1
            songs.append(entry)
            n_books += 1
        print(f"merged {n_books} songbook songs ({n_numbered} with numbers)")

    # Songbook texts from the cantaricrestine.ro public API (lyrics for
    # projection; terms permit free copying/distribution, the app is free).
    # Lyrics-only, hymn numbers included (tool/fetch_cantaricrestine.py).
    cc_file = OUT / "cantaricrestine_songs.jsonl"
    if cc_file.exists():
        # Only the books still in BOOKS: the resumable state keeps the
        # records of a book dropped from it ("ld", ADR 0016) forever.
        cc_books = set(CC_BOOKS.values())
        cc_songs = [
            rec for rec in _read_jsonl(cc_file)
            if "page_done" not in rec and rec.get("book") in cc_books
        ]
        # Titles cleaned again from the stored record (clean_title(): the
        # state is never re-parsed), so "595 - Aleluia", stored as
        # "- Aleluia", meets its unnumbered twin "Aleluia" below.
        for rec in cc_songs:
            rec["title"] = cc_clean_title(rec["title"], rec["text"])
        # The site keeps duplicate uploads: most unnumbered entries shadow a
        # numbered one of the same title, or of the same words, in the same
        # book ("Cantati marire lui Isus - v2" is nr. 9 without diacritics);
        # drop those (and repeated unnumbered ones), keep the canonical
        # numbered hymn. Same words = the text folded like a search (case,
        # diacritics, punctuation and spacing ignored), nothing looser: a
        # guard on the shape of the data, not a judgment of which version is
        # better. Two NUMBERED entries with the same words both stay ("Nu mai
        # sunt al meu (I)" 217 and "(II)" 218: the book prints both).
        def text_key(rec):
            words = re.sub(r"[^a-z0-9]+", " ", _fold_search(rec["text"]))
            return (rec["book"], words.strip())

        numbered = set()
        for rec in cc_songs:
            if rec.get("number") is not None:
                numbered.add((rec["book"], _fold_search(rec["title"])))
                numbered.add(text_key(rec))
        seen_unnumbered = set()
        n_cc = n_cc_dropped = 0
        for rec in cc_songs:
            if rec.get("number") is None:
                keys = {(rec["book"], _fold_search(rec["title"])), text_key(rec)}
                if keys & (numbered | seen_unnumbered):
                    n_cc_dropped += 1
                    continue
                seen_unnumbered |= keys
            doc = "\n".join([
                f"{{title: {rec['title']}}}",
                f"# Carte: {rec['book']}",
                f"# Sursă: cantaricrestine.ro — {rec['url']}",
                "",
                rec["text"],
            ])
            entry = {
                "id": rec["id"],
                "title": rec["title"],
                "author": "",
                "theme": "",
                "url": rec["url"],
                "book": rec["book"],
                "album": rec["book"],
                "chordpro": doc,
            }
            if rec.get("number") is not None:
                entry["number"] = rec["number"]
            songs.append(entry)
            n_cc += 1
        print(f"merged {n_cc} cantaricrestine.ro songbook songs "
              f"({n_cc_dropped} duplicate uploads dropped)")
    songs.sort(key=lambda s: s["title"].translate(COMMA_BELOW).lower())
    CATALOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Ziua pe ceasul UTC (ADR-0056), nu pe cel al mașinii: aceeași zi la
    # workflow și pe laptop, iar aplicația știe că `addedAt` poate fi "mâine".
    day = time.strftime("%Y-%m-%d", time.gmtime())
    content_hash = _content_hash(songs)  # before addedAt, see its docstring
    stamp_added(songs, _published_dates(), day)
    # `source` and `license` come from write_songs_file(), per song source.
    payload = {
        "generated": day,
        "count": len(songs),
        "content_hash": content_hash,
        "songs": songs,
    }
    write_songs_file(CATALOG_FILE, payload)
    size_mb = CATALOG_FILE.stat().st_size / 1e6
    print(f"catalog.json written: {len(songs)} songs, {size_mb:.1f} MB")


if __name__ == "__main__":
    phase = sys.argv[1] if len(sys.argv) > 1 else "all"
    if phase in ("enumerate", "all"):
        pages = SWEEP_PAGES
        if "--sweep-pages" in sys.argv:
            pages = int(sys.argv[sys.argv.index("--sweep-pages") + 1])
        enumerate_songs(pages)
    if phase in ("fetch", "all"):
        fetch_songs()
    if phase == "reconvert":
        reconvert()
    if phase in ("finalize", "all", "reconvert"):
        finalize()
