"""Diagnostics for a site: what the store holds and how backing up stands, never a value.

Settings are listed by name and stamp only. The site's key, every setting's value and the boards'
addresses stay out: the first two are left out by construction, the addresses are redacted.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import ChereConfigEntry

REDACTED_BOARD = {"ip"}


def _setting(e: dict[str, Any]) -> dict[str, Any]:
    """An entry's slot and stamp. "secret" and "deleted" say what kind of value it had."""
    return {"scope": e["s"], "qual": e.get("q", ""), "name": f"{e['n']}/{e['k']}", "stamp": e["t"],
            "secret": e.get("x") == 1, "deleted": e.get("d") == 1}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ChereConfigEntry) -> dict[str, Any]:
    data = entry.runtime_data
    site = data.site
    if site is None:
        return {"site": None}
    hub = site["hub"] or {}
    return {
        "site": {
            "name": site["name"],
            "ring": data.ring,
            "profiles": site["profiles"],
            "hub": {"no": hub.get("no"), "member": hub.get("m")},
            "acknowledged": site["ack"],
            "complete_ms": site["complete_ms"],
            "stopped": site["stopped"],
        },
        "settings": [_setting(e) for e in site["entries"]],
        "boards": async_redact_data(list(site["roster"].values()), REDACTED_BOARD),
        "restore_window_open": data.store.backend.window_open(data.ring),
    }
