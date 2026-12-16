"""Backing up a site (chereveco's docs/ring-protocol.md section 10): Home Assistant shows the
address to enter on the hub's web page, waits for the board, takes the code the board shows (it
is never shown here), and adds the site once the board's person taps Allow."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import CONF_RING, DOMAIN, POLL_S
from .hub import DATA_STORE, async_get_store
from .ring.store_wire import SESSION_S

CODE = "code"


def ha_address(hass) -> str:
    """Home Assistant's address as a board takes it: host:port, on the local network."""
    try:
        url = URL(get_url(hass, allow_external=False, allow_cloud=False))
    except NoURLAvailableError:
        return "this Home Assistant's address:8123"
    return f"{url.host}:{url.port}"


class ChereConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._sid: str | None = None
        self._task: asyncio.Task | None = None
        self._ring: str | None = None
        self._ended = False

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await async_get_store(self.hass)  # the boards can reach us from now on
        if user_input is not None:
            return await self.async_step_wait_board()
        return self.async_show_form(step_id="user", description_placeholders={"address": ha_address(self.hass)})

    async def async_step_wait_board(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._task is None:
            self._task = self.hass.async_create_task(self._wait_for_board(), eager_start=False)
        if not self._task.done():
            return self.async_show_progress(step_id="wait_board", progress_action="wait_board",
                                            description_placeholders={"address": ha_address(self.hass)},
                                            progress_task=self._task)
        self._task = None
        return self.async_show_progress_done(next_step_id=CODE if self._sid else "no_board")

    async def _wait_for_board(self) -> None:
        store = await async_get_store(self.hass)
        deadline = time.monotonic() + SESSION_S
        while time.monotonic() < deadline:
            for sid, op, _site in store.backend.waiting():
                if op == "backup" and sid not in store.flows:
                    store.flows.add(sid)
                    self._sid = sid
                    return
            await asyncio.sleep(POLL_S)

    async def async_step_no_board(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="no_board")

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            store = await async_get_store(self.hass)
            result = store.backend.type_code(self._sid, user_input[CODE])
            if result == "match":
                return await self.async_step_wait_allow()
            if result == "ended":
                return self.async_abort(reason="pairing_ended")
            errors[CODE] = "wrong_code"
        return self.async_show_form(step_id=CODE, data_schema=vol.Schema({vol.Required(CODE): str}), errors=errors)

    async def async_step_wait_allow(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._task is None:
            self._task = self.hass.async_create_task(self._wait_for_allow(), eager_start=False)
        if not self._task.done():
            return self.async_show_progress(step_id="wait_allow", progress_action="wait_allow",
                                            progress_task=self._task)
        self._task = None
        return self.async_show_progress_done(next_step_id="finish" if self._ring else "ended")

    async def _wait_for_allow(self) -> None:
        store = await async_get_store(self.hass)
        while True:
            state, ring = store.backend.pairing(self._sid)
            if state == "done" or state == "ended":
                self._ring = ring
                return
            await asyncio.sleep(POLL_S)

    async def async_step_ended(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="pairing_ended")

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await async_get_store(self.hass)
        store.flows.discard(self._sid)
        self._sid = None  # followed to the end: async_remove has nothing left to do
        site = store.backend.data["sites"][self._ring]
        await self.async_set_unique_id(self._ring)
        self._abort_if_unique_id_configured(error="backed_up_again")
        return self.async_create_entry(title=site["name"], data={CONF_RING: self._ring})

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """A site that paired while no flow was following it (closed, or HA restarted)."""
        store = await async_get_store(self.hass)
        ring = import_data[CONF_RING]
        await self.async_set_unique_id(ring)
        self._abort_if_unique_id_configured()
        if (site := store.backend.data["sites"].get(ring)) is None:
            return self.async_abort(reason="no_site")
        return self.async_create_entry(title=site["name"], data={CONF_RING: ring})

    def async_remove(self) -> None:
        if self._task is not None:
            self._task.cancel()
        if self._sid is not None and (store := self.hass.data.get(DATA_STORE)) is not None:
            store.flows.discard(self._sid)
            state, ring = store.backend.pairing(self._sid)
            if ring is not None and state == "done":
                store.async_add_entry(ring)  # finished after this flow was closed
