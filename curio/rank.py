"""Normalise, de-duplicate, tag, score and diversify fetched items.

No model calls: every step is a deterministic rule you can read and change.
"""
from __future__ import annotations

import hashlib
import math
import random
import re
import urllib.parse
from datetime import date, datetime

STOP = set(
    """a an the of and or for to in on with by from as at is are be we our this that
    using use via new novel towards toward show shows propose proposed method approach""".split()
)

CLICKBAIT = re.compile(
    r"\b(you won.?t believe|shocking|this one|here.?s why|goes viral|in \d+ seconds)\b",
    re.I,
)

# A product launch or a funding round is news about a company, not something
# that teaches a transferable idea. These patterns are the single biggest
# source of noise once company blogs are in the source list.
PROMO = re.compile(
    r"\b(introducing|announcing|we.?re excited|now available|general availability|"
    r"generally available|coming soon|sign ?up today|try it (now|free)|"
    r"sponsored|in partnership with|we raised|series [a-e]\b|funding round|"
    r"acquires|acquisition of|joins forces|new pricing|webinar|register now)\b",
    re.I,
)


# ----------------------------------------------------------------- normalisation

def canonical_url(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query)
        if not k.startswith("utm_") and k not in {"ref", "source", "fbclid", "si"}
    ]
    path = p.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((p.scheme or "https", p.netloc.lower(), path,
                                    urllib.parse.urlencode(query), ""))


def tokens(text: str, cap: int = 150) -> list[str]:
    """Distinctive words in order of first appearance, so the title leads.

    Order matters: truncating an alphabetically sorted list would throw away
    every late-alphabet word and make unrelated items look alike.
    """
    out: list[str] = []
    seen: set[str] = set()
    for w in re.findall(r"[a-z][a-z\-']{2,}", text.lower()):
        if w in STOP or w in seen:
            continue
        seen.add(w)
        out.append(w)
        if len(out) >= cap:
            break
    return out


def normalise(raw: list[dict]) -> list[dict]:
    out = []
    for it in raw:
        url = canonical_url(it["url"])
        item = dict(it)
        item["url"] = url
        item["id"] = hashlib.sha1(url.encode()).hexdigest()[:16]
        item.setdefault("is_short", None)
        item["tokens"] = tokens(item["title"] + " " + item.get("body", "")[:400])
        item["title_tokens"] = tokens(item["title"], 40)
        out.append(item)
    return out


# -------------------------------------------------------------------- dedup

def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def dedupe(items: list[dict], body_threshold: float = 0.72, title_threshold: float = 0.8) -> list[dict]:
    """Drop exact URL repeats, then near-duplicates.

    Two gates, because one is not enough: shared jargon makes two different
    papers in the same subfield look similar, while a syndicated article keeps
    its headline and loses its body.
    """
    by_url: dict[str, dict] = {}
    for it in items:
        by_url.setdefault(it["url"], it)
    kept: list[dict] = []
    for it in sorted(by_url.values(), key=lambda x: x["published"], reverse=True):
        t, tt = set(it["tokens"]), set(it["title_tokens"])
        if any(
            jaccard(t, set(k["tokens"])) >= body_threshold
            or jaccard(tt, set(k["title_tokens"])) >= title_threshold
            for k in kept
        ):
            continue
        kept.append(it)
    return kept


# ------------------------------------------------------------------- tagging

def topic_scores(title: str, body: str, topics: dict) -> dict[str, float]:
    """Weighted keyword match.

    A hit in the title counts double, and a multi-word keyword counts double:
    `vision language` identifies a subject, `model` appears everywhere.
    """
    t, b = title.lower(), body.lower()
    scores: dict[str, float] = {}
    for tid, spec in topics.items():
        total = 0.0
        for kw in spec["keywords"]:
            specificity = 2.0 if " " in kw or "-" in kw else 1.0
            if kw in t:
                total += 2.0 * specificity
            elif kw in b:
                total += 1.0 * specificity
        scores[tid] = total
    return scores


def tag(items: list[dict], topics: dict) -> list[dict]:
    for it in items:
        scores = topic_scores(it["title"], it.get("body", ""), topics)
        best = max(scores, key=lambda k: scores[k]) if scores else "other"
        it["topic"] = best if scores.get(best, 0) > 0 else "other"
        it["topic_hits"] = scores.get(it["topic"], 0.0)
        runner = sorted(scores.items(), key=lambda kv: -kv[1])[1:2]
        it["topic_alt"] = runner[0][0] if runner and runner[0][1] > 0 else None
    return items


# ------------------------------------------------------------------- quality

def quality(item: dict) -> float:
    """0..1, from signals present in the item itself."""
    score = 0.4
    body = item.get("body", "")
    if item["kind"] == "video":
        # a video carries its content in the video; the description is a caption,
        # so judging it by description length throws out good short explainers
        score += 0.15 if item.get("duration_sec") else 0.0
    elif len(body) > 120:
        score += 0.2          # enough text to carry a point
    else:
        score -= 0.15         # a bare headline teaches nothing
    if item["kind"] == "paper":
        score += 0.15               # abstracts carry an argument
    if item.get("topic_hits", 0) >= 4:
        score += 0.15
    if CLICKBAIT.search(item["title"]):
        score -= 0.35
    blob = item["title"] + " " + body[:300]
    if PROMO.search(item["title"]):
        score -= 0.5          # in the title it is almost certainly an announcement
    elif PROMO.search(blob):
        score -= 0.2
    if item["title"].isupper() or item["title"].count("!") > 1:
        score -= 0.15
    words = len(item["title"].split())
    if words < 4 or words > 24:
        score -= 0.1
    return max(0.0, min(1.0, score))


def read_minutes(item: dict, wpm: int = 200) -> tuple[float, bool]:
    """Minutes to get through this item, and whether the number is measured.

    A feed that ships the whole article gives a real word count. A feed that
    ships a teaser gives an estimate, and the UI says so rather than pretending.
    """
    if item["kind"] == "video":
        secs = item.get("duration_sec")
        if secs:
            return round(secs / 60, 1), True
        return 8.0, False                      # unknown video: assume mid-length
    full = item.get("full_words") or 0
    if full:
        return max(0.5, round(full / wpm, 1)), True
    if item["kind"] == "paper":
        return 9.0, False                      # an abstract is not the paper
    words = len(item.get("body", "").split())
    return max(0.5, round(words * 3 / wpm, 1)), False


def length_fit(minutes: float, target: float, hard_max: float) -> float:
    """1.0 at the target, falling away on both sides, 0 past the ceiling."""
    if minutes > hard_max:
        return 0.0
    return round(math.exp(-abs(minutes - target) / target), 3)


def freshness(item: dict, today: date, half_life_days: float = 5.0) -> float:
    try:
        age = (today - datetime.fromisoformat(item["published"]).date()).days
    except ValueError:
        age = 30
    return 0.5 ** (max(age, 0) / half_life_days)


# --------------------------------------------------------------------- scoring

def score_all(items: list[dict], interests: dict, weights: dict, seed: int | None = None,
              prefs: dict | None = None) -> list[dict]:
    rng = random.Random(seed)
    today = date.today()
    prefs = prefs or {}
    wpm = prefs.get("words_per_minute", 200)
    max_affinity = max([1.0] + [abs(v) for v in interests.values()])
    for it in items:
        aff = interests.get(it["topic"], 0.0) / max_affinity
        q = quality(it)
        f = freshness(it, today)
        mins, measured = read_minutes(it, wpm)
        if it["kind"] == "video":
            lf = length_fit(mins, prefs.get("target_video_minutes", 6),
                            prefs.get("max_video_minutes", 25))
        else:
            lf = length_fit(mins, prefs.get("target_read_minutes", 4),
                            prefs.get("max_read_minutes", 15))
        base = (weights["affinity"] * aff + weights["quality"] * q
                + weights["freshness"] * f + weights.get("length", 0) * lf)
        noise = rng.uniform(0, weights["noise"])
        it["quality"] = round(q, 3)
        it["freshness"] = round(f, 3)
        it["minutes"] = mins
        it["minutes_measured"] = measured
        it["parts"] = {"affinity": round(aff, 3), "quality": round(q, 3),
                       "freshness": round(f, 3), "length": lf, "noise": round(noise, 3)}
        it["score"] = round(base + noise, 4)
    return sorted(items, key=lambda x: -x["score"])


def age_days(item: dict, today: date) -> int:
    try:
        return (today - datetime.fromisoformat(item["published"]).date()).days
    except ValueError:
        return 9999


def diversify(items: list[dict], limits: dict, weights: dict) -> list[dict]:
    """Greedy pick with a similarity penalty and hard caps on topic, source and age.

    Age is a hard gate, not a score term. A channel that stopped uploading still
    serves its last fifteen videos, and a 2021 video with a high quality score
    outranks a fresh one on every other term — the weight on freshness cannot
    fix that, only a cutoff can.
    """
    per_day = limits["per_day"]
    today = date.today()
    max_age = limits.get("max_age_days")
    cap_topic = math.floor(per_day * limits["max_share_per_topic"])
    picked: list[dict] = []
    topic_count: dict[str, int] = {}
    source_count: dict[str, int] = {}
    for it in items:
        if len(picked) >= per_day:
            break
        if it["quality"] < limits["min_quality"]:
            continue
        if max_age and age_days(it, today) > max_age:
            continue
        if topic_count.get(it["topic"], 0) >= cap_topic:
            continue
        if source_count.get(it["source_id"], 0) >= limits["max_per_source"]:
            continue
        t = set(it["tokens"])
        sim = max([0.0] + [jaccard(t, set(p["tokens"])) for p in picked])
        if it["score"] - weights["similarity"] * sim < 0:
            continue
        it["parts"]["similarity_penalty"] = round(weights["similarity"] * sim, 3)
        it["final_score"] = round(it["score"] - weights["similarity"] * sim, 4)
        picked.append(it)
        topic_count[it["topic"]] = topic_count.get(it["topic"], 0) + 1
        source_count[it["source_id"]] = source_count.get(it["source_id"], 0) + 1
    picked.sort(key=lambda x: -x["final_score"])
    for i, it in enumerate(picked):
        it["position"] = i
    return picked


def reason(item: dict, topics: dict, interests: dict) -> str:
    name = topics.get(item["topic"], {}).get("name", item["topic"])
    aff = interests.get(item["topic"], 0.0)
    if item["parts"]["noise"] > 0.1 and aff <= 1:
        return f"הרחבה מחוץ לתחומים שבחרת — {name}"
    if aff >= 8:
        return f"{name} הוא מהתחומים החזקים שלך"
    if aff >= 4:
        return f"סימנת עניין ב־{name}"
    return f"ציון איכות גבוה ({item['quality']}) בתחום {name}"


def prepare(raw: list[dict], config: dict) -> list[dict]:
    """Fetch-time work: normalise, de-duplicate, tag. Done once per fetch."""
    items = tag(dedupe(normalise(raw)), config["topics"])
    for it in items:
        it["quality"] = round(quality(it), 3)
        it["topic_name"] = config["topics"].get(it["topic"], {}).get("name", "אחר")
    return items


def build_feed(candidates: list[dict], config: dict, interests: dict, seed: int | None = None,
               muted: list[str] | None = None) -> list[dict]:
    """Request-time work: score against the current interest profile and diversify.

    Ranking runs on every request, so a `less like this` tap changes the next
    feed without waiting for the nightly fetch.
    """
    import copy

    topics, weights, limits = config["topics"], config["weights"], config["limits"]
    hidden = set(muted or [])
    items = [copy.deepcopy(c) for c in candidates if c["id"] not in hidden]
    picked = diversify(
        score_all(items, interests, weights, seed, config.get("preferences", {})), limits, weights)
    for it in picked:
        it["reason"] = reason(it, topics, interests)
        it.pop("tokens", None)
        it.pop("title_tokens", None)
    return picked
