from pathlib import Path
import gzip
import json
import time
from urllib.request import urlopen
from xml.etree import ElementTree as ET

BASE = "http://127.0.0.1:8000"
def get(path):
    with urlopen(BASE + path, timeout=5) as response:
        return response.read()

for attempt in range(60):
    try:
        state = json.loads(get("/api/status"))
        if state["last_run"] and not state["running"]:
            break
    except OSError:
        pass
    time.sleep(2)
else:
    raise SystemExit("Container did not finish its demo collection")
assert state["errors"] == 0, state
assert state["version"] == Path("VERSION").read_text().strip()
assert b"Modular EPG" in get("/")
root = ET.fromstring(get("/epg.xml"))
assert len(root.findall("channel")) == 2
assert root.findall("programme")
assert root.find("programme/sub-title") is not None
assert root.find("programme/desc") is not None
assert root.find("programme/episode-num") is not None
assert root.find("programme/rating/value") is not None
programmes=json.loads(get("/api/programmes?channel=demo.1"))
assert programmes and programmes[0]["subtitle"] and programmes[0]["category"] and programmes[0]["rating"]
assert "image" in programmes[0]
channels=json.loads(get("/api/channels"))
assert channels and "logo" in channels[0]
assert b'name="images"' in get("/")
assert ET.fromstring(gzip.decompress(get("/epg.xml.gz"))).tag == "tv"
sources=json.loads(get("/api/sources"))
demo=next(s for s in sources if s["id"]=="demo")
assert demo["status"]["success"] > 0
assert demo["config"]["interval_hours"] == 6
assert b'/settings/demo' in get("/") and b'/update/demo' in get("/")
quality=json.loads(get("/api/quality"))["demo"]
assert quality["catalogue_known"] and quality["coverage_percent"] == 100
assert quality["last_success"]
history=json.loads(get("/api/history/demo"))
assert history and history[0]["success"] == history[0]["expected"]
assert "История обновлений".encode() in get("/")
for page in ('overview','sources','channels','guide','queue','logs','export','settings','system'):
    assert ('id="'+page+'"').encode() in get("/")
assert b"timeline" in get("/static/app.css")
assert b"/api/dashboard" in get("/static/app.js")
dashboard=json.loads(get("/api/dashboard"))
assert dashboard["channels"]==2 and dashboard["programmes"]>0
assert dashboard["system"]["disk_total"]>0
assert json.loads(get("/api/system"))["min_free_mb"]==500
from datetime import datetime
day=programmes[0]["start"][:10]
guide=json.loads(get("/api/guide?day="+day+"&ids=demo.1"))
assert guide and all(p["channel"]=="demo.1" for p in guide)
print("Docker smoke test passed")
