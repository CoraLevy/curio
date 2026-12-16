"""Fetch items from arXiv, RSS/Atom feeds and YouTube channel feeds.

Standard library only. No API keys.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

UA = "curio-learning-feed/1.0 (personal reader)"
TIMEOUT = 25

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "media": "http://search.yahoo.com/mrss/",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def _clean(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _iso(value: str | None) -> str:
    """Best-effort date parse -> ISO date string."""
    if not value:
        return datetime.now(timezone.utc).date().isoformat()
    value = value.strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    m = re.search(r"(\d{4}-\d{2}-\d{2})", value)
    return m.group(1) if m else datetime.now(timezone.utc).date().isoformat()


# --------------------------------------------------------------------------- arXiv

def arxiv(categories: list[str], per_category: int = 25, report: list | None = None) -> list[dict]:
    out: list[dict] = []
    for cat in categories:
        before = len(out)
        q = urllib.parse.urlencode(
            {
                "search_query": f"cat:{cat}",
                "sortBy": "submittedDate",
                "sortOrder": "descending",
                "max_results": per_category,
            }
        )
        url = f"http://export.arxiv.org/api/query?{q}"
        try:
            root = ET.fromstring(_get(url))
        except (urllib.error.URLError, ET.ParseError, OSError) as e:
            print(f"  ! arxiv {cat}: {e}")
            if report is not None:
                report.append({"id": f"arxiv:{cat}", "name": f"arXiv {cat}", "count": 0,
                               "ok": False, "error": str(e)[:120], "newest": None})
            continue
        for entry in root.findall("atom:entry", NS):
            link = entry.findtext("atom:id", default="", namespaces=NS)
            title = _clean(entry.findtext("atom:title", namespaces=NS))
            body = _clean(entry.findtext("atom:summary", namespaces=NS))
            if not title or not link:
                continue
            authors = [
                _clean(a.findtext("atom:name", namespaces=NS))
                for a in entry.findall("atom:author", NS)
            ]
            out.append(
                {
                    "kind": "paper",
                    "source": f"arXiv {cat}",
                    "source_id": f"arxiv:{cat}",
                    "title": title,
                    "body": body,
                    "url": link.replace("http://", "https://"),
                    "author": ", ".join(authors[:3]),
                    "published": _iso(entry.findtext("atom:published", namespaces=NS)),
                }
            )
        if report is not None:
            got = out[before:]
            report.append({"id": f"arxiv:{cat}", "name": f"arXiv {cat}", "count": len(got),
                           "ok": bool(got), "error": None,
                           "newest": max((g["published"] for g in got), default=None)})
        time.sleep(3)  # arXiv asks for one request every 3 seconds
    return out


# ----------------------------------------------------------------------------- RSS

def _rss_items(root: ET.Element) -> list[ET.Element]:
    items = root.findall(".//item")
    return items if items else root.findall("atom:entry", NS)


def _entry_link(node: ET.Element) -> str:
    link = node.findtext("link")
    if link and link.strip():
        return link.strip()
    for a in node.findall("atom:link", NS):
        if a.get("rel") in (None, "alternate") and a.get("href"):
            return a.get("href", "")
    return ""


def rss(urls: list[str], per_feed: int = 15, report: list | None = None) -> list[dict]:
    out: list[dict] = []
    for url in urls:
        before = len(out)
        host = urllib.parse.urlparse(url).netloc
        try:
            root = ET.fromstring(_get(url))
        except (urllib.error.URLError, ET.ParseError, OSError) as e:
            print(f"  ! rss {url}: {e}")
            if report is not None:
                report.append({"id": f"rss:{host}", "name": host, "count": 0,
                               "ok": False, "error": str(e)[:120], "newest": None})
            continue
        feed_name = _clean(
            root.findtext(".//channel/title") or root.findtext("atom:title", namespaces=NS)
        ) or urllib.parse.urlparse(url).netloc
        for node in _rss_items(root)[:per_feed]:
            title = _clean(node.findtext("title") or node.findtext("atom:title", namespaces=NS))
            link = _entry_link(node)
            if not title or not link:
                continue
            full = _clean(
                node.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
                or node.findtext("atom:content", namespaces=NS)
            )
            summary = _clean(
                node.findtext("description") or node.findtext("atom:summary", namespaces=NS)
            )
            body = summary or full
            # full_words is a real count when the feed ships the article; when it
            # ships only a summary the read time below is an estimate, and says so.
            full_words = len(full.split()) if full else 0
            date = (
                node.findtext("pubDate")
                or node.findtext("{http://purl.org/dc/elements/1.1/}date")
                or node.findtext("atom:published", namespaces=NS)
                or node.findtext("atom:updated", namespaces=NS)
            )
            out.append(
                {
                    "kind": "article",
                    "source": feed_name,
                    "source_id": f"rss:{urllib.parse.urlparse(url).netloc}",
                    "title": title,
                    "body": body[:1200],
                    "full_words": full_words,
                    "url": link,
                    "author": _clean(node.findtext("author") or ""),
                    "published": _iso(date),
                }
            )
        if report is not None:
            got = out[before:]
            report.append({"id": f"rss:{host}", "name": feed_name or host, "count": len(got),
                           "ok": bool(got), "error": None if got else "feed returned no usable entries",
                           "newest": max((g["published"] for g in got), default=None)})
    return out


# ------------------------------------------------------------------------- YouTube

CHANNEL_ID_RE = re.compile(rb'"(?:channelId|externalId)":"(UC[\w-]{22})"')


def resolve_channel(url: str) -> dict | None:
    """Resolve a channel URL or @handle to its id + uploads playlist.

    Reads the public channel page; no API key involved.
    """
    try:
        page = _get(url)
    except (urllib.error.URLError, OSError) as e:
        print(f"  ! channel {url}: {e}")
        return None
    m = CHANNEL_ID_RE.search(page)
    if not m:
        print(f"  ! channel {url}: id not found on page")
        return None
    cid = m.group(1).decode()
    name = ""
    t = re.search(rb"<title>(.*?)</title>", page)
    if t:
        name = _clean(t.group(1).decode("utf-8", "replace")).replace(" - YouTube", "")
    return {
        "url": url,
        "id": cid,
        "name": name or url.rsplit("/", 1)[-1],
        "uploads_playlist": "UU" + cid[2:],
        "feed": f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}",
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - block the redirect
        return None


_NO_REDIRECT = urllib.request.build_opener(_NoRedirect)


def is_short(video_id: str) -> bool | None:
    """True for a Short, False for a normal video, None when the check fails.

    The channel feed does not say which is which and the duration needs an API
    key, so this uses YouTube's own routing: /shorts/<id> serves a Short
    directly and redirects anything else to /watch.
    """
    url = f"https://www.youtube.com/shorts/{video_id}"
    req = urllib.request.Request(url, headers={"User-Agent": UA}, method="HEAD")
    try:
        with _NO_REDIRECT.open(req, timeout=15) as r:
            return r.status == 200
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            return False
        return None
    except (urllib.error.URLError, OSError):
        return None


LENGTH_RE = re.compile(rb'"(?:lengthSeconds|approxDurationMs)":"(\d+)"')


def duration_seconds(video_id: str) -> int | None:
    """Length of a video, read off its watch page. None when it cannot be read."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        page = _get(url)
    except (urllib.error.URLError, OSError):
        return None
    m = LENGTH_RE.search(page)
    if not m:
        return None
    value = int(m.group(1))
    # approxDurationMs is milliseconds; lengthSeconds is seconds
    return value // 1000 if value > 86400 else value


def youtube(channels: list[dict], per_channel: int = 8, classify: bool = True,
            report: list | None = None) -> list[dict]:
    out: list[dict] = []
    for ch in channels:
        before = len(out)
        try:
            root = ET.fromstring(_get(ch["feed"]))
        except (urllib.error.URLError, ET.ParseError, OSError) as e:
            print(f"  ! youtube {ch['name']}: {e}")
            if report is not None:
                report.append({"id": f"yt:{ch['id']}", "name": ch["name"], "count": 0,
                               "ok": False, "error": str(e)[:120], "newest": None})
            continue
        for entry in root.findall("atom:entry", NS)[:per_channel]:
            vid = entry.findtext("yt:videoId", namespaces=NS)
            title = _clean(entry.findtext("atom:title", namespaces=NS))
            if not vid or not title:
                continue
            group = entry.find("media:group", NS)
            body = _clean(group.findtext("media:description", namespaces=NS)) if group is not None else ""
            short = is_short(vid) if classify else None
            secs = duration_seconds(vid) if classify else None
            if classify:
                time.sleep(0.4)
            out.append(
                {
                    "kind": "video",
                    "is_short": short,
                    "duration_sec": secs,
                    "source": ch["name"],
                    "source_id": f"yt:{ch['id']}",
                    "title": title,
                    "body": body[:800],
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "video_id": vid,
                    "author": ch["name"],
                    "published": _iso(entry.findtext("atom:published", namespaces=NS)),
                }
            )
        if report is not None:
            got = out[before:]
            report.append({"id": f"yt:{ch['id']}", "name": ch["name"], "count": len(got),
                           "ok": bool(got), "error": None,
                           "newest": max((g["published"] for g in got), default=None),
                           "shorts": sum(1 for g in got if g.get("is_short"))})
    return out


def check_feed(url: str) -> dict:
    """Does this URL actually serve a feed, and how recent is it?"""
    try:
        root = ET.fromstring(_get(url))
    except urllib.error.HTTPError as e:
        return {"url": url, "ok": False, "why": f"HTTP {e.code}", "items": 0, "newest": None}
    except ET.ParseError:
        return {"url": url, "ok": False, "why": "not XML", "items": 0, "newest": None}
    except (urllib.error.URLError, OSError) as e:
        return {"url": url, "ok": False, "why": str(e)[:60], "items": 0, "newest": None}

    nodes = _rss_items(root)
    if not nodes:
        return {"url": url, "ok": False, "why": "no entries", "items": 0, "newest": None}
    dates = []
    for n in nodes:
        d = (n.findtext("pubDate") or n.findtext("atom:published", namespaces=NS)
             or n.findtext("atom:updated", namespaces=NS))
        if d:
            dates.append(_iso(d))
    title = _clean(root.findtext(".//channel/title") or root.findtext("atom:title", namespaces=NS))
    return {"url": url, "ok": True, "why": title or "ok", "items": len(nodes),
            "newest": max(dates) if dates else None}


def fetch_all(config: dict, channels: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return every fetched item plus a per-source report.

    The report is the point: a feed that quietly returns nothing looks exactly
    like a quiet week, and without it a stale pool is invisible.
    """
    items: list[dict] = []
    report: list[dict] = []
    src = config["sources"]
    print("· arXiv…")
    items += arxiv(src.get("arxiv", []), report=report)
    print("· RSS…")
    items += rss(src.get("rss", []), report=report)
    print("· YouTube…")
    items += youtube(channels, classify=src.get("detect_shorts", True), report=report)
    print(f"· {len(items)} raw items")
    return items, report


if __name__ == "__main__":
    print(json.dumps(resolve_channel("https://www.youtube.com/@3blue1brown"), indent=2))
