"""Each board's Connected: whether the site's hub saw it in the last 15 minutes."""

from __future__ import annotations

import time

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
    """On if the hub saw the board recently. It changes only between on and off, so history gets
    a row per change, not per report: when the board was last seen is its own sensor, off until
    enabled."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, data, member: str) -> None:
        super().__init__(data, member, "connected")

    @property
    def is_on(self) -> bool | None:
        row = self.row
        return None if row is None else time.time() * 1000 - row["seen_ms"] < CONNECTED_S * 1000
