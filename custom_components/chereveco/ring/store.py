"""A store's side of the ring (docs/ring-protocol.md sections 10-12): the sites it backs, the
uploads from their hubs, pairing version 2 as the responder, restore windows and snapshots.

StoreBackend does no I/O. Its caller (Home Assistant's views, or bin/ring_peer.py's `store`)
passes each HTTP request to `http()` and persists `data` whenever `save` is called. The person's
side (typing a code, opening a window, forgetting a site) are the methods without `http`.
Nothing secret is logged or returned outside a sealed box.
"""

import collections
import copy
import hmac
import json
import secrets
import time

from . import pairing2
from .core import MAX_ENTRIES, PAGE_MAX, hub_cmp, open_box, seal, slot, stamp_order, wire_entry, x25519_pair
from .pairing2 import ZERO_RING
from .store_wire import (BODY_MAX, CODE_TRIES, HANDLE_HEX, ROSTER_MAX, SESSION_S, SITES_MAX, WINDOW_S, compact, decode_upload,
                         forgotten_digest, invitation_valid, open_json, restorer_valid, snapshot_digest, store_key,
                         text_ok)

RATE_PER_SOURCE = 10  # commit and sites requests a minute, per source address
RATE_ALL = 60  # and in all
SESSIONS_MAX = 4  # open at once
RETRY_S = 60  # a finished session's answer is kept this long for retries
PAGE_BYTES = 8192  # a snapshot page's content at most (section 12), so a board without PSRAM can take it
PAGE_HEADROOM = 160  # the page's own fields around its entries

# A pairing session's states. Only "done" sessions are finished: they keep their answer for
# retries and don't count as open. A restore's session reads its snapshot while "reading".
# ENDED is never stored: it is what pairing() says of a session that is gone.
COMMITTED, CODE, ALLOWED, READING, DONE = "committed", "code", "allowed", "reading", "done"
ENDED = "ended"


def _json(status, obj):
    return status, "application/json", json.dumps(obj).encode()


def _empty(status):
    return status, "application/octet-stream", b""


def _pages(entries):
    """A snapshot's pages as (start, end) ranges: at most PAGE_MAX entries and PAGE_BYTES each."""
    pages, start, size = [], 0, PAGE_HEADROOM
    for i, e in enumerate(entries):
        need = len(compact(wire_entry(e))) + 1
        if i > start and (i - start == PAGE_MAX or size + need > PAGE_BYTES):
            pages.append((start, i))
            start, size = i, PAGE_HEADROOM
        size += need
    pages.append((start, len(entries)))
    return pages


class RateLimit:
    """At most `per_source` starts a minute from one address and `total` from all."""

    def __init__(self, now, per_source=RATE_PER_SOURCE, total=RATE_ALL):
        self.now, self.per_source, self.total = now, per_source, total
        self.times = collections.deque()  # (time, source)

    def allow(self, source):
        t = self.now()
        while self.times and self.times[0][0] <= t - 60:
            self.times.popleft()
        if len(self.times) >= self.total or sum(1 for _, s in self.times if s == source) >= self.per_source:
            return False
        self.times.append((t, source))
        return True


class StoreBackend:
    """The store: `data` is what it keeps (section 11), sessions and windows live in memory."""

    def __init__(self, data=None, name="Home Assistant", now=time.time, save=lambda data: None):
        self.data = data if data is not None else {"store": secrets.token_hex(8), "sites": {}, "forgotten": []}
        self.name, self.now, self.save = name, now, save
        self.sessions = {}  # sid -> session (dict)
        self.windows = {}  # handle -> {"ring": ring id hex, "until": time}
        self.limit = RateLimit(now)

    # ---- the person's side ----

    def sites(self):
        """A summary per site: no keys, no values."""
        return [{"ring": ring, "site": s["name"], "entries": len(s["entries"]), "complete_ms": s["complete_ms"],
                 "stopped": s["stopped"], "hub": s["hub"]["m"] if s["hub"] else None,
                 "roster": copy.deepcopy(list(s["roster"].values()))}
                for ring, s in self.data["sites"].items()]

    def rings_named(self, name):
        return [ring for ring, s in self.data["sites"].items() if s["name"] == name]

    def open_window(self, ring):
        """Opens a 10-minute restore window for a site; returns its handle."""
        if ring not in self.data["sites"]:
            raise KeyError(ring)
        self._drop_windows(ring)  # one window per site
        handle = secrets.token_hex(HANDLE_HEX // 2)
        self.windows[handle] = {"ring": ring, "until": self.now() + WINDOW_S}
        return handle

    def close_window(self, handle):
        """Closes a restore window before its ten minutes are up: its person left. A pairing
        started through it ends too, unless its code was typed (then only the board's Allow is
        left): nobody is there to type it any more."""
        self.windows.pop(handle, None)
        for sid in [sid for sid, p in self.sessions.items()
                    if p["op"] == "restore" and p["handle"] == handle and p["state"] in (COMMITTED, CODE)]:
            self._end(sid)

    def window_open(self, ring):
        self._expire()
        return any(w["ring"] == ring for w in self.windows.values())

    def forget(self, ring):
        """Deletes a site; later uploads for it get 410 (section 11)."""
        self.data["sites"].pop(ring, None)
        digest = forgotten_digest(ring)
        if digest not in self.data["forgotten"]:
            self.data["forgotten"].append(digest)
        self._drop_windows(ring)
        for sid in [sid for sid, p in self.sessions.items() if p["ring"] == ring]:
            self._end(sid)
        self.save(self.data)

    def remove_row(self, ring, member):
        """Removes a board from a site's list; it comes back if its hub reports it again."""
        site = self.data["sites"].get(ring)
        if site and site["roster"].pop(member, None) is not None:
            self.save(self.data)

    def waiting(self):
        """Pairings waiting for their code to be typed: [(sid, op, site name or None)]."""
        self._expire()
        return [(sid, p["op"], self.data["sites"].get(p["ring"], {}).get("name"))
                for sid, p in self.sessions.items() if p["state"] == CODE]

    def waiting_for(self, handle):
        """The restore pairing through window `handle` that waits for its code, or None."""
        self._expire()
        return next((sid for sid, p in self.sessions.items()
                     if p["op"] == "restore" and p["handle"] == handle and p["state"] == CODE), None)

    def type_code(self, sid, code):
        """The code read off the board, typed by the store's person: "match", "wrong" or "ended"."""
        self._expire()
        p = self.sessions.get(sid)
        if not p or p["state"] != CODE:
            return ENDED
        if hmac.compare_digest(str(code).strip().encode(), p["code"].encode()):
            p["state"] = ALLOWED
            return "match"
        p["tries"] += 1
        if p["tries"] >= CODE_TRIES:
            self._end(sid)
            return ENDED
        return "wrong"

    def refuse(self, sid):
        self._end(sid)

    def pairing(self, sid):
        """How a pairing stands, for the store's person to follow: (state, ring). state is
        "committed" (the board hasn't revealed yet), "code" (waiting for the code), "allowed"
        (typed; waiting for the board's Allow), "reading" (a restore downloading), "done", or
        "ended" (refused, expired or wrong three times). ring is the site a backup pairing added,
        or the site being restored; None before that."""
        self._expire()
        p = self.sessions.get(sid)
        return (ENDED, None) if p is None else (p["state"], p["ring"])

    # ---- HTTP ----

    def http(self, path, body, source):
        """One request: (status, content type, body)."""
        if len(body) > BODY_MAX:
            return _empty(413)
        self._expire()
        route = {"/ring/v1/store": self._upload, "/ring/v1/sites": self._sites,
                 "/ring/v1/pair/commit": self._commit, "/ring/v1/pair/reveal": self._reveal,
                 "/ring/v1/pair/invite": self._invite, "/ring/v1/pair/ask": self._ask,
                 "/ring/v1/pair/cancel": self._cancel, "/ring/v1/snapshot": self._snapshot}.get(path)
        if not route:
            return _empty(404)
        try:
            return route(body, source)
        except (ValueError, KeyError, TypeError, AttributeError):  # malformed, whatever the field
            return _empty(400)

    # ---- sessions and windows ----

    def _end(self, sid):
        self.sessions.pop(sid, None)

    def _drop_windows(self, ring):
        for h in [h for h, w in self.windows.items() if w["ring"] == ring]:
            del self.windows[h]

    def _expire(self):
        t = self.now()
        for sid in [sid for sid, p in self.sessions.items() if p["until"] <= t]:
            self._end(sid)
        for h in [h for h, w in self.windows.items() if w["until"] <= t]:
            del self.windows[h]

    def _session(self, msg):
        p = self.sessions.get(msg.get("sid"))
        if not isinstance(msg.get("sid"), str) or p is None:
            raise KeyError("no such session")
        return p

    def _finish(self, p, answer, state=DONE, keep_s=RETRY_S):
        """Gives a session its final answer, kept for retries; READING keeps it open for the snapshot."""
        p["state"], p["final"], p["until"] = state, answer, self.now() + keep_s
        return answer

    # ---- backing up (section 10) ----

    def _upload(self, body, source):
        if len(body) < 22:
            return _empty(400)
        ring_id = body[2:10]
        ring = ring_id.hex()
        site = self.data["sites"].get(ring)
        if site is None:
            return _empty(410 if forgotten_digest(ring) in self.data["forgotten"] else 400)
        key = store_key(bytes.fromhex(site["key"]), ring_id)
        plain = open_box(key, "U", ring_id, body)
        if plain is None:
            return _empty(400)
        msg = decode_upload(plain)
        if site["hub"] is None or hub_cmp(msg["hub"], site["hub"]) > 0:
            site["hub"] = copy.deepcopy(msg["hub"])
        # The one rule: a box counts if it starts no later than what the store holds for its epoch.
        held = site["ack"] if msg["epoch"] == site["epoch"] else 0
        accepted = msg["after"] <= held
        if accepted:
            self._merge(site, msg["e"])
            site["name"] = self._site_name(site)
            site["epoch"], site["ack"], site["stopped"] = msg["epoch"], msg["upto"], msg["stop"]
            if not msg["more"]:
                site["complete_ms"] = int(self.now() * 1000)
            if msg["from"] == site["hub"]["m"] and msg.get("roster"):
                self._roster(site, msg["roster"])
        self.save(self.data)  # saved before the acknowledgement leaves
        ack = {"v": 1, "req": msg["req"], "epoch": site["epoch"], "ack": site["ack"] if accepted else 0}
        return 200, "application/octet-stream", seal(key, "A", ring_id, compact(ack))

    @staticmethod
    def _merge(site, incoming):
        where = {slot(e): i for i, e in enumerate(site["entries"])}
        for e in incoming:
            e = wire_entry(e)
            i = where.get(slot(e))
            if i is not None:
                if stamp_order(e["t"]) > stamp_order(site["entries"][i]["t"]):
                    site["entries"][i] = e
            elif len(site["entries"]) < MAX_ENTRIES:  # a full ring: the hub can't hold more either
                where[slot(e)] = len(site["entries"])
                site["entries"].append(e)
                if e["s"] == "p" and e["q"] not in site["profiles"]:
                    site["profiles"].append(e["q"])

    @staticmethod
    def _site_name(site):
        """The site's own name setting (`site`/`name`, profile scope), newest first; else the name
        the site gave when it paired (section 11): a rename on a board reaches the store's lists."""
        names = [e for e in site["entries"] if e["s"] == "p" and e["n"] == "site" and e["k"] == "name"
                 and isinstance(e.get("v"), str) and e["v"] and not e.get("d")]
        return max(names, key=lambda e: stamp_order(e["t"]))["v"] if names else site["name"]

    def _roster(self, site, rows):
        now_ms = int(self.now() * 1000)
        for r in rows:
            site["roster"][r["m"]] = {"m": r["m"], "dev": r["dev"], "name": r["name"], "build": r["build"],
                                      "ip": r["ip"], "seen_ms": now_ms - r["age"] * 1000}
        if len(site["roster"]) > ROSTER_MAX:  # the longest unseen go first
            keep = sorted(site["roster"].values(), key=lambda r: r["seen_ms"], reverse=True)[:ROSTER_MAX]
            site["roster"] = {r["m"]: r for r in keep}

    # ---- restore: the open windows (section 12) ----

    def _sites(self, body, source):
        if not self.limit.allow(source):
            return _empty(429)
        if json.loads(body or b"{}").get("v") != 2:
            return _empty(400)
        sites = [{"site": self.data["sites"][w["ring"]]["name"], "h": h} for h, w in self.windows.items()
                 if w["ring"] in self.data["sites"]]
        return _json(200, {"v": 2, "sites": sites})

    # ---- pairing version 2, the store as responder (section 10) ----

    def _commit(self, body, source):
        msg = json.loads(body)
        if (msg.get("v") != 2 or msg.get("op") not in pairing2.OPS or msg.get("role") != "board"
                or not isinstance(msg.get("site"), str)):
            return _empty(400)
        commit = bytes.fromhex(msg["commit"])
        if len(commit) != 32:
            return _empty(400)
        if not self.limit.allow(source):
            return _empty(429)
        ring = None
        if msg["op"] == "restore":
            window = self.windows.get(msg["site"])
            if not window:
                return _empty(404)
            ring = window["ring"]
        elif msg["site"] != "":
            return _empty(400)
        open_ = [p for p in self.sessions.values() if p["state"] != DONE]
        if len(open_) >= SESSIONS_MAX or any(p["op"] == msg["op"] and p["handle"] == msg["site"] for p in open_):
            return _empty(409)  # one backup pairing at a time, and one per restore window
        private, pub = x25519_pair()
        nonce = secrets.token_bytes(16)
        sid = secrets.token_hex(8)
        self.sessions[sid] = {"op": msg["op"], "handle": msg["site"], "ring": ring, "commit": commit,
                              "private": private, "pub_r": pub, "nonce_r": nonce, "state": COMMITTED,
                              "tries": 0, "until": self.now() + SESSION_S, "final": None}
        return _json(200, {"v": 2, "sid": sid, "role": "store", "pub": pub.hex(), "nonce": nonce.hex()})

    def _reveal(self, body, source):
        msg = json.loads(body)
        p = self._session(msg)
        pub_i, nonce_i = bytes.fromhex(msg["pub"]), bytes.fromhex(msg["nonce"])
        if p["state"] != COMMITTED:
            # A retried reveal with the same values gets the same answer.
            return _json(200, {"v": 2}) if p.get("reveal") == (pub_i, nonce_i) else _empty(403)
        ctx = pairing2.context(p["op"], p["handle"], "board", "store")
        if len(pub_i) != 32 or len(nonce_i) != 16 or pairing2.commit(ctx, pub_i, nonce_i) != p["commit"]:
            self._end(msg["sid"])
            return _empty(403)
        trans = pairing2.transcript(ctx, pub_i, p["pub_r"], nonce_i, p["nonce_r"])
        try:
            p["key"] = pairing2.key(p["private"], pub_i, trans)
        except ValueError:
            self._end(msg["sid"])
            return _empty(403)
        p.update(code=pairing2.code(trans), state=CODE, reveal=(pub_i, nonce_i))
        return _json(200, {"v": 2})

    def _wait_or_final(self, p, op):
        """The answer for a session that can't go on yet, or None if it is allowed to."""
        if p["op"] != op:
            return _empty(403)
        if p["final"] is not None:
            return p["final"]
        if p["state"] == CODE:
            return _json(202, {"v": 2, "wait": True})
        return None if p["state"] == ALLOWED else _empty(403)

    def _invite(self, body, source):
        msg = json.loads(body)
        p = self._session(msg)
        answer = self._wait_or_final(p, "backup")
        if answer:
            return answer
        inv = open_json(p["key"], "I", ZERO_RING, msg["box"])
        if not invitation_valid(inv) or not text_ok(inv.get("site"), 63) or (
                inv["ring"] not in self.data["sites"] and len(self.data["sites"]) >= SITES_MAX):
            self._end(msg["sid"])
            return _empty(403)
        ring = inv["ring"]
        old = self.data["sites"].get(ring)
        same = old is not None and old["key"] == inv["key"]  # backed up again: keep the copy
        self.data["sites"][ring] = {
            "key": inv["key"], "name": inv["site"], "profiles": old["profiles"] if same else [inv["prof"]],
            "entries": old["entries"] if same else [], "hub": copy.deepcopy(inv["hub"]),
            "roster": old["roster"] if same else {}, "epoch": old["epoch"] if same else "",
            "ack": old["ack"] if same else 0, "complete_ms": old["complete_ms"] if same else 0, "stopped": False}
        if forgotten_digest(ring) in self.data["forgotten"]:
            self.data["forgotten"].remove(forgotten_digest(ring))
        p["ring"] = ring  # for pairing(): the site this backup pairing added
        self.save(self.data)
        joined = compact({"v": 2, "store": self.data["store"], "name": self.name})
        return self._finish(p, _json(200, {"v": 2, "box": seal(p["key"], "J", ZERO_RING, joined).hex()}))

    def _ask(self, body, source):
        msg = json.loads(body)
        p = self._session(msg)
        answer = self._wait_or_final(p, "restore")
        if answer:
            return answer
        site = self.data["sites"].get(p["ring"])
        if site is None or not restorer_valid(open_json(p["key"], "J", ZERO_RING, msg["box"])):
            self._end(msg["sid"])
            return _empty(403)
        entries = sorted((copy.deepcopy(e) for e in site["entries"]), key=slot)
        p["snapshot"] = {"entries": entries, "digest": snapshot_digest(entries), "pages": _pages(entries)}
        inv = {"v": 1, "ring": p["ring"], "key": site["key"], "hub": site["hub"], "prof": site["profiles"][0],
               "from": self.data["store"]}
        self.windows.pop(p["handle"], None)  # one restore per window
        answer = _json(200, {"v": 2, "box": seal(p["key"], "I", ZERO_RING, compact(inv)).hex()})
        return self._finish(p, answer, READING, SESSION_S)

    def _snapshot(self, body, source):
        msg = json.loads(body)
        p = self._session(msg)
        if p["state"] != READING:
            return _empty(403)
        req = open_json(p["key"], "P", ZERO_RING, msg["box"])
        if not isinstance(req, dict) or req.get("v") != 2 or type(req.get("page")) is not int:
            return _empty(400)
        snap = p["snapshot"]
        pages = snap["pages"]
        n = req["page"]
        if not 0 <= n < len(pages):
            return _empty(400)
        start, end = pages[n]
        page = {"v": 2, "page": n, "of": len(pages), "count": len(snap["entries"]), "sha256": snap["digest"],
                "e": snap["entries"][start:end]}
        return _json(200, {"v": 2, "box": seal(p["key"], "S", ZERO_RING, compact(page)).hex()})

    def _cancel(self, body, source):
        msg = json.loads(body)
        p = self._session(msg)
        if "key" not in p or open_box(p["key"], "C", ZERO_RING, bytes.fromhex(msg["box"])) is None:
            return _empty(403)
        self._end(msg["sid"])
        return _empty(200)
