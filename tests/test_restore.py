"""Restoring a board (section 12) from a site's options: the window, the code typed, one use; and
the site's diagnostics, which never carry a value."""

from __future__ import annotations

import json
import time

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.chereveco.const import DOMAIN
from custom_components.chereveco.diagnostics import async_get_config_entry_diagnostics
from custom_components.chereveco.hub import DATA_STORE
from custom_components.chereveco.ring import board

from .conftest import PT, Hub, back_up, flow_step, type_code, until

WIPED = {"m": "5c4e8a90b1d2f3e4", "dev": "s3-lcd-43", "name": "Board B", "build": "v1.0-150-gabcdef0"}


async def backed_up_with_settings(hass: HomeAssistant, setup) -> Hub:
    hub = Hub(hass, setup)
    await back_up(hass, hub)
    assert await hass.async_add_executor_job(hub.upload) == "complete"
    await hass.async_block_till_done()
    return hub


def entry(hass: HomeAssistant):
    return hass.config_entries.async_entries(DOMAIN)[0]


def sites_now(hub: Hub) -> list[dict]:
    """The sites a board would be offered (from a board's thread)."""
    return hub.post_json("/ring/v1/sites", {"v": 2})[1]["sites"]


async def open_sites(hub: Hub) -> list[dict]:
    """The same, asked from the test, as a board on the network would."""
    r = await hub.client.post("/ring/v1/sites", data=json.dumps({"v": 2}).encode())
    return (await r.json())["sites"]


class Wiped:
    """A wiped board choosing Restore from Home Assistant: it lists the open sites, takes the
    first, shows its code and waits for its person's Allow."""

    def __init__(self, hub: Hub) -> None:
        self.hub = hub  # the hub's client posts as any board on the network would
        self.code: str | None = None

    def show(self, code: str) -> None:
        self.code = code

    def restore(self, allowed=lambda: True):
        [site] = sites_now(self.hub)
        return board.restore_from(self.hub.post_json, site["h"], WIPED, self.show, allowed,
                                  PT + 60_000, wait=lambda: time.sleep(0.01))  # a minute after the hub's edits


async def open_window(hass: HomeAssistant, entry_id: str) -> str:
    """The owner opens Restore a board for a site and submits: the flow's id, now waiting."""
    result = await hass.config_entries.options.async_init(entry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS and result["step_id"] == "wait_board"
    return result["flow_id"]


async def start_restore(hass: HomeAssistant, hub: Hub, allowed=lambda: True):
    """A window opened, then the wiped board asks: returns (flow id, the board, its job) once HA
    asks for the code."""
    flow_id = await open_window(hass, entry(hass).entry_id)
    wiped = Wiped(hub)
    job = hass.async_add_executor_job(wiped.restore, allowed)
    # HA asks for the code while answering the board's reveal; the board shows it only once that
    # answer arrives.
    await until(lambda: options_step(hass, flow_id) == "code" and wiped.code is not None)
    return flow_id, wiped, job


def options_step(hass: HomeAssistant, flow_id: str) -> str | None:
    return flow_step(hass, flow_id, hass.config_entries.options)


async def test_a_wiped_board_gets_the_site_back(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    flow_id, wiped, job = await start_restore(hass, hub)
    result = await type_code(hass, flow_id, wiped.code, hass.config_entries.options)
    assert result["type"] is FlowResultType.ABORT
    assert (result["reason"], result["description_placeholders"]) == ("restoring", {"site": "Example"})
    inv, entries = await job
    assert inv["ring"] == hub.ring and inv["key"] == hub.ring_key.hex()
    got = {(e["n"], e["k"]): e.get("v") for e in entries}
    assert got[("ha", "token")] == "s3cr3t-token" and got[("site", "name")] == "Example"
    assert ("shell", "name") not in got  # board scope never left the hub
    assert await open_sites(hub) == []  # the window worked once


async def test_the_flow_never_shows_the_code(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    flow_id, wiped, job = await start_restore(hass, hub)
    shown = str(hass.config_entries.options.async_get(flow_id)) + str(
        await hass.config_entries.options.async_configure(flow_id, {"code": "x"}))
    assert wiped.code not in shown
    hass.config_entries.options.async_abort(flow_id)
    with pytest.raises((board.PairFailed, board.RestoreFailed)):
        await job


async def test_three_wrong_codes_end_the_restore(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    flow_id, wiped, job = await start_restore(hass, hub)
    wrong = "000000" if wiped.code != "000000" else "111111"
    for _ in range(2):
        result = await hass.config_entries.options.async_configure(flow_id, {"code": wrong})
        assert result["type"] is FlowResultType.FORM and result["errors"] == {"code": "wrong_code"}
    result = await hass.config_entries.options.async_configure(flow_id, {"code": wrong})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "pairing_ended"
    with pytest.raises(board.PairFailed):
        await job
    assert await open_sites(hub) == []  # leaving the flow closed the window


async def test_refused_on_the_board_ends_the_flow(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    flow_id, wiped, job = await start_restore(hass, hub, allowed=lambda: False)
    result = await type_code(hass, flow_id, wiped.code, hass.config_entries.options)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "pairing_ended"
    with pytest.raises(board.PairFailed):
        await job


async def test_only_the_open_window_s_site_is_listed(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    other = Hub(hass, setup, site="Elsewhere")
    await back_up(hass, other)
    assert await open_sites(hub) == []
    home = next(e for e in hass.config_entries.async_entries(DOMAIN) if e.title == "Example")
    flow_id = await open_window(hass, home.entry_id)
    assert [s["site"] for s in await open_sites(hub)] == ["Example"]
    hass.config_entries.options.async_abort(flow_id)
    assert await open_sites(hub) == []


async def test_leaving_before_a_board_asks_closes_the_window(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    flow_id = await open_window(hass, entry(hass).entry_id)
    [site] = await open_sites(hub)
    hass.config_entries.options.async_abort(flow_id)
    assert await open_sites(hub) == []
    with pytest.raises(board.PairFailed):
        await hass.async_add_executor_job(
            lambda: board.pair(hub.post_json, "restore", site["h"], lambda code: None, lambda: True))


async def test_no_board_within_the_window(hass: HomeAssistant, setup, monkeypatch) -> None:
    await backed_up_with_settings(hass, setup)
    monkeypatch.setattr("custom_components.chereveco.config_flow.WINDOW_S", 0.05)
    flow_id = await open_window(hass, entry(hass).entry_id)
    await until(lambda: options_step(hass, flow_id) != "wait_board")
    result = await hass.config_entries.options.async_configure(flow_id)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_board"


async def test_diagnostics_carry_names_and_stamps_never_values(hass: HomeAssistant, setup) -> None:
    hub = await backed_up_with_settings(hass, setup)
    diag = await async_get_config_entry_diagnostics(hass, entry(hass))
    text = json.dumps(diag)
    assert "s3cr3t-token" not in text
    assert hub.ring_key.hex() not in text
    assert "192.0.2.10" not in text
    names = {s["name"]: s for s in diag["settings"]}
    assert set(names) == {"site/name", "ha/token"}
    assert names["ha/token"]["secret"] and not names["site/name"]["secret"]
    assert all("value" not in s and "v" not in s for s in diag["settings"])
    assert [b["name"] for b in diag["boards"]] == ["Board A"]
    assert diag["boards"][0]["ip"] == "**REDACTED**"
    assert diag["site"]["name"] == "Example" and diag["restore_window_open"] is False


async def test_diagnostics_of_a_deleted_site(hass: HomeAssistant, setup) -> None:
    await backed_up_with_settings(hass, setup)
    e = entry(hass)
    hass.data[DATA_STORE].backend.data["sites"].clear()
    assert await async_get_config_entry_diagnostics(hass, e) == {"site": None}

