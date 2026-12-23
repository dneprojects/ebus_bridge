"""Water-heater-Plattform: Warmwasser (Hwc) als echte HA-water_heater-Entity.

Kuratierter Vaillant-Overlay: erkennt die WW-Register der Regler (sensoCOMFORT,
VRC 700/470/430 …) und die Warmwasserkreise der Mode/Status-Familie (geoTHERM,
zeoTHERM, auroMATIC, calorMATIC 630 …, `model.water_heater_specs`) und bildet
daraus ein water_heater ab. Fehlen sie (Nicht-Vaillant), entsteht keins.
Die rohen Einzel-Entitäten bleiben zusätzlich bestehen.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import EbusdError
from .const import DOMAIN
from .coordinator import EbusdCoordinator
from .entity import add_specs_when_active, build_device_info
from .model import FieldDesc, WaterHeaterSpec, water_heater_specs


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: EbusdCoordinator = hass.data[DOMAIN][entry.entry_id]
    entry.async_on_unload(add_specs_when_active(
        coordinator, async_add_entities, water_heater_specs(coordinator.fields),
        lambda spec: EbusdWaterHeater(coordinator, spec)))


class EbusdWaterHeater(CoordinatorEntity[EbusdCoordinator], WaterHeaterEntity):
    _attr_has_entity_name = True
    _attr_name = "Warmwasser"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 35
    _attr_max_temp = 70

    def __init__(self, coordinator: EbusdCoordinator, spec: WaterHeaterSpec) -> None:
        super().__init__(coordinator)
        self._circuit = spec.circuit
        self._target = spec.target
        self._current = spec.current
        self._opmode = spec.opmode
        self._target_w = spec.target_write or spec.target
        self._opmode_w = spec.opmode_write or spec.opmode
        self._attr_unique_id = f"{DOMAIN}_{spec.circuit}_water_heater".lower()
        self._attr_device_info = build_device_info(coordinator, spec.circuit)
        feature = WaterHeaterEntityFeature(0)
        if spec.target_settable:
            feature |= WaterHeaterEntityFeature.TARGET_TEMPERATURE
            step = spec.step if spec.step is not None else spec.target.step
            if step is not None:
                self._attr_target_temperature_step = step
        labels = (self._opmode_w.values or {}).values() if self._opmode_w else ()
        if labels:
            self._attr_operation_list = [
                v for v in dict.fromkeys(labels) if v not in spec.hidden]
            if self._opmode_w.writable:
                feature |= WaterHeaterEntityFeature.OPERATION_MODE
        self._attr_supported_features = feature

    def _val(self, desc: FieldDesc | None) -> Any:
        return self.coordinator.data.get(desc.key) if desc else None

    @property
    def current_temperature(self) -> float | None:
        try:
            return float(self._val(self._current))
        except (TypeError, ValueError):
            return None

    @property
    def target_temperature(self) -> float | None:
        try:
            return float(self._val(self._target))
        except (TypeError, ValueError):
            return None

    @property
    def current_operation(self) -> str | None:
        if not self._opmode:
            return None
        value = self._val(self._opmode)
        labels = (self._opmode.values or {}).values()
        if value in (self._attr_operation_list or []) or value in labels:
            return value
        return (self._opmode.values or {}).get(str(value))

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get("temperature")
        if temp is None or not self.supported_features & WaterHeaterEntityFeature.TARGET_TEMPERATURE:
            return
        out: object = int(temp) if float(temp).is_integer() else temp
        await self._write(self._target_w, self._target, out)

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        if self._opmode_w and self._opmode_w.writable and self._opmode:
            await self._write(self._opmode_w, self._opmode, operation_mode)

    async def _write(self, desc: FieldDesc, shown: FieldDesc, value: object) -> None:
        try:
            await self.coordinator.client.write(desc.circuit, desc.message, value)
        except EbusdError as err:
            raise HomeAssistantError(f"WW-Write fehlgeschlagen: {err}") from err
        try:
            await self.coordinator.client.read(shown.circuit, shown.message)
        except EbusdError:
            pass
        await self.coordinator.async_request_refresh()
