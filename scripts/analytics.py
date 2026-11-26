"""Collect post metrics (where the X API access level allows) and write reports/daily_report.md.

Metrics that the API does not return are shown as "not available" - never invented.
Usage: python -m scripts.analytics
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

import requests
from requests_oauthlib import OAuth1

from scripts import publish_x, utils

log = utils.get_logger("analytics")

TWEETS_LOOKUP = "https://api.x.com/2/tweets"
LOOKBACK_DAYS = 14
NA = "n/a"


def _fetch_metrics(tweet_ids: list[str], auth: OAuth1, api_errors: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(tweet_ids), 100):
        batch = tweet_ids[i:i + 100]
        try:
            resp = requests.get(TWEETS_LOOKUP, auth=auth, timeout=(10, 30), headers={"User-Agent": utils.user_agent()},
                                params={"ids": ",".join(batch), "tweet.fields": "public_metrics,created_at"})
        except requests.RequestException as exc:
            api_errors.append(f"metrics lookup network error: {type(exc).__name__}")
            break
        if resp.status_code != 200:
            api_errors.append(f"metrics lookup HTTP {resp.status_code}: {publish_x._error_text(resp)}")
            break
        for item in resp.json().get("data", []) or []:
            pm = item.get("public_metrics") or {}
            impressions = pm.get("impression_count")
            likes, reposts = pm.get("like_count"), pm.get("retweet_count")
            replies, quotes = pm.get("reply_count"), pm.get("quote_count")
            interactions = sum(v for v in (likes, reposts, replies, quotes) if isinstance(v, int))
            rate = round(interactions / impressions, 4) if isinstance(impressions, int) and impressions > 0 else None
            out[item["id"]] = {"collected_at": utils.iso(utils.utcnow()), "impressions": impressions, "likes": likes,
                               "reposts": reposts, "replies": replies, "quotes": quotes,
                               "interactions": interactions, "engagement_rate": rate}
    return out


def _fetch_followers(auth: OAuth1, api_errors: list[str]) -> int | None:
    try:
        resp = requests.get(publish_x.ME_URL, auth=auth, timeout=(10, 30), headers={"User-Agent": utils.user_agent()},
                            params={"user.fields": "public_metrics"})
    except requests.RequestException as exc:
        api_errors.append(f"followers lookup network error: {type(exc).__name__}")
        return None
    if resp.status_code != 200:
        api_errors.append(f"followers lookup HTTP {resp.status_code}: {publish_x._error_text(resp)}")
        return None
    return (resp.json().get("data", {}).get("public_metrics") or {}).get("followers_count")


def _score(m: dict | None) -> float:
    """Ranking value: engagement rate when impressions exist, else raw interactions."""
    if not m:
        return -1.0
    if m.get("engagement_rate") is not None:
        return m["engagement_rate"]
    return float(m.get("interactions") or 0) / 1000.0  # raw counts ranked below any true rate scale


def _fmt(v: Any, pct: bool = False) -> str:
    if v is None:
        return NA
    return f"{v * 100:.2f}%" if pct else str(v)


def build_report(history: dict, store: dict, api_errors: list[str], now) -> str:
    today = utils.to_ist(now).date()
    posts = [p for p in history.get("posts", []) if p.get("status") == "published"]
    attempts = history.get("attempts", [])
    metrics = store.get("metrics", {})

    def day(ts: str):
        return utils.to_ist(utils.parse_iso(ts)).date()

    todays = [p for p in posts if p.get("published_at") and day(p["published_at"]) == today]
    todays_att = [a for a in attempts if a.get("at") and day(a["at"]) == today]
    failed = [a for a in todays_att if a["outcome"] in ("failed", "uncertain")]
    skipped = [a for a in todays_att if a["outcome"] == "skipped"]
    window_start = now - timedelta(days=LOOKBACK_DAYS)
    recent = [p for p in posts if p.get("published_at") and utils.parse_iso(p["published_at"]) >= window_start]
    measured = [p for p in recent if p.get("tweet_id") in metrics]

    L: list[str] = [f"# Daily Report - {today.isoformat()} (IST)", "",
                    f"_Generated {utils.to_ist(now).strftime('%Y-%m-%d %H:%M')} IST. All times below are IST._", "",
                    "## Summary", "",
                    f"- Posts published today: **{len(todays)}**",
                    f"- Failed / uncertain publishing attempts today: **{len(failed)}**",
                    f"- Slots skipped today (no post passed quality checks): **{len(skipped)}**",
                    f"- Posts with metrics available (last {LOOKBACK_DAYS} days): **{len(measured)}** of {len(recent)}", ""]

    L += ["## Today's posts", ""]
    if todays:
        L += ["| Time (IST) | Category | Tweet ID | Impressions | Likes | Reposts | Replies | Eng. rate |",
              "|---|---|---|---|---|---|---|---|"]
        for p in sorted(todays, key=lambda x: x["published_at"]):
            m = metrics.get(p.get("tweet_id"), {})
            t = utils.to_ist(utils.parse_iso(p["published_at"])).strftime("%H:%M")
            L.append(f"| {t} | {p.get('category')} | {p.get('tweet_id')} | {_fmt(m.get('impressions'))} | "
                     f"{_fmt(m.get('likes'))} | {_fmt(m.get('reposts'))} | {_fmt(m.get('replies'))} | "
                     f"{_fmt(m.get('engagement_rate'), pct=True)} |")
    else:
        L.append("No posts were published today.")
    L.append("")

    L += ["## Best-performing post", ""]
    if measured:
        best = max(measured, key=lambda p: _score(metrics[p["tweet_id"]]))
        m = metrics[best["tweet_id"]]
        L += [f"> {best['body'].replace(chr(10), ' ')}", "",
              f"Tweet `{best['tweet_id']}` ({best.get('category')}) - impressions {_fmt(m.get('impressions'))}, "
              f"likes {_fmt(m.get('likes'))}, reposts {_fmt(m.get('reposts'))}, replies {_fmt(m.get('replies'))}, "
              f"engagement rate {_fmt(m.get('engagement_rate'), pct=True)}."]
    else:
        L.append("Not available: no metrics could be collected from the X API.")
    L.append("")

    by_cat: dict[str, list[float]] = defaultdict(list)
    by_tag: dict[str, list[float]] = defaultdict(list)
    for p in measured:
        s = _score(metrics[p["tweet_id"]])
        by_cat[p.get("category", "?")].append(s)
        for tag in p.get("hashtags", []):
            by_tag[tag].append(s)

    use_rate = any(metrics[p["tweet_id"]].get("engagement_rate") is not None for p in measured)
    unit = "avg engagement rate" if use_rate else "avg interactions / 1000 (impressions unavailable)"
    L += ["## Best-performing category", ""]
    if by_cat:
        ranked = sorted(((sum(v) / len(v), k, len(v)) for k, v in by_cat.items()), reverse=True)
        L += [f"| Category | Posts | {unit} |", "|---|---|---|"]
        L += [f"| {k} | {n} | {a * 100:.2f}% |" if use_rate else f"| {k} | {n} | {a * 1000:.0f} |" for a, k, n in ranked]
    else:
        L.append("Not available: no measurable posts yet.")
    L.append("")

    L += ["## Hashtag performance", ""]
    if by_tag:
        ranked_t = sorted(((sum(v) / len(v), k, len(v)) for k, v in by_tag.items()), reverse=True)
        L += [f"| Hashtag | Posts | {unit} |", "|---|---|---|"]
        L += [f"| {k} | {n} | {a * 100:.2f}% |" if use_rate else f"| {k} | {n} | {a * 1000:.0f} |" for a, k, n in ranked_t[:15]]
        L.append("\n_Small samples: treat as directional only._")
    else:
        L.append("Not available: no measurable posts yet.")
    L.append("")

    L += ["## Follower growth", ""]
    fol = store.get("followers", [])
    if len(fol) >= 2:
        L.append(f"{fol[0]['date']}: {fol[0]['count']} -> {fol[-1]['date']}: {fol[-1]['count']} "
                 f"(change {fol[-1]['count'] - fol[0]['count']:+d}).")
    elif fol:
        L.append(f"Current followers: {fol[-1]['count']} (growth needs at least two daily snapshots).")
    else:
        L.append("Not available (follower count could not be read from the API yet).")
    L.append("")

    L += ["## API errors", ""]
    day_errs = [f"{a['at']} - {a.get('slot_id')}: {a.get('error_kind', a['outcome'])} {a.get('error', '')}".strip()
                for a in todays_att if a["outcome"] in ("failed", "uncertain")]
    all_errs = day_errs + api_errors
    L += [f"- {e}" for e in all_errs] if all_errs else ["None recorded today."]
    L.append("")

    L += ["## Recommendations", ""]
    recs: list[str] = []
    if not measured:
        recs.append("Metrics are unavailable. Reading post metrics needs an X API access level that includes read access; "
                    "publishing still works without it. Check the API errors above.")
    if len(by_cat) >= 2:
        ranked = sorted(((sum(v) / len(v), k) for k, v in by_cat.items()), reverse=True)
        recs.append(f"'{ranked[0][1]}' is currently the strongest category; consider raising its weight in "
                    f"config/categories.yml. '{ranked[-1][1]}' is weakest - review its prompts or lower its weight.")
    if failed:
        recs.append("Some publishing attempts failed today; inspect the Publish workflow logs and the API errors above.")
    if skipped:
        recs.append("A slot was skipped because nothing passed the quality filter; check data/generated_posts.json "
                    "rejection reasons and consider adding more sources or relaxing thresholds slightly.")
    if len(measured) < 10 and measured:
        recs.append("Fewer than 10 posts have metrics; wait for more data before changing strategy.")
    if not recs:
        recs.append("No changes recommended today.")
    L += [f"- {r}" for r in recs]
    L.append("")
    return "\n".join(L)


def run() -> int:
    now = utils.utcnow()
    history = utils.load_json(utils.DATA_DIR / "posted_history.json", {"posts": [], "slots": {}, "attempts": []})
    store = utils.load_json(utils.DATA_DIR / "analytics_data.json", {"version": 1, "metrics": {}, "followers": []})
    api_errors: list[str] = []
    cutoff = now - timedelta(days=LOOKBACK_DAYS)
    ids = [p["tweet_id"] for p in history.get("posts", [])
           if p.get("status") == "published" and p.get("tweet_id") and p.get("published_at")
           and utils.parse_iso(p["published_at"]) >= cutoff]
    try:
        auth = publish_x.build_auth()
    except utils.ConfigError as exc:
        auth = None
        api_errors.append(str(exc))
    if auth and ids:
        fresh = _fetch_metrics(ids, auth, api_errors)
        store["metrics"].update(fresh)
        log.info("metrics collected", extra={"requested": len(ids), "received": len(fresh)})
    if auth:
        count = _fetch_followers(auth, api_errors)
        if isinstance(count, int):
            today = utils.to_ist(now).date().isoformat()
            fol = [f for f in store["followers"] if f["date"] != today] + [{"date": today, "count": count}]
            store["followers"] = fol[-400:]
    for err in api_errors:
        log.warning("analytics API issue", extra={"detail": err})
    utils.save_json(utils.DATA_DIR / "analytics_data.json", store)
    report = build_report(history, store, api_errors, now)
    utils.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (utils.REPORTS_DIR / "daily_report.md").write_text(report, encoding="utf-8")
    log.info("report written", extra={"path": "reports/daily_report.md"})
    utils.append_step_summary(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
