"""Exact and near-duplicate detection (no AI, no network).

A new post is a duplicate when ANY of these holds against a known post:
  * identical normalised text (content hash)
  * character similarity >= seq_threshold
  * content-word overlap (Jaccard) >= jaccard_threshold
  * the first N words are identical (repetitive variations of the same opening)
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable

from scripts import utils

STOPWORDS = set("""a an and are as at be but by for from has have he her his i if in into is it its me my no not of on or
our she so than that the their them then there these they this to up us was we were what when where which who will with
you your do does did can could would should just more most very too""".split())


def _tokens(norm: str) -> set[str]:
    return {t for t in norm.split() if t not in STOPWORDS and len(t) > 1}


def similarity(a: str, b: str) -> tuple[float, float]:
    """(character similarity, word Jaccard) of two bodies."""
    na, nb = utils.normalize_text(a), utils.normalize_text(b)
    if not na or not nb:
        return 0.0, 0.0
    if na == nb:
        return 1.0, 1.0
    ta, tb = _tokens(na), _tokens(nb)
    jac = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    sm = SequenceMatcher(None, na, nb)
    seq = sm.ratio() if sm.quick_ratio() >= 0.5 else 0.0
    return seq, jac


def _opening(body: str, n: int) -> str:
    return " ".join(utils.normalize_text(body).split()[:n])


def find_duplicate(body: str, known: Iterable[dict], rules: dict, ignore_id: str | None = None) -> tuple[dict, str] | None:
    """Return (matching_post, reason) or None. `known` items need a 'text' field."""
    cfg = rules["duplicates"]
    chash = utils.content_hash(body)
    n_open = int(cfg.get("same_opening_words", 5))
    opening = _opening(body, n_open)
    for other in known:
        if ignore_id and other.get("id") == ignore_id:
            continue
        ob = other.get("text", "")
        if not ob:
            continue
        if other.get("content_hash") == chash or utils.content_hash(ob) == chash:
            return other, f"exact duplicate of {other.get('id')}"
        seq, jac = similarity(body, ob)
        if seq >= cfg["seq_threshold"] or jac >= cfg["jaccard_threshold"]:
            return other, f"near-duplicate of {other.get('id')} (similarity {max(seq, jac):.2f})"
        if len(opening.split()) >= n_open and opening == _opening(ob, n_open):
            return other, f"same opening words as {other.get('id')}"
    return None


def is_exact(reason: str) -> bool:
    return reason.startswith("exact duplicate")


def dedupe_batch(items: list[dict], rules: dict) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Remove near-duplicates inside one batch, keeping the first (caller sorts best-first)."""
    kept: list[dict] = []
    dropped: list[tuple[dict, str]] = []
    for item in items:
        hit = find_duplicate(item["text"], kept, rules)
        if hit:
            dropped.append((item, hit[1]))
        else:
            kept.append(item)
    return kept, dropped
