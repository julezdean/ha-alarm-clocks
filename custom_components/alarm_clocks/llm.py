"""LLM tools of the Alarm Clocks integration.

Lets a conversation agent with the Assist API ("Device control") list the
alarm clocks, set one, switch one off, rename one, snooze and dismiss, so
that "wake me up at 7:30" works by voice in any language the agent
understands.

Home Assistant only loads this platform from the version that introduced LLM
tools platforms; older versions never import it, so the integration keeps
working there without voice control.
"""

from __future__ import annotations

from datetime import time as dt_time
from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, intent
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util import dt as dt_util

from .const import DOMAIN, WEEKDAYS
from .coordinator import AlarmClockCoordinator

ATTR_ALARM = "alarm"
ATTR_DAYS = "days"
ATTR_MINUTES = "minutes"
ATTR_NEW_NAME = "new_name"
ATTR_TIME = "time"

_ALARM_FIELD_DESCRIPTION = (
    "Name of the alarm clock. Leave it out when there is only one."
)


def _coordinators(hass: HomeAssistant) -> list[AlarmClockCoordinator]:
    """The loaded alarm clocks, sorted by name."""
    return sorted(
        (
            entry.runtime_data
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ),
        key=lambda coordinator: coordinator.config_entry.title.casefold(),
    )


def _clean(args: dict[str, Any]) -> dict[str, Any]:
    """Drop the blank values some models send for fields they leave out."""
    return {
        key: value
        for key, value in args.items()
        if not intent.is_blank_slot_value(value)
    }


class AlarmNotFound(Exception):
    """No alarm clock, or no unambiguous one, matches the request."""


def _error(err: AlarmNotFound) -> ToolResult:
    return ToolResult(data={"error": str(err)}, error=True)


def _resolve(hass: HomeAssistant, name: str | None) -> AlarmClockCoordinator:
    """The alarm clock with the given name, or the only one there is."""
    coordinators = _coordinators(hass)
    if not coordinators:
        raise AlarmNotFound("There is no alarm clock")
    if name is None:
        if len(coordinators) == 1:
            return coordinators[0]
        raise AlarmNotFound(
            "There are several alarm clocks, name one of: "
            + ", ".join(c.config_entry.title for c in coordinators)
        )
    wanted = name.strip().casefold()
    for coordinator in coordinators:
        if coordinator.config_entry.title.casefold() == wanted:
            return coordinator
    raise AlarmNotFound(
        f"No alarm clock named {name}, the alarm clocks are: "
        + ", ".join(c.config_entry.title for c in coordinators)
    )


def _describe(coordinator: AlarmClockCoordinator) -> dict[str, Any]:
    """What the model needs to know about one alarm clock."""
    config = coordinator.config
    next_alarm = coordinator.next_alarm
    return {
        "name": coordinator.config_entry.title,
        "enabled": config.enabled,
        "state": coordinator.state,
        "time": config.alarm_time.strftime("%H:%M"),
        "days": [day for day, on in zip(WEEKDAYS, config.days, strict=True) if on],
        "repeats": not config.is_one_shot,
        "next_alarm": (
            dt_util.as_local(next_alarm).isoformat(timespec="minutes")
            if next_alarm
            else None
        ),
    }


class ListAlarmsTool(Tool):
    """List the alarm clocks."""

    name = f"{DOMAIN}__list_alarms"
    title = "List alarm clocks"
    description = (
        "Lists the alarm clocks with their time, weekdays, whether they are on "
        "and when they ring next."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return every alarm clock."""
        return ToolResult(
            data={"alarm_clocks": [_describe(c) for c in _coordinators(hass)]}
        )


class SetAlarmTool(Tool):
    """Set the time and weekdays of an alarm clock and switch it on."""

    name = f"{DOMAIN}__set_alarm"
    title = "Set alarm clock"
    description = (
        "Sets an alarm clock to a time and switches it on. "
        "Use it when the user asks to be woken up or to set an alarm. "
        "Leave out days to keep the alarm's current weekdays; "
        "give an empty list for an alarm that rings only once, at the next "
        "occurrence of the time. "
        "Reply with the time and when it rings next."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                ATTR_TIME, description="Alarm time as HH:MM, 24-hour clock"
            ): cv.time,
            probatio.Optional(
                ATTR_DAYS,
                description="Weekdays the alarm repeats on; empty for once",
            ): [probatio.In(list(WEEKDAYS))],
            probatio.Optional(ATTR_ALARM, description=_ALARM_FIELD_DESCRIPTION): (
                cv.string
            ),
        }
    )
    annotations = ToolAnnotations(destructive=False, open_world=False)
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Set the alarm."""
        args = self.parameters(_clean(tool_input.tool_args))
        try:
            coordinator = _resolve(hass, args.get(ATTR_ALARM))
        except AlarmNotFound as err:
            return _error(err)
        alarm_time: dt_time = args[ATTR_TIME]
        await coordinator.async_set_alarm(alarm_time, args.get(ATTR_DAYS))
        if not coordinator.config.enabled:
            await coordinator.async_set_enabled(True)
        return ToolResult(data=_describe(coordinator))


class TurnOffAlarmTool(Tool):
    """Switch an alarm clock off."""

    name = f"{DOMAIN}__turn_off_alarm"
    title = "Turn off alarm clock"
    description = (
        "Switches an alarm clock off so that it does not ring, keeping its "
        "time and weekdays. Use it to cancel or delete an alarm."
    )
    parameters = probatio.Schema(
        {probatio.Optional(ATTR_ALARM, description=_ALARM_FIELD_DESCRIPTION): cv.string}
    )
    annotations = ToolAnnotations(
        destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Switch the alarm off."""
        args = self.parameters(_clean(tool_input.tool_args))
        try:
            coordinator = _resolve(hass, args.get(ATTR_ALARM))
        except AlarmNotFound as err:
            return _error(err)
        await coordinator.async_set_enabled(False)
        return ToolResult(data=_describe(coordinator))


class SnoozeAlarmTool(Tool):
    """Snooze a ringing alarm clock."""

    name = f"{DOMAIN}__snooze"
    title = "Snooze alarm clock"
    description = "Snoozes a ringing alarm clock."
    parameters = probatio.Schema(
        {
            probatio.Optional(
                ATTR_MINUTES,
                description="Snooze length; leave it out for the configured one",
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=60)),
            probatio.Optional(ATTR_ALARM, description=_ALARM_FIELD_DESCRIPTION): (
                cv.string
            ),
        }
    )
    annotations = ToolAnnotations(destructive=False, open_world=False)
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Snooze the alarm."""
        args = self.parameters(_clean(tool_input.tool_args))
        try:
            coordinator = _ringing_or_named(hass, args.get(ATTR_ALARM))
        except AlarmNotFound as err:
            return _error(err)
        await coordinator.async_snooze(args.get(ATTR_MINUTES))
        return ToolResult(data=_describe(coordinator))


class DismissAlarmTool(Tool):
    """Dismiss a ringing or snoozed alarm clock."""

    name = f"{DOMAIN}__dismiss"
    title = "Dismiss alarm clock"
    description = (
        "Stops a ringing or snoozed alarm clock for today. "
        "It stays on for its next alarm; use turn_off_alarm to cancel it."
    )
    parameters = probatio.Schema(
        {probatio.Optional(ATTR_ALARM, description=_ALARM_FIELD_DESCRIPTION): cv.string}
    )
    annotations = ToolAnnotations(destructive=False, open_world=False)
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Dismiss the alarm."""
        args = self.parameters(_clean(tool_input.tool_args))
        try:
            coordinator = _ringing_or_named(hass, args.get(ATTR_ALARM))
        except AlarmNotFound as err:
            return _error(err)
        await coordinator.async_dismiss()
        return ToolResult(data=_describe(coordinator))


class RenameAlarmTool(Tool):
    """Rename an alarm clock."""

    name = f"{DOMAIN}__rename_alarm"
    title = "Rename alarm clock"
    description = (
        "Renames an alarm clock, keeping its time, weekdays and settings. "
        "Use it when the user asks to rename or to call an alarm differently."
    )
    parameters = probatio.Schema(
        {
            probatio.Required(ATTR_NEW_NAME, description="The new name"): cv.string,
            probatio.Optional(ATTR_ALARM, description=_ALARM_FIELD_DESCRIPTION): (
                cv.string
            ),
        }
    )
    annotations = ToolAnnotations(
        destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Rename the alarm clock the way the reconfigure step does."""
        args = self.parameters(_clean(tool_input.tool_args))
        try:
            coordinator = _resolve(hass, args.get(ATTR_ALARM))
        except AlarmNotFound as err:
            return _error(err)
        new_name = args[ATTR_NEW_NAME].strip()
        entry = coordinator.config_entry
        old_name = entry.title
        if not new_name:
            return ToolResult(data={"error": "The new name is empty"}, error=True)
        if any(
            c.config_entry.title.casefold() == new_name.casefold()
            for c in _coordinators(hass)
            if c is not coordinator
        ):
            return ToolResult(
                data={"error": f"An alarm clock named {new_name} already exists"},
                error=True,
            )
        if coordinator.runtime.ringing or coordinator.snooze_active:
            # Reloading the entry would cut the ringing alarm short.
            return ToolResult(
                data={"error": "The alarm is ringing; dismiss it before renaming"},
                error=True,
            )
        if new_name != old_name:
            hass.config_entries.async_update_entry(entry, title=new_name)
            await hass.config_entries.async_reload(entry.entry_id)
        return ToolResult(
            data={**_describe(entry.runtime_data), "previous_name": old_name}
        )


def _ringing_or_named(hass: HomeAssistant, name: str | None) -> AlarmClockCoordinator:
    """The named alarm clock, else the one ringing or snoozed right now.

    "Snooze" and "stop" rarely name the alarm: the one that is ringing is meant.
    """
    if name is None:
        active = [
            c for c in _coordinators(hass) if c.runtime.ringing or c.snooze_active
        ]
        if len(active) == 1:
            return active[0]
    return _resolve(hass, name)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the alarm clock tools while at least one alarm clock is loaded."""
    if api_id != LLM_API_ASSIST or not _coordinators(hass):
        return None
    return LLMTools(
        tools=[
            ListAlarmsTool(),
            SetAlarmTool(),
            TurnOffAlarmTool(),
            SnoozeAlarmTool(),
            DismissAlarmTool(),
            RenameAlarmTool(),
        ]
    )
