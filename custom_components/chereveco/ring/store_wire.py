"""The store's messages (docs/ring-protocol.md sections 10-12): the store key, the upload and its
acknowledgement, roster rows, and the snapshot's digest."""

import hashlib
import json

from .core import (BUILD_MAX, DEVICE_RE, ID_RE, NAME_MAX, PAGE_MAX, PAIR_TIMEOUT_S, PLAIN_MAX, PROFILE_RE,
                   entry_valid, hkdf, hub_valid, open_box, slot, stamp_valid, text_ok, wire_entry)

BODY_MAX = 20 * 1024  # a request body is read only up to this
SITES_MAX = 16
ROSTER_MAX = 32
WINDOW_S = 600  # a restore window
SESSION_S = PAIR_TIMEOUT_S  # a pairing session, from its commit
CODE_TRIES = 3
SEQ_MAX = 2 ** 32 - 1
HANDLE_HEX = 8


def store_key(ring_key, ring_id):
    return hkdf(ring_id, ring_key, b"chereveco ring v1 store")


def forgotten_digest(ring):
    """How a store remembers a ring it was told to forget (section 11): SHA-256 of its id."""
    return hashlib.sha256(bytes.fromhex(ring)).hexdigest()


def open_json(key, kind, ring_id, box_hex):
    """A sealed box's JSON content, or None if it doesn't open or isn't JSON."""
    plain = open_box(key, kind, ring_id, bytes.fromhex(box_hex))
    if plain is None:
        return None
    try:
        return json.loads(plain)
    except ValueError:
        return None


def compact(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()


def entry_text(e):
    """An entry as the snapshot digest takes it: compact JSON, keys in the order s q n k t v d x."""
    return compact(wire_entry(e))


def snapshot_digest(entries):
    """SHA-256 over the entries sorted by slot, each as entry_text, joined by newlines."""
    lines = [entry_text(e) for e in sorted(entries, key=slot)]
    return hashlib.sha256(b"\n".join(lines)).hexdigest()


def roster_row_valid(r):
    return (isinstance(r, dict) and isinstance(r.get("m"), str) and ID_RE.match(r["m"])
            and isinstance(r.get("dev"), str) and DEVICE_RE.match(r["dev"])
            and (r.get("name") == "" or text_ok(r.get("name"), NAME_MAX))
            and (r.get("build") == "" or text_ok(r.get("build"), BUILD_MAX))
            and type(r.get("age")) is int and 0 <= r["age"] < 2 ** 31
            and isinstance(r.get("ip"), str) and len(r["ip"]) <= 45)


def seq_ok(n):
    return type(n) is int and 0 <= n <= SEQ_MAX


def decode_upload(plain):
    """A `U` box's content, checked; ValueError if anything is wrong."""
    if len(plain) > PLAIN_MAX:
        raise ValueError("too long")
    msg = json.loads(plain)
    if not isinstance(msg, dict) or msg.get("v") != 1:
        raise ValueError("not version 1")
    entries, roster = msg.get("e"), msg.get("roster", [])
    ok = (isinstance(msg.get("req"), str) and ID_RE.match(msg["req"])
          and isinstance(msg.get("from"), str) and ID_RE.match(msg["from"])
          and hub_valid(msg.get("hub")) and stamp_valid(msg.get("now"))
          and isinstance(msg.get("epoch"), str) and ID_RE.match(msg["epoch"])
          and seq_ok(msg.get("after")) and seq_ok(msg.get("upto")) and msg["after"] <= msg["upto"]
          and isinstance(entries, list) and len(entries) <= PAGE_MAX
          and isinstance(roster, list) and len(roster) <= ROSTER_MAX and all(roster_row_valid(r) for r in roster)
          and isinstance(msg.get("more"), bool) and isinstance(msg.get("stop", False), bool))
    if not ok:
        raise ValueError("a field is missing or wrong")
    last = msg["after"]
    for e in entries:
        if not isinstance(e, dict) or not entry_valid(e, wire=True) or not seq_ok(e.get("seq")):
            raise ValueError("an entry is wrong")
        if not last < e["seq"] <= msg["upto"]:
            raise ValueError("entries out of seq order")
        last = e["seq"]
    return msg


def decode_ack(plain, req):
    """An `A` box's content, if it answers the upload `req`; ValueError otherwise."""
    msg = json.loads(plain)
    if (not isinstance(msg, dict) or msg.get("v") != 1 or msg.get("req") != req
            or not isinstance(msg.get("epoch"), str) or not (msg["epoch"] == "" or ID_RE.match(msg["epoch"]))
            or not seq_ok(msg.get("ack"))):
        raise ValueError("not an acknowledgement of this upload")
    return msg


def invitation_valid(inv):
    """Section 7's invitation (an `I` box's content)."""
    try:
        return (isinstance(inv, dict) and inv.get("v") == 1 and isinstance(inv.get("ring"), str)
                and bool(ID_RE.match(inv["ring"])) and isinstance(inv.get("key"), str)
                and len(bytes.fromhex(inv["key"])) == 32 and hub_valid(inv.get("hub"))
                and isinstance(inv.get("prof"), str) and bool(PROFILE_RE.match(inv["prof"])))
    except ValueError:
        return False


def restorer_valid(joined):
    """A restoring board's `J` content (section 10)."""
    return (isinstance(joined, dict) and joined.get("v") == 2 and isinstance(joined.get("m"), str)
            and bool(ID_RE.match(joined["m"])) and isinstance(joined.get("dev"), str)
            and bool(DEVICE_RE.match(joined["dev"])) and text_ok(joined.get("name"), NAME_MAX)
            and text_ok(joined.get("build"), BUILD_MAX))
