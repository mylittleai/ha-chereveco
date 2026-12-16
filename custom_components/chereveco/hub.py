"""The store as Home Assistant runs it: one StoreBackend for every site, its storage, and the
views the boards post to (chereveco's docs/ring-protocol.md sections 10-12).

The backend (ring/store.py, a copy of chereveco's tools/ring) holds the protocol. This module
gives it storage and HTTP. Each site is its own private storage file, written only when that
site changed, and always before the answer that depends on it leaves: an acknowledgement means
the upload is on disk (section 10).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import CONF_RING, DOMAIN, SIGNAL_SITE, SITE_STORAGE_KEY, STORAGE_KEY, STORAGE_VERSION, STORE_NAME
from .ring.store import StoreBackend
from .ring.store_wire import BODY_MAX

_LOGGER = logging.getLogger(__name__)

DATA_STORE: HassKey[RingStore] = HassKey(DOMAIN)
DATA_LOCK: HassKey[asyncio.Lock] = HassKey(DOMAIN + "_lock")


def _text(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


class RingStore:
    """Every site this Home Assistant backs, with their storage."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._meta = Store[dict[str, Any]](hass, STORAGE_VERSION, STORAGE_KEY, private=True, atomic_writes=True)
        self._sites: dict[str, Store[dict[str, Any]]] = {}
        self._saved: dict[str, str] = {}  # ring -> the site as last written
        self._saved_meta = ""
        self._lock = asyncio.Lock()
        self.backend: StoreBackend
        self.flows: set[str] = set()  # pairing sessions a backup flow is following

    def _site_store(self, ring: str) -> Store[dict[str, Any]]:
        if ring not in self._sites:
            self._sites[ring] = Store(self.hass, STORAGE_VERSION, SITE_STORAGE_KEY.format(ring), private=True,
                                      atomic_writes=True)
        return self._sites[ring]

    @staticmethod
    def _meta_of(data: dict[str, Any]) -> dict[str, Any]:
        return {"store": data["store"], "forgotten": data["forgotten"], "sites": sorted(data["sites"])}

    async def async_load(self) -> None:
        meta = await self._meta.async_load()
        data: dict[str, Any] | None = None
        if meta:
            data = {"store": meta["store"], "forgotten": meta["forgotten"], "sites": {}}
            for ring in meta["sites"]:
                site = await self._site_store(ring).async_load()
                if site is None:
                    _LOGGER.warning("Site %s is listed but its file is missing; it is no longer backed up", ring)
                    continue
                data["sites"][ring] = site
                self._saved[ring] = _text(site)
            self._saved_meta = _text(self._meta_of(data))
        self.backend = StoreBackend(data, name=STORE_NAME)

    async def async_flush(self) -> set[str]:
        """Writes what changed since the last flush; returns the sites that changed."""
        async with self._lock:
            data = self.backend.data
            changed = set()
            for ring, site in data["sites"].items():
                text = _text(site)
                if self._saved.get(ring) != text:
                    await self._site_store(ring).async_save(json.loads(text))
                    self._saved[ring] = text
                    changed.add(ring)
            meta = self._meta_of(data)
            if (text := _text(meta)) != self._saved_meta:
                await self._meta.async_save(meta)
                self._saved_meta = text
            for ring in [ring for ring in self._saved if ring not in data["sites"]]:
                await self._site_store(ring).async_remove()
                del self._saved[ring]
                del self._sites[ring]
                changed.add(ring)
            return changed

    @callback
    def async_notify(self, rings: set[str]) -> None:
        """Tells each changed site's entities, and gives a site paired without a flow its entry."""
        following = {self.backend.pairing(sid)[1] for sid in self.flows}
        entries = {entry.data[CONF_RING] for entry in self.hass.config_entries.async_entries(DOMAIN)}
        for ring in rings:
            async_dispatcher_send(self.hass, SIGNAL_SITE.format(ring))
            if ring in self.backend.data["sites"] and ring not in entries and ring not in following:
                self.async_add_entry(ring)

    @callback
    def async_add_entry(self, ring: str) -> None:
        self.hass.async_create_task(
            self.hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_IMPORT}, data={CONF_RING: ring}),
            eager_start=True,
        )

    async def async_changed(self) -> None:
        """After the person's side changed the backend: write, then tell."""
        self.async_notify(await self.async_flush())


async def async_get_store(hass: HomeAssistant) -> RingStore:
    """The one store, loaded and answering the boards from the first call on."""
    async with hass.data.setdefault(DATA_LOCK, asyncio.Lock()):
        if DATA_STORE not in hass.data:
            store = RingStore(hass)
            await store.async_load()
            hass.http.register_view(RingView(store))
            hass.data[DATA_STORE] = store
    return hass.data[DATA_STORE]


class RingView(HomeAssistantView):
    """The boards' requests (sections 10-12). Home Assistant's login doesn't apply: every request
    proves itself to the backend, by a box only the site's key opens or by a pairing session."""

    url = "/ring/v1/{path:.+}"
    name = "api:chereveco:ring"
    requires_auth = False

    def __init__(self, store: RingStore) -> None:
        self.store = store

    async def post(self, request: web.Request, path: str) -> web.Response:
        if request.content_length is not None and request.content_length > BODY_MAX:
            return web.Response(status=413)
        body = await request.content.read(BODY_MAX + 1)  # more than the cap: the backend refuses it
        status, content_type, answer = self.store.backend.http("/ring/v1/" + path, body, request.remote or "")
        self.store.async_notify(await self.store.async_flush())
        return web.Response(status=status, body=answer, content_type=content_type)
