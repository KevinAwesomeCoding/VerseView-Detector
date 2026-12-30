# -*- coding: utf-8 -*-
import re
import unicodedata

# ------------------- English Dictionaries (For Code-Switching) -------------------
BOOKS_ENG = {
    # Genesis
    "genesis": "Genesis", "gen": "Genesis", "ge": "Genesis", "gn": "Genesis",
    # Exodus
    "exodus": "Exodus", "ex": "Exodus", "exo": "Exodus",
    # Leviticus
    "leviticus": "Leviticus", "lev": "Leviticus", "lv": "Leviticus",
    # Numbers
    "numbers": "Numbers", "num": "Numbers", "nu": "Numbers", "nm": "Numbers",
    # Deuteronomy
    "deuteronomy": "Deuteronomy", "deut": "Deuteronomy", "dt": "Deuteronomy",
    "deutronomy": "Deuteronomy", "dueteronomy": "Deuteronomy", "deuteronmy": "Deuteronomy",
    # Joshua
    "joshua": "Joshua", "josh": "Joshua", "jos": "Joshua",
    # Judges
    "judges": "Judges", "judg": "Judges", "jdg": "Judges",
    # Ruth
    "ruth": "Ruth", "ru": "Ruth",
    # 1 Samuel
    "1 samuel": "1 Samuel", "first samuel": "1 Samuel", "one samuel": "1 Samuel",
    "1sa": "1 Samuel", "1 sam": "1 Samuel", "i samuel": "1 Samuel", "i sam": "1 Samuel",
    # 2 Samuel
    "2 samuel": "2 Samuel", "second samuel": "2 Samuel", "two samuel": "2 Samuel",
    "2sa": "2 Samuel", "2 sam": "2 Samuel", "ii samuel": "2 Samuel", "ii sam": "2 Samuel",
    # 1 Kings
    "1 kings": "1 Kings", "first kings": "1 Kings", "one kings": "1 Kings",
    "1ki": "1 Kings", "1 kgs": "1 Kings", "i kings": "1 Kings", "i kgs": "1 Kings",
    # 2 Kings
    "2 kings": "2 Kings", "second kings": "2 Kings", "two kings": "2 Kings",
    "2ki": "2 Kings", "2 kgs": "2 Kings", "ii kings": "2 Kings", "ii kgs": "2 Kings",
    # 1 Chronicles
    "1 chronicles": "1 Chronicles", "first chronicles": "1 Chronicles", "one chronicles": "1 Chronicles",
    "1ch": "1 Chronicles", "1 chr": "1 Chronicles", "i chronicles": "1 Chronicles", "i chr": "1 Chronicles",
    # 2 Chronicles
    "2 chronicles": "2 Chronicles", "second chronicles": "2 Chronicles", "two chronicles": "2 Chronicles",
    "2ch": "2 Chronicles", "2 chr": "2 Chronicles", "ii chronicles": "2 Chronicles", "ii chr": "2 Chronicles",
    # Ezra
    "ezra": "Ezra", "ezr": "Ezra",
    # Nehemiah
    "nehemiah": "Nehemiah", "neh": "Nehemiah", "nehamiah": "Nehemiah",
    # Esther
    "esther": "Esther", "est": "Esther",
    # Job
    "job": "Job",
    # Psalms
    "psalm": "Psalm", "psalms": "Psalm", "psa": "Psalm", "ps": "Psalm", "pss": "Psalm",
    # Proverbs
    "proverbs": "Proverbs", "prov": "Proverbs", "pro": "Proverbs", "prv": "Proverbs", "pr": "Proverbs",
    # Ecclesiastes
    "ecclesiastes": "Ecclesiastes", "ecc": "Ecclesiastes", "eccl": "Ecclesiastes",
    "qoheleth": "Ecclesiastes",
    # Song of Solomon
    "song of solomon": "Song of Solomon", "songs of solomon": "Song of Solomon",
    "song of songs": "Song of Solomon", "canticles": "Song of Solomon",
    "song": "Song of Solomon", "sos": "Song of Solomon",
    # Isaiah
    "isaiah": "Isaiah", "isa": "Isaiah", "isaya": "Isaiah", "isaaiah": "Isaiah",
    "isiah": "Isaiah", "esaias": "Isaiah",
    # Jeremiah
    "jeremiah": "Jeremiah", "jer": "Jeremiah", "jeremaiah": "Jeremiah",
    # Lamentations
    "lamentations": "Lamentations", "lam": "Lamentations",
    # Ezekiel
    "ezekiel": "Ezekiel", "ezek": "Ezekiel", "eze": "Ezekiel",
    "ezakiel": "Ezekiel", "ezechiel": "Ezekiel",
    # Daniel
    "daniel": "Daniel", "dan": "Daniel", "dn": "Daniel",
    # Hosea
    "hosea": "Hosea", "hos": "Hosea", "hoshea": "Hosea", "osee": "Hosea",
    # Joel
    "joel": "Joel", "jl": "Joel",
    # Amos
    "amos": "Amos", "am": "Amos",
    # Obadiah
    "obadiah": "Obadiah", "ob": "Obadiah", "obad": "Obadiah",
    # Jonah
    "jonah": "Jonah", "jon": "Jonah", "jnh": "Jonah",
    # Micah
    "micah": "Micah", "mic": "Micah",
    # Nahum
    "nahum": "Nahum", "nah": "Nahum",
    # Habakkuk
    "habakkuk": "Habakkuk", "hab": "Habakkuk", "habakuk": "Habakkuk",
    "habbakuk": "Habakkuk", "habacuc": "Habakkuk",
    # Zephaniah
    "zephaniah": "Zephaniah", "zeph": "Zephaniah", "zep": "Zephaniah",
    "sophonias": "Zephaniah",
    # Haggai
    "haggai": "Haggai", "hag": "Haggai", "aggeus": "Haggai",
    # Zechariah
    "zechariah": "Zechariah", "zech": "Zechariah", "zec": "Zechariah",
    "zacharias": "Zechariah", "zachariah": "Zechariah",
    # Malachi
    "malachi": "Malachi", "mal": "Malachi", "malachai": "Malachi",
    # Matthew
    "matthew": "Matthew", "matt": "Matthew", "mt": "Matthew", "mathew": "Matthew",
    # Mark
    "mark": "Mark", "mk": "Mark", "mrk": "Mark",
    # Luke
    "luke": "Luke", "lk": "Luke", "lu": "Luke",
    # John
    "john": "John", "jn": "John", "joh": "John", "jhn": "John",
    # Acts
    "acts": "Acts", "act": "Acts", "ac": "Acts",
    # Romans
    "romans": "Romans", "rom": "Romans", "ro": "Romans",
    # 1 Corinthians
    "1 corinthians": "1 Corinthians", "first corinthians": "1 Corinthians", "one corinthians": "1 Corinthians",
    "1co": "1 Corinthians", "1 cor": "1 Corinthians", "i corinthians": "1 Corinthians",
    "1 corinthins": "1 Corinthians", "1 corinthans": "1 Corinthians",
    # 2 Corinthians
    "2 corinthians": "2 Corinthians", "second corinthians": "2 Corinthians", "two corinthians": "2 Corinthians",
    "2co": "2 Corinthians", "2 cor": "2 Corinthians", "ii corinthians": "2 Corinthians",
    # Galatians
    "galatians": "Galatians", "gal": "Galatians", "ga": "Galatians",
    "galatins": "Galatians",
    # Ephesians
    "ephesians": "Ephesians", "eph": "Ephesians", "ep": "Ephesians",
    "ephesans": "Ephesians",
    # Philippians
    "philippians": "Philippians", "phil": "Philippians", "php": "Philippians",
    "philipians": "Philippians", "philippins": "Philippians",
    # Colossians
    "colossians": "Colossians", "col": "Colossians",
    "colossans": "Colossians",
    # 1 Thessalonians
    "1 thessalonians": "1 Thessalonians", "first thessalonians": "1 Thessalonians",
    "one thessalonians": "1 Thessalonians",
    "1 thess": "1 Thessalonians", "1 thes": "1 Thessalonians", "1th": "1 Thessalonians",
    "i thessalonians": "1 Thessalonians",
    # 2 Thessalonians
    "2 thessalonians": "2 Thessalonians", "second thessalonians": "2 Thessalonians",
    "two thessalonians": "2 Thessalonians",
    "2 thess": "2 Thessalonians", "2 thes": "2 Thessalonians", "2th": "2 Thessalonians",
    "ii thessalonians": "2 Thessalonians",
    # 1 Timothy
    "1 timothy": "1 Timothy", "first timothy": "1 Timothy", "one timothy": "1 Timothy",
    "1ti": "1 Timothy", "1 tim": "1 Timothy", "i timothy": "1 Timothy",
    "1 timothey": "1 Timothy",
    # 2 Timothy
    "2 timothy": "2 Timothy", "second timothy": "2 Timothy", "two timothy": "2 Timothy",
    "2ti": "2 Timothy", "2 tim": "2 Timothy", "ii timothy": "2 Timothy",
    # Titus
    "titus": "Titus", "tit": "Titus",
    # Philemon
    "philemon": "Philemon", "phm": "Philemon", "philemon": "Philemon",
    # Hebrews
    "hebrews": "Hebrews", "heb": "Hebrews",
    # James
    "james": "James", "jas": "James", "jam": "James",
    # 1 Peter
    "1 peter": "1 Peter", "first peter": "1 Peter", "one peter": "1 Peter",
    "1pe": "1 Peter", "1 pet": "1 Peter", "i peter": "1 Peter",
    # 2 Peter
    "2 peter": "2 Peter", "second peter": "2 Peter", "two peter": "2 Peter",
    "2pe": "2 Peter", "2 pet": "2 Peter", "ii peter": "2 Peter",
    # 1 John
    "1 john": "1 John", "first john": "1 John", "one john": "1 John",
    "1jo": "1 John", "1 jn": "1 John", "i john": "1 John",
    # 2 John
    "2 john": "2 John", "second john": "2 John", "two john": "2 John",
    "2jo": "2 John", "2 jn": "2 John", "ii john": "2 John",
    # 3 John
    "3 john": "3 John", "third john": "3 John", "three john": "3 John",
    "3jo": "3 John", "3 jn": "3 John", "iii john": "3 John",
    # Jude
    "jude": "Jude", "jud": "Jude",
    # Revelation
    "revelation": "Revelation", "revelations": "Revelation", "rev": "Revelation",
    "re": "Revelation", "apocalypse": "Revelation",
}

# ── EXPANDED: now covers fourth–twentieth for verse-jump phrases ──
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

NOISE_ENG = (r"\b(let s|let us|read|the|a|an|chapter|chap|ch"
             r"|verse|verses|versus|vs|forward|attention|to|now|our"
             r"|turn|open|look|see|go|pay|pages|bible|book|books"
             r"|words|word|says|said|saying|it|in|and|at|from"
             r"|today|we|will|are|is|was|back|going|return|again|of)\b")

REF_RE_ENG = re.compile(
    r"(?P<book>(?:[123] )?[a-z]+(?:[a-z ]+)?)"
    r"\s+"
    r"(?P<chap>\d{1,3})"
    r"(?:[:\s]+"
    r"(?P<verses>\d{1,3}))?",
    re.IGNORECASE
)

# ------------------- Malayalam Book Dictionary -------------------
BOOKS_ML = {

    # Genesis
    "ഉല്പത്തി": "Genesis", "ഉൽപ്പത്തി": "Genesis", "ഉൽഭവം": "Genesis",
    "ഉൽ": "Genesis", "ഉത്": "Genesis",

    # Exodus
    "പുറപ്പാട്": "Exodus", "പുറ": "Exodus",

    # Leviticus
    "ലേവ്യപുസ്തകം": "Leviticus", "ലേവ്യർ": "Leviticus", "ലേവ്യ": "Leviticus",
    "ലേവ്യപു": "Leviticus",

    # Numbers
    "സംഖ്യാപുസ്തകം": "Numbers", "സംഖ്യ": "Numbers", "സംഖ്യാ": "Numbers",

    # Deuteronomy
    "ആവർത്തനം": "Deuteronomy", "ദ്വിതീയ നിയമം": "Deuteronomy",
    "ദ്വിതീയ": "Deuteronomy",

    # Joshua
    "യോശുവ": "Joshua", "ജോഷ്വ": "Joshua", "ജോഷ്വാ": "Joshua",

    # Judges
    "ന്യായാധിപന്മാർ": "Judges", "ന്യായ": "Judges", "ന്യായാ": "Judges",

    # Ruth
    "റൂത്ത്": "Ruth", "രൂത്ത്": "Ruth", "രൂത്": "Ruth", "റൂത്": "Ruth",

    # 1 Samuel
    "1 ശമൂവേൽ": "1 Samuel", "1ശമൂവേൽ": "1 Samuel",
    "ഒന്ന് ശമൂവേൽ": "1 Samuel", "ഒന്നാം ശമൂവേൽ": "1 Samuel",
    "1 ശമുവേൽ": "1 Samuel", "1ശമുവേൽ": "1 Samuel",
    "ഒന്ന് ശമുവേൽ": "1 Samuel",

    # 2 Samuel
    "2 ശമൂവേൽ": "2 Samuel", "2ശമൂവേൽ": "2 Samuel",
    "രണ്ട് ശമൂവേൽ": "2 Samuel", "രണ്ടാം ശമൂവേൽ": "2 Samuel",
    "2 ശമുവേൽ": "2 Samuel", "2ശമുവേൽ": "2 Samuel",
    "രണ്ട് ശമുവേൽ": "2 Samuel",

    # 1 Kings
    "1 രാജാ": "1 Kings", "ഒന്നു രാജ്": "1 Kings", "ഒന്ന് രാജാ": "1 Kings",
    "1 രാജാക്കന്മാർ": "1 Kings", "1രാജാക്കന്മാർ": "1 Kings",
    "ഒന്ന് രാജാക്കന്മാർ": "1 Kings", "ഒന്നാം രാജാക്കന്മാർ": "1 Kings",

    # 2 Kings
    "2 രാജാ": "2 Kings", "രണ്ടു രാജ്": "2 Kings", "രണ്ട് രാജാ": "2 Kings",
    "2 രാജാക്കന്മാർ": "2 Kings", "2രാജാക്കന്മാർ": "2 Kings",
    "രണ്ട് രാജാക്കന്മാർ": "2 Kings", "രണ്ടാം രാജാക്കന്മാർ": "2 Kings",

    # 1 Chronicles
    "1 ദിനവൃത്താന്തം": "1 Chronicles", "1ദിനവൃത്താന്തം": "1 Chronicles",
    "ഒന്ന് ദിനവൃത്താന്തം": "1 Chronicles",
    "1 ദിനവൃത്താന്തങ്ങൾ": "1 Chronicles", "1ദിനവൃത്താന്തങ്ങൾ": "1 Chronicles",
    "ഒന്ന് ദിനവൃത്താന്തങ്ങൾ": "1 Chronicles",

    # 2 Chronicles
    "2 ദിനവൃത്താന്തം": "2 Chronicles", "2ദിനവൃത്താന്തം": "2 Chronicles",
    "രണ്ട് ദിനവൃത്താന്തം": "2 Chronicles",
    "2 ദിനവൃത്താന്തങ്ങൾ": "2 Chronicles", "2ദിനവൃത്താന്തങ്ങൾ": "2 Chronicles",
    "രണ്ട് ദിനവൃത്താന്തങ്ങൾ": "2 Chronicles",

    # Ezra
    "എസ്രാ": "Ezra", "എസ്ര": "Ezra",

    # Nehemiah
    "നെഹെമ്യാവു": "Nehemiah", "നെഹെമ്യാ": "Nehemiah",
    "നെഹമിയ": "Nehemiah", "നെഹ": "Nehemiah",

    # Esther
    "എസ്തേർ": "Esther", "എസ്ഥേർ": "Esther", "എസ്തർ": "Esther",

    # Job
    "ഇയ്യോബ്": "Job", "ഇയ്യോബ": "Job", "ജോബ്": "Job",

    # Psalms
    "സങ്കീർത്തനങ്ങൾ": "Psalms", "സങ്കീർത്തനം": "Psalms",
    "സങ്കീ": "Psalms", "സങ്കീർ": "Psalms",

    # Proverbs
    "സദൃശ്യവാക്യങ്ങൾ": "Proverbs", "സദൃശ്യവാക്യം": "Proverbs",
    "സദൃശ്യം": "Proverbs", "സദൃ": "Proverbs",

    # Ecclesiastes
    "സഭാപ്രസംഗി": "Ecclesiastes", "പ്രസംഗി": "Ecclesiastes", "സഭ": "Ecclesiastes",

    # Song of Solomon
    "ഉത്തമഗീതം": "Song of Solomon", "പരമഗീതം": "Song of Solomon",
    "ഉത്തമ ഗീതം": "Song of Solomon",

    # Isaiah
    "യെശയ്യാവ്": "Isaiah", "യെശയ്യാ": "Isaiah", "യെശയ്യ": "Isaiah",
    "ഏഷ്യാ": "Isaiah",

    # Jeremiah
    "യിരെമ്യാവ്": "Jeremiah", "ഇര മ്യാവൂ": "Jeremiah",
    "യിരെമ്യാ": "Jeremiah", "യിരെ": "Jeremiah",

    # Lamentations
    "വിലാപങ്ങൾ": "Lamentations", "വിലാപം": "Lamentations",

    # Ezekiel
    "യെഹെസ്കേൽ": "Ezekiel", "യഹ് സ്കിൽ": "Ezekiel",
    "എസക്കിയേൽ": "Ezekiel", "യഹ്സ്കേൽ": "Ezekiel",

    # Daniel
    "ദാനിയേൽ": "Daniel", "ദാനി": "Daniel",

    # Hosea — all Sarvam ASR variants (ശ/ഷ confusion, doubled-consonant, etc.)
    "ഹോശേയാവ്": "Hosea", "ഹോശേയാ": "Hosea", "ഹോസിയ": "Hosea",
    "ഹോശേയ": "Hosea", "ഹോശിയ": "Hosea",
    "ഹോഷയ്യ": "Hosea", "ഹോഷയ്യാ": "Hosea",
    "ഹോഷിയ": "Hosea", "ഹോഷിയാ": "Hosea",
    "ഹോശയ്യ": "Hosea", "ഹോശയ്യാ": "Hosea",
    "ഹൊശേ": "Hosea",

    # Joel
    "യോവേൽ": "Joel", "യോബേൽ": "Joel",

    # Amos
    "ആമോസ്": "Amos",

    # Obadiah
    "ഒബദ്യാവ്": "Obadiah", "ഒബദ്യാ": "Obadiah", "ഓബദ്യാവ്": "Obadiah",

    # Jonah
    "യോന": "Jonah", "യോനാ": "Jonah",

    # Micah
    "മീഖാ പുസ്തകം": "Micah", "മീഖാപുസ്തകം": "Micah", "മീഖാ": "Micah",

    # Nahum
    "നാഹും": "Nahum", "നഹൊം": "Nahum",

    # Habakkuk
    "ഹബക്കൂക്ക്": "Habakkuk", "അബൂക്ക": "Habakkuk",
    "അബുക്ക": "Habakkuk", "ഹബ": "Habakkuk",

    # Zephaniah
    "സെഫന്യാവ്": "Zephaniah", "സെഫന്യാവു": "Zephaniah",
    "സഫ ന്യ": "Zephaniah", "സെഫന്യാ": "Zephaniah",

    # Haggai
    "ഹഗ്ഗായി": "Haggai", "ഹഗ്ഗ": "Haggai",

    # Zechariah
    "സെഖര്യാവ്": "Zechariah", "സക്കറിയയുടെ പുസ്തകം": "Zechariah",
    "സക്കറിയ": "Zechariah", "സെഖര്യാ": "Zechariah", "സെഖ": "Zechariah",

    # Malachi
    "മലാഖി": "Malachi", "മലാഖ്യ": "Malachi",

    # Matthew
    "മത്തായി": "Matthew", "മത്തായിയുടെ": "Matthew", "മത്": "Matthew",

    # Mark
    "മർക്കോസ്": "Mark", "മർക്ക്": "Mark", "മർ": "Mark",

    # Luke
    "ലൂക്കോസ്": "Luke", "ലൂക്കോസിന്റെ": "Luke", "ലൂക്കാ": "Luke",
    "ലൂക്ക": "Luke", "ലൂക്കൊ": "Luke",

    # John
    "യോഹന്നാൻ": "John", "യോഹന്നാന്റെ": "John", "യോഹന്നാന്റേ": "John", "യോഹ": "John",
    "ജോഹന്നോൻ": "John",

    # Acts
    "അപ്പൊസ്തലപ്രവൃത്തികൾ": "Acts", "അപ്പോസ്തോല പ്രവർത്തി": "Acts",
    "അപ്പൊ": "Acts",

    # Romans
    "റോമർ": "Romans", "റോമ": "Romans", "റോ": "Romans",

    # 1 Corinthians
    "1 കൊരിന്ത്യർ": "1 Corinthians", "1കൊരിന്ത്യർ": "1 Corinthians",
    "ഒന്ന് കൊരിന്ത്യർ": "1 Corinthians", "ഒന്ന് കൊരിന്ത്യര്": "1 Corinthians",
    "ഒന്നാം കൊരിന്ത്യർ": "1 Corinthians",

    # 2 Corinthians
    "2 കൊരിന്ത്യർ": "2 Corinthians", "2കൊരിന്ത്യർ": "2 Corinthians",
    "രണ്ട് കൊരിന്ത്യർ": "2 Corinthians", "രണ്ട് കൊരിന്ത്യര്": "2 Corinthians",
    "2 കൊരിന്ത്യര്": "2 Corinthians", "രണ്ടാം കൊരിന്ത്യർ": "2 Corinthians",

    # Galatians
    "ഗലാത്യർ": "Galatians", "ഗലാത്യ ലേഖനം": "Galatians", "ഗലാ": "Galatians",

    # Ephesians
    "എഫെസ്യർ": "Ephesians", "എഫെസ്യ ലേഖനം": "Ephesians", "എഫ": "Ephesians",

    # Philippians
    "ഫിലിപ്പിയർ": "Philippians", "ഫിലി": "Philippians",

    # Colossians
    "കൊലോസ്യർ": "Colossians", "കൊലോസ്യർ ലേഖനം": "Colossians",
    "കൊലൊ": "Colossians",

    # 1 Thessalonians
    "1 തെസ്സലോനിക്ക്യർ": "1 Thessalonians",
    "ഒന്നു തെസ്സലോനിക്ക": "1 Thessalonians",
    "1തെസ്സലോനിക്ക്യർ": "1 Thessalonians",
    "ഒന്ന് തെസ്സലോനിക്ക്യർ": "1 Thessalonians",
    "ഒന്നാം തെസ്സ": "1 Thessalonians",

    # 2 Thessalonians
    "2 തെസ്സലോനിക്ക്യർ": "2 Thessalonians",
    "2തെസ്സലോനിക്ക്യർ": "2 Thessalonians",
    "രണ്ട് തെസ്സലോനിക്ക്യർ": "2 Thessalonians",
    "രണ്ട് സിലോണിൽ": "2 Thessalonians",
    "രണ്ട് തെസ്സലൊനീക്യർ": "2 Thessalonians",
    "2 തെസ്സലൊനീക്യർ": "2 Thessalonians",

    # 1 Timothy
    "1 തിമോത്തെയോസ്": "1 Timothy", "1തിമോത്തെയോസ്": "1 Timothy",
    "ഒന്ന് തീമോത്തിയോസ്": "1 Timothy", "1തിമോത്തി": "1 Timothy",
    "1 തിമോത്തി": "1 Timothy", "ഒന്ന് തിമോത്തി": "1 Timothy",
    "ഒന്നാം തിമൊ": "1 Timothy",

    # 2 Timothy
    "2 തിമോത്തിയോസ്": "2 Timothy", "2 തിമോത്തി": "2 Timothy",
    "രണ്ട് തി മതി": "2 Timothy", "2തിമോത്തെയോസ്": "2 Timothy",
    "രണ്ട് തിമോത്തെയോസ്": "2 Timothy", "രണ്ടാം തിമൊ": "2 Timothy",

    # Titus
    "തീത്തൊസ്": "Titus", "തീതൊസ്": "Titus",
    "തീത്തോസ്": "Titus", "ഫിറോസ്": "Titus",

    # Philemon
    "ഫിലേമോൻ": "Philemon", "ഫിലേമോൻ ലേഖനം": "Philemon",
    "ഫിലോമിന ലേഖനം": "Philemon",

    # Hebrews
    "എബ്രായർ": "Hebrews", "എബ്രായ": "Hebrews",
    "എബ്രായർ എഴുതിയ ലേഖനം": "Hebrews",

    # James
    "യാക്കോബ്": "James", "യാക്കോബിനെ ലേഖനം": "James", "യാക്കൊ": "James",

    # 1 Peter
    "1 പത്രോസ്": "1 Peter", "1പത്രോസ്": "1 Peter",
    "പത്രോസിനെ ഒന്നാം ലേഖനം": "1 Peter", "ഒന്ന് പത്രോസ്": "1 Peter",
    "ഒന്നാം പത്ര": "1 Peter",

    # 2 Peter
    "2 പത്രോസ്": "2 Peter", "2പത്രോസ്": "2 Peter",
    "രണ്ട് പത്രോസ്": "2 Peter", "രണ്ടു പത്രോസ്": "2 Peter",
    "പത്രോസിനെ രണ്ടാം ലേഖനം": "2 Peter", "രണ്ടാം പത്ര": "2 Peter",

    # 1 John
    "1 യോഹന്നാൻ": "1 John", "1യോഹന്നാൻ": "1 John",
    "ഒന്ന് യോഹന്നാൻ": "1 John",
    "യോഹന്നാൻ എഴുതിയ ഒന്നാം ലേഖനം": "1 John",
    "ഒന്നാം യോഹ": "1 John",

    # 2 John
    "2 യോഹന്നാൻ": "2 John", "2യോഹന്നാൻ": "2 John",
    "രണ്ട് യോഹന്നാൻ": "2 John",
    "യോഹന്നാൻ എഴുതിയ രണ്ടാം ലേഖനം": "2 John",

    # 3 John
    "3 യോഹന്നാൻ": "3 John", "3യോഹന്നാൻ": "3 John",
    "മൂന്ന് യോഹന്നാൻ": "3 John",
    "യോഹന്നാൻ എഴുതിയ മൂന്നാം ലേഖനം": "3 John",

    # Jude
    "യൂദാസ്": "Jude", "യൂദാ": "Jude", "യൂദായുടെ ലേഖനം": "Jude",

    # Revelation
    "വെളിപാടു": "Revelation", "വെളിപ്പാട്": "Revelation",
    "വെളിപാടുപുസ്തകം": "Revelation", "വെളിപാടു പുസ്തകം": "Revelation",
    "വെളിപ്പാടു": "Revelation", "വെളി": "Revelation",

    # ── Sarvam ASR Transliterations ──────────────────────────────────────────
    # When a Malayalam preacher code-switches into English, Sarvam transcribes
    # the spoken English book name in Malayalam script.  These entries ensure
    # parse_ml (now the PRIMARY_PARSER for Sarvam mode) can resolve them.
    # e.g. "ജോൺ ചാപ്റ്റർ 12:27"  →  John 12:27

    # Matthew
    "മത്ത": "Matthew", "മാത്യൂ": "Matthew",

    # Mark
    "മാർക്ക്": "Mark",

    # Luke
    "ലൂക്ക്": "Luke",

    # John
    "ജോൺ": "John", "ജോഹ്ൻ": "John",

    # Acts
    "ആക്ട്സ്": "Acts", "ആക്ട്": "Acts",

    # Romans
    "റോമൻ": "Romans", "റോമൻസ്": "Romans",

    # 1 Corinthians (transliterated)
    "1 കൊരിന്ത്യൻ": "1 Corinthians", "1കൊരിന്ത്യൻ": "1 Corinthians",
    "ഒന്ന് കൊരിന്ത്യൻ": "1 Corinthians",

    # 2 Corinthians (transliterated)
    "2 കൊരിന്ത്യൻ": "2 Corinthians", "2കൊരിന്ത്യൻ": "2 Corinthians",
    "രണ്ട് കൊരിന്ത്യൻ": "2 Corinthians",

    # Ephesians
    "എഫേഷ്യൻ": "Ephesians", "എഫേഷ്യൻസ്": "Ephesians",

    # Philippians
    "ഫിലിപ്പ്യൻ": "Philippians", "ഫിലിപ്പ്യൻസ്": "Philippians",

    # Hebrews
    "ഹീബ്രൂ": "Hebrews", "ഹീബ്രൂസ്": "Hebrews",

    # 1 Peter (transliterated)
    "1 പീറ്റർ": "1 Peter", "ഒന്ന് പീറ്റർ": "1 Peter",

    # 2 Peter (transliterated)
    "2 പീറ്റർ": "2 Peter", "രണ്ട് പീറ്റർ": "2 Peter",

    # Revelation (multiple Sarvam spellings seen in sermons)
    "റവലേഷൻ": "Revelation", "റെവലേഷൻ": "Revelation",
    "റെവല്യൂഷൻ": "Revelation", "റിവലേഷൻ": "Revelation",

    # Isaiah
    "ഐസ്സയ": "Isaiah", "ഐസ്സയ്യ": "Isaiah",

    # Daniel
    "ദാനിയൽ": "Daniel",

    # Nehemiah
    "നഹീമ്യ": "Nehemiah",

    # Genesis
    "ജനസിസ്": "Genesis",

    # Exodus
    "എക്സോഡസ്": "Exodus",
}

ML_DIGITS = str.maketrans({
    "൦": "0", "൧": "1", "൨": "2", "൩": "3", "൪": "4",
    "൫": "5", "൬": "6", "൭": "7", "൮": "8", "൯": "9"
})

ORDINAL_MAP_ML = {
    "ഒന്നാം": "1", "ഒന്നാമത്തെ": "1",
    "രണ്ടാം": "2", "രണ്ടാമത്തെ": "2",
    "മൂന്നാം": "3", "മൂന്നാമത്തെ": "3",
    "നാലാം": "4", "നാലാമത്തെ": "4",
    "അഞ്ചാം": "5", "അഞ്ചാമത്തെ": "5",
    "ആറാം": "6", "ആറാമത്തെ": "6",
    "ഏഴാം": "7", "ഏഴാമത്തെ": "7",
    "എട്ടാം": "8", "എട്ടാമത്തെ": "8",
    "ഒൻപതാം": "9", "ഒൻപതാമത്തെ": "9",
    "പത്താം": "10", "പത്താമത്തെ": "10",
    "പതിനൊന്നാം": "11", "പതിനൊന്നാമത്തെ": "11",
    "പന്ത്രണ്ടാം": "12", "പന്ത്രണ്ടാമത്തെ": "12",
    "പതിമൂന്നാം": "13", "പതിമൂന്നാമത്തെ": "13",
    "പതിനാലാം": "14", "പതിനാലാമത്തെ": "14",
    "പതിനഞ്ചാം": "15", "പതിനഞ്ചാമത്തെ": "15",
    "പതിനാറാം": "16", "പതിനാറാമത്തെ": "16",
    "പതിനേഴാം": "17", "പതിനേഴാമത്തെ": "17", "പതിനേരാം": "17",
    "പതിനെട്ടാം": "18", "പതിനെട്ടാമത്തെ": "18",
    "പതിനൊൻപതാം": "19", "പതിനൊൻപതാമത്തെ": "19",
    "ഇരുപതാം": "20", "ഇരുപതാമത്തെ": "20",
    "ഇരുപത്തി": "20 ", "മുപ്പത്തി": "30 ",
    "നാൽപ്പത്തി": "40 ", "അൻപത്തി": "50 ",
    "അറുപത്തി": "60 ", "എഴുപത്തി": "70 ",
    "എൺപത്തി": "80 ", "തൊണ്ണൂറ്റി": "90 ",
    # ── FIX: added ആദ്യ (first/initial) ──
    "ആദ്യ": "1", "ആദ്യത്തെ": "1",
    "ഒന്ന്": "1", "ഒരൊന്ന്": "1", "ഒന്നു": "1", "ഒന്നാമൻ": "1",
    "രണ്ട്": "2", "രണ്ടു": "2", "രണ്ടാമൻ": "2",
    "മൂന്ന്": "3", "മൂന്നു": "3", "മുന്ന്": "3", "മൂന്നാമൻ": "3",
    "നാല്": "4", "നാലു": "4", "നാലാമൻ": "4",
    "അഞ്ച്": "5", "അഞ്ചു": "5", "അഞ്ചാമൻ": "5",
    "ആറ്": "6", "ആറു": "6", "ആറാമൻ": "6",
    "ഏഴ്": "7", "ഏഴു": "7", "ഏഴാമൻ": "7",
    "എട്ട്": "8", "എട്ടു": "8", "എട്ടാമൻ": "8",
    "ഒമ്പത്": "9", "ഒൻപതു": "9", "ഒമ്പതു": "9", "ഒമ്പതാമൻ": "9",
    "പത്ത്": "10", "പത്തു": "10", "പത്താമൻ": "10",
    "പതിനൊന്ന്": "11", "പതിനൊന്നു": "11",
    "പന്ത്രണ്ട്": "12", "പന്ത്രണ്ടു": "12",
    "പതിമൂന്ന്": "13", "പതിമൂന്നു": "13",
    "പതിനാല്": "14", "പതിനാലു": "14",
    "പതിനഞ്ച്": "15", "പതിനഞ്ചു": "15",
    "പതിനാറ്": "16", "പതിനാറു": "16",
    "പതിനേഴ്": "17", "പതിനേഴു": "17", "പതിനേഴാമൻ": "17",
    "പതിനെട്ട്": "18", "പതിനെട്ടു": "18",
    "പതിനൊൻപത്": "19", "പതിനൊമ്പത്": "19",
    "ഇരുപത്": "20", "ഇരുപതു": "20",
    "മുപ്പത്": "30", "മുപ്പതു": "30",
    "നാൽപ്പത്": "40", "നാൽപ്പതു": "40",
    "അൻപത്": "50", "അൻപതു": "50",
    "അറുപത്": "60", "അറുപതു": "60",
    "എഴുപത്": "70", "എഴുപതു": "70",
    "എൺപത്": "80", "എൺപതു": "80",
    "തൊണ്ണൂറ്": "90", "തൊണ്ണൂറു": "90",
    "നൂറ്": "100", "നൂറു": "100",
}

NOISE_ML = [
    "അധ്യായം", "അധ്യാ.", "വാക്യം", "വാക്യങ്ങൾ", "വാ.", "പുസ്തകം",
    "ലേഖനം", "എഴുതിയ", "പ്രകാരം", "തുറക്കൂ", "വായിക്കൂ", "നോക്കൂ",
    "കാണുക", "ഉള്ള", "യുടെ",
    "പ്രവചനം",   # "prophecy/book of"
    "എന്റെ",     # "my" — connector between chapter & verse ordinals
    "ചാപ്റ്റർ",  # transliterated "chapter"
    "വേഴ്സ്",   # transliterated "verse"
    "ബുക്ക്",   # transliterated "book"
    "ഓഫ്",      # transliterated "of"
    "ബാക്ക്",   # transliterated "back"
    "ടു",       # transliterated "to"
]

CHILLU_MAP = {"ൻ": "ന്", "ർ": "ര്", "ൾ": "ള്", "ൽ": "ല്", "ൺ": "ണ്", "ം": "മ്"}

# ------------------- English Math & Resolver -------------------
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
            if i + 2 < len(words) and words[i + 2] in NUMBER_MAP_ENG:
                result.append(str(base + int(NUMBER_MAP_ENG[words[i + 2]])))
                i += 3
            else:
                result.append(str(base))
                i += 2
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

# Books whose names are also common English words — require a chapter/verse
# co-signal nearby before triggering (mirrors parse_reference_eng.py guard).
_AMBIGUOUS_BOOK_NAMES_ML: set = {
    "Ruth", "Mark", "James", "Numbers", "Acts", "Job", "Amos",
    "Lamentations", "Obadiah",
}
_COSIGNAL_RE_ML = re.compile(
    r'\b(?:chapter|chap|ch|verse|verses|the\s+book\s+of)\b|\d',
    re.IGNORECASE
)

# Maximum chapters per book — used to reject implausible chapter numbers
_BOOK_CHAPTER_COUNTS_ML = {
    "Genesis": 50, "Exodus": 40, "Leviticus": 27, "Numbers": 36, "Deuteronomy": 34,
    "Joshua": 24, "Judges": 21, "Ruth": 4,
    "1 Samuel": 31, "2 Samuel": 24, "1 Kings": 22, "2 Kings": 25,
    "1 Chronicles": 29, "2 Chronicles": 36,
    "Ezra": 10, "Nehemiah": 13, "Esther": 10, "Job": 42,
    "Psalm": 150, "Proverbs": 31, "Ecclesiastes": 12, "Song of Solomon": 8,
    "Isaiah": 66, "Jeremiah": 52, "Lamentations": 5, "Ezekiel": 48, "Daniel": 12,
    "Hosea": 14, "Joel": 3, "Amos": 9, "Obadiah": 1, "Jonah": 4, "Micah": 7,
    "Nahum": 3, "Habakkuk": 3, "Zephaniah": 3, "Haggai": 2, "Zechariah": 14, "Malachi": 4,
    "Matthew": 28, "Mark": 16, "Luke": 24, "John": 21, "Acts": 28, "Romans": 16,
    "1 Corinthians": 16, "2 Corinthians": 13, "Galatians": 6, "Ephesians": 6,
    "Philippians": 4, "Colossians": 4, "1 Thessalonians": 5, "2 Thessalonians": 3,
    "1 Timothy": 6, "2 Timothy": 4, "Titus": 3, "Philemon": 1, "Hebrews": 13,
    "James": 5, "1 Peter": 5, "2 Peter": 3, "1 John": 5, "2 John": 1, "3 John": 1,
    "Jude": 1, "Revelation": 22,
}

def resolve_book_eng(bookraw: str):
    b = bookraw.strip().lower()
    if b in BOOKS_ENG:
        return BOOKS_ENG[b]
    # Word-boundary search — prevents "am" (Amos) matching inside "sanctuary",
    # "acts" matching inside "lamentations", etc.
    if len(b) >= 4:
        for key in BOOKS_ENG:
            if len(key) >= 4 and re.search(r'\b' + re.escape(key) + r'\b', b):
                return BOOKS_ENG[key]
    return None

# ------------------- Malayalam Normalizers -------------------
def normalize_chillu(s: str) -> str:
    for ch, rep in CHILLU_MAP.items():
        s = s.replace(ch, rep)
    return s

def strip_marks(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", s) if not unicodedata.combining(ch))

def norm_for_match(s: str) -> str:
    s = " ".join(s.split())
    s = normalize_chillu(s)
    return strip_marks(s)

def normalize_digits_ml(s: str) -> str:
    return s.translate(ML_DIGITS)

def normalize_romanized_ml(s: str) -> str:
    """Recognize common Manglish Gospel references supplied by Sarvam translit."""
    replacements = (
        (r'\byohann(?:a|an)(?:nte|te)?\b(?:\s+ande)?', 'john'),
        (r'\bmath(?:a|aa)yi(?:yude|ude)?\b', 'matthew'),
        (r'\bmarkos(?:inte)?\b', 'mark'),
        (r'\blook(?:a|os)(?:yude)?\b', 'luke'),
        (r'\b(?:onnaam|onnam|onnamathe|onnu|onamadi\s+ayyam|onnamadi\s+ayyam)\b', '1'),
        (r'\b(?:randaam|randam|randamathe|randu|rendu)\b', '2'),
        (r'\b(?:moonnaam|moonnam|moonam|moonnamathe|moonamathe|moonnu|moonu)\b', '3'),
        (r'\b(?:naalaam|nalam|nalaam|naalu|nalu)\b', '4'),
        (r'\b(?:anchaam|ancham|anjam|anchu|anju)\b', '5'),
        (r'\b(?:aaraam|aram|aaru|aru)\b', '6'),
        (r'\b(?:ezhaam|ezham|ezhu)\b', '7'),
        (r'\b(?:ettaam|ettam|ettu)\b', '8'),
        (r'\b(?:onpathaam|onpatham|onpathu|ombathu)\b', '9'),
        (r'\b(?:pathaam|patham|pathu)\b', '10'),
        (r'\b(?:adhyaayam|adhyayam|adhyayathile|adhyaya|adiyayam)\b', 'chapter'),
        (r'\b(?:vaakyam|vakyam|vachanam)\b', 'verse'),
        (r'\b(?:suvishesham|suvisesham|suvisheshathil)\b', 'gospel'),
    )
    for pattern, replacement in replacements:
        s = re.sub(pattern, replacement, s, flags=re.IGNORECASE)
    return s

def convert_number_words_ml(s: str) -> str:
    for k in sorted(ORDINAL_MAP_ML.keys(), key=len, reverse=True):
        s = s.replace(k, ORDINAL_MAP_ML[k])
    s = re.sub(
        r'\b(20|30|40|50|60|70|80|90)\s+([1-9])\b',
        lambda m: str(int(m.group(1)) + int(m.group(2))),
        s
    )
    return s

def normalize_numbers_only(s: str) -> str:
    """Combined Normalizer: English numbers first, then Malayalam."""
    s = s.lower()
    for word, num in ORDINAL_WORDS_ENG.items():
        s = re.sub(rf"\b{word}\b", num, s)
    s = convert_word_numbers_eng(s)
    s = normalize_digits_ml(s)
    s = re.sub(r"[।\.,!?;:\-–]", " ", s)
    s = convert_number_words_ml(s)
    return " ".join(s.split())

def resolve_book_ml(book_raw: str):
    s = normalize_digits_ml(" ".join(book_raw.split()))
    if s in BOOKS_ML:
        return BOOKS_ML[s]

    parts = s.split()
    if parts and parts[-1].isdigit():
        s = " ".join(parts[:-1])

    prefix_num = None
    parts = s.split()
    if parts and parts[0] in {"1", "2", "3"}:
        prefix_num = parts[0]
        s_wo_num = " ".join(parts[1:])
    else:
        s_wo_num = s

    CASE_SUFFIXES = ("ന്", "ിൽ", "ൽ", "ലെ", "ന്റെ", "യുടെ", "ത്തിൽ", "ക്കു", "ക്ക്")
    tokens = s_wo_num.split()
    if tokens:
        base_last = tokens[-1]
        for suf in CASE_SUFFIXES:
            if base_last.endswith(suf) and len(base_last) > len(suf) + 1:
                tokens[-1] = base_last[:-len(suf)]
                break
    s_wo_num_trim = " ".join(tokens)

    hay_variants = {norm_for_match(s_wo_num), norm_for_match(s_wo_num_trim)}
    best_key, best_len = None, -1

    for k in BOOKS_ML.keys():
        k_norm = norm_for_match(normalize_digits_ml(k))
        for hay in hay_variants:
            # A short alias such as "മത്" must be a complete word. Substring
            # matching mistakes "ഒന്നാമത്തേയായ" (an ASR rendering of "first")
            # for Matthew and can then turn John 1:3 into Matthew 3:3.
            if k_norm and re.search(r'(?<![\w\u0d00-\u0d7f])' + re.escape(k_norm) +
                                    r'(?![\w\u0d00-\u0d7f])',
                                    normalize_digits_ml(hay)):
                if len(k_norm) > best_len:
                    best_key = k
                    best_len = len(k_norm)

    if not best_key:
        if prefix_num and s_wo_num in BOOKS_ML:
            eng = BOOKS_ML[s_wo_num]
            if not eng.startswith((prefix_num + " ")):
                eng = f"{prefix_num} {eng}"
            return eng
        return None

    eng = BOOKS_ML[best_key]
    if prefix_num:
        # A numeral from the preceding clause must not turn the next Gospel
        # mention into a numbered epistle ("... മൂന്ന് യോഹന്നാന്റെ സുവിശേഷം").
        if "സുവിശേഷ" in s_wo_num:
            return None
        if eng.startswith(("1 ", "2 ", "3 ")):
            return eng
        return f"{prefix_num} {eng}"
    return eng

# ------------------- Main Code-Switched Parser -------------------
REF_RE_ENG = re.compile(
    r"(?P<book>(?:[123] )?[a-z]+(?:[a-z ]+)?)"
    r"\s+"
    r"(?P<chap>\d{1,3})"
    r"(?:[:\s]+"
    r"(?P<verses>\d{1,3}))?",
    re.IGNORECASE
)

REF_RE_ML = re.compile(
    r"(?P<book>(?:[1-3]\s*)?[^\d:]+?)\s+(?P<chap>\d{1,3})\s*[: ]\s*(?P<verses>\d{1,3}(?:\s*[-–]\s*\d{1,3})?)"
)

NOISE_ENG_RE = (r"\b(let s|let us|read|the|a|an|chapter|chap|ch"
                r"|verse|verses|versus|vs|forward|attention|to|now|our"
                r"|turn|open|look|see|go|pay|pages|bible|book|books"
                r"|words|word|says|said|saying|it|in|and|at|from"
                r"|today|we|will|are|is|was|back|going|return|again|of)\b")

def parse_references(text: str):
    if not text:
        return []

    results = []

    t = normalize_romanized_ml(text.lower())
    # Sarvam sometimes writes the English number word "four" phonetically
    # inside Malayalam-script references (for example, "ചാപ്റ്റർ ഫോർ").
    t = re.sub(r'(?<![\w\u0d00-\u0d7f])ഫോ(?:ർ|ര്)(?![\w\u0d00-\u0d7f])', '4', t)
    for word, num in ORDINAL_WORDS_ENG.items():
        t = re.sub(rf"\b{word}\b", num, t)
    t = convert_word_numbers_eng(t)
    t = normalize_digits_ml(t)
    t = convert_number_words_ml(t)

    # Explicit Malayalam/transliterated chapter + verse ranges may put the
    # verse cue before the range ("chapter four verses 25 to 26") or after it
    # ("fourth chapter 25 മുതൽ 26-ാം verse"). Keep the book, chapter and range
    # in one local span so unrelated earlier numbers cannot form Luke 25:26.
    book_matches = []
    for book_raw in BOOKS_ML:
        pattern = (r'(?<![\w\u0d00-\u0d7f])' + re.escape(book_raw) +
                   r'(?![\w\u0d00-\u0d7f])')
        for match in re.finditer(pattern, t):
            book_matches.append((match.start(), match.end(), book_raw))
    book_matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    for _, end, book_raw in book_matches:
        eng_book = BOOKS_ML[book_raw]
        after_book = t[end:]
        chapter_match = re.search(
            r'(?:chapter|chap|ചാപ്റ്റർ|അധ്യായം|അദ്ധ്യായം)\s*(\d{1,3})\b'
            r'|(\d{1,3})\s*(?:-?ാം\s*)?(?:അധ്യായം|അദ്ധ്യായം)',
            after_book, re.IGNORECASE,
        )
        if not chapter_match:
            continue
        chapter = chapter_match.group(1) or chapter_match.group(2)
        after_chapter = after_book[chapter_match.end():]
        range_match = re.search(
            r'(?:verses?|versus|vv?|വേഴ്സ്|വാക്യ\S*|വചന\S*)\s*'
            r'(\d{1,3})\s*(?:to|through|thru|ടു|മുതൽ|[-–])\s*(\d{1,3})'
            r'|(\d{1,3})\s*(?:to|through|thru|ടു|മുതൽ|[-–])\s*'
            r'(\d{1,3})\s*(?:-?ാം\s*)?(?:വാക്യ\S*|വചന\S*)',
            after_chapter, re.IGNORECASE,
        )
        if not range_match:
            continue
        start = range_match.group(1) or range_match.group(3)
        end_verse = range_match.group(2) or range_match.group(4)
        try:
            chapter_num, start_num, end_num = int(chapter), int(start), int(end_verse)
        except (TypeError, ValueError):
            continue
        max_chapter = _BOOK_CHAPTER_COUNTS_ML.get(eng_book, 999)
        if (1 <= chapter_num <= max_chapter and 1 <= start_num <= end_num <= 150
                and end_num <= start_num + 30):
            return [f"{eng_book} {chapter_num}:{start_num}"]

    # 1. English Parser Pipeline
    t_eng = re.sub(r"[^a-z0-9 ]", " ", t)
    t_eng = re.sub(NOISE_ENG_RE, " ", t_eng)
    t_eng = " ".join(t_eng.split())

    for m in REF_RE_ENG.finditer(t_eng):
        eng = resolve_book_eng(m.group("book"))
        if not eng:
            continue
        # Ambiguous book names require a chapter/verse co-signal nearby
        if eng in _AMBIGUOUS_BOOK_NAMES_ML:
            raw_start = max(0, m.start() - 60)
            raw_end   = min(len(text), m.end() + 60)
            if not _COSIGNAL_RE_ML.search(text[raw_start:raw_end]):
                continue
        # Reject implausible chapter numbers
        try:
            chap_int = int(m.group("chap"))
            max_chap = _BOOK_CHAPTER_COUNTS_ML.get(eng, 999)
            if chap_int > max_chap:
                continue
        except (ValueError, TypeError):
            pass
        results.append(f"{eng} {m.group('chap')}{(':' + m.group('verses')) if m.group('verses') else ''}")

    if results:
        return results

    # 2. Malayalam Parser Pipeline (Regex)
    t_ml = t
    for filler in NOISE_ML:
        t_ml = t_ml.replace(filler, " ")
    t_ml = re.sub(NOISE_ENG_RE, " ", t_ml)
    t_ml = " ".join(t_ml.split())

    for m in REF_RE_ML.finditer(t_ml):
        book_raw = m.group("book").strip()
        chap = m.group("chap")
        verses = m.group("verses").replace("–", "-")
        eng = resolve_book_ml(book_raw)
        if eng:
            results.append(f"{eng} {chap}:{verses}")

    if results:
        return results

    # 3. Malayalam Parser Pipeline (Brute Force). Keep each book's numbers
    # within its own span; otherwise a verse before a repeated book name can
    # be combined with the next mention's chapter/verse.
    book_hits = []
    for ml_book in BOOKS_ML:
        pattern = (r'(?<![\w\u0d00-\u0d7f])' + re.escape(ml_book) +
                   r'(?![\w\u0d00-\u0d7f])')
        for match in re.finditer(pattern, t):
            book_hits.append((match.start(), match.end(), ml_book))
    book_hits.sort(key=lambda hit: (hit[0], -(hit[1] - hit[0])))
    distinct_hits = []
    for hit in book_hits:
        if not distinct_hits or hit[0] >= distinct_hits[-1][1]:
            distinct_hits.append(hit)

    for index, (_, end, ml_book) in enumerate(distinct_hits):
        eng_book = BOOKS_ML[ml_book]
        next_start = distinct_hits[index + 1][0] if index + 1 < len(distinct_hits) else len(t)
        after_raw = t[end:next_start]
        after = after_raw

        for filler in NOISE_ML:
            after = after.replace(filler, " ")
        after = re.sub(NOISE_ENG_RE, " ", after)
        after = " ".join(after.split())

        m = re.search(r'(\d{1,3})\s*[:\-।]\s*(\d{1,3})', after)
        if m:
            results.append(f"{eng_book} {m.group(1)}:{m.group(2)}")
            continue

        m2 = re.search(r'(\d{1,3})\D+(\d{1,3})', after)
        if m2:
            results.append(f"{eng_book} {m2.group(1)}:{m2.group(2)}")
            continue

        m3 = re.search(r'(?<!\d)(\d{1,3})(?!\d)', after)
        # "അപ്പൊ" is also a common Malayalam conversational word. A lone
        # number later in the same sentence (often the polite "ഒന്ന്") is not
        # enough evidence to turn it into an Acts chapter. Keep the short book
        # alias usable when the speaker supplies explicit chapter wording or a
        # full two-number reference above.
        ambiguous_acts_chapter = (
            ml_book == "അപ്പൊ"
            and not re.search(r'\bchapter\b|അദ്ധ്യായ|അധ്യായ', after_raw, re.IGNORECASE)
        )
        if m3 and not ambiguous_acts_chapter:
            results.append(f"{eng_book} {m3.group(1)}")
            continue

    return results

def parse_reference(text: str):
    refs = parse_references(text)
    return refs[0] if refs else None

# ------------------- Verse-Jump Parser -------------------
_VERSE_JUMP_RE = re.compile(
    r'\b(\d{1,3})\s*(?:st|nd|rd|th)?\s+verse\b'
    r'|\bverse\s+(\d{1,3})\b',
    re.IGNORECASE
)
_VERSE_JUMP_RE_ML = re.compile(
    r'(\d{1,3})\s*വാക്യ'
    r'|വാക്യ\S*\s+(\d{1,3})',
)
_VERSE_JUMP_RE_ML_DIGIT_ORDINAL = re.compile(
    r'(?<!\d)(\d{1,3})\s*(?:-?ാം|ആം)\s*വാക്യ\S*'
    r'|വാക്യ\S*\s+(?<!\d)(\d{1,3})(?!\d)',
)
_VERSE_JUMP_RE_TRANS = re.compile(
    r'(\d{1,3})\s*വേഴ്സ്'
    r'|വേഴ്സ്\s+(\d{1,3})',
)

def parse_verse_jump(text: str):
    """
    Detects standalone verse navigation like:
    English : "go back to the first verse", "let's read verse five", "third verse"
    Malayalam: "ഒന്നാം വാക്യം", "അഞ്ചാം വാക്യത്തിലേക്ക്", "വാക്യം മൂന്ന്"
    Sarvam ML: "ബാക്ക് ടു വേഴ്സ് ത്രീ", "1 വേഴ്സ്"
    Returns the verse number as int, or None if not found.
    """
    if not text:
        return None

    # Spoken digit ordinals such as "12-ാം വാക്യത്തിൽ" must be read before
    # Malayalam number-word normalization: that normalization also sees the
    # polite "ഒന്ന്" later in a request and can otherwise return 1.
    raw_ml = normalize_digits_ml(unicodedata.normalize("NFC", text).lower())
    raw_targets = []
    for match in _VERSE_JUMP_RE_ML_DIGIT_ORDINAL.finditer(raw_ml):
        val = match.group(1) or match.group(2)
        if val:
            raw_targets.append(int(val))
    if raw_targets:
        # Repeated transcriptions of the same target are one choice. Distinct
        # explicit verse numbers in one utterance are alternatives/range text;
        # do not silently select the first one.
        unique_targets = set(raw_targets)
        return next(iter(unique_targets)) if len(unique_targets) == 1 else None

    t = normalize_romanized_ml(unicodedata.normalize("NFC", text).lower())
    # Malayalam "ഒന്ന്" often softens a request ("വാക്യം ഒന്ന് വായിക്ക്")
    # instead of naming verse one. Remove it only when it directly precedes a
    # reading/action verb. Explicit "ഒന്നാം"/"ആദ്യ" ordinals remain intact.
    t = re.sub(
        r'(?<![\w\u0d00-\u0d7f])(?:ഒന്ന്|ഒന്നു)(?![\w\u0d00-\u0d7f])'
        r'\s*(?=(?:വായ|നോക്ക|പറയ|ചെയ്യ|എടുക്ക|തുറക്ക))',
        ' ', t,
    )
    for word, num in ORDINAL_WORDS_ENG.items():
        t = re.sub(rf"\b{word}\b", num, t)
    t = convert_word_numbers_eng(t)
    t = normalize_digits_ml(t)
    t = convert_number_words_ml(t)

    m = _VERSE_JUMP_RE.search(t)
    if m:
        val = m.group(1) or m.group(2)
        if val:
            return int(val)

    ml_matches = list(_VERSE_JUMP_RE_ML.finditer(t))
    ml_targets = []
    for match in ml_matches:
        val = match.group(1) or match.group(2)
        if val:
            ml_targets.append(int(val))
    if ml_targets:
        unique_targets = set(ml_targets)
        return next(iter(unique_targets)) if len(unique_targets) == 1 else None

    m = _VERSE_JUMP_RE_TRANS.search(t)
    if m:
        val = m.group(1) or m.group(2)
        if val:
            return int(val)

    return None
