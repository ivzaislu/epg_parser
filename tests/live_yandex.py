"""Opt-in live smoke test; run as python -m tests.live_yandex."""
import os
from datetime import datetime
from sources.yandex import Source, CatalogueNotRecognized
from core.models import StopSource, Channel

# Public channel page verified via web browsing; not a substitute for discovery.
PROBE = Channel("641", "Москва. Доверие", "https://tv.yandex.ru/213/channel/moskva-doverie-641")

def probe(source):
    catalogue_ok = True
    try:
        channels = source.channels()
        print(f"Catalogue: {len(channels)} discovered (completeness not verified)", flush=True)
    except CatalogueNotRecognized:
        catalogue_ok = False
        print("Catalogue: no channel links recognized; checking a known public channel separately", flush=True)
    day = datetime.now(source.zone).date()
    events = source.schedule(PROBE, day)
    if not events or not all(e.title and e.start.tzinfo is not None for e in events):
        raise ValueError("Invalid or empty schedule")
    if not all(a.start < b.start for a, b in zip(events, events[1:])):
        raise ValueError("Schedule out of order")
    print(f"Schedule: {len(events)} programmes parsed (completeness not verified)", flush=True)
    return catalogue_ok

def main():
    if os.environ.get("EPG_LIVE_AUTHORIZED") != "true":
        raise SystemExit("Live test requires confirmed permission; set EPG_LIVE_AUTHORIZED=true")
    source = Source({"authorized": True, "region": "213", "timezone": "Europe/Moscow", "delay": 2})
    try:
        if not probe(source):
            raise SystemExit("Schedule parsed, but catalogue failed")
    except StopSource as exc:
        raise SystemExit(f"Source stopped: {exc}") from exc
    finally:
        source.close()

if __name__ == "__main__":
    main()
