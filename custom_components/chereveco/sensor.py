"""The site's backup (last complete backup, settings held, its hub), and each board's last seen
time and IP address: diagnostics, off until enabled, because each hub report changes them."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ChereConfigEntry, SiteData
from .entity import BoardEntity, SiteEntity, add_boards

PARALLEL_UPDATES = 0


async def async_setup_entry(hass: HomeAssistant, entry: ChereConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    data = entry.runtime_data
    async_add_entities([LastBackup(data), Settings(data), Hub(data)])
    add_boards(entry, async_add_entities, "sensor", lambda data, member: [LastSeen(data, member), Address(data, member)])


class LastBackup(SiteEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, data: SiteData) -> None:
        super().__init__(data, "last_backup")

    @property
    def native_value(self) -> datetime | None:
        site = self.data.site
        return datetime.fromtimestamp(site["complete_ms"] / 1000, UTC) if site and site["complete_ms"] else None


class Settings(SiteEntity, SensorEntity):
    """The settings the store holds for the site (deleted ones not counted)."""

    def __init__(self, data: SiteData) -> None:
        super().__init__(data, "settings")

    @property
    def native_value(self) -> int | None:
        site = self.data.site
        return sum(1 for e in site["entries"] if not e.get("d")) if site else None


class Hub(SiteEntity, SensorEntity):
    """The board that is the site's hub, by name once it has reported itself."""

    def __init__(self, data: SiteData) -> None:
        super().__init__(data, "hub")

    @property
    def native_value(self) -> str | None:
        site = self.data.site
        if not site or not site["hub"]:
            return None
        member = site["hub"]["m"]
        row = site["roster"].get(member)
        return (row and row["name"]) or member


class Address(BoardEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, data: SiteData, member: str) -> None:
        super().__init__(data, member, "address")

    @property
    def native_value(self) -> str | None:
        row = self.row
        return (row and row["ip"]) or None


class LastSeen(BoardEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, data: SiteData, member: str) -> None:
        super().__init__(data, member, "last_seen")

    @property
    def native_value(self) -> datetime | None:
        row = self.row
        return datetime.fromtimestamp(row["seen_ms"] / 1000, UTC) if row else None
