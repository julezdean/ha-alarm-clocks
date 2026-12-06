"""The one-shot startup listener must not be canceled twice."""

from __future__ import annotations

import logging

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant


async def test_started_listener_is_not_removed_twice(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unload after startup must not cancel the listen_once listener again.

    The listener removes itself when ``homeassistant_started`` fires. Shutdown
    still calls every stored unsubscribe, which used to log
    ``ValueError: list.remove(x): x not in list`` from ``core.py``.
    """
    hass.state = CoreState.not_running
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert "Unable to remove unknown job listener" not in caplog.text
    assert "list.remove(x): x not in list" not in caplog.text
