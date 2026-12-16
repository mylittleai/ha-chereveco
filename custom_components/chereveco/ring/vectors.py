"""Test vectors for the store's protocol (docs/ring-protocol.md sections 10-12), made from fixed
inputs so that any implementation (the boards' C, ha-chereveco) can reproduce them exactly.

    python -m ring.vectors > deployments/host/fixtures/ring/store-vectors.json   (from tools/)

tests/test_vectors.py checks that the committed file still matches what this makes.
"""

import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from . import pairing2
from .core import seal
from .store_wire import compact, snapshot_digest, store_key

RING_ID = bytes.fromhex("0102030405060708")
RING_KEY = bytes(range(32))
NONCE = bytes.fromhex("a0a1a2a3a4a5a6a7a8a9aaab")
PRIVATE_I = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")  # RFC 7748 6.1
PRIVATE_R = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
NONCE_I = bytes(range(16))
NONCE_R = bytes(range(16, 32))
HANDLE = "0a0b0c0d"

ENTRIES = [
    {"s": "p", "q": "0a1b2c3d", "n": "site", "k": "name", "t": [1800000000000, 0, "1111111111111111"], "v": "Example"},
    {"s": "h", "q": "0a1b2c3d/s3-lcd-43", "n": "display", "k": "bright", "t": [1800000000001, 2, "2222222222222222"], "v": 70},
    {"s": "p", "q": "0a1b2c3d", "n": "ha", "k": "token", "t": [1800000000002, 0, "1111111111111111"], "v": "tokén", "x": 1},
    {"s": "p", "q": "0a1b2c3d", "n": "old", "k": "gone", "t": [1800000000003, 1, "2222222222222222"], "d": 1},
]


def public(private):
    return X25519PrivateKey.from_private_bytes(private).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def pairing(op, site):
    ctx = pairing2.context(op, site, "board", "store")
    pub_i, pub_r = public(PRIVATE_I), public(PRIVATE_R)
    trans = pairing2.transcript(ctx, pub_i, pub_r, NONCE_I, NONCE_R)
    key_i = pairing2.key(X25519PrivateKey.from_private_bytes(PRIVATE_I), pub_r, trans)
    key_r = pairing2.key(X25519PrivateKey.from_private_bytes(PRIVATE_R), pub_i, trans)
    assert key_i == key_r
    return {"op": op, "site": site, "context": ctx.hex(), "commit": pairing2.commit(ctx, pub_i, NONCE_I).hex(),
            "code": pairing2.code(trans), "pair_key": key_i.hex()}


def make():
    skey = store_key(RING_KEY, RING_ID)
    upload = {"v": 1, "req": "00112233aabbccdd", "from": "1111111111111111",
              "hub": {"no": 1, "m": "1111111111111111", "a": "board-a:7741", "t": [1800000000000, 0, "1111111111111111"]},
              "now": [1800000000010, 0, "1111111111111111"], "epoch": "eeeeeeeeeeeeeeee", "after": 0,
              "e": [dict(e, seq=i + 1) for i, e in enumerate(ENTRIES)], "upto": 4,
              "roster": [{"m": "2222222222222222", "dev": "s3-lcd-43", "name": "Board B", "build": "v0.9-212-gac2af25",
                          "age": 12, "ip": "192.0.2.11"}], "more": False, "stop": False}
    ack = {"v": 1, "req": "00112233aabbccdd", "epoch": "eeeeeeeeeeeeeeee", "ack": 4}
    restore = pairing("restore", HANDLE)
    pkey = bytes.fromhex(restore["pair_key"])
    page = {"v": 2, "page": 0, "of": 1, "count": len(ENTRIES), "sha256": snapshot_digest(ENTRIES), "e": ENTRIES}
    return {
        "about": "Test vectors for the store, docs/ring-protocol.md sections 10-12. Written by "
                 "`python -m ring.vectors` (tools/ring/vectors.py). The X25519 private keys are RFC 7748's.",
        "inputs": {"ring_id": RING_ID.hex(), "ring_key": RING_KEY.hex(), "nonce": NONCE.hex(),
                   "private_i": PRIVATE_I.hex(), "private_r": PRIVATE_R.hex(),
                   "nonce_i": NONCE_I.hex(), "nonce_r": NONCE_R.hex()},
        "pairing_v2": [pairing("backup", ""), restore],
        "store": {"store_key": skey.hex(),
                  "upload_plaintext": compact(upload).decode(), "upload_box": seal(skey, "U", RING_ID, compact(upload), NONCE).hex(),
                  "ack_plaintext": compact(ack).decode(), "ack_box": seal(skey, "A", RING_ID, compact(ack), NONCE).hex()},
        "snapshot": {"entries": ENTRIES, "sha256": snapshot_digest(ENTRIES),
                     "request_box": seal(pkey, "P", bytes(8), compact({"v": 2, "page": 0}), NONCE).hex(),
                     "page_plaintext": compact(page).decode(),
                     "page_box": seal(pkey, "S", bytes(8), compact(page), NONCE).hex()},
    }


if __name__ == "__main__":
    print(json.dumps(make(), indent=1, ensure_ascii=False))
