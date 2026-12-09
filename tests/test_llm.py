"""Tests of the LLM tools (voice control through a conversation agent)."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import Context, HomeAssistant

llm_helper = pytest.importorskip("homeassistant.helpers.llm")
pytest.importorskip("homeassistant.components.llm")

from custom_components.alarm_clocks import llm  # noqa: E402
from custom_components.alarm_clocks.const import (  # noqa: E402
    CONF_DAYS,
    CONF_ENABLED,
    DOMAIN,
    STATE_ARMED,
    STATE_DISABLED,
    STATE_RINGING,
    STATE_SNOOZED,
)


def _context() -> llm_helper.LLMContext:
    return llm_helper.LLMContext(
        platform="test",
        context=Context(),
        language="en",
        assistant="conversation",
        device_id=None,
    )


async def _call(hass: HomeAssistant, name: str, **args: Any) -> llm_helper.ToolResult:
    tools = llm.async_get_tools(hass, _context(), llm_helper.LLM_API_ASSIST)
    assert tools is not None
    tool = next(t for t in tools.tools if t.name == f"{DOMAIN}__{name}")
    result = await tool.async_call(
        hass, llm_helper.ToolInput(tool_name=tool.name, tool_args=args), _context()
    )
    await hass.async_block_till_done()
    return result


async def test_no_tools_without_alarm_clock(hass: HomeAssistant) -> None:
    """Without a loaded alarm clock the model gets no tools."""
    assert llm.async_get_tools(hass, _context(), llm_helper.LLM_API_ASSIST) is None


async def test_no_tools_for_other_api(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """The tools belong to the Assist API only."""
    assert llm.async_get_tools(hass, _context(), "some_other_api") is None


async def test_tools_are_prefixed(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Every tool is prefixed with the domain and tagged with it."""
    tools = llm.async_get_tools(hass, _context(), llm_helper.LLM_API_ASSIST)
    assert tools is not None
    assert {t.name for t in tools.tools} == {
        f"{DOMAIN}__list_alarms",
        f"{DOMAIN}__set_alarm",
        f"{DOMAIN}__turn_off_alarm",
        f"{DOMAIN}__snooze",
        f"{DOMAIN}__dismiss",
        f"{DOMAIN}__rename_alarm",
    }
    assert all(t.integration == DOMAIN for t in tools.tools)


async def test_list_alarms(hass: HomeAssistant, setup_alarm: MockConfigEntry) -> None:
    """The list carries time, weekdays and state."""
    result = await _call(hass, "list_alarms")
    assert not result.error
    (alarm,) = result.data["alarm_clocks"]
    assert alarm["name"] == "Alarm 1"
    assert alarm["enabled"] is True
    assert alarm["state"] == STATE_ARMED
    assert alarm["time"] == "07:00"
    assert alarm["days"] == ["mon", "tue", "wed", "thu", "fri"]
    assert alarm["repeats"] is True
    assert alarm["next_alarm"] is not None


async def test_set_alarm_keeps_days_and_switches_on(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Without days the weekdays stay; a disabled alarm clock is switched on."""
    coordinator = setup_alarm.runtime_data
    await coordinator.async_set_enabled(False)
    assert coordinator.state == STATE_DISABLED

    result = await _call(hass, "set_alarm", time="07:30")

    assert not result.error
    assert result.data["time"] == "07:30"
    assert result.data["enabled"] is True
    assert result.data["days"] == ["mon", "tue", "wed", "thu", "fri"]
    assert setup_alarm.options[CONF_ENABLED] is True
    assert coordinator.state == STATE_ARMED


async def test_set_alarm_once(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """An empty list of days makes a one-shot alarm."""
    result = await _call(hass, "set_alarm", time="06:45", days=[])

    assert not result.error
    assert result.data["repeats"] is False
    assert result.data["days"] == []
    assert setup_alarm.options[CONF_DAYS] == [False] * 7


async def test_set_alarm_weekdays(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Given days replace the weekdays."""
    result = await _call(hass, "set_alarm", time="08:00", days=["sat", "sun"])

    assert result.data["days"] == ["sat", "sun"]
    assert setup_alarm.options[CONF_DAYS] == [False] * 5 + [True, True]


async def test_set_alarm_rejects_bad_time(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """A time that does not parse is refused before anything changes."""
    with pytest.raises(Exception):  # noqa: B017 - the schema's own error type
        await _call(hass, "set_alarm", time="half past seven")
    assert setup_alarm.runtime_data.config.alarm_time.strftime("%H:%M") == "07:00"


async def test_blank_optional_fields_are_ignored(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Models often send an empty string for a field they leave out."""
    result = await _call(hass, "set_alarm", time="07:15", alarm="")
    assert not result.error
    assert result.data["time"] == "07:15"


async def test_turn_off_alarm(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Turning off keeps time and days."""
    result = await _call(hass, "turn_off_alarm")

    assert result.data["enabled"] is False
    assert result.data["state"] == STATE_DISABLED
    assert result.data["time"] == "07:00"
    assert result.data["next_alarm"] is None


async def test_several_alarm_clocks_need_a_name(
    hass: HomeAssistant, setup_alarm: MockConfigEntry, options: dict[str, Any]
) -> None:
    """With two alarm clocks an unnamed request is an error naming both."""
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Weekend",
        data={},
        options={**options, CONF_ENABLED: False},
        unique_id="wecker_2",
        version=2,
        minor_version=2,
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    result = await _call(hass, "set_alarm", time="09:00")
    assert result.error
    assert "Alarm 1" in result.data["error"]
    assert "Weekend" in result.data["error"]

    result = await _call(hass, "set_alarm", time="09:00", alarm="weekend")
    assert not result.error
    assert result.data["name"] == "Weekend"
    assert second.runtime_data.config.enabled is True
    assert setup_alarm.runtime_data.config.alarm_time.strftime("%H:%M") == "07:00"


async def test_unknown_name(hass: HomeAssistant, setup_alarm: MockConfigEntry) -> None:
    """An unknown name is reported with the names that exist."""
    result = await _call(hass, "turn_off_alarm", alarm="kitchen")
    assert result.error
    assert "Alarm 1" in result.data["error"]


async def test_snooze_and_dismiss_the_ringing_alarm(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Snooze and dismiss find the ringing alarm clock without a name."""
    coordinator = setup_alarm.runtime_data
    await coordinator.async_trigger_alarm()
    await hass.async_block_till_done()
    assert coordinator.state == STATE_RINGING

    result = await _call(hass, "snooze", minutes=5)
    assert not result.error
    assert coordinator.state == STATE_SNOOZED

    result = await _call(hass, "dismiss")
    assert not result.error
    assert coordinator.state != STATE_SNOOZED
    assert coordinator.config.enabled is True


async def test_rename_alarm(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """Renaming changes the entry title and keeps the settings."""
    result = await _call(hass, "rename_alarm", new_name="Buongiorno")

    assert not result.error
    assert result.data["name"] == "Buongiorno"
    assert result.data["previous_name"] == "Alarm 1"
    assert result.data["time"] == "07:00"
    assert result.data["days"] == ["mon", "tue", "wed", "thu", "fri"]
    assert setup_alarm.title == "Buongiorno"
    assert setup_alarm.runtime_data.config.enabled is True

    result = await _call(hass, "list_alarms")
    assert [a["name"] for a in result.data["alarm_clocks"]] == ["Buongiorno"]


async def test_rename_rejects_duplicate_and_empty(
    hass: HomeAssistant, setup_alarm: MockConfigEntry, options: dict[str, Any]
) -> None:
    """A name another alarm clock has, or an empty one, is refused."""
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Weekend",
        data={},
        options=options,
        unique_id="wecker_2",
        version=2,
        minor_version=2,
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    result = await _call(hass, "rename_alarm", alarm="Alarm 1", new_name="weekend")
    assert result.error
    assert setup_alarm.title == "Alarm 1"

    # A blank name counts as left out, which the schema refuses.
    with pytest.raises(Exception):  # noqa: B017 - the schema's own error type
        await _call(hass, "rename_alarm", alarm="Alarm 1", new_name="   ")
    assert setup_alarm.title == "Alarm 1"


async def test_rename_refused_while_ringing(
    hass: HomeAssistant, setup_alarm: MockConfigEntry
) -> None:
    """A ringing alarm is not reloaded by a rename."""
    coordinator = setup_alarm.runtime_data
    await coordinator.async_trigger_alarm()
    await hass.async_block_till_done()
    assert coordinator.state == STATE_RINGING

    result = await _call(hass, "rename_alarm", new_name="Buongiorno")
    assert result.error
    assert setup_alarm.title == "Alarm 1"
    assert coordinator.state == STATE_RINGING
