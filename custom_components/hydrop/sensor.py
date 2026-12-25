"""Sensor entity for the Hydrop integration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any

import aiohttp

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolumeFlowRate
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .const import (
    API_BASE_URL,
    CONF_DEVICE_NAME,
    CONF_SENSOR_NAME,
    DOMAIN,
)

MAX_BACKOFF_SECONDS = 6 * 60 * 60

STORAGE_VERSION = 1

# Longer gaps between two readings are not booked on a single day.
MAX_GAP_SECONDS = 48 * 60 * 60
# Without a new reading for this long, the last flow rate is outdated.
MAX_FLOW_AGE_SECONDS = 2 * 60 * 60
# Tolerated clock difference for readings from the future.
MAX_CLOCK_SKEW_SECONDS = 60 * 60

_LOGGER = logging.getLogger(__name__)

SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="meterReading",
        translation_key="meter_reading",
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement="m³",
        icon="mdi:water-pump",
    ),
    SensorEntityDescription(
        key="averageFlowRate",
        translation_key="average_flow_rate",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        icon="mdi:water-flow",
    ),
    SensorEntityDescription(
        key="dailyConsumption",
        translation_key="daily_consumption",
        device_class=SensorDeviceClass.WATER,
        # With last_reset: at long polling intervals a new day may start with a
        # value close to the previous one, which TOTAL_INCREASING would miss.
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement="L",
        icon="mdi:water",
    ),
    SensorEntityDescription(
        key="measurementTime",
        translation_key="measurement_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        state_class=None,
        native_unit_of_measurement=None,
        icon="mdi:clock-outline",
    ),
)


def get_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the store holding the readings of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def _is_valid_state(state: Any) -> bool:
    """Check the structure of a stored state."""
    return (
        isinstance(state, dict)
        and isinstance(state.get("day"), str)
        and dt_util.parse_date(state["day"]) is not None
        and all(
            isinstance(state.get(key), (int, float)) and math.isfinite(state[key])
            for key in ("day_start_value", "value", "timestamp", "flow")
        )
    )


def _next_state(
    state: dict[str, Any] | None, value: float, timestamp: int, now: int, today: str
) -> dict[str, Any]:
    """Return the new state after receiving a meter reading."""
    if state is None:
        return {
            "day": today,
            "day_start_value": value,
            "value": value,
            "timestamp": timestamp,
            "flow": 0.0,
        }

    state = dict(state)
    if state["day"] != today:
        # The last known reading is the start of the new day, so nothing
        # consumed between two polls around midnight gets lost.
        state["day"] = today
        state["day_start_value"] = state["value"]

    seconds = timestamp - state["timestamp"]
    if seconds > 0:
        if seconds > MAX_GAP_SECONDS:
            state["day_start_value"] = value
        delta_liters = (value - state["value"]) * 1000
        state["flow"] = max(0.0, round(delta_liters / (seconds / 60), 3))
        state["value"] = value
        state["timestamp"] = timestamp
    elif now - state["timestamp"] > MAX_FLOW_AGE_SECONDS:
        state["flow"] = 0.0
    return state


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Hydrop sensor platform."""
    coordinator: HydropDataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    sensor_name = config_entry.data[CONF_SENSOR_NAME]

    async_add_entities(
        HydropSensor(coordinator, config_entry, sensor_name, description)
        for description in SENSOR_DESCRIPTIONS
    )


class HydropDataUpdateCoordinator(DataUpdateCoordinator):
    """Coordinator to fetch data from Hydrop API."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        device_name: str,
        api_key: str,
        scan_interval: timedelta,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=scan_interval,
            config_entry=config_entry,
        )
        self._scan_interval = scan_interval
        self.device_name = device_name
        self.api_key = api_key
        self.url = API_BASE_URL.format(device_name=device_name)
        self._store = get_store(hass, config_entry.entry_id)
        self._state: dict[str, Any] | None = None
        self._failures = 0

    @property
    def day_start(self) -> datetime | None:
        """Return the local start of the day the daily consumption refers to."""
        if self._state is None:
            return None
        day = dt_util.parse_date(self._state["day"])
        return dt_util.start_of_local_day(day) if day else None

    async def _async_setup(self) -> None:
        """Load the last readings, so they survive restarts and reloads."""
        try:
            state = await self._store.async_load()
        except Exception:  # noqa: BLE001 - must never block the setup
            _LOGGER.warning("Could not load stored Hydrop readings", exc_info=True)
            return
        if state is None:
            return
        if _is_valid_state(state):
            self._state = state
        else:
            _LOGGER.warning("Ignoring invalid stored Hydrop readings")

    async def _async_save_state(self) -> None:
        """Store the readings immediately, a delayed save could get lost on reload."""
        try:
            await self._store.async_save(self._state)
        except Exception:  # noqa: BLE001 - must not count as an API failure
            _LOGGER.warning("Could not store Hydrop readings", exc_info=True)

    def _backoff(self, seconds: float | None = None) -> None:
        """Increase the polling interval after a failed request."""
        self._failures += 1
        base_seconds = self._scan_interval.total_seconds()
        if seconds is None:
            seconds = base_seconds * 2 ** (self._failures - 1)
        self.update_interval = timedelta(
            seconds=min(max(seconds, base_seconds), MAX_BACKOFF_SECONDS)
        )

    async def _async_update_data(self) -> dict:
        """Fetch data from Hydrop API."""
        previous_state = self._state
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                self.url,
                headers={"apikey": self.api_key},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as response:
                if response.status in (401, 403):
                    # Invalid key: retrying quickly only risks an API ban.
                    self._failures += 1
                    self.update_interval = timedelta(seconds=MAX_BACKOFF_SECONDS)
                    raise UpdateFailed(
                        f"Hydrop API rejected credentials (HTTP {response.status})"
                    )
                if response.status == 429:
                    retry_after = response.headers.get("Retry-After", "")
                    self._backoff(
                        float(retry_after) if retry_after.isdigit() else None
                    )
                    raise UpdateFailed("Hydrop API rate limit reached (HTTP 429)")
                response.raise_for_status()
                raw = await response.json()
                result = self._parse(raw)
        except UpdateFailed:
            raise
        except Exception as err:
            self._backoff()
            raise UpdateFailed(f"Error fetching Hydrop data: {err}") from err

        # Success: restore the normal polling interval.
        self._failures = 0
        self.update_interval = self._scan_interval
        if self._state != previous_state:
            await self._async_save_state()
        return result

    def _parse(self, data: dict) -> dict:
        """Extract and compute all sensor values from raw API response."""
        result: dict[str, Any] = {}
        try:
            sensors = data.get("sensors", [])
            if not sensors or not sensors[0].get("records"):
                return result

            records = sensors[0]["records"]
            latest = records[0]

            current_value = float(latest["meterValue"])
            if not math.isfinite(current_value):
                raise ValueError(f"invalid meter value {current_value}")
            raw_ts = latest.get("timestamp")

            result["meterReading"] = current_value

            # Unix-Timestamp → timezone-aware datetime
            if raw_ts is not None:
                try:
                    result["measurementTime"] = datetime.fromtimestamp(
                        int(raw_ts), tz=timezone.utc
                    )
                except (ValueError, TypeError, OSError):
                    result["measurementTime"] = None
            else:
                result["measurementTime"] = None

            # Fehlender oder unplausibler Zeitstempel: Abfragezeit verwenden
            local_now = dt_util.now()
            now = int(local_now.timestamp())
            timestamp = int(raw_ts) if raw_ts is not None else now
            if timestamp > now + MAX_CLOCK_SKEW_SECONDS:
                timestamp = now

            self._state = _next_state(
                self._state,
                current_value,
                timestamp,
                now,
                local_now.date().isoformat(),
            )

            # Tagesverbrauch in Liter, nie negativ (z. B. nach Zählertausch)
            daily_m3 = self._state["value"] - self._state["day_start_value"]
            result["dailyConsumption"] = max(0.0, round(daily_m3 * 1000, 2))

            # Durchfluss in L/min
            result["averageFlowRate"] = self._state["flow"]

        except (KeyError, IndexError, TypeError, ValueError) as err:
            _LOGGER.warning("Could not parse Hydrop data: %s", err)

        return result


class HydropSensor(CoordinatorEntity, SensorEntity):
    """Representation of a Hydrop sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: HydropDataUpdateCoordinator,
        config_entry: ConfigEntry,
        sensor_name: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the Hydrop sensor."""
        super().__init__(coordinator, config_entry)
        self.entity_description = description
        self._attr_unique_id = (
            f"hydrop_{config_entry.data[CONF_DEVICE_NAME]}_{description.key}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.data[CONF_DEVICE_NAME])},
            name=sensor_name,
            manufacturer="Hydrop Systems",
            model="Wasserzähler",
            configuration_url="https://hydrop-systems.com",
        )

    @property
    def native_value(self) -> Any:
        """Return the current sensor value."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get(self.entity_description.key)

    @property
    def last_reset(self) -> datetime | None:
        """Return the start of the day for the daily consumption."""
        if self.entity_description.key != "dailyConsumption":
            return None
        return self.coordinator.day_start
