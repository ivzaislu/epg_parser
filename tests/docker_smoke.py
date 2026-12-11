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
assert ET.fromstring(gzip.decompress(get("/epg.xml.gz"))).tag == "tv"
print("Docker smoke test passed")
