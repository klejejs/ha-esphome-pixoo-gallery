"""Show the album art of what a media player is playing."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.components.media_player import DATA_COMPONENT
from homeassistant.const import STATE_OFF, STATE_STANDBY
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

if TYPE_CHECKING:
    from .gallery import Gallery

_LOGGER = logging.getLogger(__name__)

PLAYING = "playing"
# Paused, buffering and unavailable keep the art; these end it.
STOPPED = {STATE_OFF, STATE_STANDBY, "idle"}
# A track change often sets the picture more than once in a row.
SETTLE_S = 1


class ArtFollower:
    """Watches one media player and puts its artwork on the display while it plays."""

    def __init__(self, hass: HomeAssistant, gallery: Gallery, entity_id: str) -> None:
        self.hass = hass
        self.gallery = gallery
        self.entity_id = entity_id
        self._picture: str | None = None
        self._unsub: Callable[[], None] | None = None
        self._pending: Callable[[], None] | None = None

    @callback
    def async_start(self) -> None:
        self._unsub = async_track_state_change_event(self.hass, [self.entity_id], self._on_state)
        self._schedule()

    @callback
    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        self._cancel()

    @callback
    def _on_state(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        # Players update their position every few seconds; only the state and the picture matter here.
        if (
            old
            and new
            and old.state == new.state
            and old.attributes.get("entity_picture") == new.attributes.get("entity_picture")
        ):
            return
        self._schedule()

    @callback
    def _schedule(self) -> None:
        self._cancel()
        self._pending = async_call_later(self.hass, SETTLE_S, self._update)

    @callback
    def _cancel(self) -> None:
        if self._pending:
            self._pending()
            self._pending = None

    async def _update(self, _now: datetime) -> None:
        self._pending = None
        state = self.hass.states.get(self.entity_id)
        picture = state.attributes.get("entity_picture") if state else None
        if state is None:
            return
        if state.state == PLAYING and picture:
            if picture != self._picture:
                await self._show(picture)
        elif state.state in STOPPED or (state.state == PLAYING and not picture):
            self._picture = None
            await self.gallery.async_end_art()

    async def _show(self, picture: str) -> None:
        token = self.gallery.begin_auto()
        data = await self._artwork()
        current = self.hass.states.get(self.entity_id)
        # Skip it if the track changed again while the artwork was loading; that change has its own update.
        if data is None or current is None or current.attributes.get("entity_picture") != picture:
            return
        try:
            await self.gallery.async_show_art(token, data)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not show the artwork of %s: %s", self.entity_id, err)
            return
        self._picture = picture

    async def _artwork(self) -> bytes | None:
        component = self.hass.data.get(DATA_COMPONENT)
        entity = component.get_entity(self.entity_id) if component else None
        if entity is None:
            return None
        try:
            data, _content_type = await entity.async_get_media_image()
        except Exception as err:  # noqa: BLE001 - a player's image fetch can fail in many ways
            _LOGGER.warning("Could not get the artwork of %s: %s", self.entity_id, err)
            return None
        return data
