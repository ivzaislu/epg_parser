"""Opt-in live smoke test; run as python -m tests.live_yandex."""
import os
from datetime import datetime
from sources.yandex import Source
from core.models import StopSource

def main():
    if os.environ.get("EPG_LIVE_AUTHORIZED") != "true":
        raise SystemExit("Live test requires confirmed permission; set EPG_LIVE_AUTHORIZED=true")
    source = Source({"authorized": True, "region": "213", "timezone": "Europe/Moscow", "delay": 2})
    try:
        channels = source.channels()
        assert channels, "No channels"
        print(f"Discovered {len(channels)} channels (completeness not verified)", flush=True)
        day = datetime.now(source.zone).date()
        events = source.schedule(channels[0], day)
        assert events, "Empty schedule"
        assert all(e.title and e.start.tzinfo is not None for e in events)
        assert all(a.start < b.start for a, b in zip(events, events[1:]))
        print(f"Parsed {len(events)} programmes from one channel (completeness not verified)")
    except StopSource as exc:
        raise SystemExit(f"Source stopped: {exc}") from exc
    finally:
        source.close()

if __name__ == "__main__":
    main()
