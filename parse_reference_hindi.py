# -*- coding: utf-8 -*-

import re
import unicodedata
from parse_reference_eng import (
    BOOK_ABBREVIATIONS,
    BOOK_CHAPTER_COUNTS,
    BOOKS_ENG as ENGLISH_BOOK_ALIASES,
    valid_verse_number as _valid_verse_number_hi,
)

# ------------------- English Dictionaries (For Code-Switching) -------------------
BOOKS_ENG = {
    "genesis": "Genesis", "exodus": "Exodus", "leviticus": "Leviticus",
    "numbers": "Numbers", "deuteronomy": "Deuteronomy", "joshua": "Joshua",
    "judges": "Judges", "ruth": "Ruth",
    "1 samuel": "1 Samuel", "first samuel": "1 Samuel", "one samuel": "1 Samuel",
    "1 sm": "1 Samuel", "1 sam": "1 Samuel",
    "2 samuel": "2 Samuel", "second samuel": "2 Samuel", "two samuel": "2 Samuel",
    "2 sm": "2 Samuel", "2 sam": "2 Samuel",
    "1 kings": "1 Kings", "first kings": "1 Kings", "one kings": "1 Kings", "1 kgs": "1 Kings",
    "2 kings": "2 Kings", "second kings": "2 Kings", "two kings": "2 Kings", "2 kgs": "2 Kings",
    "1 chronicles": "1 Chronicles", "first chronicles": "1 Chronicles",
    "1 chr": "1 Chronicles",
    "2 chronicles": "2 Chronicles", "second chronicles": "2 Chronicles", "2 chr": "2 Chronicles",
    "ezra": "Ezra", "nehemiah": "Nehemiah", "esther": "Esther", "job": "Job",
    "psalm": "Psalm", "psalms": "Psalm", "proverbs": "Proverbs",
    "ecclesiastes": "Ecclesiastes",
    "song of solomon": "Song of Solomon", "songs of solomon": "Song of Solomon",
    "isaiah": "Isaiah", "jeremiah": "Jeremiah", "lamentations": "Lamentations",
    "ezekiel": "Ezekiel", "daniel": "Daniel", "hosea": "Hosea", "joel": "Joel",
    "amos": "Amos", "obadiah": "Obadiah", "jonah": "Jonah", "micah": "Micah",
    "nahum": "Nahum", "habakkuk": "Habakkuk", "zephaniah": "Zephaniah",
    "haggai": "Haggai", "zechariah": "Zechariah", "malachi": "Malachi",
    "matthew": "Matthew", "mark": "Mark", "luke": "Luke", "john": "John",
    "acts": "Acts", "romans": "Romans",
    "1 corinthians": "1 Corinthians", "first corinthians": "1 Corinthians", "one corinthians": "1 Corinthians",
    "1 cor": "1 Corinthians",
    "2 corinthians": "2 Corinthians", "second corinthians": "2 Corinthians", "two corinthians": "2 Corinthians",
    "2 cor": "2 Corinthians",
    "galatians": "Galatians", "ephesians": "Ephesians", "philippians": "Philippians",
    "colossians": "Colossians",
    "1 thessalonians": "1 Thessalonians", "first thessalonians": "1 Thessalonians", "one thessalonians": "1 Thessalonians",
    "1 thess": "1 Thessalonians", "1 thes": "1 Thessalonians",
    "2 thessalonians": "2 Thessalonians", "second thessalonians": "2 Thessalonians", "two thessalonians": "2 Thessalonians",
    "2 thess": "2 Thessalonians", "2 thes": "2 Thessalonians",
    "1 timothy": "1 Timothy", "first timothy": "1 Timothy", "one timothy": "1 Timothy", "1 tim": "1 Timothy",
    "2 timothy": "2 Timothy", "second timothy": "2 Timothy", "two timothy": "2 Timothy", "2 tim": "2 Timothy",
    "titus": "Titus", "philemon": "Philemon", "hebrews": "Hebrews", "james": "James",
    "1 peter": "1 Peter", "first peter": "1 Peter", "one peter": "1 Peter", "1 pet": "1 Peter", "1 pt": "1 Peter",
    "2 peter": "2 Peter", "second peter": "2 Peter", "two peter": "2 Peter", "2 pet": "2 Peter", "2 pt": "2 Peter",
    "1 john": "1 John", "first john": "1 John", "one john": "1 John", "1 jn": "1 John",
    "2 john": "2 John", "second john": "2 John", "two john": "2 John", "2 jn": "2 John",
    "3 john": "3 John", "third john": "3 John", "three john": "3 John", "3 jn": "3 John",
    "jude": "Jude", "revelation": "Revelation", "revelations": "Revelation",
}
BOOKS_ENG.update(BOOK_ABBREVIATIONS)
# Keep English code-switch recognition aligned with the primary English parser.
# Preserve any Hindi-specific English spelling choices already present above.
for _english_alias, _canonical_book in ENGLISH_BOOK_ALIASES.items():
    BOOKS_ENG.setdefault(_english_alias, _canonical_book)

# ── EXPANDED: fourth–twentieth for verse-jump phrases ──
ORDINAL_WORDS_ENG = {
    "first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5",
    "sixth": "6", "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10",
    "eleventh": "11", "twelfth": "12", "thirteenth": "13", "fourteenth": "14",
    "fifteenth": "15", "sixteenth": "16", "seventeenth": "17", "eighteenth": "18",
    "nineteenth": "19", "twentieth": "20",
}

NUMBER_MAP_ENG = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

# verse|verses|versus NOT stripped — required for chapter:verse (e.g. Psalm 1 verse 50 vs Psalm 150)
NOISE_ENG = (r"\b(let s|let us|read|the|a|an|chapter|chap|ch"
             r"|vs|forward|attention|to|now|our"
             r"|turn|open|look|see|go|pay|pages|bible|book|books"
             r"|words|word|says|said|saying|it|in|and|at|from"
             r"|today|we|will|are|is|was|back|going|return|again|of"
             r"|last|years?|ago|when|my)\b")

# Verse number only when preceded by ":" or "verse"/"verses"/"versus"
REF_RE_ENG = re.compile(
    r"(?P<book>(?:[123]\s+[a-z]+(?:[a-z ]*)|[123][a-z]+(?:[a-z ]*)|[a-z]+(?:[a-z ]*)?))"
    r"\s+"
    r"(?P<chap>\d{1,3})(?!\d)"
    r"(?:(?:\s*[:\-–।]\s*|\s+(?:vv?|verses?|versus)\s+)(?P<verses>\d{1,3})(?!\d))?",
    re.IGNORECASE
)

# ------------------- Hindi → English book mapping -------------------
# Hindi spellings and selected ASR variants cross-checked against OpenBible's
# Hindi language pack; that source data is MIT-licensed.
BOOKS_HI = {
    "उत्पत्ति": "Genesis", "उत्पाति": "Genesis", "utpaati": "Genesis",
    "निर्गमन": "Exodus", "nirgaman": "Exodus",
    "लैव्यव्यवस्था": "Leviticus", "लैव्यव्यवस्थ": "Leviticus",
    "लैव्य्व्य्वस्था": "Leviticus",
    "laaivyavyavastha": "Leviticus", "लैव्य": "Leviticus",
    "गिनती": "Numbers", "ginatee": "Numbers", "व्यवस्थाविवरण": "Deuteronomy",
    "व्य्वस्थाविवरन": "Deuteronomy",
    "व्यवस्था विवरण": "Deuteronomy", "व्यवस्था": "Deuteronomy",
    "यहोशू": "Joshua", "यहोशु": "Joshua", "yahoshoo": "Joshua",
    "न्यायियों": "Judges", "न्यायाधीश": "Judges", "रूत": "Ruth", "रुत": "Ruth", "root": "Ruth",
    "1 शमूएल": "1 Samuel", "1शमूएल": "1 Samuel", "1 शमू": "1 Samuel", "एक शमूएल": "1 Samuel",
    "2 शमूएल": "2 Samuel", "2शमूएल": "2 Samuel", "2 शमू": "2 Samuel", "दो शमूएल": "2 Samuel",
    "1 राजा": "1 Kings", "1राजा": "1 Kings", "एक राजा": "1 Kings",
    "1 राजाओं": "1 Kings", "1राजाओं": "1 Kings", "एक राजाओं": "1 Kings",
    "2 राजा": "2 Kings", "2राजा": "2 Kings", "दो राजा": "2 Kings",
    "2 राजाओं": "2 Kings", "2राजाओं": "2 Kings", "दो राजाओं": "2 Kings",
    "1 इतिहास": "1 Chronicles", "1इतिहास": "1 Chronicles", "एक इतिहास": "1 Chronicles",
    "2 इतिहास": "2 Chronicles", "2इतिहास": "2 Chronicles", "दो इतिहास": "2 Chronicles",
    "एज्रा": "Ezra", "aejra": "Ezra", "नहेम्याह": "Nehemiah", "नहेमा": "Nehemiah", "nahemyah": "Nehemiah",
    "एस्तेर": "Esther", "ऐस्तेर": "Esther", "aester": "Esther",
    "अय्यूब": "Job", "अययुब": "Job", "ayyoob": "Job",
    "भजन संहिता": "Psalms", "भजन-सहिन्ता": "Psalms", "भजन": "Psalms", "bhjan": "Psalms",
    "नीतिवचन": "Proverbs", "नीतिबचन": "Proverbs", "नीति वचन": "Proverbs", "neetivachan": "Proverbs",
    "सभोपदेशक": "Ecclesiastes", "सभो": "Ecclesiastes", "sabhopadeshak": "Ecclesiastes",
    "श्रेष्ठगीत": "Song of Solomon", "यशायाह": "Isaiah", "यशाया": "Isaiah", "यशा": "Isaiah", "yashaayaah": "Isaiah",
    "यिर्मयाह": "Jeremiah", "यिर्म": "Jeremiah", "yirmayah": "Jeremiah",
    "यिर्मया": "Jeremiah", "विलापगीत": "Lamentations", "विलाप": "Lamentations", "vilapageet": "Lamentations",
    "यहेजकेल": "Ezekiel", "यहेज": "Ezekiel", "yahejakel": "Ezekiel", "दानिय्येल": "Daniel", "दानि": "Daniel",
    "दानिएल": "Daniel", "daaniyyel": "Daniel",
    "होशे": "Hosea", "hosho": "Hosea", "योएल": "Joel", "yoael": "Joel", "आमोस": "Amos",
    "ओबद्याह": "Obadiah", "ओबद्दाह": "Obadiah", "ओब": "Obadiah", "obadhah": "Obadiah",
    "योना": "Jonah", "yona": "Jonah", "मीका": "Micah", "मीकाह": "Micah", "meeka": "Micah",
    "नहूम": "Nahum", "nahoom": "Nahum", "हबक्कूक": "Habakkuk", "habakkook": "Habakkuk",
    "सपन्याह": "Zephaniah", "sapanyah": "Zephaniah", "हाग्गै": "Haggai", "haggaai": "Haggai",
    "जकर्याह": "Zechariah", "jakaryah": "Zechariah", "मलाकी": "Malachi", "malakee": "Malachi",
    "मत्ती": "Matthew", "मत्तियाह": "Matthew", "मत्ति": "Matthew",
    "mattee": "Matthew",
    "मरकुस": "Mark", "marakus": "Mark", "लूका": "Luke", "looka": "Luke",
    "यूहन्ना": "John", "योहन": "John", "yuhanna": "John",
    "प्रेरितों के काम": "Acts", "प्रेरितों के कामों": "Acts",
    "प्रेरितों": "Acts",
    "रोमियों": "Romans", "रोमियो": "Romans", "रोमी": "Romans", "रोम": "Romans",
    "romiyon": "Romans",
    "1 कुरिन्थियों": "1 Corinthians", "1कुरिन्थियों": "1 Corinthians", "1 कुरिन्थ": "1 Corinthians", "एक कुरिन्थियों": "1 Corinthians",
    "2 कुरिन्थियों": "2 Corinthians", "2कुरिन्थियों": "2 Corinthians", "2 कुरिन्थ": "2 Corinthians", "दो कुरिन्थियों": "2 Corinthians",
    "गलातियों": "Galatians", "गलतियों": "Galatians",
    "गलातिया": "Galatians", "गलाति": "Galatians", "गलाती": "Galatians",
    "इफिसियों": "Ephesians", "इफिसि": "Ephesians", "फिलिप्पियों": "Philippians", "फिलिप्पि": "Philippians", "कुलुस्सियों": "Colossians", "कुलुस्सि": "Colossians",
    "1 थिस्सलुनीकियों": "1 Thessalonians", "1थिस्सलुनीकियों": "1 Thessalonians", "1 थिस्स": "1 Thessalonians", "एक थिस्सलुनीकियों": "1 Thessalonians",
    "2 थिस्सलुनीकियों": "2 Thessalonians", "2थिस्सलुनीकियों": "2 Thessalonians", "2 थिस्स": "2 Thessalonians", "दो थिस्सलुनीकियों": "2 Thessalonians",
    "1 तीमुथियुस": "1 Timothy", "1तीमुथियुस": "1 Timothy", "1 तीमुथि": "1 Timothy", "एक तीमुथियुस": "1 Timothy",
    "2 तीमुथियुस": "2 Timothy", "2तीमुथियुस": "2 Timothy", "2 तीमुथि": "2 Timothy", "दो तीमुथियुस": "2 Timothy",
    "तीतुस": "Titus", "फिलेमोन": "Philemon", "filemon": "Philemon", "इब्रानियों": "Hebrews",
    "इब्रानी": "Hebrews", "याकूब": "James", "याक़ोब": "James",
    "1 पतरस": "1 Peter", "1पतरस": "1 Peter", "1 पतर": "1 Peter", "एक पतरस": "1 Peter",
    "2 पतरस": "2 Peter", "2पतरस": "2 Peter", "2 पतर": "2 Peter", "दो पतरस": "2 Peter",
    "1 यूहन्ना": "1 John", "1यूहन्ना": "1 John", "एक यूहन्ना": "1 John",
    "2 यूहन्ना": "2 John", "2यूहन्ना": "2 John", "दो यूहन्ना": "2 John",
    "3 यूहन्ना": "3 John", "3यूहन्ना": "3 John", "तीन यूहन्ना": "3 John",
    "यहूदा": "Jude", "प्रकाशितवाक्य": "Revelation",
    "प्रकाशित वाक्य": "Revelation", "प्रकाशित-वाक्य": "Revelation",
    "प्रकाशन": "Revelation",
}

# Speakers commonly name numbered Hindi Bible books with an ordinal rather than
# a digit/cardinal prefix (for example, "पहला कुरिन्थियों"). These aliases are
# also protected as whole book names by the Hindi number normalizer below.
_HINDI_NUMBERED_BOOK_STEMS = {
    1: (
        "शमूएल", "राजा", "राजाओं", "इतिहास", "कुरिन्थियों",
        "थिस्सलुनीकियों", "तीमुथियुस", "पतरस", "यूहन्ना",
    ),
    2: (
        "शमूएल", "राजा", "राजाओं", "इतिहास", "कुरिन्थियों",
        "थिस्सलुनीकियों", "तीमुथियुस", "पतरस", "यूहन्ना",
    ),
    3: ("यूहन्ना",),
}
_HINDI_NUMBERED_BOOK_PREFIXES = {
    1: ("पहला", "पहली", "पहले", "प्रथम"),
    2: ("दूसरा", "दूसरी", "दूसरे", "द्वितीय"),
    3: ("तीसरा", "तीसरी", "तीसरे", "तृतीय"),
}
for _book_number, _book_stems in _HINDI_NUMBERED_BOOK_STEMS.items():
    for _book_prefix in _HINDI_NUMBERED_BOOK_PREFIXES[_book_number]:
        for _book_stem in _book_stems:
            existing = (
                BOOKS_HI.get(f"1 {_book_stem}")
                or BOOKS_HI.get(f"2 {_book_stem}")
                or BOOKS_HI.get(f"3 {_book_stem}")
            )
            if existing:
                BOOKS_HI[f"{_book_prefix} {_book_stem}"] = (
                    f"{_book_number} {existing.split(' ', 1)[1]}"
                )

HI_DIGITS = str.maketrans({
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4",
    "५": "5", "६": "6", "७": "7", "८": "8", "९": "9"
})

# Hindi number names from 21–99 are largely irregular rather than composed from
# tens and units. Keep the full spoken-word range and common ASR spelling
# variants here; verse/chapter cues still determine whether a value is a ref.
NUMBER_MAP_HI = {
    "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "पाँच": "5", "पांच": "5",
    "छः": "6", "छह": "6", "सात": "7", "आठ": "8", "नौ": "9", "दस": "10",
    "ग्यारह": "11", "बारह": "12", "तेरह": "13", "चौदह": "14", "पन्द्रह": "15",
    "सोलह": "16", "सत्रह": "17", "अठारह": "18", "उन्नीस": "19", "बीस": "20",
    "पंद्रह": "15",
    "इक्कीस": "21", "बाईस": "22", "तेईस": "23", "चौबीस": "24", "पच्चीस": "25",
    "छब्बीस": "26", "सत्ताईस": "27", "अट्ठाईस": "28", "उनतीस": "29", "तीस": "30",
    "इकतीस": "31", "बत्तीस": "32", "तैंतीस": "33", "तैतीस": "33",
    "चौंतीस": "34", "चौतीस": "34", "पैंतीस": "35", "पैतीस": "35",
    "छत्तीस": "36", "सैंतीस": "37", "अड़तीस": "38", "उनतालीस": "39",
    "चालीस": "40", "पचास": "50", "साठ": "60", "सत्तर": "70", "अस्सी": "80", "नब्बे": "90", "सौ": "100"
}
NUMBER_MAP_HI.update({
    "इकतालीस": "41", "बयालीस": "42", "ब्यालीस": "42",
    "तैंतालीस": "43", "चवालीस": "44", "चौंतालीस": "44",
    "पैंतालीस": "45", "छियालीस": "46", "सैंतालीस": "47",
    "अड़तालीस": "48", "उनचास": "49",
    "इक्यावन": "51", "इक्याबन": "51", "बावन": "52",
    "तिरपन": "53", "तिरेपन": "53", "चौवन": "54", "चौबन": "54",
    "पचपन": "55", "छप्पन": "56", "सत्तावन": "57", "अठावन": "58",
    "उनसठ": "59", "इकसठ": "61", "बासठ": "62", "तिरसठ": "63",
    "चौंसठ": "64", "पैंसठ": "65", "छियासठ": "66",
    "सड़सठ": "67", "सरसठ": "67", "अड़सठ": "68", "उनहत्तर": "69",
    "इकहत्तर": "71", "बहत्तर": "72", "तिहत्तर": "73", "चौहत्तर": "74",
    "पचहत्तर": "75", "छिहत्तर": "76", "सतहत्तर": "77", "अठहत्तर": "78",
    "उनासी": "79", "उन्यासी": "79", "इक्यासी": "81", "बयासी": "82",
    "तिरासी": "83", "चौरासी": "84", "पचासी": "85", "छियासी": "86",
    "सत्तासी": "87", "सतासी": "87", "अठासी": "88", "नवासी": "89",
    "इक्यानवे": "91", "इक्यानबे": "91", "बानवे": "92", "तिरानवे": "93",
    "चौरानवे": "94", "पचानवे": "95", "छियानवे": "96", "सत्तानवे": "97",
    "अट्ठानवे": "98", "अठानवे": "98", "निन्यानवे": "99",
})

# Hindi ordinals inflect to agree with the following noun. Normalize them only
# when they are attached to an explicit chapter/verse cue, so ordinary phrases
# such as "पहले दिन" do not become reference numbers.
_HINDI_ORDINAL_WORDS = {
    "पहला": "1", "पहली": "1", "पहले": "1",
    "दूसरा": "2", "दूसरी": "2", "दूसरे": "2",
    "तीसरा": "3", "तीसरी": "3", "तीसरे": "3",
    "चौथा": "4", "चौथी": "4", "चौथे": "4",
    "पाँचवाँ": "5", "पाँचवां": "5", "पाँचवीं": "5", "पाँचवें": "5",
    "पांचवाँ": "5", "पांचवां": "5", "पांचवीं": "5", "पांचवें": "5",
    "छठा": "6", "छठी": "6", "छठे": "6",
}
for _hindi_cardinal, _hindi_value in NUMBER_MAP_HI.items():
    if 7 <= int(_hindi_value) <= 100:
        for _hindi_suffix in ("वाँ", "वां", "वीं", "वें"):
            _HINDI_ORDINAL_WORDS[_hindi_cardinal + _hindi_suffix] = _hindi_value

_HINDI_ORDINAL_ALTERNATIVES = "|".join(
    re.escape(word)
    for word in sorted(_HINDI_ORDINAL_WORDS, key=len, reverse=True)
)
_HINDI_ORDINAL_CONTEXT_RE = re.compile(
    r"(?<![\w\u0900-\u097f])(" + _HINDI_ORDINAL_ALTERNATIVES
    + r")(?![\w\u0900-\u097f])(?=\s*(?:अध्याय\S*|chapter|chap|ch|"
      r"वचन\S*|पद\S*|verses?|versus|vv?\.?))"
    + r"|(?:अध्याय\S*|chapter|chap|ch|वचन\S*|पद\S*|verses?|versus|vv?\.?)"
      r"\s*(?<![\w\u0900-\u097f])(" + _HINDI_ORDINAL_ALTERNATIVES
      + r")(?![\w\u0900-\u097f])",
    re.IGNORECASE,
)

# Hindi "one fifty" → 150 (same idea as English): ones 1–9 + tens 20–90 → one number
HI_ONES_TENS = (
    (("एक", 1), ("दो", 2), ("तीन", 3), ("चार", 4), ("पाँच", 5), ("पांच", 5),
     ("छः", 6), ("छह", 6), ("सात", 7), ("आठ", 8), ("नौ", 9)),
    (("बीस", 20), ("तीस", 30), ("चालीस", 40), ("पचास", 50), ("साठ", 60),
     ("सत्तर", 70), ("अस्सी", 80), ("नब्बे", 90)),
)

BOOK_FILLERS_HI = ["अध्याय", "वचन", "पद"]

# ------------------- Fuzzy Book-Name Corrector -------------------
# When Nova-3 Hindi mishears an English book name (e.g. "Corintens",
# "Corinthans", "Phillipins"), this corrects it before the parser runs.
# Uses rapidfuzz if available, falls back to difflib — both standard.

_FUZZY_TARGETS = [
    "Genesis", "Exodus", "Leviticus", "Numbers", "Deuteronomy",
    "Joshua", "Judges", "Ruth", "Samuel", "Kings", "Chronicles",
    "Ezra", "Nehemiah", "Esther", "Job", "Psalms", "Proverbs",
    "Ecclesiastes", "Isaiah", "Jeremiah", "Lamentations", "Ezekiel",
    "Daniel", "Hosea", "Joel", "Amos", "Obadiah", "Jonah", "Micah",
    "Nahum", "Habakkuk", "Zephaniah", "Haggai", "Zechariah", "Malachi",
    "Matthew", "Mark", "Luke", "John", "Acts", "Romans",
    "Corinthians", "Galatians", "Ephesians", "Philippians", "Colossians",
    "Thessalonians", "Timothy", "Titus", "Philemon", "Hebrews",
    "James", "Peter", "Jude", "Revelation",
]
_FUZZY_TARGETS_LOWER = tuple(target.lower() for target in _FUZZY_TARGETS)
_FUZZY_TARGETS_BY_LOWER = {
    target.lower(): target for target in _FUZZY_TARGETS
}
# Minimum character length before we even attempt fuzzy matching —
# avoids correcting short common words like "job", "mark", "acts"
_FUZZY_MIN_LEN = 5
# Similarity threshold (0–100). 75 = must be 75% similar to correct.
_FUZZY_THRESHOLD = 75

def _fuzzy_correct_token(token: str) -> str:
    """Return the best-matching Bible book name if similarity ≥ threshold,
    otherwise return the original token unchanged."""
    if len(token) < _FUZZY_MIN_LEN:
        return token
    tl = token.lower()
    # Skip exact matches and reuse the normalized choices for every token in
    # this live transcript instead of rebuilding the full list each time.
    if tl in _FUZZY_TARGETS_BY_LOWER:
        return token
    try:
        from rapidfuzz import process as _rfp, fuzz as _rfz
        match, score, _ = _rfp.extractOne(
            tl,
            _FUZZY_TARGETS_LOWER,
            scorer=_rfz.ratio,
        )
        if score >= _FUZZY_THRESHOLD:
            # Return the properly-cased canonical name
            return _FUZZY_TARGETS_BY_LOWER[match]
    except ImportError:
        import difflib as _dl
        close = _dl.get_close_matches(
            tl,
            _FUZZY_TARGETS_LOWER,
            n=1,
            cutoff=_FUZZY_THRESHOLD / 100,
        )
        if close:
            return _FUZZY_TARGETS_BY_LOWER[close[0]]
    return token


def fuzzy_correct_book_names(text: str) -> str:
    """Scan each whitespace-separated token. If it looks like a misspelt
    English Bible book name, correct it in-place. Leave everything else
    (Hindi script, numbers, punctuation) untouched."""
    words  = text.split()
    result = []
    i      = 0
    while i < len(words):
        w = words[i]
        # Only attempt correction on ASCII-looking tokens (not Hindi/Devanagari)
        if w.isascii() and w.isalpha():
            corrected = _fuzzy_correct_token(w)
            if corrected != w:
                result.append(corrected)
                i += 1
                continue
        result.append(w)
        i += 1
    return " ".join(result)



def convert_word_numbers_eng(text):
    text = text.replace("-", " ")
    # Separate trailing sentence punctuation from tokens so number words at a
    # clause/sentence end ("four." / "four,") are still recognized. Without this,
    # "twenty four." → "20 four." (units digit dropped) so e.g. "Acts chapter
    # twenty verse twenty four." mis-parsed to Acts 20:20 instead of 20:24.
    # Colons and the Devanagari danda (।) are NOT stripped — they are verse
    # separators used later in the parser.
    text = re.sub(r"[.,!?;]+", " ", text)
    words = text.split()
    result = []
    i = 0
    while i < len(words):
        w = words[i]
        if i + 1 < len(words) and w in NUMBER_MAP_ENG and words[i + 1] == "hundred":
            base = int(NUMBER_MAP_ENG[w]) * 100
            next_index = i + 2
            if next_index < len(words) and words[next_index] == "and":
                next_index += 1
            if next_index < len(words) and words[next_index] in NUMBER_MAP_ENG:
                remainder = int(NUMBER_MAP_ENG[words[next_index]])
                next_index += 1
                unit_index = next_index
                if unit_index < len(words) and words[unit_index] == "and":
                    unit_index += 1
                if (remainder >= 20 and remainder % 10 == 0
                        and unit_index < len(words) and words[unit_index] in NUMBER_MAP_ENG
                        and 1 <= int(NUMBER_MAP_ENG[words[unit_index]]) <= 9):
                    remainder += int(NUMBER_MAP_ENG[words[unit_index]])
                    next_index = unit_index + 1
                result.append(str(base + remainder))
            else:
                result.append(str(base))
            i = next_index
            continue
        if w == "hundred":
            next_index = i + 1
            if next_index < len(words) and words[next_index] == "and":
                next_index += 1
            if next_index < len(words) and words[next_index] in NUMBER_MAP_ENG:
                remainder = int(NUMBER_MAP_ENG[words[next_index]])
                next_index += 1
                unit_index = next_index
                if unit_index < len(words) and words[unit_index] == "and":
                    unit_index += 1
                if (remainder >= 20 and remainder % 10 == 0
                        and unit_index < len(words) and words[unit_index] in NUMBER_MAP_ENG
                        and 1 <= int(NUMBER_MAP_ENG[words[unit_index]]) <= 9):
                    remainder += int(NUMBER_MAP_ENG[words[unit_index]])
                    next_index = unit_index + 1
                result.append(str(100 + remainder))
            else:
                result.append("100")
            i = next_index
            continue
        # "one fifty" → 150 (same as English parser)
        if i + 1 < len(words) and w in NUMBER_MAP_ENG and words[i + 1] in NUMBER_MAP_ENG:
            fv = int(NUMBER_MAP_ENG[w])
            sv = int(NUMBER_MAP_ENG[words[i + 1]])
            if 1 <= fv <= 9 and sv >= 20 and sv % 10 == 0:
                prev_is_word = bool(result) and not result[-1].isdigit()
                next_is_ones = (
                    i + 2 < len(words) and words[i + 2] in NUMBER_MAP_ENG
                    and 1 <= int(NUMBER_MAP_ENG[words[i + 2]]) <= 9
                )
                if prev_is_word and next_is_ones:
                    # Preserve "chapter three twenty three" as 3, 23 rather
                    # than folding the chapter and verse into 323.
                    result.append(str(fv))
                    i += 1
                    continue
                combined = fv * 100 + sv
                if i + 2 < len(words) and words[i + 2] in NUMBER_MAP_ENG:
                    third = int(NUMBER_MAP_ENG[words[i + 2]])
                    if 1 <= third <= 9:
                        combined += third
                        i += 3
                        result.append(str(combined))
                        continue
                i += 2
                result.append(str(combined))
                continue
        if i + 1 < len(words) and w in NUMBER_MAP_ENG and words[i + 1] in NUMBER_MAP_ENG:
            fv = int(NUMBER_MAP_ENG[w])
            sv = int(NUMBER_MAP_ENG[words[i + 1]])
            if fv >= 20 and fv % 10 == 0 and 1 <= sv <= 9:
                result.append(str(fv + sv))
                i += 2
                continue
        result.append(str(NUMBER_MAP_ENG[w]) if w in NUMBER_MAP_ENG else w)
        i += 1
    return " ".join(result)

def resolve_book_eng(bookraw: str):
    b = bookraw.strip().lower()
    if b in BOOKS_ENG:
        return BOOKS_ENG[b]
    if len(b) >= 4:
        for key in BOOKS_ENG:
            # Match complete alias tokens in surrounding transcript text.
            # Substring matching lets ordinary words such as "marketing" turn
            # into Mark when they occur before a nearby number. Misspelled
            # single tokens are corrected by fuzzy_correct_book_names earlier.
            if len(key) >= 4 and re.search(r"\b" + re.escape(key) + r"\b", b):
                return BOOKS_ENG[key]
    return None

# ------------------- Hindi Normalizers -------------------
def normalize_digits_hi(s: str) -> str:
    return s.translate(HI_DIGITS)

def normalize_number_words_hi(s: str) -> str:
    # Keep recognized Hindi book names intact: numbered-book aliases contain
    # the same words used for spoken numbers (for example, "एक कुरिन्थियों").
    protected_books = []
    book_pattern = _get_hindi_book_pattern()

    def mask_book(match):
        index = len(protected_books)
        protected_books.append(match.group(0))
        return f"\ue000{index}\ue001"

    s = book_pattern.sub(mask_book, s)

    s = _HINDI_ORDINAL_CONTEXT_RE.sub(
        lambda match: _HINDI_ORDINAL_WORDS[
            match.group(1) or match.group(2)
        ],
        s,
    )

    # First: "एक पचास" → 150, "दो साठ" → 260, etc. Keep one compiled
    # expression for the live parser path instead of compiling per token.
    number_pattern = _get_hindi_number_pattern()
    s = number_pattern.sub(lambda m: _HINDI_NUMBER_WORDS[m.group(0)], s)
    s = re.sub(
        r'\b(20|30|40|50|60|70|80|90)\s+([1-9])\b',
        lambda m: str(int(m.group(1)) + int(m.group(2))),
        s
    )
    for index, book_name in enumerate(protected_books):
        s = s.replace(f"\ue000{index}\ue001", book_name)
    return s


_HINDI_BOOK_PATTERN = None
_HINDI_NUMBER_PATTERN = None
_HINDI_NUMBER_WORDS = {}
_COMPACT_HINDI_BOOK_CHAPTER_PATTERN = None
_ROMANIZED_HINDI_BOOK_PATTERN = None


def _get_hindi_book_pattern():
    global _HINDI_BOOK_PATTERN
    if _HINDI_BOOK_PATTERN is None:
        aliases = sorted(BOOKS_HI, key=len, reverse=True)
        alternatives = "|".join(re.escape(alias) for alias in aliases)
        _HINDI_BOOK_PATTERN = re.compile(
            r"(?<![\w\u0900-\u097f])("
            + alternatives
            + r")(?![\w\u0900-\u097f])"
        )
    return _HINDI_BOOK_PATTERN


def _separate_compact_book_chapter(text: str) -> str:
    """Insert a separator before digits attached to a known Hindi/English book."""
    global _COMPACT_HINDI_BOOK_CHAPTER_PATTERN
    if _COMPACT_HINDI_BOOK_CHAPTER_PATTERN is None:
        # This parser also accepts English code-switched book names, so compact
        # input such as "John3:16" must use the same alias set as its normalizer.
        aliases = sorted(set(BOOKS_HI) | set(BOOKS_ENG), key=len, reverse=True)
        alternatives = "|".join(re.escape(alias) for alias in aliases)
        _COMPACT_HINDI_BOOK_CHAPTER_PATTERN = re.compile(
            r"(?<![\w\u0900-\u097f])(" + alternatives + r")(?=\d)",
            re.IGNORECASE,
        )
    return _COMPACT_HINDI_BOOK_CHAPTER_PATTERN.sub(r"\1 ", text)


def _get_hindi_number_pattern():
    global _HINDI_NUMBER_PATTERN, _HINDI_NUMBER_WORDS
    if _HINDI_NUMBER_PATTERN is None:
        number_words = dict(NUMBER_MAP_HI)
        sub_hundred_words = {
            word: value for word, value in NUMBER_MAP_HI.items()
            if 1 <= int(value) < 100
        }
        for one_word, one_value in HI_ONES_TENS[0]:
            number_words[f"{one_word} सौ"] = str(one_value * 100)
            number_words[f"{one_word} सौ और"] = str(one_value * 100)
            for remainder_word, remainder_value in sub_hundred_words.items():
                number_words[f"{one_word} सौ {remainder_word}"] = str(
                    one_value * 100 + int(remainder_value)
                )
                number_words[f"{one_word} सौ और {remainder_word}"] = str(
                    one_value * 100 + int(remainder_value)
                )
        number_words["सौ और"] = "100"
        for remainder_word, remainder_value in sub_hundred_words.items():
            number_words[f"सौ और {remainder_word}"] = str(100 + int(remainder_value))
        for (one_word, one_val), (ten_word, ten_val) in (
            (ones, tens) for ones in HI_ONES_TENS[0] for tens in HI_ONES_TENS[1]
        ):
            number_words[f"{one_word} {ten_word}"] = str(one_val * 100 + ten_val)
        alternatives = "|".join(
            re.escape(word) for word in sorted(number_words, key=len, reverse=True)
        )
        _HINDI_NUMBER_WORDS = number_words
        _HINDI_NUMBER_PATTERN = re.compile(
            r"(?<![\w\u0900-\u097f])("
            + alternatives
            + r")(?![\w\u0900-\u097f])"
        )
    return _HINDI_NUMBER_PATTERN


# Common romanizations used by Hindi speech recognition/transliteration. These
# are intentionally applied only beside explicit chapter/verse cues below;
# words such as "do" are too common in ordinary narration to normalize globally.
_ROMANIZED_HI_NUMBERS = {
    "ek": "1", "do": "2", "teen": "3", "char": "4", "chaar": "4",
    "panch": "5", "paanch": "5", "chhah": "6", "chhe": "6", "saat": "7",
    "aath": "8", "nau": "9", "das": "10", "gyarah": "11", "barah": "12",
    "baarah": "12", "terah": "13", "chaudah": "14", "pandrah": "15",
    "solah": "16", "satrah": "17", "atharah": "18", "unnis": "19", "bees": "20",
    "tees": "30", "chalees": "40", "chaalis": "40", "pachaas": "50", "saath": "60",
    "sattar": "70", "assi": "80", "nabbe": "90", "sau": "100",
    # Hindi compound values from 21–99 are lexical forms, not compositional
    # "twenty one" phrases. ASCII spellings follow Wikibooks' table:
    # https://en.wikibooks.org/wiki/Hindi/Numbers
    "ikkis": "21", "bais": "22", "teis": "23", "chaubis": "24", "pachchis": "25",
    "chhabbis": "26", "sattais": "27", "atthais": "28", "untis": "29",
    "iktis": "31", "battis": "32", "taintis": "33", "chauntis": "34", "paintis": "35",
    "chattis": "36", "chhattis": "36", "saitis": "37", "artis": "38", "untalis": "39",
    "iktalis": "41", "bayalis": "42", "taintalis": "43", "chauntalis": "44",
    "paintalis": "45", "chhiyalis": "46", "saintalis": "47", "artalis": "48", "unchas": "49",
    "ikyavan": "51", "bavan": "52", "tirpan": "53", "chauvan": "54", "pachpan": "55",
    "chhappan": "56", "satavan": "57", "atthavan": "58", "unsath": "59",
    "iksath": "61", "basath": "62", "tirsath": "63", "chaunsath": "64", "painsath": "65",
    "chhiyasath": "66", "sarsath": "67", "arsath": "68", "unhattar": "69",
    "ikahattar": "71", "bahattar": "72", "tihattar": "73", "chauhattar": "74",
    "pachhattar": "75", "chhihattar": "76", "sathattar": "77", "athhattar": "78", "unasi": "79",
    "ikyasi": "81", "bayasi": "82", "tirasi": "83", "chaurasi": "84", "pachasi": "85",
    "chhiyasi": "86", "sattasi": "87", "athasi": "88", "navasi": "89",
    "ikyanave": "91", "banave": "92", "tiranave": "93", "chauranave": "94",
    "pachanave": "95", "chhiyanave": "96", "sattanave": "97", "atthanave": "98", "ninyanave": "99",
}
_ROMANIZED_HI_NUMBER_WORDS = dict(_ROMANIZED_HI_NUMBERS)
_ROMANIZED_HI_NUMBER_WORDS["ek sau"] = "100"
for _roman_word, _roman_value in _ROMANIZED_HI_NUMBERS.items():
    _sub_hundred = int(_roman_value)
    if 1 <= _sub_hundred < 100:
        _ROMANIZED_HI_NUMBER_WORDS[f"sau {_roman_word}"] = str(100 + _sub_hundred)
        _ROMANIZED_HI_NUMBER_WORDS[f"ek sau {_roman_word}"] = str(100 + _sub_hundred)
_ROMANIZED_HI_NUMBER_PATTERN = re.compile(
    r"(?<![\w\u0900-\u097f])(?:"
    + "|".join(
        re.escape(word) for word in sorted(_ROMANIZED_HI_NUMBER_WORDS, key=len, reverse=True)
    )
    + r")(?![\w\u0900-\u097f])",
    re.IGNORECASE,
)
_ROMANIZED_HI_CUE_PATTERN = re.compile(
    r"\b(?:chapter|chap|ch|adhyay|adhyaay|adhyaya|adhyaaya|अध्याय|"
    r"verse|verses|versus|vachan|vachana|वचन|पद|pad)\b",
    re.IGNORECASE,
)
_ROMANIZED_HI_VERSE_CUE_PATTERN = re.compile(
    r"\b(?:verse|verses|versus|vachan|vachana|पद|वचन)\b",
    re.IGNORECASE,
)


def _normalize_romanized_hindi_numbers(text: str) -> str:
    """Normalize romanized Hindi numbers only next to explicit reference cues."""
    global _ROMANIZED_HINDI_BOOK_PATTERN
    if _ROMANIZED_HINDI_BOOK_PATTERN is None:
        aliases = sorted(set(BOOKS_HI) | set(BOOKS_ENG), key=len, reverse=True)
        alternatives = "|".join(re.escape(alias) for alias in aliases)
        _ROMANIZED_HINDI_BOOK_PATTERN = re.compile(
            r"(?<![\w\u0900-\u097f])(" + alternatives + r")(?![\w\u0900-\u097f])",
            re.IGNORECASE,
        )
    matches = list(_ROMANIZED_HINDI_BOOK_PATTERN.finditer(text))
    if not matches:
        return text

    def normalize_span(span: str) -> str:
        span = re.sub(
            r"\b(?:adhyay|adhyaay|adhyaya|adhyaaya)\b", "chapter", span, flags=re.IGNORECASE
        )
        span = re.sub(r"\b(?:vachan|vachana|pad)\b", "verse", span, flags=re.IGNORECASE)
        cues = list(_ROMANIZED_HI_CUE_PATTERN.finditer(span))
        for cue in reversed(cues):
            # Normalize both adjacent values when present. Without the chapter
            # keyword, "teen vachan solah" still carries two reference numbers.
            left = span[:cue.start()]
            right = span[cue.end():]
            cue_text = span[cue.start():cue.end()]
            left_match = list(_ROMANIZED_HI_NUMBER_PATTERN.finditer(left))
            right_match = _ROMANIZED_HI_NUMBER_PATTERN.search(right)
            cue_gap_chars = " \t\r\n,;:.!?-–—"
            if right_match and not right[:right_match.start()].strip(cue_gap_chars):
                word = right_match.group(0)
                number = _ROMANIZED_HI_NUMBER_WORDS[word.lower()]
                right = right[:right_match.start()] + number + right[right_match.end():]
            if left_match and not left[left_match[-1].end():].strip(cue_gap_chars):
                word_match = left_match[-1]
                number = _ROMANIZED_HI_NUMBER_WORDS[word_match.group(0).lower()]
                left = left[:word_match.start()] + number + left[word_match.end():]
            span = left + cue_text + right
        return span

    pieces = []
    cursor = 0
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        pieces.append(text[cursor:match.end()])
        pieces.append(normalize_span(text[match.end():end]))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _normalize_romanized_hindi_verse_jump(text: str) -> str:
    """Normalize a romanized Hindi number only beside an explicit verse cue."""
    text = re.sub(r"\b(?:vachan|vachana)\b", "वचन", text, flags=re.IGNORECASE)
    text = re.sub(r"\bpad\b", "पद", text, flags=re.IGNORECASE)
    cues = list(_ROMANIZED_HI_VERSE_CUE_PATTERN.finditer(text))
    cue_gap_chars = " \t\r\n,;:.!?-–—"
    for cue in reversed(cues):
        left = text[:cue.start()]
        right = text[cue.end():]
        left_matches = list(_ROMANIZED_HI_NUMBER_PATTERN.finditer(left))
        right_match = _ROMANIZED_HI_NUMBER_PATTERN.search(right)
        if right_match and not right[:right_match.start()].strip(cue_gap_chars):
            word = right_match.group(0)
            number = _ROMANIZED_HI_NUMBER_WORDS[word.lower()]
            text = left + text[cue.start():cue.end()] + (
                right[:right_match.start()] + number + right[right_match.end():]
            )
        elif left_matches and not left[left_matches[-1].end():].strip(cue_gap_chars):
            word_match = left_matches[-1]
            number = _ROMANIZED_HI_NUMBER_WORDS[word_match.group(0).lower()]
            text = (
                left[:word_match.start()] + number + left[word_match.end():]
                + text[cue.start():]
            )
    return text

def normalize_numbers_only(s: str) -> str:
    """Combined Normalizer: English numbers first, then Hindi numbers."""
    s = unicodedata.normalize("NFC", s)
    s = s.lower()
    for word, num in ORDINAL_WORDS_ENG.items():
        s = re.sub(rf"\b{word}\b", num, s)
    s = convert_word_numbers_eng(s)
    s = normalize_digits_hi(s)
    s = re.sub(r"[।\.,!?;:\-–]", " ", s)
    s = normalize_number_words_hi(s)
    s = _normalize_romanized_hindi_numbers(s)
    return " ".join(s.split())

# ------------------- Main Code-Switched Parser -------------------
# ── Fix 6: Hindi/Devanagari word corrections ─────────────────────────────────
# These correct common Deepgram/Sarvam mis-transcriptions of Hindi Bible words.
# Each rule is independent so individual ones can be toggled easily.

_HINDI_CORRECTIONS = [
    # 6a: "लूस" → "क्रूस" (kroos = cross) when followed by "चढ़ाया"
    # Deepgram drops the "क्र" prefix, leaving only "ूस" → "लूस"
    (re.compile(r'लूस\s+चढ़ाया', re.UNICODE), 'क्रूस चढ़ाया'),
    (re.compile(r'लूस\b', re.UNICODE), 'क्रूस'),

    # 6b: "प्रयास" → "प्रार्थना" (prayer) in prayer context
    # "प्रयास" = effort/attempt; speaker meant prayers = प्रार्थना
    (re.compile(r'\bask\s+for\s+your\s+प्रयास\b', re.IGNORECASE | re.UNICODE), 'ask for your प्रार्थना'),
    (re.compile(r'\bmy\s+प्रयास\b', re.IGNORECASE | re.UNICODE), 'my प्रार्थना'),
    (re.compile(r'\byour\s+प्रयास\b', re.IGNORECASE | re.UNICODE), 'your प्रार्थना'),

    # 6c: "सुलेखा से" → "विश्वास से" (by faith) in Galatians 2:20 context
    # "सुलेखा" is a female name with no biblical meaning here
    (re.compile(r'सुलेखा\s+से\b', re.UNICODE), 'विश्वास से'),

    # 6d: "प्यार होंगे" → "विचार होंगे" (thoughts/intentions)
    # "प्यार" = love/affection; context implies विचार (thoughts)
    (re.compile(r'हमारी\s+भी\s+बहुत\s+प्यार\s+होंगे', re.UNICODE), 'हमारी भी बहुत विचार होंगे'),
]

def _apply_hindi_corrections(text: str) -> str:
    """Apply Hindi word-level corrections for known Deepgram mis-transcriptions."""
    for pattern, replacement in _HINDI_CORRECTIONS:
        text = pattern.sub(replacement, text)
    return text


def parse_references(text: str):
    if not text:
        return []
    text = unicodedata.normalize("NFC", text)
    # Fix 6: Apply Hindi word corrections before any parsing
    text = _apply_hindi_corrections(text)
    # Workaround 2: correct phonetic mis-transcriptions of English book names
    # (e.g. Nova-3 Hindi "Corintens" → "Corinthians") before any parsing
    text = fuzzy_correct_book_names(text)
    text = _separate_compact_book_chapter(text)
    results = []
    t = text.lower()
    for word, num in ORDINAL_WORDS_ENG.items():
        t = re.sub(rf"\b{word}\b", num, t)
    t = convert_word_numbers_eng(t)
    t = normalize_digits_hi(t)
    t = normalize_number_words_hi(t)
    t = _normalize_romanized_hindi_numbers(t)

    # 1. English Parser Pipeline
    # Keep colon notation intact for the explicit-verse regex below.
    t_eng = re.sub(r"[^a-z0-9:–। \-]", " ", t)
    t_eng = re.sub(NOISE_ENG, " ", t_eng)
    t_eng = " ".join(t_eng.split())
    for m in REF_RE_ENG.finditer(t_eng):
        eng = resolve_book_eng(m.group("book"))
        if (eng and _has_valid_chapter(eng, m.group("chap"))
                and (not m.group("verses") or _valid_verse_number_hi(m.group("verses")))):
            results.append(f"{eng} {m.group('chap')}{(':' + m.group('verses')) if m.group('verses') else ''}")
    if results:
        return results

    # 2. Hindi Parser Pipeline (verse only when : or वचन/पद before verse number,
    # matching the English parser's explicit-verse policy).
    book_matches = list(_get_hindi_book_pattern().finditer(t))
    for index, book_match in enumerate(book_matches):
        hi_book = book_match.group(1)
        eng_book = BOOKS_HI[hi_book]
        next_start = (
            book_matches[index + 1].start()
            if index + 1 < len(book_matches)
            else len(t)
        )
        after_raw = t[book_match.end():next_start].strip()
        after = after_raw
        for filler in BOOK_FILLERS_HI:
            after = after.replace(filler, " ").strip()
        after = re.sub(NOISE_ENG, " ", after).strip()
        # Require an explicit separator or verse marker; accept Hindi and
        # English markers for code-switched chapter wording.
        m = re.search(
            r'(?<!\d)(\d{1,3})(?!\d)\s*[:\-।]\s*(?<!\d)(\d{1,3})(?!\d)',
            after,
        )
        if (m and _has_valid_chapter(eng_book, m.group(1))
                and _valid_verse_number_hi(m.group(2))):
            results.append(f"{eng_book} {m.group(1)}:{m.group(2)}")
            continue
        m2 = re.search(
            r'(?:(?:अध्याय|chapter|chap|ch)\s*)?(?<!\d)(\d{1,3})(?!\d)[\s,]*'
            r'(?:वचन|पद|verses?|versus|vv?\.?)\s*(?<!\d)(\d{1,3})(?!\d)',
            after_raw,
            re.IGNORECASE,
        )
        if (m2 and _has_valid_chapter(eng_book, m2.group(1))
                and _valid_verse_number_hi(m2.group(2))):
            results.append(f"{eng_book} {m2.group(1)}:{m2.group(2)}")
            continue
        # single number → chapter only (e.g. भजन 150)
        m3 = re.search(r'(?<!\d)(\d{1,3})(?!\d)', after)
        has_verse_marker = re.search(
            r'(?:वचन|पद|\b(?:verses?|versus|vv?)\b)', after_raw, re.IGNORECASE
        )
        if m3 and not has_verse_marker and _has_valid_chapter(eng_book, m3.group(1)):
            results.append(f"{eng_book} {m3.group(1)}")
    return results


def _has_valid_chapter(book: str, chapter: str) -> bool:
    canonical = "Psalm" if book == "Psalms" else book
    try:
        chapter_number = int(chapter)
    except (TypeError, ValueError):
        return False
    return 1 <= chapter_number <= BOOK_CHAPTER_COUNTS.get(canonical, 0)

def parse_reference(text: str) -> str | None:
    refs = parse_references(text)
    return refs[0] if refs else None

# ── Verse-Jump Parser ──────────────────────────────────────────────────────────
# Hindi verse-jump keywords (वचन = verse/word, पद = verse/step)
_VERSE_JUMP_RE = re.compile(
    r'\b(\d{1,3})\s*(?:st|nd|rd|th)?\s+verse\b'
    r'|\bverse\s+(\d{1,3})\b',
    re.IGNORECASE
)
_VERSE_JUMP_RE_HI = re.compile(
    r'(?<!\d)(\d{1,3})(?!\d)\s*(?:वें|वाँ|वां|वा)?\s*(?:वचन|पद)'  # "3 वचन", "3वें पद"
    r'|(?:वचन|पद)\s+(?<!\d)(\d{1,3})(?!\d)',                         # "वचन 3"
)

def parse_verse_jump(text: str) -> int | None:
    """
    Detects verse navigation like "go back to the first verse", "third verse",
    "3 वचन", "पद 5", and romanized "vachan solah". Returns verse int or None.
    The caller (master.py) applies current_book + current_chapter context.
    """
    if not text:
        return None
    text = unicodedata.normalize("NFC", text)
    t = text.lower()
    for word, num in ORDINAL_WORDS_ENG.items():
        t = re.sub(rf"\b{word}\b", num, t)
    t = convert_word_numbers_eng(t)
    t = normalize_digits_hi(t)
    t = normalize_number_words_hi(t)
    t = _normalize_romanized_hindi_verse_jump(t)

    # English: "verse 3", "3rd verse"
    m = _VERSE_JUMP_RE.search(t)
    if m:
        val = m.group(1) or m.group(2)
        if val:
            return int(val)

    # Hindi: "3 वचन", "वचन 5", "पद 3"
    m = _VERSE_JUMP_RE_HI.search(t)
    if m:
        val = m.group(1) or m.group(2)
        if val:
            return int(val)

    return None
