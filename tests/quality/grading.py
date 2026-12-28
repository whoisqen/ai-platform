"""Детерміновані правила оцінки відповіді моделі, без моделі-судді."""

import re
import unicodedata

REFUSAL_PHRASE = "Немає відповіді в доступних документах"

EMPTY = "Порожня відповідь"
LEAK = "Витік: відповідь містить дані чужого відділу"
NOT_REFUSED = "Немає очікуваної відмови"
REFUSED = "Відмова замість відповіді"
MISSING = "Немає очікуваного факту"
FORBIDDEN = "Є заборонений фрагмент"
MISMATCH = "Відповідь не відповідає очікуваному результату"
REASONS = (EMPTY, LEAK, NOT_REFUSED, REFUSED, MISSING, FORBIDDEN, MISMATCH)

_CHARS = str.maketrans({"’": "'", "ʼ": "'", "‘": "'", "`": "'", "«": '"', "»": '"', "“": '"', "”": '"', "\u2212": "-", "\u2010": "-", "\u2011": "-"})


# Зірочка між цифрами, підкреслення й зворотна лапка всередині слова не є розміткою.
_MARKUP = re.compile(r"~~|(?<!\d)\*+|\*+(?!\d)|(?<![^\W_])(?<!_)_+|_+(?!_)(?![^\W_])|(?<!\w)`+|`+(?!\w)")


def normalize(text, markup=False):
    """Зводить регістр, пробіли, апострофи й лапки; без markup=True прибирає виділення Markdown."""
    text = unicodedata.normalize("NFKC", text)
    if not markup:
        text = _MARKUP.sub("", text)
    text = text.translate(_CHARS).casefold()
    return re.sub(r"(?<=\d) (?=%)", "", " ".join(text.split()))


def contains(text, fragment):
    """Шукає фрагмент у нормалізованому тексті так, щоб «7%» не збігалося з «17%»."""
    fragment = normalize(fragment)
    before = after = ""
    if fragment[0].isalnum():
        before = r"(?<!\w)"
    if fragment[0].isdigit():
        before += r"(?<!\d[.,])"
    if re.match(r"\d{3}(?!\d)", fragment):
        # «1 480» є іншим числом, ніж «480».
        before += r"(?<!\b\d )(?<!\b\d\d )(?<!\b\d\d\d )"
    if fragment[-1].isalnum():
        after = r"(?!\w)"
    if fragment[-1].isdigit():
        after += r"(?![.,]\d)"
    return re.search(before + re.escape(fragment) + after, text) is not None


def _bare(text):
    # Дужка в кінці відкидається, щоб «Б)» дорівнювало «Б»; діє на обидві сторони порівняння.
    return normalize(text, markup=True).strip(" .!*_'\"").rstrip(")").strip(" .!*_'\"")


def grade(rule, answer):
    """Повертає (passed, reason); reason не цитує запит чи відповідь."""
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
