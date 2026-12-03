"""The pause switch. paused.json holds {"paused": true} or {"paused": false}. Every sending and scouting step checks it first."""
import json, os
PATH = "paused.json"


def is_paused():
    if not os.path.exists(PATH):
        return False
    try:
        return bool(json.load(open(PATH, encoding="utf-8")).get("paused"))
    except (ValueError, OSError):
        return True  # if the switch can't be read, stay paused


def set_paused(value):
    json.dump({"paused": bool(value)}, open(PATH, "w", encoding="utf-8"), indent=1)
    return bool(value)


if __name__ == "__main__":
    state = os.getenv("PAUSE_STATE", "").strip().lower()
    if state not in ("paused", "running"):
        raise SystemExit("Need paused or running.")
    set_paused(state == "paused")
    print(f"Bot is now {state}.")
