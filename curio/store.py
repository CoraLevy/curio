"""Small JSON store: config, channels, items, interests, events."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = ROOT / "config.json"

DEFAULT_INTERESTS: dict[str, float] = {}

SIGNALS = {"pick": 6.0, "save": 3.0, "like": 2.0, "complete": 1.0, "view": 0.0, "less": -4.0}


def _read(path: Path, fallback):
    if not path.exists():
        return fallback
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def config() -> dict:
    return _read(CONFIG, {})


def channels() -> list[dict]:
    return _read(DATA / "channels.json", [])


def save_channels(value: list[dict]) -> None:
    _write(DATA / "channels.json", value)


def pool() -> dict:
    """The candidate pool written by `fetch` — ranked fresh on every request."""
    return _read(DATA / "items.json", {"built_at": None, "candidates": []})


def save_pool(value: dict, publish: bool = False) -> None:
    _write(DATA / "items.json", value)
    if publish:
        # the static site reads this copy; ranking happens in the browser
        _write(ROOT / "docs" / "items.json", value)


def interests() -> dict:
    stored = _read(DATA / "interests.json", None)
    if stored is not None:
        return stored
    return dict(DEFAULT_INTERESTS)


def save_interests(value: dict) -> None:
    _write(DATA / "interests.json", value)


def muted() -> list[str]:
    return _read(DATA / "muted.json", [])


def events() -> list[dict]:
    return _read(DATA / "events.json", [])


def record_event(event: dict) -> dict:
    """Append a raw event and fold its signal into the interest profile."""
    log = events()
    log.append(event)
    _write(DATA / "events.json", log)

    if event.get("type") == "less" and event.get("id"):
        hidden = muted()
        if event["id"] not in hidden:
            hidden.append(event["id"])
            _write(DATA / "muted.json", hidden)

    profile = interests()
    delta = SIGNALS.get(event.get("type", ""), 0.0)
    topic = event.get("topic")
    if topic and delta:
        profile[topic] = max(0.0, profile.get(topic, 0.0) + delta)
        save_interests(profile)
    return profile
