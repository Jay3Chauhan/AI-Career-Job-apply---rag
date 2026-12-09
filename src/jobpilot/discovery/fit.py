"""Job-description fit: years of experience asked for, and how close the stack is to AI / Python.

Both read only the posting text, so they work for every board. They never invent a requirement:
when the description says nothing, the job is neither boosted nor dropped.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_NUM = r"(\d{1,2}(?:\.\d)?|" + "|".join(_WORDS) + r")"
_YRS = r"(?:years?|yrs?)"
_MENTION_RE = re.compile(
    rf"(?:(?P<lo>{_NUM})\s*(?:-|–|—|to)\s*(?P<hi>{_NUM})\s*\+?\s*{_YRS}"
    rf"|(?:minimum(?: of)?|at least|min\.?)\s*(?P<min>{_NUM})\s*\+?\s*{_YRS}"
    rf"|(?P<plus>{_NUM})\s*(?:\+|plus|or more)\s*{_YRS}"
    rf"|(?P<plus2>{_NUM})\s*{_YRS}\s*(?:\+|plus|or more)"
    rf"|(?:\+|plus)\s*(?P<pre>{_NUM})\s*{_YRS}"
    rf"|(?P<plain>{_NUM})\s*{_YRS})",
    re.I,
)
_EXPERIENCE_CTX_RE = re.compile(
    r"experien|\bexp\b|hands[- ]on|track record|working (with|on|in)|professional|industry|"
    r"in (the )?(software|it|tech|industry|field|role|development|engineering)|of (relevant|related|proven|building|developing)",
    re.I,
)
# Only the words right next to the number: "Bachelor's degree and 5+ years of experience" is still a requirement.
_NOT_AFTER_RE = re.compile(
    r"^\s*\)?\s*(old|of age|warranty|history|ago|contract|tenure|vesting|guarantee|anniversar\w*|degree|course|"
    r"of (history|legacy|existence|operations?|innovation|excellence|service|trust|growth|leadership in)|"
    r"program(me)?|(full[- ]time )?(bachelor|b\.?tech|undergraduate)\w*)\b",
    re.I,
)
_NOT_BEFORE_RE = re.compile(
    r"(within|founded|age of|history of|(over|in|for|during) the (last|past|next)|(degree|course|program(me)?)\s*\(?)"
    r"\s*(about|nearly|over|more than|almost)?\s*$",
    re.I,
)
_PREFERRED_RE = re.compile(r"prefer|nice[- ]to[- ]have|good[- ]to[- ]have|bonus|desirable|ideally|a plus|is a plus|added advantage", re.I)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;•\n])\s+|\n")


_BLOCK_TAG_RE = re.compile(r"<\s*(br|/?li|/?p|/?ul|/?ol|/?h\d|/?div|/?tr)\b[^>]*>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def plain_text(description: str) -> str:
    """Board descriptions are often (double-)escaped HTML; list items must stay separate lines."""
    text = description or ""
    for _ in range(2):
        if "&lt;" in text or "&amp;" in text:
            text = html.unescape(text)
    text = _BLOCK_TAG_RE.sub("\n", text)
    return html.unescape(_TAG_RE.sub(" ", text))


def _num(text: str | None) -> float | None:
    if not text:
        return None
    t = text.lower()
    return float(_WORDS[t]) if t in _WORDS else float(t)


@dataclass
class YearsAsked:
    low: float | None = None  # minimum years the posting asks for
    high: float | None = None  # upper end of a range ("1-3 years" -> 3), None for "3+"
    text: str = ""


def years_required(description: str) -> YearsAsked:
    """Smallest bar the posting sets as a requirement (nice-to-have lines ignored)."""
    text = re.sub(r"[ \t]+", " ", plain_text(description))
    required: list[tuple[float, float | None, str]] = []
    preferred: list[tuple[float, float | None, str]] = []
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        if not re.search(_YRS, sentence, re.I):
            continue
        for m in _MENTION_RE.finditer(sentence):
            after = sentence[m.end(): m.end() + 70]
            before = sentence[max(0, m.start() - 45): m.start()]
            if _NOT_AFTER_RE.search(after) or _NOT_BEFORE_RE.search(before):
                continue
            # "N years" alone is ambiguous; "N+ years", "N-M years", "minimum N years" are requirements.
            if m.group("plain") and not _EXPERIENCE_CTX_RE.search(before + " " + after):
                continue
            if m.group("lo"):
                lo, hi = _num(m.group("lo")), _num(m.group("hi"))
            else:
                lo = _num(m.group("min") or m.group("plus") or m.group("plus2") or m.group("pre") or m.group("plain"))
                hi = None
            if lo is None or lo > 20 or (hi is not None and (hi < lo or hi > 25)):
                continue
            item = (lo, hi, m.group(0).strip())
            (preferred if _PREFERRED_RE.search(sentence) else required).append(item)
    mentions = required or preferred
    if not mentions:
        return YearsAsked()
    # "5+ years overall, 2+ with LLMs" -> the overall bar (5) is what decides.
    lo, hi, raw = max(mentions, key=lambda x: x[0])
    return YearsAsked(lo, hi, raw)


def experience_fit(description: str, my_years: float, stretch: float = 1.0) -> tuple[float, str, str]:
    """(score factor, note, skip_reason). Factor 1.0 = fits; skip_reason set = do not apply."""
    asked = years_required(description)
    if asked.low is None or my_years <= 0:
        return 1.0, "", ""
    span = f"{asked.low:g}-{asked.high:g} yrs" if asked.high is not None else f"{asked.low:g}+ yrs"
    if asked.low > my_years + stretch:
        return 0.0, f"asks {span}", f"needs {span} (you have {my_years:g})"
    if asked.high is not None and asked.high < my_years - 1:
        return 0.0, f"asks {span}", f"junior role ({span}; you have {my_years:g})"
    if asked.low > my_years:
        return 0.9, f"asks {span} (stretch)", ""
    if asked.high is not None and asked.high < my_years:
        return 0.95, f"asks {span}", ""
    return 1.0, f"asks {span} ✓", ""


# ---------------------------------------------------------------- stack

AI_RE = re.compile(
    r"(?<![a-z])(ai|genai|gen ai|generative|llms?|large language models?|rag|retrieval[- ]augmented|langchain|"
    r"llama ?index|langgraph|agentic|ai agents?|multi-agent|nlp|natural language|machine learning|\bml\b|"
    r"deep learning|pytorch|tensorflow|hugging ?face|transformers|openai|prompt engineering|vector (db|database|search|store)|"
    r"embeddings?|mlops|llmops|fine[- ]tun\w*|computer vision)(?![a-z])",
    re.I,
)
PY_RE = re.compile(r"(?<![a-z])(python|fastapi|django|flask|pydantic|celery|asyncio|pandas|numpy|pyspark)(?![a-z])", re.I)
FASTAPI_RE = re.compile(r"\b(fastapi|django|flask)\b", re.I)
OTHER_STACK_TITLE_RE = re.compile(
    r"(?<![a-z])(java|j2ee|spring( boot)?|\.net|dotnet|c#|c\+\+|golang|android|ios|swift|kotlin|flutter|"
    r"react native|front[- ]?end|ui developer|angular|vue(\.?js)?|react(\.?js)? (developer|engineer)|node\.?js|"
    r"php|ruby|rails|scala|rust|embedded|firmware|salesforce|mainframe|cobol|abap|power ?bi|tableau|unity|"
    r"servicenow|workday (developer|consultant)|oracle (apps|ebs)|pega|guidewire)(?![a-z])",
    re.I,
)
_OTHER_DESC_RE = {
    "Java": re.compile(r"\b(java|spring boot|spring|j2ee|hibernate)\b", re.I),
    "Go": re.compile(r"\b(golang|go language|written in go)\b", re.I),
    "C#/.NET": re.compile(r"(\.net\b|\bc#|asp\.net|dotnet)", re.I),
    "C++": re.compile(r"c\+\+", re.I),
    "JavaScript/Node": re.compile(r"\b(node\.?js|typescript|react|angular)\b", re.I),
}


def stack_fit(title: str, description: str) -> tuple[float, str, str]:
    """(0..1 score, note, skip_reason) for an AI / GenAI / Python / FastAPI profile."""
    t = title or ""
    d = plain_text(description)
    ai_title = bool(AI_RE.search(t))
    py_title = bool(PY_RE.search(t))
    other = OTHER_STACK_TITLE_RE.search(t)
    if other and not (ai_title or py_title):
        return 0.0, "", f"other stack in title ({other.group(0)})"
    py_hits = len(PY_RE.findall(d))
    ai_terms = {m.group(0).lower() for m in AI_RE.finditer(d)}
    framework = bool(FASTAPI_RE.search(d))
    if ai_title:
        note = "AI role" + (" + Python" if py_hits or py_title else "")
        return (1.0 if (py_hits or py_title or not d) else 0.85), note, ""
    if py_title:
        return 0.95, "Python role" + (" + AI" if ai_terms else ""), ""
    if not d.strip():
        return 0.55, "no description", ""
    if not py_hits:
        counts = {name: len(rx.findall(d)) for name, rx in _OTHER_DESC_RE.items()}
        main, n = max(counts.items(), key=lambda kv: kv[1])
        if n >= 3:
            return 0.0, "", f"{main} role (no Python in the description)"
        return 0.35, "no Python mentioned", ""
    score = 0.55 + 0.15 * min(py_hits, 3) / 3 + 0.2 * min(len(ai_terms), 4) / 4 + (0.1 if framework else 0.0)
    bits = ["Python"] + (["FastAPI/Django/Flask"] if framework else []) + (["AI"] if ai_terms else [])
    return min(1.0, score), " + ".join(bits), ""
