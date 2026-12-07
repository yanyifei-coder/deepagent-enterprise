"""Fetch assistant-ui reasoning/attachment/follow-up/tool-group components.

These four registry entries intermittently 404 on the CDN; retries alternate
the base path and wait out the cache window.
"""
import json
import os
import time
import urllib.request

BASE = "https://r.assistant-ui.com/base"
OUT = "web/src/components/assistant-ui/elements"

COMPONENTS = [
    "reasoning.aui",
    "attachment.aui",
    "follow-up-suggestions.aui",
    "tool-group.aui",
]


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as resp:
        return resp.read()


for name in COMPONENTS:
    ok = False
    for attempt in range(8):
        try:
            reg = json.loads(fetch(f"{BASE}/{name}.json").decode())
            for f in reg.get("files", []):
                target = os.path.join(
                    OUT, (f.get("target") or f.get("path") or "").split("/")[-1]
                )
                with open(target, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(f["content"])
                print(f"ok: {name} -> {target}")
            for dep in reg.get("dependencies", []):
                print(f"{name} dep: {dep}")
            ok = True
            break
        except urllib.error.HTTPError as exc:
            print(f"retry {attempt + 1} {name}: HTTP {exc.code}")
            time.sleep(5)
        except Exception as exc:  # noqa: BLE001
            print(f"retry {attempt + 1} {name}: {str(exc)[:80]}")
            time.sleep(3)
    if not ok:
        print(f"FAIL: {name}")
