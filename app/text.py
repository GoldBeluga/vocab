"""Matching words in text: spelling checks, inflected forms, gapped sentences."""
import re
import unicodedata

MARK = re.compile(r"\[\[(.+?)\]\]")
BLANK = "_____"
PARTICLES = {"up", "off", "out", "in", "on", "down", "away", "over", "back", "through", "of", "to", "at", "for", "with", "the", "a", "an"}
OWNERS = {"one's": ["my", "your", "his", "her", "its", "our", "their"], "oneself": ["myself", "yourself", "himself", "herself", "itself", "ourselves", "themselves"]}
OWNERS["someone's"] = OWNERS["somebody's"] = OWNERS["one's"]


# "take sb for granted": the gap stands for one to four words.
PLACEHOLDERS = {"someone", "somebody", "something", "sb", "sth"}
_ANYTHING = r"[\w'\u2019-]+(?:\s+[\w'\u2019-]+){0,3}?"
_INVISIBLE = re.compile("[\u00ad\u200b\u2060\ufeff]")  # soft hyphens and the like, copied from web pages


def visible(text: str) -> str:
    return _INVISIBLE.sub("", text)


def answer_key(text: str) -> str:
    """For comparing a typed answer: "sb" and "someone" are the same."""
    same = {"sb": "someone", "somebody": "someone", "sth": "something"}
    return " ".join(same.get(p, p) for p in normalise(text).split(" "))


def _plain(text: str) -> str:
    """Without accents, one character for one, so that positions still fit the original."""
    return "".join(unicodedata.normalize("NFD", c)[0] for c in text)


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", visible(text)).replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(text.split()).casefold().strip(" .,!?;:\"")


def _inflect(word: str) -> set[str]:
    """Regular English endings. Irregular forms come from the word's own list."""
    out = {word, word + "s", word + "ed", word + "ing", word + "ly", word + "'s"}
    if word in PARTICLES:
        return {word}
    if len(word) < 3:
        return out
    if word.endswith("e"):
        out |= {word + "d", word[:-1] + "ing"}
    if word.endswith("ie"):
        out.add(word[:-2] + "ying")
    if word.endswith("c"):
        out |= {word + "ked", word + "king"}
    if word.endswith(("s", "x", "z", "ch", "sh", "o")):
        out.add(word + "es")
    if word.endswith("y") and word[-2] not in "aeiou":
        out |= {word[:-1] + "ies", word[:-1] + "ied", word[:-1] + "ily"}
    if word.endswith("ic"):
        out.add(word + "ally")
    if word.endswith("le"):
        out.add(word[:-1] + "y")
    if re.search(r"(?:[^aeiou]|qu)[aeiou][bdgklmnprt]$", word):
        out |= {word + word[-1] + "ed", word + word[-1] + "ing"}
    return out


def forms_of(term: str, extra=()) -> set[str]:
    """Every form that counts as this word or phrase, normalised."""
    base = normalise(term)
    found = {base} | {normalise(f) for f in extra if normalise(f)}
    parts = base.split(" ")
    # "take umbrage" -> "took umbrage" needs the extra list; "taking umbrage" does not.
    for i in {0, len(parts) - 1}:
        for form in _inflect(parts[i]):
            found.add(" ".join(parts[:i] + [form] + parts[i + 1:]))
    found.discard("")
    for general, specific in OWNERS.items():  # bide one's time -> biding my time
        for form in [f for f in found if general in f.split(" ")]:
            found |= {" ".join(s if p == general else p for p in form.split(" ")) for s in specific}
    return found


def _pattern(forms) -> re.Pattern:
    def words(form):
        parts = form.split(" ")
        return r"\s+".join(_ANYTHING if p in PLACEHOLDERS and (len(parts) > 2 or p in ("sb", "sth") and len(parts) > 1)
                           else re.escape(p).replace("'", "['\u2019]") for p in parts)

    options = "|".join(words(f) for f in sorted(forms, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{options})(?!\w)", re.IGNORECASE)


def _searchable(text: str, term: str) -> str:
    """A word typed without accents also matches the accented spelling: deja vu, déjà vu."""
    return _plain(text) if _plain(normalise(term)) == normalise(term) else text


def _replace(text: str, term: str, extra, change) -> str:
    out, end = [], 0
    for hit in _pattern(forms_of(term, extra)).finditer(_searchable(text, term)):
        out += [text[end:hit.start()], change(text[hit.start():hit.end()])]
        end = hit.end()
    return "".join([*out, text[end:]])


def usable_forms(term: str, forms) -> list[str]:
    """Drop forms that would let other words count: "took" is no form of "take umbrage"."""
    base = normalise(term).split(" ")

    def fits(form):
        parts = normalise(form).split(" ")
        if len(base) == 1:
            return parts[0] not in PARTICLES or parts == base
        return len(parts) >= len(base) and bool(set(parts) & set(base))
    return [f for f in forms if fits(f)]


def find_use(text: str, term: str, extra=()):
    """The first match of the word in the text, or None. Finds split phrases too: put the meeting off."""
    text, forms = _searchable(unicodedata.normalize("NFC", visible(text)), term), forms_of(term, extra)
    if hit := _pattern(forms).search(text):
        return hit
    pairs = [f.split(" ") for f in forms]
    pairs = [p for p in pairs if len(p) == 2 and p[1] in PARTICLES]
    if not pairs:
        return None
    verbs = "|".join(sorted({re.escape(p[0]) for p in pairs}, key=len, reverse=True))
    return re.search(rf"(?<!\w)(?:{verbs})(?:\s+[\w'\u2019-]+){{1,4}}\s+{pairs[0][1]}(?!\w)", text, re.IGNORECASE)


def hide(text: str, term: str, extra=()) -> str:
    """Blank every form of the word, so that a question never shows its own answer."""
    return _replace(unicodedata.normalize("NFC", MARK.sub(r"\1", text)), term, extra, lambda _: BLANK)


def mark(sentence: str, term: str, extra=(), trust: bool = True) -> str:
    """Put [[ ]] round every use of the word. Marks already there are kept only if they are trusted."""
    sentence = unicodedata.normalize("NFC", visible(sentence).strip())
    if MARK.search(sentence):
        if trust:
            return sentence
        sentence = MARK.sub(r"\1", sentence)
    return _replace(sentence, term, extra, lambda hit: f"[[{hit}]]")


def gap_sentence(example: str):
    """(text with a blank, the hidden form), or None if nothing is marked."""
    hit = MARK.search(example)
    return (MARK.sub(BLANK, example), hit.group(1)) if hit else None


def is_close(a: str, b: str) -> bool:
    """One wrong, missing, extra or swapped letter."""
    a, b = normalise(a), normalise(b)
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    return longer[i + 1:] == shorter[i:]
