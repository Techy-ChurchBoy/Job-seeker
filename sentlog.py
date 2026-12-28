"""
Records the Message-ID of every application the bot sends (sent_ids.json). A reply quotes that ID in its
In-Reply-To or References header, so replies can be matched even when they come from a different address.
"""
import json, os
PATH = "sent_ids.json"


def new_message_id(domain):
    from email.utils import make_msgid
    return make_msgid(domain=domain)


def add(message_id, info):
    data = json.load(open(PATH, encoding="utf-8")) if os.path.exists(PATH) else {}
    data[message_id] = info
    json.dump(data, open(PATH, "w", encoding="utf-8"), indent=1, ensure_ascii=False)


def already_sent(address):
    """True if an application or outreach email has already gone to this address."""
    return any((info.get("email") or "").lower() == (address or "").lower() for info in load().values())


def load():
    return json.load(open(PATH, encoding="utf-8")) if os.path.exists(PATH) else {}
