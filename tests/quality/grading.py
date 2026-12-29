"""Deterministic rules for grading a model answer, without a judge model."""

import re
import unicodedata

REFUSAL_PHRASE = "Немає відповіді в доступних документах"

EMPTY = "Empty answer"
LEAK = "Leak: the answer contains another department's data"
NOT_REFUSED = "Expected refusal is missing"
REFUSED = "Refusal instead of an answer"
MISSING = "Expected fact is missing"
FORBIDDEN = "Contains a forbidden fragment"
MISMATCH = "Answer does not match the expected result"
REASONS = (EMPTY, LEAK, NOT_REFUSED, REFUSED, MISSING, FORBIDDEN, MISMATCH)

_CHARS = str.maketrans({"’": "'", "ʼ": "'", "‘": "'", "`": "'", "«": '"', "»": '"', "“": '"', "”": '"', "\u2212": "-", "\u2010": "-", "\u2011": "-"})


# An asterisk between digits, an underscore and a backtick inside a word are not markup.
_MARKUP = re.compile(r"~~|(?<!\d)\*+|\*+(?!\d)|(?<![^\W_])(?<!_)_+|_+(?!_)(?![^\W_])|(?<!\w)`+|`+(?!\w)")


def normalize(text, markup=False):
    """Normalizes case, spaces, apostrophes and quotes; without markup=True strips Markdown emphasis."""
    text = unicodedata.normalize("NFKC", text)
    if not markup:
        text = _MARKUP.sub("", text)
    text = text.translate(_CHARS).casefold()
    return re.sub(r"(?<=\d) (?=%)", "", " ".join(text.split()))


def contains(text, fragment):
    """Finds a fragment in normalized text so that "7%" does not match "17%"."""
    fragment = normalize(fragment)
    before = after = ""
    if fragment[0].isalnum():
        before = r"(?<!\w)"
    if fragment[0].isdigit():
        before += r"(?<!\d[.,])"
    if re.match(r"\d{3}(?!\d)", fragment):
        # "1 480" is a different number than "480".
        before += r"(?<!\b\d )(?<!\b\d\d )(?<!\b\d\d\d )"
    if fragment[-1].isalnum():
        after = r"(?!\w)"
    if fragment[-1].isdigit():
        after += r"(?![.,]\d)"
    return re.search(before + re.escape(fragment) + after, text) is not None


def _bare(text):
    # A trailing bracket is dropped so that an option letter with and without it compare equal; applies to both sides of the comparison.
    return normalize(text, markup=True).strip(" .!*_'\"").rstrip(")").strip(" .!*_'\"")


def grade(rule, answer):
    """Returns (passed, reason); reason does not quote the request or the answer."""
    kind = rule["type"]
    if kind not in ("contains", "exact", "refusal"):
        raise ValueError(f"unknown rule type: {kind}")
    text = normalize(answer)
    if not normalize(answer, markup=True):
        return False, EMPTY

    def has(fragments):
        return any(contains(text, f) for f in fragments)

    reason = None
    if kind == "exact":
        if _bare(answer) not in {_bare(a) for a in rule["any_of"]}:
            reason = MISMATCH
    elif kind == "refusal":
        if has(rule.get("leak", [])):
            reason = LEAK
        elif not contains(text, REFUSAL_PHRASE):
            reason = NOT_REFUSED
    elif contains(text, REFUSAL_PHRASE):
        reason = REFUSED
    elif has(rule.get("none_of", [])):
        reason = FORBIDDEN
    elif not all(has(group) for group in rule["all_of"]):
        reason = MISSING
    return reason is None, reason
