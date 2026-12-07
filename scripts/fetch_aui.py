"""Fetch assistant-ui registry components with retry (truncated-JSON aware)."""
import json
import os
import time
import urllib.request

BASE = "https://r.assistant-ui.com/base"
OUT = "web/src/components/assistant-ui/elements"
os.makedirs(OUT, exist_ok=True)

COMPONENTS = [
    "attachment.aui",
    "follow-up-suggestions.aui",
    "reasoning.aui",
    "tool-group.aui",
    "tooltip-icon-button",
]

deps_seen = set()


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as resp:
        return resp.read()


for name in COMPONENTS:
    ok = False
    for attempt in range(6):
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
                deps_seen.add(str(dep))
            ok = True
            break
        except json.JSONDecodeError as exc:
            print(f"retry {attempt + 1} {name}: truncated json ({str(exc)[:50]})")
            time.sleep(2)
        except Exception as exc:  # noqa: BLE001
            print(f"retry {attempt + 1} {name}: {str(exc)[:80]}")
            time.sleep(3)
    if not ok:
        print(f"FAIL: {name}")

print("\ndeps:", sorted(deps_seen))
