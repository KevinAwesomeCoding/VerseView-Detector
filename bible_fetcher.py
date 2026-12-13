# -*- coding: utf-8 -*-
import requests
import certifi
import logging
import re

logger = logging.getLogger(__name__)

TIMEOUT = 6

# ── Book name → number map (for biblebytopic) ──
BOOK_NUMBERS = {
    "genesis": 1, "exodus": 2, "leviticus": 3, "numbers": 4,
    "deuteronomy": 5, "joshua": 6, "judges": 7, "ruth": 8,
    "1 samuel": 9, "2 samuel": 10, "1 kings": 11, "2 kings": 12,
    "1 chronicles": 13, "2 chronicles": 14, "ezra": 15, "nehemiah": 16,
    "esther": 17, "job": 18, "psalms": 19, "psalm": 19, "proverbs": 20,
    "ecclesiastes": 21, "song of solomon": 22, "isaiah": 23, "jeremiah": 24,
    "lamentations": 25, "ezekiel": 26, "daniel": 27, "hosea": 28,
    "joel": 29, "amos": 30, "obadiah": 31, "jonah": 32, "micah": 33,
    "nahum": 34, "habakkuk": 35, "zephaniah": 36, "haggai": 37,
    "zechariah": 38, "malachi": 39, "matthew": 40, "mark": 41,
    "luke": 42, "john": 43, "acts": 44, "romans": 45,
    "1 corinthians": 46, "2 corinthians": 47, "galatians": 48,
    "ephesians": 49, "philippians": 50, "colossians": 51,
    "1 thessalonians": 52, "2 thessalonians": 53, "1 timothy": 54,
    "2 timothy": 55, "titus": 56, "philemon": 57, "hebrews": 58,
    "james": 59, "1 peter": 60, "2 peter": 61, "1 john": 62,
    "2 john": 63, "3 john": 64, "jude": 65, "revelation": 66,
}

# ── bible.helloao.org book IDs ──
HELLOAO_BOOK_IDS = {
    "genesis": "GEN", "exodus": "EXO", "leviticus": "LEV", "numbers": "NUM",
    "deuteronomy": "DEU", "joshua": "JOS", "judges": "JDG", "ruth": "RUT",
    "1 samuel": "1SA", "2 samuel": "2SA", "1 kings": "1KI", "2 kings": "2KI",
    "1 chronicles": "1CH", "2 chronicles": "2CH", "ezra": "EZR", "nehemiah": "NEH",
    "esther": "EST", "job": "JOB", "psalms": "PSA", "psalm": "PSA",
    "proverbs": "PRO", "ecclesiastes": "ECC", "song of solomon": "SNG",
    "isaiah": "ISA", "jeremiah": "JER", "lamentations": "LAM", "ezekiel": "EZK",
    "daniel": "DAN", "hosea": "HOS", "joel": "JOL", "amos": "AMO",
    "obadiah": "OBA", "jonah": "JON", "micah": "MIC", "nahum": "NAM",
    "habakkuk": "HAB", "zephaniah": "ZEP", "haggai": "HAG", "zechariah": "ZEC",
    "malachi": "MAL", "matthew": "MAT", "mark": "MRK", "luke": "LUK",
    "john": "JHN", "acts": "ACT", "romans": "ROM", "1 corinthians": "1CO",
    "2 corinthians": "2CO", "galatians": "GAL", "ephesians": "EPH",
    "philippians": "PHP", "colossians": "COL", "1 thessalonians": "1TH",
    "2 thessalonians": "2TH", "1 timothy": "1TI", "2 timothy": "2TI",
    "titus": "TIT", "philemon": "PHM", "hebrews": "HEB", "james": "JAS",
    "1 peter": "1PE", "2 peter": "2PE", "1 john": "1JN", "2 john": "2JN",
    "3 john": "3JN", "jude": "JUD", "revelation": "REV",
}

# HelloAO uses translation IDs rather than the short labels exposed in the UI.
# Keep only verified public-domain aliases here; unknown labels retain the
# legacy uppercase path behavior for callers using other catalog IDs.
HELLOAO_TRANSLATION_IDS = {
    "kjv": "eng_kjv",
    "web": "ENGWEBP",
    "asv": "eng_asv",
    "webbe": "eng_webpb",
    "bsb": "BSB",
}

# ── Translation routing ──
# Maps user-selected translation → which APIs support it
TRANSLATION_APIS = {
    "kjv":  ["bible_api_com", "biblebytopic", "helloao"],
    "web":  ["bible_api_com", "biblebytopic", "helloao"],
    "asv":  ["biblebytopic", "helloao"],
    "net":  ["biblebytopic", "biblesdk", "helloao"],
    "oeb":  ["bible_api_com"],
    "webbe":["bible_api_com"],
    "nlt":  ["helloao"],
    "esv":  ["helloao"],
    "niv":  ["helloao"],
    "nasb": ["helloao"],
    "amp":  ["helloao"],
    "nkjv": ["helloao"],
    "csb":  ["helloao"],
    "msg":  ["helloao"],
    "bsb":  ["helloao"],
}

_HELLOAO_NON_BODY_CONTENT_TYPES = frozenset({
    "heading", "verse_number", "footnote", "note", "cross_reference",
    "poetry_indent", "line_break", "hebrew_subtitle",
})


def _helloao_is_non_body_item(item: dict) -> bool:
    item_type = item.get("type")
    return (
        isinstance(item_type, str)
        and item_type in _HELLOAO_NON_BODY_CONTENT_TYPES
    )


def _parse_ref(ref: str):
    """Parse 'John 3:16' → (book, chapter, verse)"""
    ref = ref.strip()
    m = re.match(r'^(.+?)\s+(\d+):(\d+)$', ref)
    if not m:
        return None, None, None
    return m.group(1).lower(), m.group(2), m.group(3)


# ─────────────────────────────────────
# API 1: bible-api.com (Tim Morgan)
# Supports: kjv, web, oeb, webbe, clementine
# ─────────────────────────────────────
def _fetch_bible_api_com(ref: str, translation: str) -> str | None:
    try:
        url = f"https://bible-api.com/{ref.replace(' ', '+')}?translation={translation}"
        r   = requests.get(url, timeout=TIMEOUT, verify=certifi.where())
        if r.status_code == 200:
            text = r.json().get("text", "").strip()
            if text:
                logger.debug(f"✅ bible-api.com: {ref} [{translation}]")
                return text
    except Exception as e:
        logger.debug(f"bible-api.com error: {e}")
    return None


# ─────────────────────────────────────
# API 2: biblebytopic.com
# Supports: kjv, asv, net, ulb, web
# ─────────────────────────────────────
def _fetch_biblebytopic(ref: str, translation: str) -> str | None:
    book, chapter, verse = _parse_ref(ref)
    if not book:
        return None
    book_num = BOOK_NUMBERS.get(book)
    if not book_num:
        return None
    tl = translation if translation in ["kjv", "asv", "net", "ulb", "web"] else "kjv"
    try:
        url = f"https://biblebytopic.com/api/getverse-{tl}/{book_num}/{chapter}/{verse}"
        r   = requests.get(url, timeout=TIMEOUT, verify=certifi.where())
        if r.status_code == 200:
            text = r.json().get("text", "").strip()
            if text:
                logger.debug(f"✅ biblebytopic: {ref} [{tl}]")
                return text
    except Exception as e:
        logger.debug(f"biblebytopic error: {e}")
    return None


# ─────────────────────────────────────
# API 3: bible.helloao.org
# Supports: 1000+ translations
# ─────────────────────────────────────
def _fetch_helloao(ref: str, translation: str) -> str | None:
    book, chapter, verse = _parse_ref(ref)
    if not book:
        return None
    book_id = HELLOAO_BOOK_IDS.get(book)
    if not book_id:
        return None
    tl = translation.upper()
    translation_id = HELLOAO_TRANSLATION_IDS.get(
        translation.lower(), translation.upper()
    )
    try:
        url = f"https://bible.helloao.org/api/{translation_id}/{book_id}/{chapter}.json"
        r   = requests.get(url, timeout=TIMEOUT, verify=certifi.where())
        if r.status_code == 200:
            data     = r.json()
            chapter  = data.get("chapter", {})
            verses   = _helloao_chapter_verses(chapter)
            verse_int = int(verse)
            for v in verses:
                if v.get("number") == verse_int:
                    content = v.get("content", [])
                    text = _parse_helloao_verse_content(content)
                    if text:
                        logger.debug(f"✅ helloao: {ref} [{tl}]")
                        return text
    except Exception as e:
        logger.debug(f"helloao error: {e}")
    return None


# ─────────────────────────────────────
# API 4: biblesdk.com
# Supports: NET only
# ─────────────────────────────────────
def _fetch_biblesdk(ref: str, translation: str) -> str | None:
    book, chapter, verse = _parse_ref(ref)
    if not book:
        return None
    book_id = HELLOAO_BOOK_IDS.get(book, "").upper()
    if not book_id:
        return None
    try:
        url = f"https://biblesdk.com/api/books/{book_id}/chapters/{chapter}/verses/{verse}"
        r   = requests.get(url, timeout=TIMEOUT, verify=certifi.where())
        if r.status_code == 200:
            text = r.json().get("text", "").strip()
            if text:
                logger.debug(f"✅ biblesdk: {ref}")
                return text
    except Exception as e:
        logger.debug(f"biblesdk error: {e}")
    return None


# ─────────────────────────────────────
# MAIN FETCH — tries APIs in order
# ─────────────────────────────────────
_API_FUNCS = {
    "bible_api_com": _fetch_bible_api_com,
    "biblebytopic":  _fetch_biblebytopic,
    "helloao":       _fetch_helloao,
    "biblesdk":      _fetch_biblesdk,
}

def fetch_verse(ref: str, translation: str = "kjv") -> str | None:
    """
    Try APIs in priority order for the given translation.
    Falls back to next API if one fails.
    Falls back to KJV if translation not found anywhere.
    """
    tl       = translation.lower()
    api_list = TRANSLATION_APIS.get(tl, ["bible_api_com", "helloao"])

    for api_name in api_list:
        fn   = _API_FUNCS.get(api_name)
        if not fn:
            continue
        text = fn(ref, tl)
        if text:
            return text

    # Final fallback — KJV on bible-api.com
    if tl != "kjv":
        logger.warning(f"⚠️ {translation} not found for {ref}, falling back to KJV")
        return _fetch_bible_api_com(ref, "kjv")

    return None


def _parse_helloao_verse_content(content: list | tuple | dict | str | None) -> str:
    """Extract plain text from a helloao verse content array.
    Items can be plain strings or dicts with a 'text' key. Formatting markers,
    inline headings, and footnote references do not contain verse body text and
    are skipped.
    If no recognized body text exists, retain the legacy fallback to any text
    field so unfamiliar API content types do not make a valid verse disappear."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        content = (content,)
    if not isinstance(content, (list, tuple)):
        return ""
    parts = []
    for item in content:
        if isinstance(item, str):
            if item.strip():
                parts.append(item.strip())
            continue
        if not isinstance(item, dict):
            continue
        # Only accept items whose sole or primary purpose is body text
        if _helloao_is_non_body_item(item):
            continue
        raw_text = item.get("text", "")
        if not isinstance(raw_text, str):
            continue
        t = raw_text.strip()
        if t:
            parts.append(t)
    if parts:
        return " ".join(parts).strip()
    return " ".join(
        item["text"] for item in content
        if isinstance(item, dict)
        and not _helloao_is_non_body_item(item)
        and isinstance(item.get("text"), str)
        and item["text"].strip()
    ).strip()


def _helloao_chapter_verses(chapter: dict) -> list[dict]:
    """Read verse rows from either HelloAO chapter response layout.

    Older responses exposed ``chapter.verses``. The documented standard API
    uses ``chapter.content`` with verse objects interleaved with headings and
    line breaks, so retain both layouts while ignoring non-verse entries.
    """
    if not isinstance(chapter, dict):
        return []
    verses = chapter.get("verses")
    if isinstance(verses, list):
        rows = [item for item in verses if isinstance(item, dict)]
        if rows:
            return rows
    content = chapter.get("content")
    if not isinstance(content, list):
        return []
    return [
        item for item in content
        if isinstance(item, dict) and item.get("type") == "verse"
    ]


def _fetch_chapter_helloao(book: str, chapter: str, translation: str) -> list:
    book_id = HELLOAO_BOOK_IDS.get(book.lower())
    if not book_id:
        return []
    tl = translation.upper()
    translation_id = HELLOAO_TRANSLATION_IDS.get(
        translation.lower(), translation.upper()
    )
    try:
        url = f"https://bible.helloao.org/api/{translation_id}/{book_id}/{chapter}.json"
        r   = requests.get(url, timeout=10, verify=certifi.where())
        if r.status_code != 200:
            logger.debug(f"fetch_chapter helloao: HTTP {r.status_code} [{tl}]")
            return []
        chapter = r.json().get("chapter", {})
        verses  = _helloao_chapter_verses(chapter)
        result  = []
        for v in verses:
            text = _parse_helloao_verse_content(v.get("content", []))
            if text:
                result.append({"num": v.get("number"), "text": text})
        return result
    except Exception as e:
        logger.debug(f"fetch_chapter helloao error: {e}")
    return []


def _fetch_chapter_bible_api_com(book: str, chapter: str, translation: str) -> list:
    """bible-api.com supports WEB/KJV/ASV etc. and returns full chapters."""
    tl = translation.lower()
    # bible-api.com only supports a subset
    if tl not in ("kjv", "web", "asv", "oeb", "webbe", "clementine", "almeida", "rccv"):
        tl = "kjv"
    try:
        book_slug = book.lower().replace(" ", "+")
        url = f"https://bible-api.com/{book_slug}+{chapter}?translation={tl}"
        r   = requests.get(url, timeout=10, verify=certifi.where())
        if r.status_code != 200:
            logger.debug(f"fetch_chapter bible-api.com: HTTP {r.status_code} [{tl}]")
            return []
        data   = r.json()
        verses = data.get("verses", [])
        return [
            {"num": v.get("verse"), "text": v.get("text", "").strip()}
            for v in verses
            if v.get("text", "").strip()
        ]
    except Exception as e:
        logger.debug(f"fetch_chapter bible-api.com error: {e}")
    return []


def fetch_chapter(book: str, chapter: str, translation: str = "kjv") -> list:
    """Return [{num: int, text: str}, ...] for every verse in the chapter.

    Tries helloao first (supports 1000+ translations), then falls back to
    bible-api.com (reliable WEB/KJV support), then falls back to KJV on
    bible-api.com as a last resort.
    """
    tl = translation.lower()

    # 1 — helloao (best coverage)
    result = _fetch_chapter_helloao(book, chapter, tl)
    if result:
        return result

    # 2 — bible-api.com
    result = _fetch_chapter_bible_api_com(book, chapter, tl)
    if result:
        return result

    # 3 — KJV fallback on bible-api.com
    if tl != "kjv":
        logger.warning(f"⚠️ fetch_chapter: {translation} failed for {book} {chapter}, falling back to KJV")
        result = _fetch_chapter_bible_api_com(book, chapter, "kjv")
        if result:
            return result

    logger.warning(f"⚠️ fetch_chapter: all APIs failed for {book} {chapter} [{translation}]")
    return []
