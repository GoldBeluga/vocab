"""Word types and themes: fixed lists, so that the catalogue can be filtered by them. Also the standard for Recognise or Use."""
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


# Quotations and topics are from the 2026 syllabus: https://www.seab.gov.sg/gce-a-level/a-level-syllabuses-examined-for-school-candidates-2026/
PURPOSE_STANDARD = (
    'Judge by the standard of the Singapore-Cambridge GCE A-Level H1 General Paper (syllabus 8881), which asks candidates to "use and demonstrate '
    'understanding of a range of vocabulary". Answer "use" if a candidate aiming for the top language band ("sophisticated and wide in range, with '
    'nuanced and convincing language", used appropriately) should be able to write it accurately from memory in a formal discursive essay on society and culture, economics, '
    'politics, the arts and humanities, science and technology or the environment: it is precise, in a suitable register, and useful across many '
    'questions. Answer "recognise" if understanding it in a reading passage is enough: it is rare, literary, dated, informal, narrowly technical, or '
    'a plainer word would serve an essay as well. If in doubt, answer "recognise", because only a few words can be taken to full mastery.'
)


def purpose(text: str) -> str:
    """'use', 'recognise' or, if it is neither, ''."""
    word = _plain(text)
    return "use" if word in ("use", "internalise", "internalize") else "recognise" if word in ("recognise", "recognize") else ""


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
