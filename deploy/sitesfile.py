"""Writes a user's watched job boards into their job-search folder (companies.json). Used by the worker."""
import json, os

STATE = "sites.json"


def write_companies(folder):
    path_state = os.path.join(folder, STATE)
    sites = json.load(open(path_state, encoding="utf-8")) if os.path.exists(path_state) else []
    out = {}
    for s in sites:
        if s.get("status") == "watching" and s.get("system") and s.get("board"):
            out.setdefault(s["system"], []).append({"name": s["name"], "board": s["board"]})
    path = os.path.join(folder, "companies.json")
    if os.path.islink(path):
        os.unlink(path)  # never write through the link to the shared file
    json.dump(out, open(path, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    return sum(len(v) for v in out.values())
