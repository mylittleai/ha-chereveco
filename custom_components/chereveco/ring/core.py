"""The settings ring's protocol core in plain Python (docs/ring-protocol.md sections 1-7).

No Home Assistant import and no I/O: the cryptography, stamps and clock, entries, the hub record,
a member's copy of the ring (Node) and the sync exchange. bin/ring_peer.py, bin/flash-secrets and
the Home Assistant integration (ha-chereveco, which carries an identical copy of this package)
build on it. Its only dependency is `cryptography`, which Home Assistant already has.
"""

import copy
import hashlib
import json
import re
import secrets
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Protocol constants (docs/ring-protocol.md; platform/include/ring.h).
RING_PORT = 7741
PAGE_MAX = 64
PLAIN_MAX = 16384
MAX_ENTRIES = 256
TEXT_MAX = 511
FUTURE_MS = 24 * 60 * 60 * 1000
MS_MAX = (1 << 48) - 1
BOX_VERSION = 1
BOX_OVERHEAD = 1 + 1 + 8 + 12 + 16
MSG_HEADROOM = 1024
PAIR_TIMEOUT_S = 600

ID_RE = re.compile(r"[0-9a-f]{16}\Z")
PROFILE_RE = re.compile(r"[0-9a-f]{8}\Z")
NAME_RE = re.compile(r"[a-z0-9_]{1,15}\Z")
DEVICE_RE = re.compile(r"[a-z0-9-]{1,15}\Z")
NAME_MAX = 24  # a board's name, in bytes
BUILD_MAX = 47  # a board's firmware version, in bytes


def text_ok(value, most):
    """1 to `most` bytes of UTF-8 with no control characters (ring_roster_text_valid)."""
    return (isinstance(value, str) and 0 < len(value.encode()) <= most
            and not any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value))


# ---- cryptography (sections 5 and 7) ----

def hkdf(salt, ikm, info):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(ikm)


def sync_key(ring_key, ring_id):
    return hkdf(ring_id, ring_key, b"chereveco ring v1 sync")


def seal(key, kind, ring_id, plain, nonce=None):
    header = bytes([BOX_VERSION]) + kind.encode() + ring_id
    nonce = nonce or secrets.token_bytes(12)
    return header + nonce + AESGCM(key).encrypt(nonce, plain, header)


def open_box(key, kind, ring_id, box):
    """The plaintext, or None if the box isn't a good one of this kind for this ring."""
    if len(box) < BOX_OVERHEAD or box[0] != BOX_VERSION or box[1:2] != kind.encode() or box[2:10] != ring_id:
        return None
    try:
        plain = AESGCM(key).decrypt(box[10:22], box[22:], box[:10])
    except Exception:
        return None
    return plain if len(plain) <= PLAIN_MAX else None


def x25519_pair():
    private = X25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, public


def pair_commit(pub, nonce):
    return hashlib.sha256(b"chereveco pair v1 commit" + pub + nonce).digest()


def six_digits(digest):
    """A pairing code: the digest's first 4 bytes, big-endian, modulo 1 000 000, as 6 digits."""
    return f"{int.from_bytes(digest[:4], 'big') % 1000000:06d}"


def pair_code(pub_i, pub_r, nonce_i, nonce_r):
    return six_digits(hashlib.sha256(b"chereveco pair v1 code" + pub_i + pub_r + nonce_i + nonce_r).digest())


def pair_key(private, peer_pub, pub_i, pub_r, nonce_i, nonce_r):
    shared = private.exchange(X25519PublicKey.from_public_bytes(peer_pub))
    return hkdf(pub_i + pub_r + nonce_i + nonce_r, shared, b"chereveco pair v1 key")


# ---- stamps, the clock, entries and the hub record (sections 2-4) ----

def stamp_valid(t):
    return (isinstance(t, list) and len(t) == 3 and type(t[0]) is int and 0 <= t[0] <= MS_MAX
            and type(t[1]) is int and 0 <= t[1] <= 65535 and isinstance(t[2], str) and ID_RE.match(t[2]))


def stamp_order(t):
    return (t[0], t[1], t[2])


class Clock:
    def __init__(self, member, l=0, c=0):
        self.member, self.l, self.c = member, l, c

    def _step(self, l, c):
        if c > 65535:
            l, c = l + 1, 0
        self.l, self.c = l, c

    def tick(self, pt):
        l = max(self.l, pt)
        self._step(l, self.c + 1 if l == self.l else 0)
        return [self.l, self.c, self.member]

    def observe(self, t, pt):
        if not acceptable(t, pt):
            return False
        lm, cm = t[0], t[1]
        l = max(self.l, lm, pt)
        if l == self.l and l == lm:
            c = max(self.c, cm) + 1
        elif l == self.l:
            c = self.c + 1
        elif l == lm:
            c = cm + 1
        else:
            c = 0
        self._step(l, c)
        return True


def acceptable(t, pt):
    return t[0] <= MS_MAX and (pt == 0 or t[0] <= pt + FUTURE_MS)


def qual_valid(scope, q):
    if not isinstance(q, str) or len(q) > 31:
        return False
    if scope == "p":
        return bool(PROFILE_RE.match(q))
    if scope == "b":
        return bool(ID_RE.match(q))
    if scope == "h":
        return len(q) > 9 and q[8] == "/" and bool(PROFILE_RE.match(q[:8])) and bool(DEVICE_RE.match(q[9:]))
    return False


def entry_valid(e, wire=False):
    """An entry's slot and value against section 3; from the wire, board entries are refused."""
    scope = e.get("s")
    if scope not in (("p", "h") if wire else ("p", "h", "b")):
        return False
    if not qual_valid(scope, e.get("q")) or not stamp_valid(e.get("t")):
        return False
    if not isinstance(e.get("n"), str) or not NAME_RE.match(e["n"]):
        return False
    if not isinstance(e.get("k"), str) or not NAME_RE.match(e["k"]):
        return False
    if "x" in e and e["x"] != 1:
        return False
    if "d" in e:
        return e["d"] == 1 and "v" not in e
    v = e.get("v")
    if type(v) is int:
        return -2 ** 31 <= v < 2 ** 31
    if isinstance(v, str):
        data = v.encode("utf-8", "surrogatepass")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return len(data) <= TEXT_MAX and "\0" not in v
    return False


def wire_entry(e):
    """An entry as it travels: no bookkeeping."""
    return {k: e[k] for k in ("s", "q", "n", "k", "t", "v", "d", "x") if k in e}


def slot(e):
    return (e["s"], e["q"], e["n"], e["k"])


def hub_cmp(a, b):
    """Positive if record a wins over b (section 4)."""
    if a["no"] != b["no"]:
        return 1 if a["no"] > b["no"] else -1
    if a["m"] != b["m"]:
        return 1 if a["m"] < b["m"] else -1
    sa, sb = stamp_order(a["t"]), stamp_order(b["t"])
    return (sa > sb) - (sa < sb)


def hub_valid(h):
    return (isinstance(h, dict) and type(h.get("no")) is int and 1 <= h["no"] < 2 ** 32
            and isinstance(h.get("m"), str) and ID_RE.match(h["m"]) and isinstance(h.get("a"), str)
            and 3 <= len(h["a"]) <= 63 and ":" in h["a"] and all(" " < ch <= "~" for ch in h["a"])
            and stamp_valid(h.get("t")))


def entry_size(e):
    v = e.get("v")
    return 200 + (6 * len(v.encode()) if isinstance(v, str) else 16)


class Node:
    """One member's copy of the ring and where it is up to with the hub (ring_node_t)."""

    def __init__(self, state):
        self.member = state["member"]
        self.profile = state["profile"]
        self.device = state["device"]
        self.epoch = state["epoch"]
        self.seq = state["seq"]
        self.clock = Clock(self.member, *state["clock"])
        self.hub = copy.deepcopy(state["hub"])
        self.cur_epoch = state["cur"]["epoch"]
        self.cur_seq = state["cur"]["seq"]
        self.push_all = state["push_all"]
        self.push_from = state["push_from"]
        self.entries = copy.deepcopy(state["entries"])
        self.sent, self.next_push_from, self.request_more, self.reply_more = [], 0, False, False
        # What a request says of this member, for the hub's roster (section 6); None to leave out.
        self.name, self.build = None, None

    def state(self):
        return {
            "member": self.member, "profile": self.profile, "device": self.device,
            "epoch": self.epoch, "seq": self.seq, "clock": [self.clock.l, self.clock.c],
            "hub": copy.deepcopy(self.hub), "cur": {"epoch": self.cur_epoch, "seq": self.cur_seq},
            "push_all": self.push_all, "push_from": self.push_from, "entries": copy.deepcopy(self.entries),
        }

    def find(self, key):
        for i, e in enumerate(self.entries):
            if slot(e) == key:
                return i
        return -1

    def _store(self, e, unsent):
        i = self.find(slot(e))
        if i < 0:
            if len(self.entries) >= MAX_ENTRIES:
                return False
            self.entries.append({})
            i = len(self.entries) - 1
        self.seq += 1
        self.entries[i] = dict(wire_entry(e), seq=self.seq, unsent=unsent)
        return True

    def merge(self, e, pt):
        if not entry_valid(e, wire=True):
            return "invalid"
        if not self.clock.observe(e["t"], pt):
            return "future"
        i = self.find(slot(e))
        if i >= 0 and stamp_order(e["t"]) <= stamp_order(self.entries[i]["t"]):
            return "unchanged"
        return "merged" if self._store(e, False) else "full"

    def qualifier(self, scope):
        return {"p": self.profile, "h": f"{self.profile}/{self.device}", "b": self.member}[scope]

    def edit(self, scope, ns, key, value, secret, pt):
        """A local edit; value None deletes (keeping the slot's secret flag)."""
        e = {"s": scope, "q": self.qualifier(scope), "n": ns, "k": key, "t": [0, 0, self.member]}
        i = self.find(slot(e))
        if value is None:
            e["d"] = 1
            secret = i >= 0 and self.entries[i].get("x") == 1
        else:
            e["v"] = value
        if secret:
            e["x"] = 1
        if not entry_valid(e):
            raise ValueError("not a valid edit")
        e["t"] = self.clock.tick(pt)
        if not self._store(e, True):
            raise ValueError("the ring is full")

    def _header(self, pt, request):
        msg = {"v": 1, "from": self.member}
        if request:
            msg.update(dev=self.device, prof=self.profile)
            msg.update({k: v for k, v in (("name", self.name), ("build", self.build)) if v})
        msg.update(now=self.clock.tick(pt), hub=copy.deepcopy(self.hub))
        return msg

    def request(self, pt):
        msg = self._header(pt, True)
        msg["cur"] = {"epoch": self.cur_epoch, "seq": self.cur_seq}
        self.sent, self.request_more, out, size = [], False, [], MSG_HEADROOM
        i = self.push_from if self.push_all else 0
        while i < len(self.entries):
            e = self.entries[i]
            if e["s"] != "b" and (self.push_all or e["unsent"]):
                need = entry_size(e)
                if len(out) == PAGE_MAX or size + need > PLAIN_MAX:
                    self.request_more = True
                    break
                size += need
                self.sent.append((i, list(e["t"])))
                out.append(wire_entry(e))
            i += 1
        self.next_push_from = i
        msg.update(e=out, more=self.request_more)
        return msg

    def serve(self, req, pt):
        """Merges a request and builds the reply. Returns (reply, entries refused)."""
        refused = 0
        if hub_cmp(req["hub"], self.hub) > 0:
            self.hub = copy.deepcopy(req["hub"])
        self.clock.observe(req["now"], pt)
        for e in req["e"]:
            if self.merge(e, pt) not in ("merged", "unchanged"):
                refused += 1
        reply = self._header(pt, False)
        since = req["cur"]["seq"] if req["cur"]["epoch"] == self.epoch else 0
        changed = sorted((e for e in self.entries if e["seq"] > since and e["s"] != "b"), key=lambda e: e["seq"])
        asked = {(slot(e), tuple(e["t"])) for e in req["e"]}
        out, size, cursor, k = [], MSG_HEADROOM, since, 0
        while k < len(changed):
            e = changed[k]
            if (slot(e), tuple(e["t"])) not in asked:
                need = entry_size(e)
                if len(out) == PAGE_MAX or size + need > PLAIN_MAX:
                    break
                size += need
                out.append(wire_entry(e))
            cursor = e["seq"]
            k += 1
        more = k < len(changed)
        reply.update(cur={"epoch": self.epoch, "seq": cursor if more else self.seq}, e=out, more=more)
        return reply, refused

    def apply(self, reply, pt):
        refused = 0
        if hub_cmp(reply["hub"], self.hub) > 0:
            self.hub = copy.deepcopy(reply["hub"])
        self.clock.observe(reply["now"], pt)
        for e in reply["e"]:
            if self.merge(e, pt) not in ("merged", "unchanged"):
                refused += 1
        for i, t in self.sent:
            if self.entries[i]["t"] == t:
                self.entries[i]["unsent"] = False
        self.sent = []
        if self.push_all:
            self.push_from = self.next_push_from
            self.push_all = self.request_more
        if reply["cur"]["epoch"] != self.cur_epoch:
            self.cur_epoch, self.push_all, self.push_from = reply["cur"]["epoch"], True, 0
        self.cur_seq = reply["cur"]["seq"]
        self.reply_more = reply["more"]
        return refused

    def pending(self):
        return (self.push_all or self.request_more or self.reply_more
                or any(e["unsent"] and e["s"] != "b" for e in self.entries))


def decode_sync(data, request):
    """A sync message from the wire, checked as ring_wire_decode_sync does; ValueError if bad."""
    if len(data) > PLAIN_MAX:
        raise ValueError("too long")
    msg = json.loads(data)
    if not isinstance(msg, dict) or msg.get("v") != 1:
        raise ValueError("not version 1")
    cur, entries = msg.get("cur"), msg.get("e")
    ok = (isinstance(msg.get("from"), str) and ID_RE.match(msg["from"]) and stamp_valid(msg.get("now"))
          and hub_valid(msg.get("hub")) and isinstance(cur, dict) and isinstance(cur.get("epoch"), str)
          and (cur["epoch"] == "" or ID_RE.match(cur["epoch"])) and type(cur.get("seq")) is int
          and 0 <= cur["seq"] < 2 ** 32 and isinstance(entries, list) and isinstance(msg.get("more"), bool))
    if ok and request:
        ok = (isinstance(msg.get("dev"), str) and DEVICE_RE.match(msg["dev"])
              and isinstance(msg.get("prof"), str) and PROFILE_RE.match(msg["prof"]))
        # These only describe the member: a broken one is dropped, not the message.
        for field, most in (("name", NAME_MAX), ("build", BUILD_MAX)):
            if field in msg and not text_ok(msg[field], most):
                del msg[field]
    if not ok or len(entries) > PAGE_MAX or not all(isinstance(e, dict) and entry_valid(e, wire=True) for e in entries):
        raise ValueError("a field is missing or wrong")
    return msg


def now_ms():
    return int(time.time() * 1000)


def fresh_node(device, profile, hub):
    """A new member's state, as Node takes it."""
    member = secrets.token_hex(8)
    return {"member": member, "profile": profile, "device": device, "epoch": secrets.token_hex(8), "seq": 0,
            "clock": [0, 0], "hub": hub, "cur": {"epoch": "", "seq": 0}, "push_all": False, "push_from": 0,
            "entries": []}
