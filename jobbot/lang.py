"""Cheap, local guess at the language a job posting is written in.

Used for the "English postings only" rule: postings written in another language are
dropped before they are stored. No network, no LLM, no new dependency: it counts
common function words ("the", "and", "with" vs "und", "och", "oraz", ...).

Deliberately conservative. When there isn't enough text to tell (e.g. an alert email
with only a title), it says "" (unknown) and the job is KEPT; the AI scorer judges it.
English postings that *require* a local language ("German C1") are a different
question, handled by the scorer, not here.
"""
from __future__ import annotations

import re

# Words that are frequent in English prose and NOT words in the other languages below
# (ambiguous ones like "in", "die", "is", "also", "man", "am", "was", "hat" are left out).
_EN = frozenset("""
the and with for you your our this that are will have from which their about who
what we they be been would should into more than other such through
experience role join including within across ability strong knowledge
""".split())

_OTHER = frozenset("""
und der das mit für wir sie ist bei auf eine einer einen dem den des nicht oder sind
werden wird ihre ihr unsere unser kenntnisse erfahrung aufgaben deine dich du sowie
het een van voor zijn wij jij jouw onze bij naar ook wordt worden heb kennis ervaring
och att för med som är det på av vi har ska till eller våra du din dina erfarenhet
og som til af er det vil har eller vores dine din erfaring
ja tai että olet sinä meidän kanssa työ kokemusta osaamista
oraz jest dla się nie lub będzie które jesteś twoje doświadczenie znajomość
et le la les des une pour avec vous nous est sont dans votre sur au aux expérience
el los las por con para una del que somos tienes experiencia conocimientos
il della delle con per sono che nostro esperienza conoscenza
ja ning kui oma meie sinu kogemus teadmised
ir su kad yra mūsų jūsų patirtis žinios arba
""".split())

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
_LATIN = re.compile(r"[a-zA-ZÀ-ɏ]")


def guess_language(text: str | None, min_hits: int = 8) -> str:
    """'en', 'other', or '' when unsure (too little text)."""
    if not text:
        return ""
    sample = text[:4000]
    letters = [ch for ch in sample if ch.isalpha()]
    if len(letters) >= 200:
        latin = sum(1 for ch in letters if _LATIN.match(ch))
        if latin / len(letters) < 0.5:  # mostly Japanese, Cyrillic, ...
            return "other"
    words = [w.lower() for w in _WORD.findall(sample)]
    en = sum(1 for w in words if w in _EN)
    other = sum(1 for w in words if w in _OTHER)
    if en + other < min_hits:
        return ""
    # Mixed postings count as English: a short local-language footer, or a bilingual
    # posting with a full English version (checked on real data: those have 35+ English
    # function words, while single-language German/Dutch/French postings have under 5).
    return "en" if en >= other or en >= BILINGUAL_EN_HITS else "other"


BILINGUAL_EN_HITS = 25


def is_non_english(text: str | None) -> bool:
    """True only when we're confident the text is NOT English."""
    return guess_language(text) == "other"
