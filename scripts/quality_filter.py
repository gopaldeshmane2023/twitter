"""Quality, duplicate, safety and copyright checks for candidate posts.

A post is a dict with at least: text, body, hashtags, category.
`evaluate()` returns a Verdict; `filter_and_rank()` filters a batch and sorts by score.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable

from scripts import utils

DEFAULTS: dict[str, Any] = {
    "min_score": 65, "max_chars": 280, "min_body_chars": 40, "max_body_chars": 240,
    "min_hashtags": 2, "max_hashtags": 4, "seq_threshold": 0.75, "jaccard_threshold": 0.55,
    "shingle_size": 8, "max_exclamations": 2, "max_emojis": 1,
}

HASHTAG_RE = re.compile(r"(?<!\w)#(\w+)", re.UNICODE)
VALID_TAG_RE = re.compile(r"^#[A-Za-z][A-Za-z0-9_]{1,29}$")
URL_RE = re.compile(r"(https?://|www\.|\b\w+\.(com|net|org|io|co|in)\b)", re.IGNORECASE)

STOPWORDS = set("""a an and are as at be but by for from has have he her his i if in into is it its me my no not of on or
our she so than that the their them then there these they this to up us was we were what when where which who will with
you your yours do does did can could would should just more most very than too""".split())

SPAM_RE = re.compile(
    r"\b(follow (me|back|for)|f4f|like (and|&) (rt|retweet|share)|retweet if|rt if|giveaway|click (the )?(link|here)|"
    r"dm me|link in bio|buy now|limited time|guaranteed|get rich quick|passive income|crypto|bitcoin|nft|forex|"
    r"casino|betting|sign up|subscribe|promo code|100% (success|guaranteed))\b", re.IGNORECASE)
MISLEADING_RE = [
    re.compile(r"\d+(\.\d+)?\s?%"),
    re.compile(r"\b\d[\d,]*\s+(percent|million|billion|thousand|times)\b", re.IGNORECASE),
    re.compile(r"\b(studies|research|scientists|experts|science|statistics|surveys|data)\s+"
               r"(show|shows|prove|proves|say|says|found|suggest|suggests|confirm|confirms)\b", re.IGNORECASE),
    re.compile(r"\b(scientifically|clinically|proven to|cure[sd]?|overnight (success|millionaire))\b", re.IGNORECASE),
]
FAKE_QUOTE_RE = [
    re.compile(r"(?m)^\s*[\u2014\u2013-]{1,2}\s*[A-Z][\w.' ]{2,40}$"),
    re.compile(r"\b(once said|famously said|famously wrote|as [A-Z][a-z]+ (said|wrote|put it)|according to [A-Z][a-z]+)\b"),
    re.compile(r"\b[A-Z][a-z]+ [A-Z][a-z]+ (said|says|wrote|once)\b"),
]
CLICHE_STARTS = ("in a world", "in today's", "remember,", "remember that", "here's", "here is", "let's", "lets ",
                 "embrace", "unlock", "imagine", "as we ", "welcome", "ready to", "are you ready", "picture this",
                 "life is a journey", "success is a journey")
CLICHE_WORDS = ("delve", "tapestry", "unleash", "game-changer", "game changer", "in conclusion", "buckle up",
                "dive into", "ever-evolving", "testament to", "navigate the", "rise and grind", "hustle culture")


@dataclass
class Verdict:
    ok: bool
    score: float
    reasons: list[str] = field(default_factory=list)
    novelty: float = 1.0
    length: int = 0

    def as_dict(self) -> dict:
        return {"ok": self.ok, "score": round(self.score, 1), "reasons": self.reasons,
                "novelty": round(self.novelty, 3), "length": self.length}


# --------------------------------------------------------------------------- helpers
def _char_weight(ch: str) -> int:
    cp = ord(ch)
    return 1 if (cp <= 4351 or 8192 <= cp <= 8205 or 8208 <= cp <= 8223 or 8242 <= cp <= 8247) else 2


def tweet_length(text: str) -> int:
    """Approximation of X's weighted length (most characters 1, CJK/emoji 2)."""
    return sum(_char_weight(c) for c in unicodedata.normalize("NFC", text))


def count_emojis(text: str) -> int:
    return sum(1 for c in text if ord(c) >= 0x1F300 or 0x2600 <= ord(c) <= 0x27BF)


def strip_hashtags(text: str) -> str:
    return re.sub(r"\s+", " ", HASHTAG_RE.sub("", text)).strip()


def body_of(entry: dict) -> str:
    return (entry.get("body") or strip_hashtags(entry.get("text", ""))).strip()


def content_tokens(text: str) -> list[str]:
    return [t for t in utils.normalize_text(text).split() if t not in STOPWORDS and len(t) > 1]


def similarity(a: str, b: str) -> tuple[float, float]:
    """Return (sequence_ratio, jaccard) between two post bodies."""
    na, nb = utils.normalize_text(a), utils.normalize_text(b)
    if not na or not nb:
        return 0.0, 0.0
    if na == nb:
        return 1.0, 1.0
    ta, tb = set(content_tokens(na)), set(content_tokens(nb))
    jac = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    sm = SequenceMatcher(None, na, nb)
    seq = sm.ratio() if sm.quick_ratio() >= 0.5 else 0.0
    return seq, jac


def _is_similar(seq: float, jac: float, s: dict) -> bool:
    return seq >= s["seq_threshold"] or jac >= s["jaccard_threshold"]


def _shingles(text: str, n: int) -> set[str]:
    words = utils.normalize_text(text).split()
    return {" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def _allowed_hashtags(post: dict, cat_cfg: dict) -> set[str]:
    cat = (cat_cfg.get("categories") or {}).get(post.get("category"), {})
    return {t.lower() for t in (cat.get("hashtags") or []) + (cat_cfg.get("generic_hashtags") or [])}


def _sentences(body: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", body) if s.strip()]


def _has_named_person(body: str) -> bool:
    for sentence in re.split(r"[.!?\n]+", body):
        words = re.findall(r"[A-Za-z']+", sentence)
        for prev, cur in zip(words[1:], words[2:]):
            if prev[0].isupper() and cur[0].isupper() and len(prev) > 1 and len(cur) > 1:
                return True
    return False


# --------------------------------------------------------------------------- core
def evaluate(post: dict, *, history: Iterable[dict] = (), queue: Iterable[dict] = (), ideas: Iterable[dict] = (),
             cat_cfg: dict | None = None, settings: dict | None = None) -> Verdict:
    s = {**DEFAULTS, **(settings or {})}
    cat_cfg = cat_cfg or {}
    reasons: list[str] = []
    text = (post.get("text") or "").strip()
    body = body_of(post)

    if not text or not body:
        return Verdict(False, 0.0, ["empty content"])

    # ---- length / structure
    length = tweet_length(text)
    if length > s["max_chars"]:
        reasons.append(f"too long ({length}>{s['max_chars']} weighted chars)")
    if len(body) < s["min_body_chars"]:
        reasons.append(f"body too short ({len(body)} chars)")
    if len(body) > s["max_body_chars"]:
        reasons.append(f"body too long ({len(body)} chars)")
    if "#" in body:
        reasons.append("hashtags must appear only after the body text")
    if "@" in text or URL_RE.search(text):
        reasons.append("contains mention or link")
    if text.count("!") > s["max_exclamations"]:
        reasons.append("too many exclamation marks")
    if count_emojis(text) > s["max_emojis"]:
        reasons.append("too many emojis")
    letters = [c for c in body if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.35:
        reasons.append("excessive capitals")
    if re.search(r"(.)\1{4,}", body):
        reasons.append("repeated characters")

    # ---- hashtags
    tags = HASHTAG_RE.findall(text)
    tags = ["#" + t for t in tags]
    cat = (cat_cfg.get("categories") or {}).get(post.get("category"))
    if cat_cfg and (cat is None or not cat.get("enabled", True)):
        reasons.append(f"unknown or disabled category {post.get('category')!r}")
    if not (s["min_hashtags"] <= len(tags) <= s["max_hashtags"]):
        reasons.append(f"hashtag count {len(tags)} outside {s['min_hashtags']}-{s['max_hashtags']}")
    lowered = [t.lower() for t in tags]
    if len(set(lowered)) != len(lowered):
        reasons.append("duplicate hashtags")
    banned = {t.lower() for t in (cat_cfg.get("banned_hashtags") or [])}
    allowed = _allowed_hashtags(post, cat_cfg) if cat_cfg else set()
    for t in tags:
        if not VALID_TAG_RE.match(t):
            reasons.append(f"invalid hashtag format {t}")
        elif t.lower() in banned:
            reasons.append(f"banned hashtag {t}")
        elif allowed and t.lower() not in allowed:
            reasons.append(f"hashtag not relevant/allowed for category: {t}")
    hashtags_ok = not any("hashtag" in r for r in reasons)

    # ---- spam / misleading / fake attribution / clichés
    if SPAM_RE.search(text):
        reasons.append("spam-like phrase")
    for rx in MISLEADING_RE:
        if rx.search(body):
            reasons.append("statistic or factual claim (not allowed)")
            break
    if re.search(r"[\"\u201c\u201d][^\"\u201c\u201d]{20,}[\"\u201c\u201d]", body):
        reasons.append("contains quoted text (possible fake or copied quote)")
    for rx in FAKE_QUOTE_RE:
        if rx.search(body):
            reasons.append("quote attribution to a named person")
            break
    if _has_named_person(body):
        reasons.append("possible reference to a named real person")
    low = body.lower()
    if low.startswith(CLICHE_STARTS):
        reasons.append("generic AI-style opening")
    cliche_hits = sum(1 for w in CLICHE_WORDS if w in low)
    if cliche_hits >= 2:
        reasons.append("overused AI-style phrases")

    # ---- duplicates (history + queue)
    max_sim = 0.0
    own_id = post.get("id")
    for other in list(history) + [q for q in queue if q.get("id") != own_id]:
        ob = body_of(other)
        if not ob:
            continue
        seq, jac = similarity(body, ob)
        max_sim = max(max_sim, seq, jac)
        if seq == 1.0:
            reasons.append("exact duplicate of earlier post")
            break
        if _is_similar(seq, jac, s):
            reasons.append(f"substantially similar to earlier post (seq={seq:.2f}, jac={jac:.2f})")
            break

    # ---- copyright / attribution: never copy source text
    n = int(s["shingle_size"])
    my_shingles = _shingles(body, n)
    my_tokens = set(content_tokens(body))
    for idea in ideas:
        it = idea.get("text", "")
        if my_shingles and my_shingles & _shingles(it, n):
            reasons.append(f"copies wording from source {idea.get('source_id')}")
            break
        itokens = set(content_tokens(it))
        if my_tokens and itokens and len(my_tokens & itokens) / len(my_tokens | itokens) > 0.5 \
                and similarity(body, it)[0] >= 0.6:
            reasons.append(f"too close to source text from {idea.get('source_id')}")
            break

    # ---- scoring
    repeats = sum(1 for tok in set(content_tokens(body)) if content_tokens(body).count(tok) >= 3)
    sents = _sentences(body)
    starts = [" ".join(x.lower().split()[:3]) for x in sents]
    repeats += len(starts) - len(set(starts))
    score = 0.0
    n_body = len(body)
    score += 20 if 80 <= n_body <= 220 else 12 if 40 <= n_body <= 240 else 4
    score += 15 if len(sents) >= 2 else 8
    score += 15 if hashtags_ok and tags else 0
    score += 30 * min(1.0, max(0.0, (1 - max_sim) / 0.7))
    score += max(0.0, 20 - 6 * cliche_hits - 5 * repeats)

    if score < s["min_score"]:
        reasons.append(f"quality score {score:.0f} below minimum {s['min_score']}")
    return Verdict(ok=not reasons, score=score, reasons=reasons, novelty=1 - max_sim, length=length)


def filter_and_rank(candidates: list[dict], *, history: Iterable[dict], queue: Iterable[dict],
                    ideas: Iterable[dict], cat_cfg: dict, settings: dict | None = None) -> tuple[list[dict], list[dict]]:
    """Evaluate a batch. Returns (accepted sorted best-first, rejected). Each post gets a `quality` dict."""
    s = {**DEFAULTS, **(settings or {})}
    history, queue, ideas = list(history), list(queue), list(ideas)
    accepted: list[dict] = []
    rejected: list[dict] = []
    for post in candidates:
        v = evaluate(post, history=history, queue=queue, ideas=ideas, cat_cfg=cat_cfg, settings=s)
        post["quality"] = v.as_dict()
        post["score"] = round(v.score, 1)
        (accepted if v.ok else rejected).append(post)
    accepted.sort(key=lambda p: p["score"], reverse=True)
    kept: list[dict] = []
    for post in accepted:
        clash = next((k for k in kept if _is_similar(*similarity(body_of(post), body_of(k)), s)), None)
        if clash:
            post["quality"]["ok"] = False
            post["quality"]["reasons"].append("similar to a better candidate in the same batch")
            rejected.append(post)
        else:
            kept.append(post)
    return kept, rejected
