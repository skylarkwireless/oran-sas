"""Hardware control for live O-RAN Agent connections and simulated V3 radios."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ruamel.yaml import YAML

from oran_sas.server.config_manager import get_logger

if TYPE_CHECKING:
    from oran_sas.server.oran_agent_connection import OranAgentConnection


@dataclass
class DeviceInfo:
    """Hardware device information."""

    device_id: str  # Connection handle or identifier
    serial_number: str  # Device serial number
    device_type: str
    is_alive: bool = False
    is_configured: bool = False
    extra_info: Dict[str, Any] = None  # Hardware-specific additional info

    def __post_init__(self):
        if self.extra_info is None:
            self.extra_info = {}


@dataclass
class SpectrumGrant:
    """Spectrum grant parameters."""

    freq_low_hz: int
    freq_high_hz: int
    max_eirp_dbm: float


class Hardware(ABC):
    """Discover radios and apply SAS grants to live or simulated hardware."""

    # ============= Device Discovery & Information =============

    @abstractmethod
    def discover_base_stations(self) -> List[DeviceInfo]:
        """
        Discover all base station devices.

        Returns:
            List of DeviceInfo for discovered base stations
        """
        pass

    @abstractmethod
    def discover_user_equipment(self) -> List[DeviceInfo]:
        """
        Discover all user equipment devices (UEs/Falco).

        Returns:
            List of DeviceInfo for discovered UEs
        """
        pass

    @abstractmethod
    def get_device_info(self, device_id: str) -> Optional[DeviceInfo]:
        """
        Get detailed information about a specific device.

        Args:
            device_id: Device connection handle or identifier

        Returns:
            DeviceInfo if device found, None otherwise
        """
        pass

    @abstractmethod
    def is_device_alive(self, device_id: str) -> bool:
        """
        Check if a device is responsive/alive.

        Args:
            device_id: Device connection handle or identifier

        Returns:
            True if device is alive, False otherwise
        """
        pass

    # ============= Transmission Control =============

    @abstractmethod
    def enable_transmission(self, device_id: str) -> bool:
        """
        Enable RF transmission for a device (allow).

        Args:
            device_id: Device connection handle or identifier

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def disable_transmission(self, device_id: str) -> bool:
        """
        Disable RF transmission for a device (block).

        Args:
            device_id: Device connection handle or identifier

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def enable_transmission_multi(self, device_ids: List[str]) -> bool:
        """
        Enable RF transmission for multiple devices (bulk allow).

        Args:
            device_ids: List of device connection handles

        Returns:
            True if all successful, False otherwise
        """
        pass

    @abstractmethod
    def disable_transmission_multi(self, device_ids: List[str]) -> bool:
        """
        Disable RF transmission for multiple devices (bulk block).

        Args:
            device_ids: List of device connection handles

        Returns:
            True if all successful, False otherwise
        """
        pass

    @abstractmethod
    def get_device_states(self) -> Dict[str, List[str]]:
        """
        Get current transmission states of all devices.

        Returns:
            Dict with 'good' and 'blocked' device lists
            Example: {'good': ['device1'], 'blocked': ['device2']}
        """
        pass

    # ============= Radio Frequency Configuration =============

    @abstractmethod
    def set_center_frequency(self, device_id: str, freq_hz: int) -> bool:
        """
        Set the center frequency for a device.

        Args:
            device_id: Device connection handle or identifier
            freq_hz: Center frequency in Hz

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def get_center_frequency(
        self, device_id: str, with_details: bool = False
    ) -> Optional[int]:
        """
        Get the current center frequency of a device.

        Args:
            device_id: Device connection handle or identifier
            with_details: If True, return additional frequency details

        Returns:
            Center frequency in Hz, or None if unavailable
        """
        pass

    @abstractmethod
    def apply_spectrum_grant(self, device_id: str, grant: SpectrumGrant) -> bool:
        """
        Apply a spectrum grant to a device.

        Args:
            device_id: Device connection handle or identifier
            grant: Spectrum grant parameters

        Returns:
            True if successful, False otherwise
        """
        pass

    # ============= Hardware Configuration =============

    @abstractmethod
    def configure_hardware(self, device_id: str) -> bool:
        """
        Perform initial hardware configuration.

        Args:
            device_id: Device connection handle or identifier

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def configure_phy_layer(self, device_id: str) -> bool:
        """
        Configure the physical layer.

        Args:
            device_id: Device connection handle or identifier

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def is_configured(
        self, device_id: str, check_hw: bool = True, check_phy: bool = True
    ) -> bool:
        """
        Check if device is properly configured.

        Args:
            device_id: Device connection handle or identifier
            check_hw: Check hardware configuration
            check_phy: Check PHY configuration

        Returns:
            True if configured, False otherwise
        """
        pass

    # ============= UE-Specific Operations =============

    @abstractmethod
    def set_ue_sas_registered(self, device_id: str, registered: bool) -> bool:
        """
        Set SAS registration status for a UE device.
        For UEs, this is used instead of enable/disable_transmission.

        Args:
            device_id: UE device connection handle
            registered: True to register, False to unregister

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def get_ue_sas_registration(self, serial_number: str) -> Optional[Dict[str, Any]]:
        """
        Get SAS registration information for a UE.

        Args:
            serial_number: UE serial number

        Returns:
            Registration info dict or None if not found
        """
        pass

    # ============= SAS Mode Configuration =============

    @abstractmethod
    def is_sas_mode_enabled(self) -> bool:
        """
        Check if SAS mode is enabled system-wide.

        Returns:
            True if SAS mode is enabled, False otherwise
        """
        pass

    @abstractmethod
    def set_sas_mode(self, enabled: bool) -> bool:
        """
        Enable or disable SAS mode system-wide.

        Args:
            enabled: True to enable, False to disable

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def set_uplink_throttle(self, period_ms: int) -> bool:
        """
        Set the uplink throttle period.

        Args:
            period_ms: Throttle period in milliseconds

        Returns:
            True if successful, False otherwise
        """
        pass

    @abstractmethod
    def get_uplink_throttle(self) -> int:
        """
        Get the current uplink throttle period.

        Returns:
            Throttle period in milliseconds
        """
        pass

    @abstractmethod
    def is_phy_enabled(self, device_id: str) -> bool:
        """
        Check if PHY is enabled for a device.

        Args:
            device_id: Device connection handle or identifier

        Returns:
            True if PHY is enabled, False otherwise
        """
        pass

    # ============= System Operations =============

    @abstractmethod
    def is_hardware_alive(self) -> bool:
        """
        Check if the hardware control system is responsive.

        Returns:
            True if hardware system is alive, False otherwise
        """
        pass

    @abstractmethod
    def get_all_devices_info(self) -> Dict[str, Any]:
        """
        Get information for all devices at once (bulk retrieval).

        Returns:
            Dict mapping device_id -> device_info for all devices in the system
        """
        pass


class V3Hardware(Hardware):
    """Control live radios through Skylark's proprietary O-RAN Agent.

    The agent is external to this package. This adapter shows how to map the
    Hardware interface to a controller's discovery and radio commands.
    """

    def __init__(self, connection: OranAgentConnection):
        from oran_sas.gen import oran_messages_pb2

        self._oran = oran_messages_pb2
        self.connection = connection
        self.logger = get_logger(__name__)

    def _send(self, request) -> Any:
        """Send an OranRequest synchronously via the async connection.

        Uses run_coroutine_threadsafe to schedule the async send on the main
        event loop. Must be called from a worker thread (not the event loop
        thread) so the blocking wait doesn't deadlock the loop.
        """
        import asyncio

        loop = self.connection._loop
        if loop is None:
            raise ConnectionError("ORAN Agent connection not started")

        cf = asyncio.run_coroutine_threadsafe(
            self.connection.send_request(request), loop
        )
        from oran_sas.server.oran_agent_connection import REQUEST_TIMEOUT_SECONDS

        try:
            response = cf.result(timeout=REQUEST_TIMEOUT_SECONDS)
        except TimeoutError:
            cf.cancel()
            raise
        if not response.success:
            raise RuntimeError(response.error_message or "ORAN Agent request failed")
        expected = {
            self._oran.GET_DEVICES: "devices",
            self._oran.GET_HARDWARE_INFO: "hardware_info",
            self._oran.GET_RADIO_CONFIG: "radio_config_status",
            self._oran.GET_TRANSPORT_CONFIG: "transport_config",
            self._oran.GET_GNB_CONFIG: "gnb_config_status",
            self._oran.SET_GNB_CONFIG: "gnb_config_result",
            self._oran.SET_RADIO_CONFIG: "radio_config_result",
        }[request.command]
        if response.WhichOneof("result") != expected:
            raise RuntimeError(f"ORAN Agent response missing {expected}")
        return response

    # ============= Device Discovery & Information =============

    def discover_base_stations(self) -> List[DeviceInfo]:
        """Discover O-RU devices via GET_DEVICES."""
        try:
            response = self._send(
                self._oran.OranRequest(command=self._oran.GET_DEVICES)
            )
            return [
                DeviceInfo(
                    device_id=serial,
                    serial_number=serial,
                    device_type="O-RU",
                    is_alive=True,
                )
                for serial in response.devices.serials
            ]
        except Exception as e:
            self.logger.error(f"discover_base_stations failed: {e}", exc_info=True)
            return []

    def discover_user_equipment(self) -> List[DeviceInfo]:
        """No UE discovery for V3/O-RAN."""
        return []

    def _parse_hardware_info(self, response) -> dict[str, str]:
        """Extract hardware component fields from a HardwareInfoResponse.

        The oran-agent sends a typed HardwareInfoResponse with nested
        Hardware -> HardwareComponent protobuf messages.
        """
        comp = response.hardware_info.hardware.component
        state = comp.state
        return {
            "name": comp.name,
            "serial_num": comp.serial_num,
            "mfg_name": comp.mfg_name,
            "model_name": comp.model_name,
            "oran_name": comp.oran_name or comp.name,
            "software_rev": comp.software_rev,
            "oper_state": state.oper_state,
        }

    def get_device_info(self, device_id: str) -> Optional[DeviceInfo]:
        """Get device info via GET_HARDWARE_INFO."""
        try:
            response = self._send(
                self._oran.OranRequest(
                    command=self._oran.GET_HARDWARE_INFO, serial=device_id
                )
            )
            comp = self._parse_hardware_info(response)
            return DeviceInfo(
                device_id=device_id,
                serial_number=comp.get("serial_num") or device_id,
                device_type="O-RU",
                is_alive=True,
                extra_info={
                    "name": comp.get("name", ""),
                    "mfg_name": comp.get("mfg_name", ""),
                    "model_name": comp.get("model_name", ""),
                    "oran_name": comp.get("oran_name", ""),
                    "software_rev": comp.get("software_rev", ""),
                    "oper_state": comp.get("oper_state", ""),
                },
            )
        except Exception as e:
            self.logger.error(
                f"get_device_info failed for {device_id}: {e}", exc_info=True
            )
            return None

    def is_device_alive(self, device_id: str) -> bool:
        """Check device liveness via GET_HARDWARE_INFO."""
        return self.get_device_info(device_id) is not None

    # ============= Transmission Control =============

    def _set_rf_active(self, device_id: str, activate: bool) -> bool:
        try:
            response = self._send(
                self._oran.OranRequest(
                    command=self._oran.SET_RADIO_CONFIG,
                    serial=device_id,
                    radio_config=self._oran.RadioConfigRequest(activate=activate),
                )
            )
            if not response.radio_config_result.activate_set:
                raise RuntimeError("ORAN Agent did not apply RF activation state")
            return True
        except Exception as e:
            self.logger.warning(f"RF activate={activate} failed for {device_id}: {e}")
            return False

    def enable_transmission(self, device_id: str) -> bool:
        """Resume RF without reconfiguring the radio."""
        return self._set_rf_active(device_id, True)

    def disable_transmission(self, device_id: str) -> bool:
        """Stop RF without depending on configuration readback."""
        return self._set_rf_active(device_id, False)

    def enable_transmission_multi(self, device_ids: List[str]) -> bool:
        # Evaluate every operation, even when an earlier device failed.
        return all([self.enable_transmission(device_id) for device_id in device_ids])

    def disable_transmission_multi(self, device_ids: List[str]) -> bool:
        return all([self.disable_transmission(device_id) for device_id in device_ids])

    def get_device_states(self) -> Dict[str, List[str]]:
        """Get device states via GET_RADIO_CONFIG per device."""
        try:
            devices = self.discover_base_stations()
            good, blocked = [], []
            for dev in devices:
                response = self._send(
                    self._oran.OranRequest(
                        command=self._oran.GET_RADIO_CONFIG,
                        serial=dev.serial_number,
                    )
                )
                if response.radio_config_status.active:
                    good.append(dev.device_id)
                else:
                    blocked.append(dev.device_id)
            return {"good": good, "blocked": blocked}
        except Exception as e:
            self.logger.error(f"get_device_states failed: {e}", exc_info=True)
            return {"good": [], "blocked": []}

    # ============= Radio Frequency Configuration =============

    @staticmethod
    def _normalize_mac(mac: str) -> str:
        normalized = mac.replace(":", "").replace("-", "").replace(".", "").lower()
        if len(normalized) != 12 or any(
            c not in "0123456789abcdef" for c in normalized
        ):
            raise ValueError(f"Invalid O-RU MAC address: {mac!r}")
        if normalized == "000000000000":
            raise ValueError("O-RU MAC address is not provisioned")
        return normalized

    def _get_cell_config(self, device_id: str):
        """Resolve the physical cell from current transport and gNB inventory."""
        transport = self._send(
            self._oran.OranRequest(
                command=self._oran.GET_TRANSPORT_CONFIG, serial=device_id
            )
        ).transport_config
        mac = self._normalize_mac(transport.oru_mac)
        status = self._send(
            self._oran.OranRequest(command=self._oran.GET_GNB_CONFIG)
        ).gnb_config_status
        matches = [
            cell
            for cell in status.cells
            if cell.oru_mac and self._normalize_mac(cell.oru_mac) == mac
        ]
        if len(matches) != 1 or matches[0].cell_index == 0:
            raise ValueError(f"No unique physical cell mapping for {device_id}")
        indexes = [cell.cell_index for cell in status.cells]
        if len(set(indexes)) != len(indexes) or 0 in indexes:
            raise ValueError("Invalid or duplicate physical cell indexes")
        return status, matches[0]

    @staticmethod
    def _saved_carrier(status, cell_index: int):
        carriers = [c for c in status.cell_carriers if c.cell_index == cell_index]
        if len(carriers) != 1:
            raise ValueError(f"No unique saved carrier for cell {cell_index}")
        return carriers[0]

    def _configure_carrier(
        self, device_id: str, frequency_mhz: float, **fields
    ) -> bool:
        if frequency_mhz <= 0:
            raise ValueError("Center frequency must be positive")
        status, cell = self._get_cell_config(device_id)
        if status.missing_required:
            raise ValueError(
                "Provision the gNB baseline first; missing: "
                + ", ".join(status.missing_required)
            )
        if any(not c.HasField("active") for c in status.cells):
            raise ValueError("Agent did not report the saved cell selection")
        selected = sorted(c.cell_index for c in status.cells if c.active)
        if cell.cell_index not in selected:
            raise ValueError(
                f"Cell {cell.cell_index} is excluded from the gNB selection"
            )
        # Frequency-only updates inherit the saved bandwidth and band on the agent.
        if not fields:
            carrier = self._saved_carrier(status, cell.cell_index)
            if not carrier.channel_bw or not carrier.nr_freq_band:
                raise ValueError("Target cell has no saved bandwidth/band")
        response = self._send(
            self._oran.OranRequest(
                command=self._oran.SET_GNB_CONFIG,
                gnb_config=self._oran.GnbConfigRequest(
                    cells=selected,
                    cell_carriers=[
                        self._oran.GnbCellCarrier(
                            cell_index=cell.cell_index,
                            frequency=frequency_mhz,
                            **fields,
                        )
                    ],
                    restart_services=True,
                ),
            )
        )
        result = response.gnb_config_result
        if not result.services_restarted or device_id not in result.configured_orus:
            raise RuntimeError(
                "Agent did not confirm target radio configuration and gNB restart"
            )
        return True

    def set_center_frequency(self, device_id: str, freq_hz: int) -> bool:
        """Update one cell through the agent's ordered gNB configuration flow."""
        try:
            return self._configure_carrier(device_id, freq_hz / 1_000_000)
        except Exception as e:
            self.logger.error(f"set_center_frequency failed for {device_id}: {e}")
            return False

    def get_center_frequency(
        self, device_id: str, with_details: bool = False
    ) -> Optional[int]:
        """Return the saved per-cell frequency, not a claim about live RF state."""
        try:
            status, cell = self._get_cell_config(device_id)
            carrier = self._saved_carrier(status, cell.cell_index)
            return (
                round(carrier.frequency * 1_000_000) if carrier.frequency > 0 else None
            )
        except Exception as e:
            self.logger.error(f"get_center_frequency failed for {device_id}: {e}")
            return None

    def apply_spectrum_grant(self, device_id: str, grant: SpectrumGrant) -> bool:
        """Configure the cell's carrier and restart through SET_GNB_CONFIG.

        Power enforcement is unsupported by the current agent and is not sent.
        """
        try:
            bandwidth_hz = grant.freq_high_hz - grant.freq_low_hz
            bandwidth_mhz, remainder = divmod(bandwidth_hz, 1_000_000)
            if grant.freq_low_hz <= 0 or bandwidth_mhz <= 0 or remainder:
                raise ValueError(
                    "Grant must have positive bounds and a whole-MHz bandwidth"
                )
            return self._configure_carrier(
                device_id,
                (grant.freq_low_hz + grant.freq_high_hz) / 2_000_000,
                channel_bw=f"{bandwidth_mhz}MHZ",
                nr_freq_band="n48",
            )
        except Exception as e:
            self.logger.warning(f"apply_spectrum_grant failed for {device_id}: {e}")
            return False

    def configure_hardware(self, device_id: str) -> bool:
        return True

    def configure_phy_layer(self, device_id: str) -> bool:
        return True

    def is_configured(
        self, device_id: str, check_hw: bool = True, check_phy: bool = True
    ) -> bool:
        if not check_hw and not check_phy:
            return True
        try:
            status, cell = self._get_cell_config(device_id)
            carrier = self._saved_carrier(status, cell.cell_index)
            return bool(
                cell.active
                and not status.missing_required
                and carrier.frequency > 0
                and carrier.channel_bw
                and carrier.nr_freq_band
                and device_id in status.sonic_configured_orus
            )
        except Exception as e:
            self.logger.warning(f"is_configured failed for {device_id}: {e}")
            return False

    def set_ue_sas_registered(self, device_id: str, registered: bool) -> bool:
        return True

    def get_ue_sas_registration(self, serial_number: str) -> Optional[Dict[str, Any]]:
        return None

    def is_sas_mode_enabled(self) -> bool:
        return True

    def set_sas_mode(self, enabled: bool) -> bool:
        return True

    def set_uplink_throttle(self, period_ms: int) -> bool:
        return True

    def get_uplink_throttle(self) -> int:
        return 0

    def is_phy_enabled(self, device_id: str) -> bool:
        return True

    # ============= System Operations =============

    def is_hardware_alive(self) -> bool:
        """Check if ORAN Agent is connected."""
        return self.connection.is_connected()

    def get_all_devices_info(self) -> Dict[str, Any]:
        """Get all device info via GET_DEVICES + GET_HARDWARE_INFO."""
        try:
            devices = self.discover_base_stations()
            result = {}
            for dev in devices:
                info = self.get_device_info(dev.device_id)
                if info:
                    device_info = dict(info.extra_info)
                    # load_bs_cbsds treats two hops as a standalone reference node.
                    device_info["hops"] = 2
                    result[dev.device_id] = device_info
            return result
        except Exception as e:
            self.logger.error(f"get_all_devices_info failed: {e}", exc_info=True)
            return {}


class V3HardwareSim(Hardware):
    """Simulated V3 (O-RAN) hardware for testing without a real ORAN Agent.

    Loads simulated O-RU devices from a YAML config file and tracks
    radio configuration state (frequency, bandwidth, EIRP, active)
    so the full SAS protocol cycle can be tested end-to-end.

    Config format (device_sim_v3.yaml):
        devices:
          - serial: PP1A000001
          - serial: PP1A000002
          - serial: PP1A000003
    """

    def __init__(self, config_path: Path):
        self.logger = get_logger(__name__)
        self.config_path = config_path
        self._sim_devices = self._load_sim_devices()
        # Per-device radio config state: serial -> {center_freq, bandwidth, tx_eirp, active}
        self._radio_state: Dict[str, Dict[str, Any]] = {
            dev["serial"]: {
                "center_frequency_hz": 0,
                "channel_bandwidth_hz": 0,
                "tx_eirp_dbm": 0.0,
                "rx_eirp_dbm": 0.0,
                "active": False,
            }
            for dev in self._sim_devices
        }

    def _load_sim_devices(self) -> List[Dict[str, Any]]:
        """Load simulated O-RU devices from config file."""
        try:
            yaml = YAML(typ="safe")
            config = yaml.load(self.config_path)
            devices = config.get("devices", [])
            self.logger.info(
                f"V3HardwareSim: loaded {len(devices)} simulated O-RU devices"
            )
            return devices
        except Exception as e:
            self.logger.error(f"Failed to load sim devices: {e}")
            return []

    # ============= Device Discovery & Information =============

    def discover_base_stations(self) -> List[DeviceInfo]:
        """Return simulated O-RU devices from config."""
        return [
            DeviceInfo(
                device_id=dev["serial"],
                serial_number=dev["serial"],
                device_type="O-RU",
                is_alive=True,
            )
            for dev in self._sim_devices
        ]

    def discover_user_equipment(self) -> List[DeviceInfo]:
        return []

    def get_device_info(self, device_id: str) -> Optional[DeviceInfo]:
        """Get simulated device info."""
        for dev in self._sim_devices:
            if dev["serial"] == device_id:
                return DeviceInfo(
                    device_id=device_id,
                    serial_number=dev["serial"],
                    device_type="O-RU",
                    is_alive=True,
                    extra_info={
                        "name": f"Sim_{dev['serial']}",
                        "mfg_name": "Simulated",
                        "model_name": "SIM-O-RU",
                        "oran_name": "",
                        "software_rev": "0.0.0",
                        "oper_state": "enabled",
                    },
                )
        return None

    def is_device_alive(self, device_id: str) -> bool:
        return self.get_device_info(device_id) is not None

    # ============= Transmission Control =============

    def enable_transmission(self, device_id: str) -> bool:
        if device_id in self._radio_state:
            self._radio_state[device_id]["active"] = True
            self.logger.debug(f"V3Sim: enable_transmission({device_id})")
            return True
        return False

    def disable_transmission(self, device_id: str) -> bool:
        if device_id in self._radio_state:
            self._radio_state[device_id]["active"] = False
            self.logger.debug(f"V3Sim: disable_transmission({device_id})")
            return True
        return False

    def enable_transmission_multi(self, device_ids: List[str]) -> bool:
        for device_id in device_ids:
            self.enable_transmission(device_id)
        return True

    def disable_transmission_multi(self, device_ids: List[str]) -> bool:
        for device_id in device_ids:
            self.disable_transmission(device_id)
        return True

    def get_device_states(self) -> Dict[str, List[str]]:
        good, blocked = [], []
        for serial, state in self._radio_state.items():
            if state["active"]:
                good.append(serial)
            else:
                blocked.append(serial)
        return {"good": good, "blocked": blocked}

    # ============= Radio Frequency Configuration =============

    def set_center_frequency(self, device_id: str, freq_hz: int) -> bool:
        if device_id in self._radio_state:
            self._radio_state[device_id]["center_frequency_hz"] = freq_hz
            self.logger.debug(f"V3Sim: set_center_frequency({device_id}, {freq_hz})")
            return True
        return False

    def get_center_frequency(
        self, device_id: str, with_details: bool = False
    ) -> Optional[int]:
        state = self._radio_state.get(device_id)
        if state:
            freq = state["center_frequency_hz"]
            return freq or None
        return None

    def apply_spectrum_grant(self, device_id: str, grant: SpectrumGrant) -> bool:
        if device_id in self._radio_state:
            center_freq = (grant.freq_low_hz + grant.freq_high_hz) // 2
            bandwidth = grant.freq_high_hz - grant.freq_low_hz
            self._radio_state[device_id]["center_frequency_hz"] = center_freq
            self._radio_state[device_id]["channel_bandwidth_hz"] = bandwidth
            self._radio_state[device_id]["tx_eirp_dbm"] = grant.max_eirp_dbm
            self.logger.debug(
                f"V3Sim: apply_spectrum_grant({device_id}, "
                f"{grant.freq_low_hz}-{grant.freq_high_hz} Hz, {grant.max_eirp_dbm} dBm)"
            )
            return True
        return False

    def configure_hardware(self, device_id: str) -> bool:
        return True

    def configure_phy_layer(self, device_id: str) -> bool:
        return True

    def is_configured(
        self, device_id: str, check_hw: bool = True, check_phy: bool = True
    ) -> bool:
        return True

    def set_ue_sas_registered(self, device_id: str, registered: bool) -> bool:
        return True

    def get_ue_sas_registration(self, serial_number: str) -> Optional[Dict[str, Any]]:
        return None

    def is_sas_mode_enabled(self) -> bool:
        return True

    def set_sas_mode(self, enabled: bool) -> bool:
        return True

    def set_uplink_throttle(self, period_ms: int) -> bool:
        return True

    def get_uplink_throttle(self) -> int:
        return 0

    def is_phy_enabled(self, device_id: str) -> bool:
        return True

    # ============= System Operations =============

    def is_hardware_alive(self) -> bool:
        return True

    def get_all_devices_info(self) -> Dict[str, Any]:
        result = {}
        for dev in self._sim_devices:
            info = self.get_device_info(dev["serial"])
            if info:
                device_info = dict(info.extra_info)
                # load_bs_cbsds treats two hops as a standalone reference node.
                device_info["hops"] = 2
                result[dev["serial"]] = device_info
        return result
