"""Rule-based quality checks and 0-100 quality score (no AI, no network).

evaluate(post_dict, rules, categories) -> Verdict
  * hard failures (reasons) make the post unusable
  * score ranks usable posts (opening, concision, specificity, rhythm, originality, hashtags)
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from scripts import utils

URL_RE = re.compile(r"(https?://|www\.|\b[\w-]+\.(com|net|org|io|co|in|ai)\b)", re.IGNORECASE)
VALID_TAG_RE = re.compile(r"^#[A-Za-z][A-Za-z0-9_]{1,29}$")
HASHTAG_RE = re.compile(r"(?<!\w)#\w+")
MISLEADING_RE = [
    re.compile(r"\d+(\.\d+)?\s?%"),
    re.compile(r"\b\d[\d,]*\s+(percent|million|billion|thousand)\b", re.IGNORECASE),
    re.compile(r"\b(studies|research|scientists|experts|science|statistics|surveys|data)\s+"
               r"(show|shows|prove|proves|say|says|found|suggest|suggests|confirm|confirms)\b", re.IGNORECASE),
    re.compile(r"\b(scientifically|clinically|proven to|cures?|overnight (success|millionaire))\b", re.IGNORECASE),
]
FAKE_QUOTE_RE = [
    re.compile(r"(?m)^\s*[\u2014\u2013-]{1,2}\s*[A-Z][\w.' ]{2,40}$"),
    re.compile(r"\b(once said|famously said|famously wrote|as [A-Z][a-z]+ (said|wrote|put it)|according to [A-Z][a-z]+)\b"),
    re.compile(r"\b[A-Z][a-z]+ [A-Z][a-z]+ (said|says|wrote|once)\b"),
]


@dataclass
class Verdict:
    ok: bool
    score: int
    reasons: list[str] = field(default_factory=list)
    breakdown: dict[str, int] = field(default_factory=dict)


# --------------------------------------------------------------------------- helpers
def tweet_length(text: str) -> int:
    """Approximate X weighted length: most characters count 1, CJK/emoji count 2."""
    def w(ch: str) -> int:
        cp = ord(ch)
        return 1 if (cp <= 4351 or 8192 <= cp <= 8205 or 8208 <= cp <= 8223 or 8242 <= cp <= 8247) else 2
    return sum(w(c) for c in unicodedata.normalize("NFC", text))


def _emoji_count(text: str) -> int:
    return sum(1 for c in text if ord(c) >= 0x1F300 or 0x2600 <= ord(c) <= 0x27BF)


def _sentences(body: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", body) if s.strip()]


def _has_named_person(body: str) -> bool:
    for sentence in re.split(r"[.!?\n]+", body):
        words = re.findall(r"[A-Za-z']+", sentence)
        for prev, cur in zip(words[1:], words[2:]):
            if prev[0].isupper() and cur[0].isupper() and len(prev) > 1 and len(cur) > 1:
                return True
    return False


def guess_style(body: str) -> str:
    low = body.lower().strip()
    lines = [x for x in body.splitlines() if x.strip()]
    if lines and (low.endswith("?") or "?" in lines[-1]):
        return "question"
    if re.match(r"^(today|tonight|this week|challenge|try this|for the next)", low):
        return "daily_challenge"
    if re.match(r"^(unpopular|stop |you don'?t need|nobody|most people|the problem)", low) or " not " in low and " but " in low:
        return "contrarian"
    if re.search(r"\b(lesson|rule|step|first|second|here is how)\b", low) and len(body) > 150:
        return "mini_lesson"
    if len(lines) >= 2:
        return "two_liner"
    if len(body) <= 100:
        return "short_thought"
    return "life_lesson"


# --------------------------------------------------------------------------- core
def evaluate(post: dict, rules: dict, categories: dict) -> Verdict:
    """`post` needs: text (body only), hashtags (list), category."""
    lim = rules["limits"]
    body = (post.get("text") or "").strip()
    tags = list(post.get("hashtags") or [])
    reasons: list[str] = []
    if not body:
        return Verdict(False, 0, ["empty content"])
    full = utils.compose_text(body, tags)
    low = body.lower()
    norm = utils.normalize_text(body)

    # ---- hard rules
    length = tweet_length(full)
    if length > lim["max_chars"]:
        reasons.append(f"too long ({length}/{lim['max_chars']} characters incl. hashtags)")
    if len(body) < lim["min_body_chars"]:
        reasons.append(f"too short ({len(body)} characters)")
    if len(body) > lim["max_body_chars"]:
        reasons.append(f"body too long ({len(body)} characters)")
    if "#" in body:
        reasons.append("hashtags must be listed separately, not inside the sentence")
    if "@" in full or URL_RE.search(full):
        reasons.append("contains a link or @mention")
    if body.count("!") > lim["max_exclamations"]:
        reasons.append("too many exclamation marks")
    if _emoji_count(full) > lim["max_emojis"]:
        reasons.append("too many emojis")
    letters = [c for c in body if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > lim["max_caps_ratio"]:
        reasons.append("too many capital letters")
    if re.search(r"(.)\1{4,}", body):
        reasons.append("repeated characters")
    cat = categories.get(post.get("category"))
    if cat is None and post.get("category"):
        reasons.append(f"unknown category {post.get('category')!r}")
    elif cat is None:
        reasons.append("category missing")

    # hashtags: 0..max, valid, not banned, relevant
    if len(tags) > lim["max_hashtags"]:
        reasons.append(f"{len(tags)} hashtags (max {lim['max_hashtags']})")
    lowered = [t.lower() for t in tags]
    if len(set(lowered)) != len(lowered):
        reasons.append("duplicate hashtags")
    banned = {t.lower() for t in rules.get("banned_hashtags", [])}
    allowed = {t.lower() for t in (cat or {}).get("hashtags", [])} | \
              {t.lower() for t in post.get("_generic_hashtags", [])}
    for t in tags:
        if not VALID_TAG_RE.match(t):
            reasons.append(f"invalid hashtag {t}")
        elif t.lower() in banned:
            reasons.append(f"banned hashtag {t}")
        elif allowed and t.lower() not in allowed:
            reasons.append(f"hashtag not in allowed list for this category: {t}")

    for phrase in rules.get("spam_phrases", []):
        if re.search(r"\b" + re.escape(phrase) + r"\b", low):
            reasons.append(f"spam-like phrase: {phrase!r}")
            break
    for rx in MISLEADING_RE:
        if rx.search(body):
            reasons.append("statistic or factual/health/finance claim (not allowed)")
            break
    if re.search(r"[\"\u201c\u201d][^\"\u201c\u201d]{20,}[\"\u201c\u201d]", body):
        reasons.append("contains quoted text (possible fake or copied quote)")
    for rx in FAKE_QUOTE_RE:
        if rx.search(body):
            reasons.append("attributes words to a named person")
            break
    if _has_named_person(body):
        reasons.append("mentions what looks like a real person's name")
    for frag in rules.get("famous_quote_fragments", []):
        if utils.normalize_text(frag) in norm:
            reasons.append(f"resembles a famous quote ({frag!r})")
            break
    for opening in rules.get("cliche_openings", []):
        if low.startswith(opening):
            reasons.append(f"cliche opening ({opening!r})")
            break
    cliche_hits = sum(1 for ph in rules.get("cliche_phrases", []) if ph in low)
    if cliche_hits >= 3:
        reasons.append("too many overused phrases")

    # ---- score
    sentences = _sentences(body)
    first = re.split(r"(?<=[.!?:])\s|\n", body, maxsplit=1)[0]
    first_words = len(first.split())
    opening = 20 if first_words <= 12 else 14 if first_words <= 16 else 8
    if any(low.startswith(w) for w in rules.get("weak_openings", [])):
        opening = max(0, opening - 10)
    n = len(body)
    concision = 15 if 60 <= n <= 220 else 10 if 40 <= n <= 250 else 4
    words = set(re.findall(r"[a-z']+", low))
    concrete = len(words & set(rules.get("concrete_words", [])))
    acts = len(words & set(rules.get("action_words", [])))
    specificity = (20 if concrete >= 2 else 12 if concrete == 1 else 6)
    if acts == 0:
        specificity = max(0, specificity - 4)
    rhythm = 15 if (len(sentences) >= 2 or "?" in body or (" not " in low and " but " in low)) else 9
    originality = max(0, 20 - 7 * cliche_hits)
    if len(sentences) >= 2:  # repeated sentence openings inside the post
        starts = [" ".join(s.lower().split()[:2]) for s in sentences]
        originality = max(0, originality - 5 * (len(starts) - len(set(starts))))
    hashtag_score = 10 if len(tags) <= 2 else 6
    breakdown = {"opening": opening, "concision": concision, "specificity": specificity,
                 "rhythm": rhythm, "originality": originality, "hashtags": hashtag_score}
    score = sum(breakdown.values())
    if score < rules.get("min_quality_score", 60):
        reasons.append(f"quality score {score} below minimum {rules.get('min_quality_score', 60)}")
    return Verdict(ok=not reasons, score=score, reasons=reasons, breakdown=breakdown)
