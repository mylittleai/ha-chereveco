"""Pairing version 2 (docs/ring-protocol.md section 10): the transcript binds what the pairing is
for (the operation, the restore window and both roles) into the commit, the code and the key."""

import hashlib

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from .core import hkdf, six_digits

OPS = ("backup", "restore")
ZERO_RING = bytes(8)  # the ring id field of a box sealed with a pairing key
ROLES = ("board", "store")


def lp(text):
    """One length byte, then the text."""
    data = text.encode()
    if len(data) > 255:
        raise ValueError("too long for the transcript")
    return bytes([len(data)]) + data


def context(op, site, role_i, role_r):
    if op not in OPS or role_i not in ROLES or role_r not in ROLES:
        raise ValueError("not an operation or role of version 2")
    return lp(op) + lp(site) + lp(role_i) + lp(role_r)


def commit(ctx, pub, nonce):
    return hashlib.sha256(b"chereveco pair v2 commit" + ctx + pub + nonce).digest()


def transcript(ctx, pub_i, pub_r, nonce_i, nonce_r):
    return ctx + pub_i + pub_r + nonce_i + nonce_r


def code(trans):
    return six_digits(hashlib.sha256(b"chereveco pair v2 code" + trans).digest())


def key(private, peer_pub, trans):
    """The pairing key. ValueError for a peer key whose shared secret is all zeros (RFC 7748
    section 6.1): the pairing must end."""
    shared = private.exchange(X25519PublicKey.from_public_bytes(peer_pub))
    if shared == bytes(32):
        raise ValueError("all-zero shared secret")
    return hkdf(trans, shared, b"chereveco pair v2 key")
