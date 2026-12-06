"""Write Kannada or Hindi (Devanagari) text in English letters for bank forms.

Bank records are kept in English, so a nominee spoken as "ಉಷಾ" or "उषा" is
stored as "Usha". This is a simple phonetic transliteration (long vowels are
written as single letters, as Indian names usually are in English); the model
is asked to transliterate first, and this is the safety net.
"""

from __future__ import annotations

import re

_VIRAMA = {"्", "್"}
_NUKTA = {"़", "಼"}

_CONSONANTS = {
    # Devanagari
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    # Kannada
    "ಕ": "k", "ಖ": "kh", "ಗ": "g", "ಘ": "gh", "ಙ": "n", "ಚ": "ch", "ಛ": "chh", "ಜ": "j", "ಝ": "jh", "ಞ": "n",
    "ಟ": "t", "ಠ": "th", "ಡ": "d", "ಢ": "dh", "ಣ": "n", "ತ": "t", "ಥ": "th", "ದ": "d", "ಧ": "dh", "ನ": "n",
    "ಪ": "p", "ಫ": "ph", "ಬ": "b", "ಭ": "bh", "ಮ": "m", "ಯ": "y", "ರ": "r", "ಱ": "r", "ಲ": "l", "ಳ": "l",
    "ವ": "v", "ಶ": "sh", "ಷ": "sh", "ಸ": "s", "ಹ": "h",
}
_VOWELS = {
    "अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ಅ": "a", "ಆ": "a", "ಇ": "i", "ಈ": "i", "ಉ": "u", "ಊ": "u", "ಋ": "ru", "ಎ": "e", "ಏ": "e", "ಐ": "ai",
    "ಒ": "o", "ಓ": "o", "ಔ": "au",
}
_SIGNS = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ಾ": "a", "ಿ": "i", "ೀ": "i", "ು": "u", "ೂ": "u", "ೃ": "ru", "ೆ": "e", "ೇ": "e", "ೈ": "ai", "ೊ": "o",
    "ೋ": "o", "ೌ": "au",
}
_MARKS = {"ं": "n", "ँ": "n", "ः": "h", "ಂ": "m", "ಃ": "h"}
_DIGITS = {**{chr(0x0966 + i): str(i) for i in range(10)}, **{chr(0x0CE6 + i): str(i) for i in range(10)}}

_INDIC = re.compile(r"[ऀ-ॿಀ-೿]")


def has_indic(text: str) -> bool:
    return bool(_INDIC.search(str(text or "")))


def _is_devanagari(ch: str) -> bool:
    return "ऀ" <= ch <= "ॿ"


def _word(word: str) -> str:
    out: list[str] = []
    chars = [c for c in word if c not in _NUKTA]
    for i, ch in enumerate(chars):
        nxt = chars[i + 1] if i + 1 < len(chars) else ""
        if ch in _CONSONANTS:
            out.append(_CONSONANTS[ch])
            if nxt in _VIRAMA or nxt in _SIGNS:
                continue
            # Inherent vowel. Hindi drops it at the end of a word (राम -> Ram);
            # Kannada keeps it (ರಾಮ -> Rama).
            if not nxt and _is_devanagari(ch):
                continue
            out.append("a")
        elif ch in _SIGNS:
            out.append(_SIGNS[ch])
        elif ch in _VOWELS:
            out.append(_VOWELS[ch])
        elif ch in _MARKS:
            mark = _MARKS[ch]
            # Anusvara before p/b/m sounds like "m", elsewhere like "n".
            out.append("m" if nxt and _CONSONANTS.get(nxt, "")[:1] in {"p", "b", "m"} else ("n" if mark == "m" else mark))
        elif ch in _VIRAMA:
            continue
        elif ch in _DIGITS:
            out.append(_DIGITS[ch])
        else:
            out.append(ch)
    return "".join(out)


def to_latin(text: str, *, title: bool = False) -> str:
    """Transliterate any Kannada/Devanagari words in ``text``; Latin text is kept as is."""
    value = str(text or "")
    if not has_indic(value):
        return value
    parts = re.split(r"(\s+)", value)
    converted = []
    for part in parts:
        if has_indic(part):
            latin = _word(part)
            converted.append(latin[:1].upper() + latin[1:] if title else latin)
        else:
            converted.append(part)
    return "".join(converted)
