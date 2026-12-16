"""Each board's Connected: whether the site's hub saw it in the last 15 minutes."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ChereConfigEntry
from .const import CONNECTED_S
from .entity import BoardEntity, add_boards

PARALLEL_UPDATES = 0


async def async_setup_entry(hass: HomeAssistant, entry: ChereConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_boards(entry, async_add_entities, "binary_sensor", lambda data, member: [Connected(data, member)])


class Connected(BoardEntity, BinarySensorEntity):
    """On if the hub saw the board recently. When it was last seen is an attribute that history
    doesn't record: Home Assistant can't keep a whole entity out of history, only attributes."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _unrecorded_attributes = frozenset({"last_seen", "reported_by"})

    def __init__(self, data, member: str) -> None:
        super().__init__(data, member, "connected")

    @property
    def is_on(self) -> bool | None:
        row = self.row
        return None if row is None else time.time() * 1000 - row["seen_ms"] < CONNECTED_S * 1000

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        row = self.row
        if row is None:
            return None
        return {"last_seen": datetime.fromtimestamp(row["seen_ms"] / 1000, UTC).isoformat(),
                "reported_by": "the site's hub"}
