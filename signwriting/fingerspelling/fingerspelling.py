import functools
import json
import random
import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Tuple, Union

from signwriting.utils.join_signs import join_signs_vertical, join_signs_horizontal

FINGERSPELLING_DIR = Path(__file__).parent / "data"

CharVariants = Union[List[str], Dict[str, Union[List[str], Dict[str, List[str]]]]]


@functools.lru_cache(maxsize=128)
def get_chars(language: str) -> Dict[str, CharVariants]:
    if not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", language):
        raise ValueError("Invalid language code")
    if "-" in language:
        parts = language.split("-")
        if len(parts) < 3:
            raise ValueError("Invalid language code")
        language = parts[2]

    with open(FINGERSPELLING_DIR / f"{language}.json", "r", encoding="utf-8") as f:
        return {char.lower(): variants for char, variants in json.load(f).items()}


# Group the letters of an alphabet by their first character, in the order in which they are tried.
def index_chars(chars: Dict[str, CharVariants]) -> Dict[str, List[Tuple[str, CharVariants]]]:
    index = {}
    for char, options in chars.items():
        index.setdefault(char[0], []).append((char, options))
    return index


@functools.lru_cache(maxsize=128)
def get_char_index(language: str) -> Dict[str, List[Tuple[str, CharVariants]]]:
    return index_chars(get_chars(language))


def variant_signs(char_variants: CharVariants, variants: List[str] = None) -> List[str]:
    if isinstance(char_variants, dict):
        for variation in variants or []:
            if variation in char_variants["variations"]:
                return char_variants["variations"][variation]
        return char_variants["default"]
    return char_variants


def spell(word: str, language=None, chars=None, vertical=True, variants=None, seed=None, rng=None) -> Union[str, None]:
    # pylint: disable=too-many-arguments
    word = unicodedata.normalize("NFC", word)
    if chars is None:
        if language is None:
            raise ValueError("Either language or chars must be provided")
        chars_by_first = get_char_index(language)
    else:
        chars_by_first = index_chars(chars)

    if rng is None:
        rng = random.Random(seed) if seed is not None else random

    sl = []
    caret = 0
    while caret < len(word):
        for c, options in chars_by_first.get(word[caret].lower()[0], []):
            if word[caret:caret + len(c)].lower() == c:
                signs = variant_signs(options, variants)
                # Only draw from the rng when there is an actual choice to make.
                sl.append(signs[0] if len(signs) == 1 else rng.choice(signs))
                caret += len(c)
                break
        else:
            # Prefer the alphabet's exact character; strip accents only if it is unsupported.
            decomposed = unicodedata.normalize("NFD", word[caret])
            base = "".join(char for char in decomposed if not unicodedata.combining(char))
            if not base or base == decomposed:
                return None
            word = word[:caret] + base + word[caret + 1:]
    if vertical:
        return join_signs_vertical(*sl, spacing=5)
    return join_signs_horizontal(*sl, spacing=5)


def tokenize(text: str) -> List[str]:
    return re.findall(r'[^\W_]+|[^\w\s]|_', unicodedata.normalize("NFC", text))


def spell_text(text: str, language=None, vertical=True, variants=None, seed=None) -> Union[str, None]:
    # Share a single seeded rng across tokens so the whole text spells deterministically.
    rng = random.Random(seed) if seed is not None else None
    spellings = [spell(token, language=language, vertical=vertical, variants=variants, rng=rng)
                 for token in tokenize(text)]
    if any(spelling is None for spelling in spellings):
        return None
    return " ".join(spellings)


if __name__ == "__main__":
    print(spell_text("custom prited circuit board", language='en-us-ase-asl', vertical=True))
