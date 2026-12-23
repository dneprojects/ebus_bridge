"""Climate-Plattform: Heizkreise (Zonen) als HA-climate-Entities.

Kuratierter Vaillant-Overlay: erkennt die Zonen-Register (`model.climate_specs`:
sensoCOMFORT/VRC 700 `Z<n>DayTemp`/`Z<n>RoomTemp`/`Z<n>OpMode`, VRC 470/430
`Hc<n>…`) und bildet je **aktive** Zone ein Thermostat ab: Ziel = Sollwert (Anzeige:
der gerade wirksame, wenn der Regler ihn meldet), Ist = Raumtemperatur, Modi aus
der Betriebsart (aus→OFF, auto→AUTO, sonst HEAT + Preset). Gilt der Sollwert nur im
manuellen Betrieb (VRC 430), ist er im Automatikbetrieb nicht stellbar. Mischerkreise
der Mode/Status-Familie (geoTHERM, zeoTHERM, calorMATIC 630, VR 60 …) bekommen ein
Thermostat mit Sollwert und Betriebsart, ohne Raumtemperatur. Fehlen die
Register (Nicht-Vaillant), entsteht kein Gerät. Rohe Entitäten bleiben zusätzlich.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import EbusdError
from .const import DOMAIN
from .coordinator import EbusdCoordinator
from .entity import add_specs_when_active, build_device_info
from .model import ClimateSpec, FieldDesc, climate_specs


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: EbusdCoordinator = hass.data[DOMAIN][entry.entry_id]
    specs = [
        spec for spec in climate_specs(coordinator.fields)
        # nur aktive Zonen (mit tatsächlichen Daten) anlegen
        if spec.kind is not None or any(
            coordinator.data.get(p.key) is not None
            for p in (spec.target, spec.current, spec.opmode) if p is not None)
    ]
    entry.async_on_unload(add_specs_when_active(
        coordinator, async_add_entities, specs,
        lambda spec: EbusdZoneClimate(coordinator, spec)))


class EbusdZoneClimate(CoordinatorEntity[EbusdCoordinator], ClimateEntity):
    _attr_has_entity_name = True
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 5
    _attr_max_temp = 30

    def __init__(self, coordinator: EbusdCoordinator, spec: ClimateSpec) -> None:
        super().__init__(coordinator)
        self._spec = spec
        self._day = spec.target
        self._room = spec.current
        self._op = spec.opmode
        self._day_w = spec.target_write or spec.target
        self._op_w = spec.opmode_write or spec.opmode
        self._attr_target_temperature_step = spec.step
        self._attr_name = spec.label or f"Heizkreis {spec.zone}"
        self._attr_unique_id = f"{DOMAIN}_{spec.circuit}_z{spec.zone}_climate".lower()
        self._attr_device_info = build_device_info(coordinator, spec.circuit)

        names = list((self._op_w.values or {}).values()) if self._op_w else []
        self._off = spec.off
        self._auto = spec.auto
        self._presets = [
            v for v in names if v not in (spec.off, spec.auto, *spec.hidden)]
        self._heat_default = spec.heat

        modes = [HVACMode.HEAT]
        if self._off:
            modes.insert(0, HVACMode.OFF)
        if self._auto:
            modes.append(HVACMode.AUTO)
        self._attr_hvac_modes = modes

        feature = ClimateEntityFeature.TARGET_TEMPERATURE
        if self._off:
            feature |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        if self._presets:
            self._attr_preset_modes = self._presets
            feature |= ClimateEntityFeature.PRESET_MODE
        self._attr_supported_features = feature

    def _val(self, desc: FieldDesc | None) -> Any:
        return self.coordinator.data.get(desc.key) if desc else None

    @property
    def current_temperature(self) -> float | None:
        try:
            return float(self._val(self._room))
        except (TypeError, ValueError):
            return None

    @property
    def target_temperature(self) -> float | None:
        for desc in (self._spec.setpoint, self._day):
            try:
                return float(self._val(desc))
            except (TypeError, ValueError):
                continue
        return None

    @property
    def hvac_mode(self) -> HVACMode:
        value = self._val(self._op)
        if value is not None and (value == self._off or value in self._spec.hidden):
            return HVACMode.OFF
        if value is not None and value == self._auto:
            return HVACMode.AUTO
        return HVACMode.HEAT

    @property
    def supported_features(self) -> ClimateEntityFeature:
        features = self._attr_supported_features
        if self._setpoint_idle():
            features &= ~ClimateEntityFeature.TARGET_TEMPERATURE
        return features

    def _setpoint_idle(self) -> bool:
        """Automatikbetrieb, Sollwert gilt nur manuell: ein neuer bliebe wirkungslos."""
        return self._spec.target_manual_only and self.hvac_mode == HVACMode.AUTO

    @property
    def preset_mode(self) -> str | None:
        value = self._val(self._op)
        return value if value in (self._presets or []) else None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get("temperature")
        if temp is None:
            return
        if self._setpoint_idle():
            raise ServiceValidationError(
                f"Heizkreis {self._spec.zone}: der Sollwert gilt nur im manuellen Betrieb, "
                "das Zeitprogramm hat eigene Sollwerte")
        out: object = int(temp) if float(temp).is_integer() else temp
        await self._write(self._day_w, self._day, out)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._write_mode(self._off)
        elif hvac_mode == HVACMode.AUTO:
            await self._write_mode(self._auto)
        elif hvac_mode == HVACMode.HEAT:
            await self._write_mode(self._heat_default)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode in (self._presets or []):
            await self._write_mode(preset_mode)

    async def async_turn_off(self) -> None:
        await self._write_mode(self._off)

    async def async_turn_on(self) -> None:
        await self._write_mode(self._heat_default)

    async def _write_mode(self, value: str | None) -> None:
        if self._op_w and self._op and value:
            await self._write(self._op_w, self._op, value)

    async def _write(self, desc: FieldDesc, shown: FieldDesc, value: object) -> None:
        try:
            await self.coordinator.client.write(desc.circuit, desc.message, value)
        except EbusdError as err:
            raise HomeAssistantError(f"Zonen-Write fehlgeschlagen: {err}") from err
        try:
            await self.coordinator.client.read(shown.circuit, shown.message)
        except EbusdError:
            pass
        await self.coordinator.async_request_refresh()
