"""Backing up a site (chereveco's docs/ring-protocol.md section 10): Home Assistant shows the
address to enter on the hub's web page, waits for the board, takes the code the board shows (it
is never shown here), and waits for the board's person to tap Allow. The site's entry is made by
the store (hub.py, through the import step), as for every site it holds.

Restoring a board (section 12), from a site's options: Home Assistant opens a 10-minute window
for that site alone, waits for a wiped board to ask, takes its code, and waits for Allow. The
window works once, and closes when its person leaves the flow."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowHandler
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import CONF_RING, DOMAIN
from .hub import DATA_STORE, RingStore, async_get_store
from .ring.store import DONE, ENDED, READING
from .ring.store_wire import SESSION_S, WINDOW_S

CODE = "code"


def ha_address(hass) -> str:
    """Home Assistant's address as a board takes it: host:port, on the local network."""
    try:
        url = URL(get_url(hass, allow_external=False, allow_cloud=False))
    except NoURLAvailableError:
        return "this Home Assistant's address:8123"
    return f"{url.host}:{url.port}"


class _Waits(FlowHandler):
    """What both flows share: waits for a board, shown as progress while a task follows the
    store, and the code the board shows, typed here and never shown."""

    _task: asyncio.Task | None = None
    _sid: str | None = None

    async def _progress(self, step_id: str, waiter: Callable[[], Awaitable[None]],
                        next_step: Callable[[], str], **placeholders: str) -> ConfigFlowResult:
        if self._task is None:
            self._task = self.hass.async_create_task(waiter(), eager_start=False)
        if not self._task.done():
            return self.async_show_progress(step_id=step_id, progress_action=step_id,
                                            description_placeholders=placeholders or None, progress_task=self._task)
        self._task = None
        return self.async_show_progress_done(next_step_id=next_step())

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            store = await async_get_store(self.hass)
            result = store.backend.type_code(self._sid, user_input[CODE])
            if result == "match":
                return await self.async_step_wait_allow()
            if result == ENDED:
                return self.async_abort(reason="pairing_ended")
            errors[CODE] = "wrong_code"
        return self.async_show_form(step_id=CODE, data_schema=vol.Schema({vol.Required(CODE): str}), errors=errors)

    async def async_step_wait_allow(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        raise NotImplementedError

    async def async_step_no_board(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="no_board")

    async def async_step_ended(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="pairing_ended")


class ChereConfigFlow(_Waits, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._ring: str | None = None
        self._backed_up: set[str] = set()  # the sites backed up here before this pairing

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> RestoreFlow:
        return RestoreFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await async_get_store(self.hass)  # the boards can reach us from now on
        if user_input is not None:
            self._backed_up = set(store.backend.data["sites"])
            return await self.async_step_wait_board()
        return self.async_show_form(step_id="user", description_placeholders={"address": ha_address(self.hass)})

    async def async_step_wait_board(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        async def wait() -> None:
            store = await async_get_store(self.hass)
            self._sid = await store.async_until(
                lambda: next((sid for sid, op, _ in store.backend.waiting() if op == "backup"), None), SESSION_S)

        return await self._progress("wait_board", wait, lambda: CODE if self._sid else "no_board",
                                    address=ha_address(self.hass))

    async def async_step_wait_allow(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        async def wait() -> None:
            store = await async_get_store(self.hass)

            def finished() -> tuple[str, str | None] | None:
                state, ring = store.backend.pairing(self._sid)
                return (state, ring) if state in (DONE, ENDED) else None

            self._ring = ((await store.async_until(finished, SESSION_S)) or (ENDED, None))[1]

        return await self._progress("wait_allow", wait, lambda: "finish" if self._ring else "ended")

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await async_get_store(self.hass)
        name = store.backend.data["sites"].get(self._ring, {}).get("name", "")
        again = self._ring in self._backed_up
        return self.async_abort(reason="backed_up_again" if again else "backed_up",
                                description_placeholders={"site": name})

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Every site the store holds gets its entry this way (hub.py's async_reconcile)."""
        store = await async_get_store(self.hass)
        ring = import_data[CONF_RING]
        await self.async_set_unique_id(ring)
        self._abort_if_unique_id_configured()
        if (site := store.backend.data["sites"].get(ring)) is None:
            return self.async_abort(reason="no_site")
        return self.async_create_entry(title=site["name"], data={CONF_RING: ring})


class RestoreFlow(_Waits, OptionsFlow):
    """Restore a board: a window for this site, the wiped board's code, then its Allow."""

    def __init__(self) -> None:
        self._handle: str | None = None
        self._handed_over = False  # the board has the site's invitation and reads the snapshot

    @property
    def _ring(self) -> str:
        return self.config_entry.data[CONF_RING]

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await async_get_store(self.hass)
        if self._ring not in store.backend.data["sites"]:
            return self.async_abort(reason="no_site")
        if user_input is not None:
            self._handle = store.backend.open_window(self._ring)
            return await self.async_step_wait_board()
        return self.async_show_form(step_id="init", description_placeholders={"site": self.config_entry.title})

    async def async_step_wait_board(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        async def wait() -> None:
            store = await async_get_store(self.hass)
            self._sid = await store.async_until(lambda: store.backend.waiting_for(self._handle), WINDOW_S)

        return await self._progress("wait_board", wait, lambda: CODE if self._sid else "no_board",
                                    site=self.config_entry.title)

    async def async_step_wait_allow(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        async def wait() -> None:
            store = await async_get_store(self.hass)

            def settled() -> str | None:
                state = store.backend.pairing(self._sid)[0]
                return state if state in (READING, DONE, ENDED) else None

            self._handed_over = await store.async_until(settled, SESSION_S) in (READING, DONE)

        return await self._progress("wait_allow", wait, lambda: "finish" if self._handed_over else "ended")

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="restoring", description_placeholders={"site": self.config_entry.title})

    @callback
    def async_remove(self) -> None:
        """Leaving the flow closes the window (the backend ends a pairing still waiting for its
        code): no board restores without its person."""
        if self._handle and isinstance(store := self.hass.data.get(DATA_STORE), RingStore):
            store.backend.close_window(self._handle)
