"""The settings ring in plain Python: the protocol core (core.py), pairing version 2 (pairing2.py),
the store's messages (store_wire.py), a store such as Home Assistant (store.py) and a board's side
of backing up and restoring (board.py). See docs/ring-protocol.md and ADRs 0019 and 0022.

This package has no Home Assistant import and does no I/O of its own. The integration
ha-chereveco carries an identical copy (custom_components/chereveco/ring), which chereveco's
bin/test-host checks: change it here, in chereveco, and copy it across.
"""
