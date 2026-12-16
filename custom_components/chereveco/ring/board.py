"""A board's side of the store (docs/ring-protocol.md sections 10-12): the hub's roster and its
uploads, pairing version 2 as the initiator, and a restore's download, checks and commit.

No I/O of its own: the caller passes `post_json(path, obj) -> (status, obj)` and
`post_box(path, box) -> (status, body)`, so the same code runs against the boards' HTTP, Home
Assistant's views or, in tests, a StoreBackend in the same process.
"""

import copy
import secrets
import time

from . import pairing2
from .core import (ID_RE, MSG_HEADROOM, PAGE_MAX, PLAIN_MAX, acceptable, entry_size, entry_valid, fresh_node,
                   now_ms as wall_ms, open_box, seal, wire_entry, x25519_pair)
from .pairing2 import ZERO_RING
from .store_wire import (ROSTER_MAX, SESSION_S, compact, decode_ack, invitation_valid, open_json, snapshot_digest,
                         store_key)


class Roster:
    """What a hub knows of each member that has synced with it (section 10, `roster`)."""

    def __init__(self, now=time.time):
        self.now, self.rows = now, {}

    def note(self, member, dev, name, build, ip):
        self.rows[member] = {"m": member, "dev": dev, "name": name, "build": build, "ip": ip, "at": self.now()}
        if len(self.rows) > ROSTER_MAX:
            oldest = min(self.rows.values(), key=lambda r: r["at"])
            del self.rows[oldest["m"]]

    def report(self):
        t = self.now()
        return [{"m": r["m"], "dev": r["dev"], "name": r["name"], "build": r["build"],
                 "age": max(0, int(t - r["at"])), "ip": r["ip"]} for r in self.rows.values()]


class Uploader:
    """The hub's backup to a store (section 10). `state` persists between rounds:
    {"epoch": the epoch of the last acknowledgement, "ack": its seq, "complete_ms": time}."""

    def __init__(self, state=None):
        self.state = state or {"epoch": "", "ack": 0, "complete_ms": 0}

    def behind(self, node):
        """Changes not yet acknowledged by the store."""
        return node.seq - (self.state["ack"] if self.state["epoch"] == node.epoch else 0)

    def build(self, node, after, roster, now_stamp, stop=False):
        """One `U` (as a dict) with every profile and hardware entry after `after`, in seq order."""
        changed = sorted((e for e in node.entries if e["seq"] > after and e["s"] != "b"), key=lambda e: e["seq"])
        out, size, upto = [], MSG_HEADROOM + (len(compact(roster)) if roster else 0), node.seq
        more = False
        for e in ([] if stop else changed):
            need = entry_size(e)
            if len(out) == PAGE_MAX or size + need > PLAIN_MAX:
                more = True
                break
            size += need
            out.append(dict(wire_entry(e), seq=e["seq"]))
        if more:
            upto = out[-1]["seq"]
        msg = {"v": 1, "req": secrets.token_hex(8), "from": node.member, "hub": copy.deepcopy(node.hub),
               "now": now_stamp, "epoch": node.epoch, "after": after, "e": out, "upto": upto,
               "more": more, "stop": stop}
        if roster:
            msg["roster"] = roster
        return msg

    def run(self, node, ring_id, ring_key, post_box, roster=None, stop=False, now_ms=wall_ms, rounds=50):
        """Backs up until complete. Returns "complete", "gone" (410), or "failed"."""
        key = store_key(ring_key, ring_id)
        after = self.state["ack"] if self.state["epoch"] == node.epoch else 0
        first = True
        for _ in range(rounds):
            msg = self.build(node, after, roster.report() if (roster and first) else None,
                             node.clock.tick(now_ms()), stop)
            status, body = post_box("/ring/v1/store", seal(key, "U", ring_id, compact(msg)))
            if status == 410:
                return "gone"
            if status != 200:
                return "failed"
            plain = open_box(key, "A", ring_id, body)
            if plain is None:
                return "failed"
            try:
                ack = decode_ack(plain, msg["req"])
            except ValueError:
                return "failed"  # not the answer to this upload (a replay, or garbage)
            first = False
            if ack["epoch"] != node.epoch or ack["ack"] != msg["upto"]:
                after = 0  # the store lost track or holds another epoch: start again
                self.state.update(epoch=node.epoch, ack=0)
                continue
            self.state.update(epoch=node.epoch, ack=ack["ack"])
            if not msg["more"]:
                self.state["complete_ms"] = now_ms()
                return "complete"
            after = ack["ack"]
        return "failed"


# ---- pairing version 2, the board as initiator ----

class PairFailed(Exception):
    pass


def pair(post_json, op, site, show_code, allowed):
    """Commit and reveal with a store. show_code(code) puts the code on the board's screen;
    allowed() blocks until the board's person taps Allow (True) or not (False). Returns the
    session id and the pairing key, after Allow."""
    private, pub_i = x25519_pair()
    nonce_i = secrets.token_bytes(16)
    ctx = pairing2.context(op, site, "board", "store")
    status, r = post_json("/ring/v1/pair/commit", {"v": 2, "op": op, "site": site, "role": "board",
                                                   "commit": pairing2.commit(ctx, pub_i, nonce_i).hex()})
    if status != 200 or r.get("v") != 2 or r.get("role") != "store":
        raise PairFailed(f"the store refused the commit (HTTP {status})")
    sid, pub_r, nonce_r = r["sid"], bytes.fromhex(r["pub"]), bytes.fromhex(r["nonce"])
    status, _ = post_json("/ring/v1/pair/reveal", {"v": 2, "sid": sid, "pub": pub_i.hex(), "nonce": nonce_i.hex()})
    if status != 200:
        raise PairFailed(f"the store refused the reveal (HTTP {status})")
    trans = pairing2.transcript(ctx, pub_i, pub_r, nonce_i, nonce_r)
    try:
        key = pairing2.key(private, pub_r, trans)
    except ValueError:
        raise PairFailed("the store's key is not a usable one") from None
    show_code(pairing2.code(trans))
    if not allowed():
        post_json("/ring/v1/pair/cancel", {"v": 2, "sid": sid, "box": seal(key, "C", ZERO_RING, b'{"v":1}').hex()})
        raise PairFailed("not allowed on the board")
    return sid, key


def _poll(post_json, path, sid, box, wait, deadline):
    while True:
        status, r = post_json(path, {"v": 2, "sid": sid, "box": box})
        if status == 202 and time.time() < deadline:
            wait()
            continue
        if status != 200:
            raise PairFailed(f"the store said no (HTTP {status})")
        return r


def back_up_to(post_json, show_code, allowed, invitation, wait=lambda: time.sleep(1)):
    """Backup pairing (section 10): sends the site's invitation once the code is typed in the
    store. invitation is section 7's I content plus "site". Returns the store's J content."""
    deadline = time.time() + SESSION_S
    sid, key = pair(post_json, "backup", "", show_code, allowed)
    box = seal(key, "I", ZERO_RING, compact(invitation)).hex()
    r = _poll(post_json, "/ring/v1/pair/invite", sid, box, wait, deadline)
    joined = open_json(key, "J", ZERO_RING, r["box"])
    if not isinstance(joined, dict) or joined.get("v") != 2 or not ID_RE.match(joined.get("store", "")):
        raise PairFailed("the store's answer didn't open")
    return joined


class RestoreFailed(Exception):
    pass


def restore_from(post_json, handle, me, show_code, allowed, pt, wait=lambda: time.sleep(1)):
    """Restore (section 12): pairs for the window `handle`, asks, downloads and checks the
    snapshot. me = {"m", "dev", "name", "build"}; pt is the board's clock in ms (0 if unset).
    Returns (invitation, entries), ready to commit; nothing is written here."""
    deadline = time.time() + SESSION_S
    sid, key = pair(post_json, "restore", handle, show_code, allowed)
    box = seal(key, "J", ZERO_RING, compact(dict(me, v=2))).hex()
    r = _poll(post_json, "/ring/v1/pair/ask", sid, box, wait, deadline)
    inv = open_json(key, "I", ZERO_RING, r["box"])
    if not invitation_valid(inv):
        raise RestoreFailed("the store's invitation didn't open")
    entries, n, of, count, digest = [], 0, 1, None, None
    while n < of:
        page_box = seal(key, "P", ZERO_RING, compact({"v": 2, "page": n})).hex()
        status, r = post_json("/ring/v1/snapshot", {"v": 2, "sid": sid, "box": page_box})
        if status != 200:
            raise RestoreFailed(f"the snapshot stopped at page {n} (HTTP {status})")
        page = open_json(key, "S", ZERO_RING, r["box"])
        if not isinstance(page, dict) or page.get("page") != n or (count is not None and
                                                                  (page["count"], page["sha256"], page["of"]) != (count, digest, of)):
            raise RestoreFailed(f"page {n} doesn't belong to this snapshot")
        of, count, digest = page["of"], page["count"], page["sha256"]
        entries += page["e"]
        n += 1
    if len(entries) != count or snapshot_digest(entries) != digest:
        raise RestoreFailed("the snapshot's count or digest doesn't match")
    for e in entries:
        if not entry_valid(e, wire=True) or not acceptable(e["t"], pt):
            raise RestoreFailed("an entry in the snapshot is not valid here")
    return inv, entries


def restored_node(inv, entries, member, device):
    """A member's state (bin/ring_peer.py's node) holding the restored ring, for one write."""
    node = fresh_node(device, inv["prof"], copy.deepcopy(inv["hub"]))
    node["member"] = member
    node["entries"] = [dict(wire_entry(e), seq=i + 1, unsent=False) for i, e in enumerate(entries)]
    node["seq"] = len(node["entries"])
    return node
