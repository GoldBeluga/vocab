"""Word types and themes: fixed lists, so that the catalogue can be filtered by them."""
import re

TYPES = ["noun", "verb", "phrasal verb", "adjective", "adverb", "idiom", "phrase", "proverb", "preposition", "conjunction",
         "pronoun", "determiner", "interjection", "other"]
THEMES = ["general", "academic", "technical", "science", "health", "environment", "politics", "law", "business", "society",
          "people and feelings", "arts and literature", "philosophy and religion", "history", "everyday life"]
MAX_THEMES = 3

ALIASES = {
    "n": "noun", "v": "verb", "vb": "verb", "adj": "adjective", "adv": "adverb", "prep": "preposition", "conj": "conjunction", "pron": "pronoun",
    "det": "determiner", "exclamation": "interjection", "phr v": "phrasal verb", "phrasal v": "phrasal verb", "noun phrase": "noun",
    "verb phrase": "phrase", "collocation": "phrase", "expression": "phrase", "fixed expression": "phrase", "idiomatic expression": "idiom",
    "saying": "proverb", "article": "determiner",
}
THEME_ALIASES = {"technology": "technical", "medicine": "health", "medical": "health", "economics": "business", "finance": "business", "legal": "law",
                 "political": "politics", "scientific": "science", "literature": "arts and literature", "arts": "arts and literature",
                 "philosophy": "philosophy and religion", "religion": "philosophy and religion", "emotions": "people and feelings"}


def _plain(text: str) -> str:
    return " ".join(text.casefold().replace(".", " ").replace("&", " and ").split())


def word_type(text: str) -> str:
    """The matching type: "Adj." and "transitive verb" are understood. Empty if none fits."""
    first = _plain(re.split(r"[,;/(\[]| and | or ", text)[0])
    for name in (first, first.rpartition(" ")[2]):
        if (name := ALIASES.get(name, name)) in TYPES:
            return name
    return ""


def themes(names) -> list[str]:
    """The known themes among these, in the order of the list and without repeats."""
    known = {THEME_ALIASES.get(name, name) for name in map(_plain, names)}
    return [theme for theme in THEMES if theme in known][:MAX_THEMES]
