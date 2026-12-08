"""Lightweight language / script detection (roadmap §9.1 "Language detection").

No external language-detection package is available in this environment. This is an
honest HEURISTIC based on Unicode script analysis:

- Persian (fa) / Arabic (ar): Arabic-script letters. Persian-specific letters
  (پ چ ژ گ ک ی) distinguish Persian from Arabic when present, but short outputs
  without them cannot be told apart; script checks are used, not full
  language identification.
- Latin-script output is reported as "latin"; we cannot distinguish English from
  other Latin-script languages without a model.
- Cyrillic / Hebrew / CJK are detected by Unicode block names.

This catches the Phase-4 failure modes (untranslated output, wrong script /
wrong language, empty output); it does not claim native-language accuracy.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

# Persian-specific letters (present in Persian, not in Arabic):
# U+067E پ, U+0686 چ, U+0698 ژ, U+06AF گ, U+06A9 ک, U+06CC ی
PERSIAN_SPECIFIC = {"پ", "چ", "ژ", "گ", "ک", "ی"}

SCRIPTS = ("latin", "arabic", "cyrillic", "hebrew", "cjk", "other", "none")

_LANGUAGE_SCRIPT = {
    "en": "latin",
    "eng": "latin",
    "english": "latin",
    "latin": "latin",
    "fa": "arabic",
    "fa-ir": "arabic",
    "fa_ir": "arabic",
    "farsi": "arabic",
    "persian": "arabic",
    "fa persian": "arabic",
    "ar": "arabic",
    "arabic": "arabic",
    "ur": "arabic",
    "ps": "arabic",
    "ru": "cyrillic",
    "russian": "cyrillic",
    "uk": "cyrillic",
    "he": "hebrew",
    "hebrew": "hebrew",
    "iw": "hebrew",
    "zh": "cjk",
    "chinese": "cjk",
    "ja": "cjk",
    "japanese": "cjk",
    "ko": "cjk",
    "korean": "cjk",
    "cn": "cjk",
}


def script_of_char(ch: str) -> str:
    """Classify one character into a script bucket."""
    if not ch.isalpha():
        return "other"
    if ch.isascii():
        return "latin"
    name = unicodedata.name(ch, "")
    if name.startswith("LATIN"):
        return "latin"
    if name.startswith("ARABIC"):
        return "arabic"
    if name.startswith("CYRILLIC"):
        return "cyrillic"
    if name.startswith("HEBREW"):
        return "hebrew"
    if name.startswith("CJK"):
        return "cjk"
    if name.startswith("HIRAGANA") or name.startswith("KATAKANA") or name.startswith("HANGUL"):
        return "cjk"
    return "other"


def script_counts(text: str) -> Counter[str]:
    return Counter(script_of_char(ch) for ch in text if ch.isalpha())


def letter_total(counts: Counter[str]) -> int:
    return sum(v for k, v in counts.items() if k != "other") + counts.get("other", 0)


def dominant_script(text: str) -> str:
    counts = script_counts(text)
    counts.pop("other", None)
    if not counts:
        return "none"
    return counts.most_common(1)[0][0]


def detect_script(text: str) -> str:
    """Dominant letter script, or 'mixed' when two scripts are comparable, 'none'."""
    counts = script_counts(text)
    counts.pop("other", None)
    if not counts:
        return "none"
    top = counts.most_common(2)
    if len(top) > 1 and top[0][1] == top[1][1]:
        return "mixed"
    return top[0][0]


def has_persian_specific_letters(text: str) -> bool:
    return any(ch in PERSIAN_SPECIFIC for ch in text)


def detect_language(text: str) -> str | None:
    """Best-effort script-based language guess. Returns a short code or None.

    Honest limitation: Latin script maps to 'latin' (not 'en'); Arabic script
    maps to 'fa' only when Persian-specific letters are present, else 'ar-or-fa';
    it cannot disambiguate languages sharing a script. Returns None for no letters.
    """
    counts = script_counts(text)
    counts.pop("other", None)
    if not counts:
        return None
    if counts.get("arabic"):
        return "fa" if has_persian_specific_letters(text) else "ar-or-fa"
    if counts.get("cyrillic"):
        return "cyrillic"
    if counts.get("hebrew"):
        return "he"
    if counts.get("cjk"):
        return "cjk"
    if counts.get("latin"):
        return "latin"
    return None


def expected_script(language_code_or_name: str | None) -> str:
    """Map a language code/name (e.g. 'fa', 'Persian', 'en') to an expected script."""
    if not language_code_or_name:
        return "latin"
    key = language_code_or_name.strip().lower()
    key = re.sub(r"\s+", " ", key)
    if key in _LANGUAGE_SCRIPT:
        return _LANGUAGE_SCRIPT[key]
    # try primary subtag: fa-IR -> fa
    primary = re.split(r"[-_]", key, maxsplit=1)[0]
    if primary in _LANGUAGE_SCRIPT:
        return _LANGUAGE_SCRIPT[primary]
    return "latin"


def _is_digit_char(ch: str) -> bool:
    if not ch:
        return False
    o = ord(ch)
    return ch.isdigit() or (0x06F0 <= o <= 0x06F9) or (0x0660 <= o <= 0x0669)


def normalize_digits(text: str) -> str:
    """Convert Persian/Arabic-Indic digits and separators to Latin forms."""
    out: list[str] = []
    chars = list(text)
    for i, ch in enumerate(chars):
        o = ord(ch)
        if 0x06F0 <= o <= 0x06F9:  # Persian digits
            out.append(chr(ord("0") + o - 0x06F0))
        elif 0x0660 <= o <= 0x0669:  # Arabic-Indic digits
            out.append(chr(ord("0") + o - 0x0660))
        elif o == 0x066B:  # Arabic decimal separator
            out.append(".")
        elif o == 0x066C:  # Arabic thousands separator
            out.append(",")
        elif o == 0x066A:  # Arabic percent sign
            out.append("%")
        elif ch == "،":
            prev = chars[i - 1] if i > 0 else ""
            nxt = chars[i + 1] if i + 1 < len(chars) else ""
            if _is_digit_char(prev) and _is_digit_char(nxt):
                out.append(",")
            else:
                out.append(ch)
        else:
            out.append(ch)
    return "".join(out)
