from __future__ import annotations

import json
import socket
import ssl
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from logging import Logger
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from oran_sas.server.config_manager import ConfigManager, get_logger
from oran_sas.server.hardware import Hardware
from oran_sas.server.sas_client import SASClient

from .utils import AuthenticatedState, CBSDState, classproperty, without_keys

if TYPE_CHECKING:
    pass

# pylint: disable=arguments-differ, no-member, line-too-long


class Channel:
    """
    Represents a frequency channel in the CBRS spectrum.

    A channel is defined by its frequency range and maximum EIRP.
    Provides utilities for channel manipulation, comparison, and indexing.

    Example:
        Creating and aggregating channels from spectrum inquiry response:

        >>> # Create channel from SAS response
        >>> new_channel = Channel(
        ...     lowFrequency=3550000000, highFrequency=3560000000, max_eirp=37
        ... )
        >>>
        >>> # Aggregate contiguous channels
        >>> blocks = []
        >>> for available_channel in sas_response["availableChannel"]:
        ...     channel = Channel(
        ...         max_eirp=available_channel.get("maxEirp", 37),
        ...         **available_channel["frequencyRange"],
        ...     )
        ...     if blocks and blocks[-1].is_contiguous(channel):
        ...         blocks[-1].extend(channel)  # Merge adjacent
        ...     else:
        ...         blocks.append(channel)  # New block
    """

    # pylint: disable=invalid-name
    def __init__(self, lowFrequency, highFrequency, max_eirp):
        """
        Initialize a Channel with frequency range and power limit.

        :param lowFrequency: Lower bound of frequency range in Hz
        :param highFrequency: Upper bound of frequency range in Hz
        :param max_eirp: Maximum Effective Isotropic Radiated Power in dBm
        """
        self.low_frequency = lowFrequency
        self.high_frequency = highFrequency
        self.max_eirp = max_eirp

    @property
    def bandwidth(self):
        """Calculate bandwidth in Hz (highFrequency - lowFrequency)."""
        return self.high_frequency - self.low_frequency

    @property
    def channel_indexes(self):
        """
        Return list of 10MHz channel indexes within this frequency range.

        Channels are indexed starting at 3550MHz (index 0) with 10MHz spacing.
        The CBRS band spans indexes 0-14 (3550-3700 MHz).

        :returns: List of integer channel indexes covered by this frequency range
        """
        # return list of indexes for 10MHz channels starting at 3550MHz (first index = 0)
        spectrum_min = 3550000000
        channel_bw = 10000000
        rounded_low = (
            round((self.low_frequency - spectrum_min) / channel_bw) * channel_bw
            + spectrum_min
        )
        rounded_high = (
            round((self.high_frequency - spectrum_min) / channel_bw) * channel_bw
            + spectrum_min
        )
        start_index = max((rounded_low - spectrum_min) // channel_bw, 0)
        end_index = min((rounded_high - spectrum_min - channel_bw) // channel_bw, 14)
        return list(range(start_index, end_index + 1))

    def extend(self, channel: "Channel"):
        """
        Extend this channel by merging with a contiguous channel.

        If the provided channel is adjacent (contiguous), this channel's
        frequency range is extended and the max_eirp is set to the minimum
        of the two channels.

        :param channel: Adjacent channel to merge with this one
        """
        if self != channel:
            if self.high_frequency == channel.low_frequency:
                self.max_eirp = min(self.max_eirp, channel.max_eirp)
                self.high_frequency = channel.high_frequency
            if self.low_frequency == channel.high_frequency:
                self.max_eirp = min(self.max_eirp, channel.max_eirp)
                self.low_frequency = channel.low_frequency
            # print(
            #    f"{self.low_frequency/ 1e9}GHz - {self.high_frequency / 1e9}GHz: {self.bandwidth / 1e6}MHz"
            # )
            # self.high_frequency

            # print(f"\t -> {self.high_frequency / 1e9}GHz: {self.bandwidth / 1e6}MHz")

    def is_contiguous(self, channel: "Channel"):
        """
        Check if another channel is adjacent to this one.

        Two channels are contiguous if one's high frequency equals
        the other's low frequency (no gap between them).

        :param channel: Channel to check for contiguity
        :returns: True if channels are adjacent, False otherwise
        """
        return self != channel and (
            self.high_frequency == channel.low_frequency
            or self.low_frequency == channel.high_frequency
        )

    def __eq__(self, value: object) -> bool:
        """
        Check equality based on frequency range.

        :param value: Channel to compare with
        :returns: True if both low and high frequencies match
        """
        return (
            self.high_frequency == value.high_frequency
            and self.low_frequency == value.low_frequency
        )

    def __str__(self):
        """Format channel as human-readable string with GHz and MHz units."""
        return f"{self.low_frequency / 1e9}GHz - {self.high_frequency / 1e9}GHz: {self.bandwidth / 1e6}MHz"

    def __repr__(self) -> str:
        """Return string representation of channel."""
        return str(self)

    def __lt__(self, other):
        """
        Compare channels by low frequency, then bandwidth.

        :param other: Channel to compare with
        :returns: True if this channel sorts before the other
        """
        return (self.low_frequency, self.bandwidth) <= (
            other.low_frequency,
            other.bandwidth,
        )


class CBSD:
    """
    Citizens Broadband Radio Service Device representation.

    Manages the complete lifecycle of a CBSD including registration,
    spectrum inquiry, grant requests, heartbeats, and state transitions
    through the SAS protocol workflow.

    Example:
        Creating CBSDs from different sources:

        >>> # From configuration YAML
        >>> cbsd = CBSD({"cbsdSerialNumber": "radio-001", "fccId": "EXAMPLE-FCC-ID"})
        >>> cbsd.cbsd_state = CBSDState.CBSD_STATE_UNREGISTERED
        >>>
        >>> # From discovered hardware
        >>> cbsd = CBSD({"cbsdSerialNumber": serial, "fccId": "EXAMPLE-FCC-ID"}, serial)
        >>> cbsd.conn_handle = device_handle
        >>> cbsd.set_discovered()
        >>>
        >>> # Setting registration info with CPI signature
        >>> reg_info = {
        ...     "fccId": "EXAMPLE-FCC-ID",
        ...     "cbsdSerialNumber": "radio-001",
        ...     "cpiSignatureData": {"encodedCpiSignedData": "..."},
        ... }
        >>> cbsd.reg_info = reg_info  # Automatically filters operational state
    """

    DISCOVERED_TIMEOUT_SEC = 60  # 60 Seconds before CBSD is considered offline

    def __init__(self, cbsd_reg_info, serial=None) -> None:
        """
        Initialize a CBSD with registration information.

        :param cbsd_reg_info: Registration parameters dict including fccId,
                              cbsdSerialNumber, installationParam, etc.
        :param serial: Optional override for CBSD serial number
        """
        # Mapping of Serial number to Mu2 Control Connection Handle
        # For use with VSNs
        # ex.: LUMA[3:2:1], FL2A000009, etc
        self.device_dict: dict[str, str] = {}

        # Pulled from YAML to send reg_req
        self.reg_info = cbsd_reg_info

        self._serial = serial

        # self.serial = self.reg_info.get("cbsdSerialNumber", None)

        # Pulled from reg_resp
        self.cbsd_id = self._reg_yaml.get("cbsdId", None)

        # Pulled from siq_resp or "operationParam" to send gra_req
        self.low_frequency = self._reg_yaml.get("spectrum", {}).get("low", None)
        self.high_frequency = self._reg_yaml.get("spectrum", {}).get("high", None)
        self.max_eirp = self._reg_yaml.get("spectrum", {}).get("max_eirp", None)

        # Pulled from gra_resp
        self.grant_id = self._reg_yaml.get("grant", {}).get("grantId", None)
        self.grant_expire_time = self._reg_yaml.get("grant", {}).get(
            "grantExpireTime", None
        )
        self.heartbeat_interval = self._reg_yaml.get("grant", {}).get(
            "heartbeatInterval", None
        )
        self.channel_type = self._reg_yaml.get("grant", {}).get("channelType", None)
        self.meas_report_config = self._reg_yaml.get("grant", {}).get(
            "measReportConfig", []
        )
        last_heartbeat_time_str = self._reg_yaml.get("grant", {}).get(
            "lastHeartbeatTime", None
        )

        # Parse last heartbeat timestamp
        if last_heartbeat_time_str:
            if last_heartbeat_time_str.endswith("Z"):
                last_heartbeat_time_str = last_heartbeat_time_str.replace("Z", "+00:00")

            self.last_heartbeat_time = datetime.fromisoformat(last_heartbeat_time_str)

            # Assume UTC if timezone is not provided
            if self.last_heartbeat_time.tzinfo is None:
                self.last_heartbeat_time = self.last_heartbeat_time.replace(
                    tzinfo=timezone.utc
                )
        else:
            self.last_heartbeat_time = None

        # Used to determine if heartbeat request is required
        self.awaiting_heartbeat_response = False

        # "operationParam" may be provided, but will be stored elsewhere

        # Used to send hbt_req
        self.grant_renew = False
        self.operation_state = None

        # Used to handle a failed grant renew
        self.grant_renew_attempted = False

        # Used to handle relinquishment requests
        self.op_param_provided = False

        # Pulled from hbt_resp
        self.transmit_expire_time = self._reg_yaml.get("grant", {}).get(
            "transmitExpireTime", None
        )

        # Used to start rf transmissions
        # self.max_eirp is also used, but stored elsewhere

        # self.luma_id = self._reg_yaml.get("lumaId", None)
        self.conn_handle = self._reg_yaml.get("connHandle", None)

        # States
        self.discovered = False
        self.discovered_timestamp = None  # Last time device was discovered
        # Last-known available (non-blocked) spectrum from the most recent
        # spectrum inquiry, as (low_hz, high_hz) tuples. Empty until an inquiry
        # runs. Informational only; surfaced via GET_PRIORITY_FREQUENCIES.
        self.available_channels: list[tuple[float, float]] = []
        cbsd_state = self._reg_yaml.get(
            "cbsdState", CBSDState.CBSD_STATE_UNREGISTERED.name
        )
        self.cbsd_state = CBSDState[cbsd_state]
        # print(
        #    f"Creating CBSD obj {self.luma_id} with initial state {cbsdState}({self.cbsd_state})"
        # )

    def __str__(self):
        """Format CBSD as string showing serial and connection handle(s)."""
        # serial = self.reg_info.get("cbsdSerialNumber", None)
        if self.device_dict:
            return f"{self.serial} ({', '.join(self.device_dict.values())})"
        return f"{self.serial} ({self.conn_handle})"

    def __repr__(self):
        """Return string representation of CBSD."""
        return str(self)

    @property
    def center_frequency(self) -> float:
        """
        Calculate center frequency in Hz from allocated spectrum.

        :returns: Center frequency in Hz, or None if spectrum not allocated
        """
        if self.low_frequency is not None and self.high_frequency is not None:
            return (self.low_frequency + self.high_frequency) / 2

        return None

    @property
    def is_not_ue(self) -> bool:
        """Check if CBSD is a base station (not user equipment)."""
        return not self.is_ue

    @property
    def is_ue(self) -> bool:
        """
        Check if CBSD is user equipment (UE).

        UE devices are identified by serial numbers starting with 'FL'.

        :returns: True if CBSD is user equipment, False otherwise
        """
        return self.reg_info["cbsdSerialNumber"][:2] == "FL"

    @property
    def serial(self):
        """
        Get CBSD serial number.

        :returns: Serial number from override or registration info
        """
        return self._serial or self.reg_info.get("cbsdSerialNumber", None)

    @property
    def reg_info(self):
        """Get registration info dict (without operational state fields)."""
        return self._reg_info

    @reg_info.setter
    def reg_info(self, val):
        """
        Set registration info, filtering out operational state fields.

        Separates registration parameters (sent to SAS) from operational
        state (cbsdId, grantId, connHandle, etc.) which are managed separately.

        :param val: Full registration dict potentially including state fields
        """
        self._reg_info, self._reg_yaml = without_keys(
            val,
            # "cpiSignedData",
            "lumaId",
            "connHandle",
            "cbsdState",
            "cbsdId",
            "grantId",
            "grant",
            "spectrum",
            "device_dict",
        )

    @property
    def reg_info_yaml(self):
        """
        Get complete registration info including operational state.

        Combines registration parameters and operational state for
        persistence to YAML state files.

        :returns: Merged dict of registration info and operational state
        """
        return {**self._reg_info, **self._reg_yaml}

    def process_operation_param(self, op_param):
        """
        Process operationParam from SAS grant or heartbeat response.

        Updates CBSD spectrum allocation based on SAS-provided operational
        parameters. Used when SAS modifies the requested frequency range.

        :param op_param: operationParam dict from SAS response containing
                         frequency range or maxEirp modifications
        """
        # TODO: Check if this is compatabile with other SAS vendors
        if op_param == "maxEirp":
            self.max_eirp = None  # op_param["maxEirp"]
        else:
            freq_range = op_param["operationFrequencyRange"]
            self.low_frequency = freq_range["lowFrequency"]
            self.high_frequency = freq_range["highFrequency"]

    def set_operation_state(self):
        """
        Set operation state for heartbeat requests based on CBSD state.

        Maps CBSDState to operation state string:
        - CBSD_GRANTED -> "GRANTED"
        - CBSD_AUTHORIZED (with renewal) -> "GRANTED"
        - CBSD_AUTHORIZED -> "AUTHORIZED"
        """
        if self.cbsd_state == CBSDState.CBSD_STATE_GRANTED:
            self.operation_state = "GRANTED"
        elif (
            self.cbsd_state == CBSDState.CBSD_STATE_AUTHORIZED
            and self.grant_renew_attempted is True
        ):
            self.operation_state = "GRANTED"
            self.cbsd_state = CBSDState.CBSD_STATE_GRANTED
        elif self.cbsd_state == CBSDState.CBSD_STATE_AUTHORIZED:
            self.operation_state = "AUTHORIZED"

    def set_discovered(self):
        """
        Sets discovered flag to true and log the time
        """
        if not self.discovered:
            Message.logger.info(f"Discovered CBSD {self}")
        self.discovered = True
        self.discovered_timestamp = datetime.now(timezone.utc)

    def trigger_discovered_timeout(self):
        """
        Returns discovered flag

        Will return discovered flag to false first if discovered timeout is hit
        """
        if self.discovered:
            current_time = datetime.now(timezone.utc)

            # Calculate and update cbsd if timed out
            difference_sec = (current_time - self.discovered_timestamp).total_seconds()
            if difference_sec >= self.DISCOVERED_TIMEOUT_SEC:
                Message.logger.warning(f"Removing CBSD {self} from list due to timeout")
                self.discovered = False

        return self.discovered

    def compare_time_to_now(self, comparison_time):
        """
        Calculate time difference between SAS timestamp and current time.

        :param comparison_time: ISO8601 timestamp string from SAS (e.g., grantExpireTime)
        :returns: Time difference in seconds (positive if comparison_time is in future)
        """
        sas_format = "%Y-%m-%dT%H:%M:%SZ"
        current_time = datetime.now(timezone.utc)
        comparison_datetime = datetime.strptime(comparison_time, sas_format).replace(
            tzinfo=timezone.utc
        )
        difference = comparison_datetime - current_time
        return difference.total_seconds()

    def set_grant_renew(self):
        """
        Check if grant renewal is needed and set renewal flags.

        Renewal is requested if grant or transmission expiration is within
        60 seconds. Sets both grant_renew and grant_renew_attempted flags.
        """
        # checks if grant is about to expire
        if not self.grant_expire_time:
            # We may not have an expire time after an unexpected reboot or something
            # If this happens, just attempt to renew grant
            self.grant_renew = True
            self.grant_renew_attempted = True
            return

        grant_time_left = self.compare_time_to_now(self.grant_expire_time)
        if grant_time_left < 60:
            self.grant_renew = True
            self.grant_renew_attempted = True
        elif self.transmit_expire_time:
            trans_time_left = self.compare_time_to_now(self.transmit_expire_time)
            if trans_time_left < 60:
                self.grant_renew = True
                self.grant_renew_attempted = True

    def compare_cbsds(self, comparison_list):
        """
        Compare this CBSD with existing CBSD list and update or append.

        If a CBSD with matching serial exists but has different CPI signature,
        the existing CBSD is reset to UNREGISTERED state with new registration info.
        If no match exists, this CBSD is appended to the list.

        :param comparison_list: List of existing CBSD objects to compare against
        """
        comparison_dict = {}
        for existing_cbsd in comparison_list:
            if existing_cbsd.reg_info["cbsdSerialNumber"] not in comparison_dict:
                comparison_dict[existing_cbsd.reg_info["cbsdSerialNumber"]] = (
                    existing_cbsd.reg_info
                )
                # puts all existing CBSDs into a dictionary keyable by serial #
        if self.reg_info["cbsdSerialNumber"] in comparison_dict:
            # if the new cbsd serial is in the dictionary, check the digital signature
            existing_cpi = comparison_dict[self.reg_info["cbsdSerialNumber"]].get(
                "cpiSignatureData"
            )
            new_cpi = self.reg_info.get("cpiSignatureData")

            # Only reset state if CPI signature actually CHANGED (supports non-CPI registration)
            # Handle both dict {"encodedCpiSignedData": "..."} and raw JWT string formats
            def _get_cpi_value(cpi):
                if isinstance(cpi, dict):
                    return cpi.get("encodedCpiSignedData")
                return cpi

            cpi_signature_changed = (
                existing_cpi
                and new_cpi
                and _get_cpi_value(existing_cpi) != _get_cpi_value(new_cpi)
            )

            if cpi_signature_changed:
                # CPI signature changed - need to re-register with new signature
                for cbsd_needing_update in comparison_list:
                    if (
                        cbsd_needing_update.reg_info["cbsdSerialNumber"]
                        == self.reg_info["cbsdSerialNumber"]
                    ):
                        cbsd_needing_update.cbsd_state = (
                            CBSDState.CBSD_STATE_UNREGISTERED
                        )
                        cbsd_needing_update.reg_info = self.reg_info
                        break
            elif new_cpi and not existing_cpi:
                # New CPI signature added - update reg_info, let normal flow handle state
                for cbsd_needing_update in comparison_list:
                    if (
                        cbsd_needing_update.reg_info["cbsdSerialNumber"]
                        == self.reg_info["cbsdSerialNumber"]
                    ):
                        cbsd_needing_update.reg_info = self.reg_info
                        break
        else:
            comparison_list.append(self)
            # 13Nov23: expand this method for production release to cover the following additional scenarios:
            # 1. CBSD is permantently disconnected from the network - should be deleted from the CBSD list because it
            #    No longer appears in the source device lists that SAS manager pulls from server/mu2control
            # 2. CBSD is temporarily disconnected, but grant doesn't expire - do we want to treat this differently from
            #    scenario 1?

    def allow(self, hardware: Hardware):
        """
        Enable RF transmission on this CBSD's hardware.

        Handles base stations, sectors (multiple devices), and user equipment
        differently based on device type and configuration.

        :param hardware: Hardware adapter for transmission control
        """
        if self.device_dict:
            for _, device in self.device_dict.items():
                hardware.enable_transmission(device)
        elif self.is_not_ue:
            hardware.enable_transmission(self.conn_handle)
        else:
            hardware.set_ue_sas_registered(self.conn_handle, True)

    def block(self, hardware: Hardware):
        """
        Disable RF transmission on this CBSD's hardware.

        Called when grant expires, is suspended, or CBSD is deregistered.
        Handles base stations, sectors, and user equipment appropriately.

        :param hardware: Hardware adapter for transmission control
        """
        if self.device_dict:
            for _, device in self.device_dict.items():
                hardware.disable_transmission(device)
        elif self.is_not_ue:
            hardware.disable_transmission(self.conn_handle)
        else:
            hardware.set_ue_sas_registered(self.conn_handle, False)

    def reset(self):
        """
        Reset CBSD to UNREGISTERED state, clearing all SAS-assigned values.

        Clears cbsdId, grantId, spectrum allocation, and all grant-related
        state. Used after deregistration or fatal errors.
        """
        self.cbsd_id = None
        self.low_frequency = None
        self.high_frequency = None
        self.max_eirp = 37
        self.grant_id = None
        self.grant_expire_time = None
        self.heartbeat_interval = None
        self.grant_renew = False
        self.operation_state = None
        self.op_param_provided = False
        self.transmit_expire_time = None
        self.available_channels = []
        # self.discovered = False  # Let mu2control_monitor rediscover
        self.cbsd_state = CBSDState.CBSD_STATE_UNREGISTERED

    def relinquish(self):
        """
        Relinquish grant and return to REGISTERED or SPECTRUMINQUIRED state.

        Clears grant-related state. If operationParam was provided by SAS,
        retains spectrum allocation and transitions to SPECTRUMINQUIRED.
        Otherwise, clears spectrum and returns to REGISTERED.
        """
        self.grant_id = None
        self.grant_expire_time = None
        self.heartbeat_interval = None
        self.grant_renew = False
        self.operation_state = None
        self.transmit_expire_time = None
        if self.op_param_provided is False:
            self.low_frequency = None
            self.high_frequency = None
            self.max_eirp = 37
            self.cbsd_state = CBSDState.CBSD_STATE_REGISTERED
        else:
            self.cbsd_state = CBSDState.CBSD_STATE_SPECTRUM_INQUIRED
            self.op_param_provided = False


class Message(ABC):
    """
    Abstract base class for SAS protocol message handling.

    Manages CBSD list, SAS client communication, hardware control, and
    implements request/response workflow for SAS operations. Subclasses
    implement specific message types (Registration, Grant, Heartbeat, etc.).

    Example:
        Setup and initialization:

        >>> # Initialize Message class (once at startup)
        >>> Message.set_config_manager(config_manager)
        >>> Message.set_cbsd_state_manager(state_manager)
        >>> Message.set_hardware(hardware_adapter)
        >>>
        >>> # Load CBSDs from config and discover hardware
        >>> Message.load_cbsds()
        >>>
        >>> # Authenticate with SAS provider
        >>> Message.authenticate()
        >>> if Message.authenticated_state == AuthenticatedState.AUTHENTICATED:
        ...     print("Ready for SAS operations")

        Complete protocol cycle (runs every ~10 seconds):

        >>> # 1. Discover and validate hardware
        >>> Message.load_cbsds()
        >>>
        >>> # 2. Register CBSDs (with CPI signatures)
        >>> registration = Registration()
        >>> if registration.generate_request():
        ...     registration.process_response()
        >>>
        >>> # 3. Query available spectrum
        >>> spectrum = SpectrumInquiry()
        >>> if spectrum.generate_request(channel_bandwidth=40000000):
        ...     spectrum.process_response(
        ...         priority_frequencies=config, bandwidth=40000000
        ...     )
        >>>
        >>> # 4. Request grant
        >>> grant = Grant()
        >>> grant.validate_cbsds()
        >>> if grant.generate_request():
        ...     grant.process_response()
        >>>
        >>> # 5. Maintain grant with heartbeats
        >>> heartbeat = Heartbeat()
        >>> if heartbeat.generate_request():
        ...     heartbeat.process_response()  # Authorizes transmission
    """

    METHOD = None
    PROCESSSTATE = None
    _cbsdlist: list[CBSD] = []
    context: ssl.SSLContext = None
    _hardware: Hardware = None
    cbsd_states = None
    CWD = Path(__file__).parent
    response = None

    _sasclient: SASClient = None
    _config_manager: ConfigManager = None

    def __init__(self):
        """Initialize message handler with empty process list."""
        self.processlist = []
        self.errors = []

    @classproperty
    def logger(cls):  # pylint: disable=no-self-argument,
        """Get logger instance for this message class."""
        return get_logger(cls.__name__)

    authenticated_state = AuthenticatedState.UNAUTHENTICATED

    @classproperty
    def sasclient(cls):  # pylint: disable=no-self-argument,
        """
        Get SAS client instance for HTTP communication with SAS provider.

        Lazily initializes client on first access.

        :returns: SASClient configured from ConfigManager
        :raises RuntimeError: If ConfigManager not set via set_config_manager()
        """
        if cls._sasclient is None:
            if cls._config_manager is None:
                raise RuntimeError(
                    "Must call Message.set_config_manager() before accessing sasclient"
                )
            cls._sasclient = SASClient(cls._config_manager)

        return cls._sasclient

    @classproperty
    def hardware(cls) -> Hardware:  # pylint: disable=no-self-argument,
        """Get hardware adapter for transmission control and device discovery."""
        return cls._hardware

    @classproperty
    def mu2control(cls):  # pylint: disable=no-self-argument,
        """
        Legacy compatibility property for hardware access.

        Delegates to hardware property. Use hardware property instead.
        """
        # Compatibility property - delegates to hardware
        return cls._hardware

    @classmethod
    def get_cbsds(cls) -> list[CBSD]:
        """
        Get all CBSDs including stopped devices.

        :returns: Complete list of CBSD objects
        """
        return cls._cbsdlist

    @classmethod
    def get_cbsd(cls, identifier: str) -> CBSD:
        """
        Find CBSD by serial, connection handle, CBSD ID, or sector device handle.

        :param identifier: Serial number, conn_handle, cbsd_id, or device_dict handle to match
        :returns: Matching CBSD object, or None if not found
        """
        for cbsd in cls._cbsdlist:
            if identifier in [cbsd.serial, cbsd.conn_handle, cbsd.cbsd_id]:
                return cbsd
            if cbsd.device_dict and identifier in cbsd.device_dict.values():
                return cbsd

        return None

    @classmethod
    def get_cbsd_by_id(cls, identifier: str) -> CBSD:
        """
        Find CBSD by SAS-assigned CBSD ID.

        :param identifier: CBSD ID string assigned by SAS
        :returns: Matching CBSD object, or None if not found
        """
        for cbsd in cls._cbsdlist:
            if cbsd.cbsd_id and cbsd.cbsd_id == identifier:
                return cbsd

        return None

    @classproperty
    def cbsdlist(cls) -> list[CBSD]:  # pylint: disable=no-self-argument
        """
        Get active CBSDs (excludes stopped devices).

        :returns: List of CBSDs not in CBSD_STOPPED state
        """
        return [
            cbsd
            for cbsd in cls._cbsdlist
            if cbsd.cbsd_state != CBSDState.CBSD_STATE_STOPPED
        ]

    @classmethod
    def cbsd_from_serial(cls, serial: str) -> CBSD:
        """
        Find CBSD by serial number.

        :param serial: CBSD serial number
        :returns: Matching CBSD object, or None if not found
        """
        for cbsd in cls._cbsdlist:
            if cbsd.reg_info["cbsdSerialNumber"] == serial:
                return cbsd
        return None

    def generate_request(
        self, *args, cbsd_serials: Optional[List[str]] = None, **kwargs
    ):
        """
        Generate and send SAS request for eligible CBSDs.

        Filters CBSDs by state (PROCESSSTATE) and optional serial list,
        generates request messages, and sends to SAS provider.

        :param cbsd_serials: Optional list of serial numbers to filter CBSDs
        :returns: True if request was sent, False otherwise
        """
        req_sent = False
        # FIXME: Dividing these requests with a single self.connection is a problem
        #        There may be a good reason to use this, but I am not familiar with
        #        the original reason to separate these. Either,
        #          1. Maintian two connections (connection_ue and connection_bs)
        #          2. Properly remove the separation entirely (remove 'dev' option)
        #             and consolidate requests into one call and handle
        #
        #        For now, I am just lumping both luma and ue requests in _requests["luma"]
        request = {
            self.METHOD: [],
        }
        for cbsd in self.cbsdlist:
            # Filter by serial if specified
            if cbsd_serials and cbsd.serial not in cbsd_serials:
                continue
            if cbsd.discovered and (cbsd.cbsd_state in self.PROCESSSTATE):
                # self.processlist
                self.processlist.append(cbsd)
                # if cbsd.is_not_ue:
                #     cbsd.compare_cbsds(self.processlist["luma"])
                # else:
                #     cbsd.compare_cbsds(self.processlist["ue"])
                # cbsd.compare_cbsds(self.processlist["luma"])
        # for dev, cbsdlist in self.processlist.items():
        # Build request and filter processlist in lockstep so indices
        # match the response array (responses are matched by position).
        eligible = self.processlist
        self.processlist = []
        for cbsd in eligible:
            formatted_msg = self.process(cbsd, *args, **kwargs)
            if formatted_msg:
                # request = _requests[dev]
                request[self.METHOD].append(formatted_msg)
                self.processlist.append(cbsd)
        # for dev, request in _requests.items():
        if request[self.METHOD]:
            self.response = self._send_request(request)
            req_sent = True
        self.logger.debug(json.dumps(request, indent=2))
        return req_sent

    def process_response(self, *args, **kwargs):
        """
        Process SAS response and update CBSD states.

        Wrapper around _process_response for backward compatibility.

        :returns: True if response processed successfully, False on timeout/error
        """
        return self._process_response("luma", *args, **kwargs)

    def _process_response(self, dev, *args, **kwargs):
        """
        Internal method to parse SAS response and dispatch to CBSDs.

        Handles HTTP errors, response parsing, and error code processing.
        Calls process_resp() for each CBSD in the response.

        :param dev: Device type identifier (legacy, currently always "luma")
        :returns: True if response processed successfully, False on error
        :raises Exception: On HTTP errors with full response details
        """
        if not self.processlist:
            return False

        if self.response is None:
            self.logger.warning("Request timed out!")
            return False

        try:
            responses = self.response
            self.response = None
        except socket.timeout:
            self.logger.warning(f"Socket timeout while processing {dev} response")
            # solves for processlist duplication if response isn't received
            self.processlist.clear()
            return False
        except Exception as e:
            self.logger.warning(f"Some other error for {dev}: {e}")
            return False

        if responses is not None and responses.status_code == 200:
            self.logger.debug(f"MESSAGES - RESPONSE STATUS = 200, {dev} good response")
            response_data = responses.json()
            self.logger.debug(response_data)

            try:
                response_type = list(response_data.keys())[0]
            except:
                raise Exception(response_data) from None

            self.logger.debug(json.dumps(response_data, indent=2))

            for idx, response in enumerate(response_data[response_type]):
                _cbsd: CBSD = self.processlist[idx]

                try:
                    good_response = self._parse_response(response, response_type)
                    if _cbsd := (
                        Message.get_cbsd_by_id(good_response.get("cbsdId")) or _cbsd
                    ):
                        if good_response["response"]["responseCode"] == 105:
                            _cbsd.cbsd_state = CBSDState.CBSD_STATE_DEREGISTERING
                        if good_response["response"]["responseCode"] in [500, 501, 502]:
                            _cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                        if good_response["response"]["responseCode"] == 103:
                            # 103, invalid value, would raise an exception before this point if the
                            # response_type is anything other than deregistration or relinquishment.
                            # But in those two cases, we want to allow that step to proceed, so that
                            # this cbsd doesn't get stuck in a transitional state. If the provider
                            # does not recognize the grantId or cbsdId we provided, then we should
                            # proceed with the relinquishment or deregistration anyway to align the
                            # SAS manager's cbsd list with that of the provider.
                            field = good_response["response"].get(
                                "responseData", ["[unknown]"]
                            )[0]
                            self.logger.debug(
                                f"Provider responded with 'Invalid Value' for field {field}. Because this device is in transitional state {_cbsd.cbsd_state}, proceed with handling the {response_type}."
                            )
                        self.process_resp(
                            _cbsd,
                            response_data=good_response,
                            *args,
                            **kwargs,
                        )
                except Exception as e:  # pylint: disable=broad-except
                    self._send_error(e, _cbsd)
                    self.errors.append(f"{_cbsd.serial}: {e}")
        else:
            self.processlist.clear()
            self.logger.debug(
                f"MESSAGES ERROR - RESPONSE STATUS = {responses.status_code}"
            )

            try:
                # Read the response content once and store it in a variable
                response_content = responses.read()

                # Try to parse as JSON
                parsed_response = json.loads(response_content)
                err_msg = parsed_response.get("error", {}).get(
                    "message", "Unknown error"
                )
            except json.JSONDecodeError as e:
                # Handle non-JSON responses
                self.logger.error(
                    f"Failed to parse JSON: {e}, Raw response: {response_content}"
                )
                err_msg = f"Raw response: {response_content}"

            # Log full details for debugging
            self.logger.error(
                f"HTTP {responses.status_code} Response: Headers: {dict(responses.headers)}, Content: {response_content}"
            )

            # Raise an exception with all details
            raise Exception(
                f"HTTP Error: {responses.status_code}, Message: {err_msg}, "
                f"Headers: {dict(responses.headers)}, Content: {response_content}"
            )

        self.processlist.clear()

        return True

    @abstractmethod
    def process(self, cbsd: CBSD, *args, **kwargs):
        """
        Generate request data for a single CBSD.

        Implemented by subclasses to create message-specific request content.

        :param cbsd: CBSD to generate request for
        :returns: Request dict for this CBSD, or None to skip
        """
        pass

    @abstractmethod
    def process_resp(self, cbsd: CBSD, response_data, *args, **kwargs):
        """
        Process SAS response for a single CBSD.

        Implemented by subclasses to update CBSD state from response.

        :param cbsd: CBSD that this response corresponds to
        :param response_data: Parsed response dict from SAS
        """
        pass

    def validate_cbsds(self):
        """
        Validate CBSD states before processing.

        Optional hook for message-specific validation logic.
        Override in subclasses as needed.
        """
        pass

    @classmethod
    def add_meas_reports(cls):
        """
        Generate measurement reports for spectrum inquiry requests.

        Creates received power measurements across CBRS band (3550-3700 MHz)
        in 10 MHz increments.

        :returns: List of measurement report dicts with frequency, bandwidth, and power
        """
        rcpm = []
        current = 3550000000
        end = 3690000000

        while current <= end:
            rcpm.append(
                {
                    "measFrequency": current,
                    "measBandwidth": 10000000,
                    "measRcvdPower": -99,  # will be replaced with cbsd.rcvd_power
                }
            )
            current += 10000000

        return rcpm

    @classmethod
    def cbsd_test_mode(cls):
        """
        Enable test mode by stopping second CBSD.

        Used for development and testing with limited hardware.
        """
        cls._cbsdlist[1].cbsd_state = CBSDState.CBSD_STATE_STOPPED

    @classmethod
    def load_ue_cbsds(cls):
        """
        Discover and load user equipment (UE) CBSDs from hardware.

        Queries hardware for connected UE devices, creates CBSD objects
        from their SAS registration data, and updates discovery state.
        Removes disconnected UEs from CBSD list.
        """
        if cls._hardware is not None:
            real_devices = set()

            for device_info in cls._hardware.discover_user_equipment():
                ue_info = device_info.extra_info
                if (
                    ue_info.get("connected")
                    and ue_info.get("enabled")
                    and (handle := ue_info.get("handle")) is not None
                ):
                    sas_reg_data = cls._hardware.get_ue_sas_registration(
                        device_info.serial_number
                    )
                    if sas_reg_data:
                        sas_reg = next(iter(sas_reg_data[:1]))
                    else:
                        sas_reg = {}

                    real_devices.add(device_info.serial_number)
                    if not sas_reg.get("cbsdSerialNumber", None):
                        cls.logger.warning(
                            f"Discovered UE {sas_reg} with invalid registration"
                        )
                    else:
                        sas_reg.pop("client", None)
                        ue_cbsd = CBSD(sas_reg)
                        ue_cbsd.compare_cbsds(cls._cbsdlist)
                        # FUTURE WORK 10NOV23
                        # to attach handle to FLCO CBSD, need to check serials of falco cbsds against cbsds in ue list

                    # Grab the CBSD entry from cbsdlist after comparison
                    cbsd = Message.cbsd_from_serial(device_info.serial_number)
                    if cbsd:
                        cbsd.conn_handle = handle
                        cbsd.set_discovered()

            cls._cbsdlist = [
                cbsd
                for cbsd in cls._cbsdlist
                if cbsd.serial in real_devices or cbsd.is_not_ue
            ]

        cls.cbsd_states.set_state([cbsd.reg_info_yaml for cbsd in cls._cbsdlist])

    @classmethod
    def load_config_cbsds(cls):
        """
        Load CBSDs from configuration and state files.

        Processes sector mappings and creates CBSD objects for configured
        devices. Updates existing CBSDs with registration changes.
        """
        cbsd_list = cls._cbsdlist

        sector_map = cls._config_manager.config.sectors if cls._config_manager else {}
        # cbsd_serials = set()  # storage for serials to check for duplicates
        # if cls._cbsdlist:
        #     for cbsd in cls._cbsdlist:
        #         cbsd_serials.add(cbsd.reg_info["cbsdSerialNumber"])
        for cbsd in cls.cbsd_states.current_state(default={}):
            # if cbsd["cbsdSerialNumber"]:

            adding = True

            for _, sector_rus in sector_map.items():
                if cbsd["cbsdSerialNumber"] in sector_rus:
                    adding = False
                    break

            if not adding:
                cbsd_serial = Message.get_cbsd(cbsd["cbsdSerialNumber"])
                if cbsd_serial in cbsd_list:
                    cbsd_list.remove(cbsd_serial)
                continue

            cbsd_obj = CBSD(cbsd)
            cbsd_obj.compare_cbsds(cbsd_list)

        for sector_serial, device_list in sector_map.items():
            if existing_sector_cbsd := Message.get_cbsd(sector_serial):
                sector_cbsd = existing_sector_cbsd
            else:
                cbsd_obj = CBSD(
                    {
                        "cbsdSerialNumber": sector_serial,
                    },
                    sector_serial,
                )
                cbsd_obj.compare_cbsds(cbsd_list)
                sector_cbsd = cbsd_obj

            sector_cbsd.device_dict = {
                serial: (
                    ru.conn_handle
                    if (ru := Message.get_cbsd(serial)) and ru.conn_handle
                    else sector_cbsd.device_dict.get(serial, "[unknown handle]")
                )
                for serial in device_list
            }

            # Propagate discovered status from RUs to sector CBSD
            for ru_serial in device_list:
                if ru_cbsd := Message.get_cbsd(ru_serial):
                    if ru_cbsd.discovered:
                        sector_cbsd.set_discovered()
                        continue

            # Remove individual RU CBSDs that are now part of this sector
            for ru_serial in device_list:
                if ru_cbsd := Message.get_cbsd(ru_serial):
                    if ru_cbsd in cbsd_list and ru_cbsd is not sector_cbsd:
                        cbsd_list.remove(ru_cbsd)

        cls.cbsd_states.set_state([cbsd.reg_info_yaml for cbsd in cbsd_list])

        cls._cbsdlist = cbsd_list

    @classmethod
    def load_bs_cbsds(cls):
        """
        Populate class var _cbsdlist with provided cbsd_array (usually from config file)

        08 Sep 23: NEED TO CHECK IF CBSD IS ALREADY IN CBSD LIST BEFORE APPENDING - PREVENTS OVERWRITE/DUPLICATION
        1. Create cbsd_serials = set()
        2. After creating new CBSD objects but before adding to cbsd_list, check if serial is in the set:
            - IF NOT: add serial to set, add CBSD to cbsd_list
        """

        sector_map = cls._config_manager.config.sectors if cls._config_manager else {}
        saved_states = {
            s["cbsdSerialNumber"]: s
            for s in cls.cbsd_states.current_state(default={})
            if "cbsdSerialNumber" in s
        }

        if cls._hardware is not None:
            # Check for discovery timeouts on all CBSDs before discovery
            for cbsd in cls._cbsdlist:
                cbsd.trigger_discovered_timeout()

            real_device_serials = set()

            # Get all device info at once (includes parent devices like ROSA[3:3])
            all_devices_info = cls._hardware.get_all_devices_info()

            for device_info in cls._hardware.discover_base_stations():
                device = device_info.device_id
                serial = device_info.serial_number
                # Handle properly if device (luma) is part of RU
                # -> meaning the device (luma) is not a reference node
                if dev_info := all_devices_info.get(device, None):
                    if dev_info["hops"] != 2:
                        device = dev_info["parent"]
                        if device not in all_devices_info:
                            cls.logger.warning(
                                f"Parent device {device} not found in topology, skipping"
                            )
                            continue
                        serial = all_devices_info[device]["version"]["board"]["serial"]

                    real_device_serials.add(serial)

                    # Handle if device is still a CBSD
                    # -> meaning it wasn't part of a sector
                    if cbsd := Message.get_cbsd(serial):
                        if cbsd.serial == serial:
                            cbsd.conn_handle = device
                        else:
                            # Matched via device_dict (V3: device_id == serial)
                            cbsd.device_dict[serial] = device
                        cbsd.set_discovered()

                    # Create and add CBSD if device wasn't in the config, but was discovered
                    else:
                        # Grab all the RUs that are associated with a sector

                        sector_cbsd = None

                        # Remove each RU that is in a sector from the CBSD list
                        for vsn, sector_rus in sector_map.items():
                            if serial in sector_rus:
                                sector_cbsd = Message.get_cbsd(vsn)
                                break

                        if sector_cbsd is not None:
                            sector_cbsd.device_dict[serial] = device
                            sector_cbsd.set_discovered()
                            continue

                        cbsd = CBSD(
                            saved_states.get(
                                serial,
                                {
                                    # "airInterface": {"radioTechnology": "E_UTRA"},
                                    "cbsdSerialNumber": serial,
                                },
                            ),
                            serial,
                        )
                        cbsd.conn_handle = device
                        cbsd.set_discovered()

                        cls._cbsdlist.append(cbsd)

    @classmethod
    def load_cbsds(cls):
        """
        Load all CBSDs from configuration, hardware, and UE discovery.

        Calls load_config_cbsds(), load_bs_cbsds(), and load_ue_cbsds()
        in sequence to build complete CBSD list.
        """
        cls.load_bs_cbsds()
        cls.load_config_cbsds()
        cls.load_ue_cbsds()
        cls._cleanup_stale_cbsds()

    @classmethod
    def _cleanup_stale_cbsds(cls):
        """
        Remove offline CBSDs and sync config with current state.

        Runs after all loading is complete so sectors are properly discovered.
        """
        sector_map = cls._config_manager.config.sectors if cls._config_manager else {}

        # Remove offline CBSDs: keep discovered, sector CBSDs, and UEs
        cls._cbsdlist = [
            cbsd
            for cbsd in cls._cbsdlist
            if cbsd.discovered or cbsd.device_dict or cbsd.is_ue
        ]

        # Clean up stale sector entries
        cbsd_serials = [cbsd.serial for cbsd in cls._cbsdlist]
        sector_map = {
            vsn: device_list
            for vsn, device_list in sector_map.items()
            if (vsn in cbsd_serials) and (device_list != [])
        }

        cls.cbsd_states.set_state([cbsd.reg_info_yaml for cbsd in cls._cbsdlist])

        if cls._config_manager:
            cls._config_manager.config.sectors = sector_map
            cls._config_manager.save()

    @classmethod
    def set_hardware(cls, hardware: Hardware):
        """Set the Hardware instance for the Message class."""
        cls._hardware = hardware

    @classmethod
    def setmu2control(cls, mu2control):
        """Legacy method for backward compatibility. Use set_hardware() instead."""
        cls._hardware = mu2control

    @classmethod
    def set_cbsd_state_manager(cls, state_manager):
        """
        Set state manager for CBSD persistence.

        :param state_manager: StateManager instance for saving/loading CBSD state
        """
        cls.cbsd_states = state_manager

    @classmethod
    def set_config_manager(cls, config_manager: ConfigManager):
        """Set the ConfigManager instance for the Message class."""
        cls._config_manager = config_manager

    @classmethod
    def stop(cls):
        """
        Stop all CBSDs and disable RF transmission.

        Resets all CBSDs to UNREGISTERED state, disables transmission on
        hardware, and sets authentication state to UNAUTHENTICATED.
        """
        for cbsd in cls.get_cbsds():
            # cls.logger.info("In Message stop for loop")
            cbsd.reset()
            cls.logger.info(f"cbsd reset called on {cbsd}")

        cbsd_ids = [cbsd.conn_handle for cbsd in cls.get_cbsds() if cbsd.is_not_ue]
        cls.logger.info(f"Blacklisting {cbsd_ids}")
        cls.authenticated_state = AuthenticatedState.UNAUTHENTICATED

        if cls._hardware and cbsd_ids:
            cls._hardware.disable_transmission_multi(cbsd_ids)

    @classmethod
    def authenticate(cls):
        """
        Authenticate with SAS provider using client certificates.

        Sends test request to SAS root endpoint to verify TLS connection
        and certificate authentication. Updates authenticated_state.
        """
        try:
            with cls.sasclient.client() as client:
                client.get(url="/")

            cls.authenticated_state = AuthenticatedState.AUTHENTICATED
            cls.logger.info("CBSD Authenticated")
        except Exception as e:  # pylint: disable=broad-except
            cls.authenticated_state = AuthenticatedState.UNAUTHENTICATED
            cls.logger.debug(
                "There has been an issue with connection/authentication with the SAS.\nSetting CBSD state to UNAUTHENTICATED.\n"
            )
            cls.logger.error(f"Error: {e}")

    def _send_request(self, request_data):
        """
        Send HTTP POST request to SAS provider endpoint.

        Maps request type to SAS API endpoint and posts JSON data.
        Retries once on failure.

        :param request_data: Request dict with message type as key
        :returns: HTTP response object, or None on failure
        """
        response = None

        # take request dictionary item to get endpoint
        request_endpoints = {
            "registrationRequest": "registration",
            "spectrumInquiryRequest": "spectrumInquiry",
            "grantRequest": "grant",
            "heartbeatRequest": "heartbeat",
            "relinquishmentRequest": "relinquishment",
            "deregistrationRequest": "deregistration",
        }

        request_method = list(request_data.keys())[0]
        request_endpoint = request_endpoints[request_method]

        self.logger.info(
            f"Sending {request_endpoint} request: {json.dumps(request_data, indent=2)}"
        )

        try:
            with self.sasclient.client() as client:
                response = client.post(
                    url=f"/v1.2/{request_endpoint}",
                    headers={"Content-Type": "application/json"},
                    json=request_data,
                )
        except:  # pylint: disable=bare-except
            self.logger.error(
                f"Could not send '{request_endpoint}' request. Trying again"
            )
            try:
                with self.sasclient.client() as client:
                    response = client.post(
                        url=f"/v1.2/{request_endpoint}",
                        headers={"Content-Type": "application/json"},
                        json=request_data,
                    )
            except:
                self.logger.error(f"Could not send '{request_endpoint}' request again")

        return response

    def _parse_response(self, single_response, response_type):
        """
        Parse and validate single CBSD response from SAS.

        Checks response code against allowed codes for the response type.
        Raises exception for error codes.

        :param single_response: Response dict for one CBSD
        :param response_type: Type of response (registrationResponse, etc.)
        :returns: The response dict if valid
        :raises Exception: For error response codes with descriptive message
        """
        single_response_code = single_response["response"]["responseCode"]
        non_error_response_codes = [0, 105, 401, 500, 501, 502, 103]
        if response_type in [
            "relinquishmentResponse",
            "deregistrationResponse",
            "heartbeatResponse",
        ]:
            non_error_response_codes.append(103)
        if response_type == "registrationResponse":
            # Registration failures are expected in Winnforum tests —
            # let process_resp handle them (no cbsdId → CBSD_UNREGISTERED)
            non_error_response_codes.extend([100, 101, 102, 104, 200, 201, 300])

        if single_response_code in non_error_response_codes:
            return single_response

        error_codes = {
            100: "VERSION",
            101: "BLACKLISTED",
            102: "MISSING_PARAM",
            103: "INVALID_VALUE",
            104: "CERT_ERROR",
            105: "DEREGISTER",  # move cues, stop transmitting
            200: "REG_PENDING",
            201: "GROUP_ERROR",
            300: "UNSUPPORTED_SPECTRUM",
            400: "INTERFERENCE",
            401: "GRANT_CONFLICT",
            500: "TERMINATED_GRANT",  # move cues, stop transmitting
            501: "SUSPENDED_GRANT",  # move cues, stop transmitting
            502: "UNSYNC_OP_PARAM",  # move cues, stop transmitting
        }
        error_label = error_codes[single_response_code]
        provider_message = single_response["response"].get("responseMessage", "")
        provider_fields = single_response["response"].get("responseData", [])
        parts = [f"{error_label} ({single_response_code})"]
        if provider_message:
            parts.append(provider_message)
        if provider_fields:
            parts.append(f"[fields: {', '.join(str(f) for f in provider_fields)}]")
        raise Exception(": ".join(parts))

    def _send_error(self, error_msg, cbsd):
        """
        Handle error for a specific CBSD.

        Logs CBSD state and error details for debugging.

        :param error_msg: Exception or error message
        :param cbsd: CBSD that encountered the error
        """
        print(cbsd.cbsd_state)
        print(vars(cbsd))
        # cbsd.cbsd_state = CBSDState.CBSD_STATE_STOPPED
        # if not cbsd.is_not_ue:
        #     # print(cbsd.cbsd_state)
        #     # else:
        #     self.logger.warning(f"Removing {cbsd} from cbsdlist")
        #     Message.get_cbsds().remove(cbsd)


class Registration(Message):
    """
    SAS Registration request/response handler.

    Handles CBSD registration with SAS provider, transitioning CBSDs
    from CBSD_SIGNED to CBSD_REGISTERED state.

    Example:
        >>> # Mark CBSDs with CPI signatures as ready to register
        >>> registration = Registration()
        >>> for cbsd in registration.cbsdlist:
        ...     if cbsd.cbsd_state == CBSDState.CBSD_STATE_UNREGISTERED:
        ...         if cbsd.reg_info.get("cpiSignatureData"):
        ...             cbsd.cbsd_state = CBSDState.CBSD_STATE_SIGNED
        >>>
        >>> # Send registration requests and process responses
        >>> sent = registration.generate_request(ues_only=False)
        >>> if sent:
        ...     registration.process_response()
        ...     # CBSDs now have cbsd_id and are in CBSD_REGISTERED state
    """

    METHOD = "registrationRequest"
    PROCESSSTATE = [CBSDState.CBSD_STATE_SIGNED, CBSDState.CBSD_STATE_UNREGISTERED]

    def process(self, cbsd: CBSD, ues_only: bool = False):
        """
        Generate registration request for a CBSD.

        Extracts registration parameters (excluding operational state)
        from CBSD if it's in CBSD_SIGNED state and has CPI signature.

        :param cbsd: CBSD to register
        :param ues_only: If True, only process user equipment devices
        :returns: Registration request dict, or None to skip
        """
        reg_info = None
        if ues_only and not cbsd.is_ue:
            return None

        # Discovery supplies a serial number. Registration supplies the equipment FCC ID.
        registration_keys = set(cbsd.reg_info.keys()) - {
            "cbsdSerialNumber",
            "fccId",
            "lumaId",
            "connHandle",
            "cbsdState",
            "cbsdId",
            "grantId",
        }
        if not registration_keys or not str(cbsd.reg_info.get("fccId") or "").strip():
            self.logger.warning(
                f"{cbsd}: Skipping registration — incomplete registration data"
            )
            return None

        if cbsd.cbsd_state in [
            CBSDState.CBSD_STATE_SIGNED,
            CBSDState.CBSD_STATE_UNREGISTERED,
        ]:
            self.logger.info(f"{cbsd}: registrationRequest")
            reg_info = {
                k: v
                for k, v in cbsd.reg_info.items()
                if k
                not in [
                    "installationParam",
                    "cpiSignedData",
                    "lumaId",
                    "connHandle",
                    "cbsdState",
                    "cbsdId",
                    "grantId",
                ]
            }
            # Remove empty groupingParam entries (FW rejects empty groupType)
            if "groupingParam" in reg_info:
                reg_info["groupingParam"] = [
                    gp
                    for gp in reg_info["groupingParam"]
                    if gp.get("groupId") and gp.get("groupType")
                ]
                if not reg_info["groupingParam"]:
                    del reg_info["groupingParam"]
            # Remove empty measCapability entries
            if "measCapability" in reg_info:
                reg_info["measCapability"] = [
                    mc for mc in reg_info["measCapability"] if mc
                ]
                if not reg_info["measCapability"]:
                    del reg_info["measCapability"]
            return reg_info
        return None

    def process_resp(self, cbsd, response_data):
        """
        Process registration response from SAS.

        Extracts cbsdId from response and transitions CBSD to REGISTERED state.
        Blocks transmission until grant is obtained and authorized.

        :param cbsd: CBSD that was registered
        :param response_data: Registration response from SAS containing cbsdId
        """
        if cbsd.cbsd_state in (
            CBSDState.CBSD_STATE_SIGNED,
            CBSDState.CBSD_STATE_UNREGISTERED,
        ):
            if "cbsdId" not in response_data:
                resp = response_data.get("response", {})
                code = resp.get("responseCode")
                message = resp.get("responseMessage", "")
                fields = resp.get("responseData", [])
                parts = [f"registrationRequest FAILED ({code})"]
                if message:
                    parts.append(message)
                if fields:
                    parts.append(f"[fields: {', '.join(str(f) for f in fields)}]")
                error_str = ": ".join(parts)
                self.logger.error(f"{cbsd}: {error_str}")
                self.errors.append(f"{cbsd.serial}: {error_str}")
                cbsd.cbsd_state = CBSDState.CBSD_STATE_UNREGISTERED
                return

            cbsd.cbsd_id = response_data["cbsdId"]
            self.logger.info(
                f"{cbsd}: registrationRequest Response CBSD_ID: {cbsd.cbsd_id}"
            )

            cbsd.cbsd_state = CBSDState.CBSD_STATE_REGISTERED
            cbsd.block(self.hardware)


class SpectrumInquiry(Message):
    """
    SAS Spectrum Inquiry request/response handler.

    Queries SAS for available spectrum channels and selects optimal
    frequency allocation based on availability and preferences.

    Example:
        >>> # Try multiple bandwidths, preferring widest available
        >>> spectrum = SpectrumInquiry()
        >>> bandwidths = [40000000, 30000000, 20000000, 10000000]  # 40, 30, 20, 10 MHz
        >>>
        >>> for bandwidth in bandwidths:
        ...     sent = spectrum.generate_request(
        ...         channel_bandwidth=bandwidth, ues_only=False
        ...     )
        ...     if sent:
        ...         try:
        ...             spectrum.process_response(
        ...                 priority_frequencies_map=config.priority_frequencies,
        ...                 bandwidth=bandwidth,
        ...                 proceed_to_grant_request=True,
        ...             )
        ...             # Success - CBSDs now have spectrum allocation
        ...             break
        ...         except Exception:
        ...             continue  # Try narrower bandwidth
    """

    METHOD = "spectrumInquiryRequest"
    PROCESSSTATE = [
        CBSDState.CBSD_STATE_REGISTERED,
        CBSDState.CBSD_STATE_SPECTRUM_INQUIRED,
        CBSDState.CBSD_STATE_GRANTED,
        CBSDState.CBSD_STATE_AUTHORIZED,
    ]
    contiguous_blocks = []

    def process(self, cbsd: CBSD, channel_bandwidth=None, ues_only: bool = False):
        """
        Generate spectrum inquiry request for a CBSD.

        Creates request to query available channels across CBRS band
        (3550-3700 MHz) in 10 MHz increments for the specified bandwidth.

        :param cbsd: CBSD to query spectrum for
        :param channel_bandwidth: Requested bandwidth in Hz
        :param ues_only: If True, only process user equipment devices
        :returns: Spectrum inquiry request dict, or None to skip
        """
        if ues_only and not cbsd.is_ue:
            return None

        if cbsd.cbsd_state >= CBSDState.CBSD_STATE_REGISTERED:
            self.logger.info(f"{cbsd}: spectrumInquiryRequest")

            cbsd.low_frequency = cbsd.low_frequency or None
            cbsd.high_frequency = cbsd.high_frequency or None
            lo_end = 3550000000
            hi_end = 3700000000
            current = lo_end

            siq_req = {
                "cbsdId": cbsd.cbsd_id,
                "inquiredSpectrum": [],
                "measReport": {"rcvdPowerMeasReports": self.add_meas_reports()},
            }

            while current <= (hi_end - channel_bandwidth):
                siq_req["inquiredSpectrum"].append(
                    {
                        "lowFrequency": current,
                        "highFrequency": current + channel_bandwidth,
                    }
                )
                current += 10000000
            return siq_req

        return None

    def process_resp(
        self,
        cbsd: CBSD,
        response_data,
        priority_frequencies_map=None,
        bandwidth=None,
        proceed_to_grant_request=True,
    ):
        """
        Process spectrum inquiry response and select best channel.

        Analyzes available channels, aggregates contiguous blocks, and
        selects optimal frequency range based on priority frequencies. Updates
        CBSD spectrum allocation and transitions to SPECTRUMINQUIRED state.

        :param cbsd: CBSD receiving spectrum allocation
        :param response_data: Spectrum inquiry response with availableChannel list
        :param priority_frequencies_map: dict mapping serial -> PriorityFrequenciesConfig
        :param bandwidth: Requested bandwidth in Hz
        :param proceed_to_grant_request: Whether to select channel or just analyze
        :raises Exception: If no suitable channel found
        """
        if cbsd.cbsd_state >= CBSDState.CBSD_STATE_REGISTERED:
            self.logger.info(f"{cbsd}: spectrumInquiryRequest Response")

            # Resolve per-CBSD priority frequencies (no global fallback)
            priority_frequencies = None
            if priority_frequencies_map:
                priority_frequencies = priority_frequencies_map.get(cbsd.serial)

            best_channel = None
            if cbsd.is_ue:
                # [Setting UE spectrum same as Base Station]
                # [Accessing the configured spectrum]
                configured = (
                    Message._config_manager.config.configured_spectrum
                    if Message._config_manager
                    else None
                )
                if configured:
                    freq_low, freq_high = configured.freq_low, configured.freq_high
                else:
                    freq_low, freq_high = None, None

                # [Restricting channels to configured spectrum]
                available_channels = response_data["availableChannel"]
                self.contiguous_blocks = self.get_contiguous_channels(
                    available_channels
                )
                cbsd.available_channels = [
                    (block.low_frequency, block.high_frequency)
                    for block in self.contiguous_blocks
                ]
                channels = [
                    channel
                    for channel in self.contiguous_blocks
                    if channel.low_frequency == freq_low
                    and channel.high_frequency == freq_high
                ]
                best_channel = self.find_best_channel(
                    channels, priority_frequencies, bandwidth
                )
            else:
                # [Setting spectrum of base station]
                available_channels = response_data["availableChannel"]
                self.contiguous_blocks = self.get_contiguous_channels(
                    available_channels
                )
                cbsd.available_channels = [
                    (block.low_frequency, block.high_frequency)
                    for block in self.contiguous_blocks
                ]
                if not proceed_to_grant_request:
                    return
                best_channel = self.find_best_channel(
                    self.contiguous_blocks, priority_frequencies, bandwidth
                )

                if best_channel is None:
                    bw = (
                        f"{bandwidth / 1e6:.0f} MHz" if bandwidth else "requested-width"
                    )
                    error_msg = (
                        f"No {bw} channel available for {cbsd.cbsd_id} "
                        "(no contiguous window free after applying preferred/"
                        "mandatory/blacklisted preferences)"
                    )
                    self.logger.debug(error_msg)
                    raise Exception(error_msg)

            self.logger.info(
                f"Found {best_channel} for {cbsd} at eirp: {best_channel.max_eirp}"
            )
            cbsd.low_frequency, cbsd.high_frequency = (
                best_channel.low_frequency,
                best_channel.high_frequency,
            )
            cbsd.max_eirp = best_channel.max_eirp

            if (
                CBSDState.CBSD_STATE_REGISTERED
                <= cbsd.cbsd_state
                < CBSDState.CBSD_STATE_GRANTED
            ):
                cbsd.cbsd_state = CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    def get_contiguous_channels(self, available_channels: list[dict]) -> list[Channel]:
        """
        :param available_channels: The Spectrum Inquiry Response object as defined by
        `WINNF-TS-0016 Section 10.4 <https://winnf.memberclicks.net/assets/CBRS/WINNF-TS-0016.pdf#page=45>`_

        :returns: the contiguous 10 MHz blocks of :class:`~Channel` objects

        Takes the list of available channels and aggregates them into contiguous blocks

        .. important::

            The procedure for FCC Certification **does not** sort the channels by quality for us

            Google spoils us and returns the best channels first with this priority:

            1. Middle of CBRS
            2. Top half of CBRS
            3. Bottom half of CBRS

            This happens to coincide with our channel preferences, too.

            As such, please be aware that FCC Certification with the Test Harness will not return
            in this same order, so the channels selected for Cert will not necessarily be optimal.
            This is okay.
        """

        blocks: list[Channel] = []

        for available_channel in available_channels:
            # Initialize channel with highest EIRP (37)
            new_channel = Channel(
                max_eirp=available_channel.get("maxEirp", 37),
                **available_channel["frequencyRange"],
            )
            if not blocks:
                blocks.append(new_channel)

            else:
                if (block := blocks[-1]).is_contiguous(new_channel):
                    block.extend(new_channel)
                else:
                    blocks.append(new_channel)

        return blocks

    def find_best_channel(
        self, available_spectrum_blocks: list[Channel], priority_frequencies, bandwidth
    ) -> Channel:
        """
        Find the optimal frequency range from available spectrum blocks.

        Selection logic:
        1. Remove blacklisted channels from the candidate pool so no grant
           window can span them (local exclusion, never sent to the SAS).
        2. If mandatory frequencies are set, reject any candidate window that
           doesn't contain at least one mandatory channel. Return None if
           nothing qualifies (CBSD will wait and retry next cycle).
        3. Apply +100 priority bonus to preferred frequency channels.
        4. Default scoring: center of CBRS band > high end > low end.

        :param available_spectrum_blocks: Contiguous blocks from spectrum inquiry
        :param priority_frequencies: PriorityFrequenciesConfig with preferred/mandatory ranges
        :param bandwidth: Requested bandwidth in Hz
        :returns: Best Channel, or None if no suitable channel found
        """

        spectrum_min = 3550000000
        channel_bw = 10000000

        def get_channel_idxs_with_default_priorities(channel: Channel):
            # default priorities are highest in the center of the CBRS spectrum,
            # next highest at the high end, and lowest at the low end. Like this:

            #       /＼
            #      /    ＼
            #     /        ＼
            #    /            ＼
            #   /
            #  /
            # /

            return {
                index: (1 + index * 2 if index <= 7 else 22 - index)
                for index in channel.channel_indexes
            }

        def get_low_freq_from_channel_idx(channel_idx: int):
            return spectrum_min + channel_idx * channel_bw

        # Build mandatory, preferred, and blacklisted channel index sets from
        # priority_frequencies
        mandatory_channel_indexes = set()
        preferred_channel_indexes = []
        blacklisted_channel_indexes = set()

        if priority_frequencies:
            for fr in getattr(priority_frequencies, "mandatory_frequencies", []):
                if fr.low_frequency is not None and fr.high_frequency is not None:
                    ch = Channel(fr.low_frequency, fr.high_frequency, None)
                    mandatory_channel_indexes.update(ch.channel_indexes)

            for fr in getattr(priority_frequencies, "preferred_frequencies", []):
                if fr.low_frequency is not None and fr.high_frequency is not None:
                    ch = Channel(fr.low_frequency, fr.high_frequency, None)
                    preferred_channel_indexes.extend(ch.channel_indexes)

            for fr in getattr(priority_frequencies, "blacklisted_frequencies", []):
                if fr.low_frequency is not None and fr.high_frequency is not None:
                    ch = Channel(fr.low_frequency, fr.high_frequency, None)
                    blacklisted_channel_indexes.update(ch.channel_indexes)

        num_idxs = round(bandwidth / channel_bw)  # number of 10MHz channels in bw

        max_sum = 0
        best_freq_low = best_freq_high = None

        for block in available_spectrum_blocks:
            if block.bandwidth < bandwidth:
                continue

            aci = get_channel_idxs_with_default_priorities(block)
            # Drop blacklisted channels from the candidate pool. Removing an
            # index creates a gap, so the contiguity check below naturally
            # refuses to build any grant window spanning a blacklisted channel.
            for channel_idx in blacklisted_channel_indexes:
                aci.pop(channel_idx, None)
            if not aci:
                continue
            sorted_keys = sorted(aci.keys())
            start = 0
            current_sum = 0

            # add a bonus priority to the user's preferred channels
            for channel_idx in preferred_channel_indexes:
                if channel_idx in aci.keys():
                    aci[channel_idx] += 100

            for end, key in enumerate(sorted_keys):
                if end - start < num_idxs:
                    current_sum += aci[key]

                if end - start + 1 == num_idxs:
                    # If mandatory channels are set, reject windows that don't contain at least one
                    if mandatory_channel_indexes:
                        window_indexes = set(sorted_keys[start : end + 1])
                        if mandatory_channel_indexes.isdisjoint(window_indexes):
                            # This window doesn't contain any mandatory channel, skip it
                            current_sum -= aci[sorted_keys[start]]
                            start += 1
                            if (
                                end < len(sorted_keys) - 1
                                and sorted_keys[end + 1] != key + 1
                            ):
                                start = end + 1
                                current_sum = 0
                            continue

                    if current_sum > max_sum:
                        max_sum = current_sum
                        best_freq_low = get_low_freq_from_channel_idx(
                            sorted_keys[start]
                        )
                        best_freq_high = get_low_freq_from_channel_idx(key) + channel_bw
                        best_max_eirp = block.max_eirp

                    # slide the whole block forward
                    current_sum -= aci[sorted_keys[start]]
                    start += 1
                # Reset the count if the next 10MHz channel isn't contiguous with this one
                # This is technically redundant since we already checked at the top of this loop
                # and there shouldn't be any gaps in 'available_spectrum_blocks'.
                if end < len(sorted_keys) - 1 and sorted_keys[end + 1] != key + 1:
                    start = end + 1
                    current_sum = 0

        best_channel = (
            Channel(best_freq_low, best_freq_high, best_max_eirp)
            if best_freq_low is not None
            else None
        )

        if blacklisted_channel_indexes:
            excluded = sorted(blacklisted_channel_indexes)
            if best_channel is not None:
                low_mhz = (best_channel.low_frequency or 0) / 1e6
                high_mhz = (best_channel.high_frequency or 0) / 1e6
                self.logger.info(
                    f"Blacklist active (excluded channel indexes {excluded}): "
                    f"selected {low_mhz:.0f}-{high_mhz:.0f} MHz"
                )
            else:
                self.logger.info(
                    f"Blacklist active (excluded channel indexes {excluded}): "
                    f"no {(bandwidth or 0) / 1e6:.0f} MHz window available after exclusion"
                )

        return best_channel


class Grant(Message):
    """
    SAS Grant request/response handler.

    Requests spectrum grant from SAS for a specific frequency range
    and power level. Handles grant conflicts and operationParam modifications.

    Example:
        >>> # Request grants for CBSDs with spectrum allocation
        >>> grant = Grant()
        >>>
        >>> # Validate hardware frequencies match configuration
        >>> grant.validate_cbsds()
        >>>
        >>> # Send grant requests
        >>> sent = grant.generate_request()
        >>> if sent:
        ...     grant.process_response()
        ...     # CBSDs now have grant_id and are in CBSD_GRANTED state
        ...
        ...     for cbsd in Message.get_cbsds():
        ...         if cbsd.cbsd_state == CBSDState.CBSD_STATE_GRANTED:
        ...             print(
        ...                 f"Grant {cbsd.grant_id} expires at {cbsd.grant_expire_time}"
        ...             )
    """

    METHOD = "grantRequest"
    PROCESSSTATE = [CBSDState.CBSD_STATE_SPECTRUM_INQUIRED]

    # IF GRANT REQUEST FAILS AND OP PARAM PROVIDED, REMAKE GRANT WITH OP PARAM - MAY HAVE TO STORE IN PROCESS_RESP
    def process(self, cbsd):
        """
        Generate grant request for a CBSD.

        Creates request with operationParam specifying frequency range
        and maxEirp from spectrum inquiry results.

        :param cbsd: CBSD in SPECTRUMINQUIRED state to request grant for
        :returns: Grant request dict, or None if CBSD not ready
        """
        if cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED:
            self.logger.info(f"{cbsd}: grantRequest")
            gra_req = {
                "cbsdId": cbsd.cbsd_id,
                "operationParam": {
                    "maxEirp": cbsd.max_eirp,
                    "operationFrequencyRange": {
                        "lowFrequency": cbsd.low_frequency,
                        "highFrequency": cbsd.high_frequency,
                    },
                },
                "measReport": {"rcvdPowerMeasReports": self.add_meas_reports()},
            }

            return gra_req

        return None

    def process_resp(self, cbsd, response_data):
        """
        Process grant response from SAS.

        Handles three scenarios:
        1. Grant conflict (401) - Uses existing grantId
        2. operationParam provided - SAS modified frequency/power
        3. Success - Extracts grantId, expiration, and heartbeat interval

        Transitions CBSD to CBSD_GRANTED state on success.

        :param cbsd: CBSD receiving grant
        :param response_data: Grant response containing grantId and timing info
        """
        # 401 means 'grant_conflict': Conflict with an existing Grant of the same CBSD
        if response_data["response"]["responseCode"] == 401:
            cbsd.grant_id = response_data["response"]["responseData"][0]
            cbsd.cbsd_state = CBSDState.CBSD_STATE_GRANTED
        elif "operationParam" in response_data:
            op_param = response_data["operationParam"]
            self.logger.info(f"{cbsd}: grantRequest Processing operation param")
            cbsd.process_operation_param(op_param)
        elif cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED:
            self.logger.info(f"{cbsd}: grantRequest Response")
            cbsd.grant_id = response_data["grantId"]
            cbsd.grant_expire_time = response_data["grantExpireTime"]
            cbsd.heartbeat_interval = response_data["heartbeatInterval"]
            cbsd.channel_type = response_data.get("channelType")
            cbsd.meas_report_config = response_data.get("measReportConfig", [])
            cbsd.cbsd_state = CBSDState.CBSD_STATE_GRANTED

    def validate_cbsds(self):
        """
        Validate hardware center frequencies match configuration.

        Checks that all base station devices are tuned to the same center
        frequency as configured spectrum. Corrects mismatched frequencies.
        """
        if self.hardware is not None and self.hardware.is_hardware_alive():
            # For now, get center freq from first BS device (V2 compatibility)
            # TODO: Update to handle multiple devices properly
            configured_center_freqs = []
            for device_info in self.hardware.discover_base_stations():
                freq = self.hardware.get_center_frequency(device_info.device_id, True)
                if freq:
                    configured_center_freqs.append(
                        {
                            "luma": f"LUMA[{device_info.serial_number}]",
                            "center_freq": freq,
                        }
                    )

            all_same: bool = True

            configured_spectrum = (
                self._config_manager.config.configured_spectrum
                if self._config_manager
                else None
            )
            configured_center_freq = None
            if configured_spectrum:
                configured_center_freq = (
                    configured_spectrum.freq_high + configured_spectrum.freq_low
                ) / 2

            ref_node_freq: float = None

            for data in configured_center_freqs:
                luma = data["luma"]
                center_freq = data["center_freq"]

                if luma == "LUMA[3:1]":
                    ref_node_freq = center_freq

                    if (
                        configured_center_freq is not None
                        and configured_center_freq != ref_node_freq
                    ):
                        self.logger.warning(
                            "Ref Node frequency is not set to configured frequency"
                        )
                        all_same &= configured_center_freq == ref_node_freq
                        ref_node_freq = configured_center_freq

                else:
                    if ref_node_freq is not None:
                        all_same &= center_freq == ref_node_freq

                if not all_same:
                    break

            if not all_same:
                self.logger.warning(
                    f"Center frequencies do not match. Setting center frequency to {ref_node_freq}"
                )
                # Set center frequency for all base stations
                for device_info in self.hardware.discover_base_stations():
                    self.hardware.set_center_frequency(
                        device_info.device_id, ref_node_freq
                    )


class Heartbeat(Message):
    """
    SAS Heartbeat request/response handler.

    Maintains grant authorization by sending periodic heartbeats at
    intervals specified by SAS. Handles grant renewal, suspension,
    and automatic transmission control.

    Example:
        >>> # Send heartbeats at appropriate intervals
        >>> heartbeat = Heartbeat()
        >>>
        >>> # Only sends if interval elapsed (typically every 60 seconds at 90%)
        >>> sent = heartbeat.generate_request(force=False)
        >>> if sent:
        ...     heartbeat.process_response()
        ...     # Successful heartbeat:
        ...     # - Updates transmit_expire_time
        ...     # - Sets CBSD_AUTHORIZED state
        ...     # - Calls cbsd.allow(hardware) to enable transmission
        ...
        ...     for cbsd in Message.get_cbsds():
        ...         if cbsd.cbsd_state == CBSDState.CBSD_STATE_AUTHORIZED:
        ...             print(
        ...                 f"{cbsd.serial}: TX authorized until {cbsd.transmit_expire_time}"
        ...             )
    """

    METHOD = "heartbeatRequest"
    PROCESSSTATE = [CBSDState.CBSD_STATE_GRANTED, CBSDState.CBSD_STATE_AUTHORIZED]

    def process(self, cbsd, force: bool = False):
        """Generate the HeartbeatRequest"""

        # Initialize
        current_time = datetime.now(timezone.utc)

        # Check if CBSD state is proper
        if cbsd.cbsd_state in (
            CBSDState.CBSD_STATE_GRANTED,
            CBSDState.CBSD_STATE_AUTHORIZED,
        ):
            self.logger.debug(f"{cbsd}: heartbeatRequest")
            cbsd.set_operation_state()
            cbsd.set_grant_renew()

            hbt_req = {
                "cbsdId": cbsd.cbsd_id,
                "grantId": cbsd.grant_id,
                "grantRenew": cbsd.grant_renew,
                "operationState": cbsd.operation_state,
            }

            needs_heartbeat: bool = False

            # If we're still waiting for a response from a previous heartbeat,
            if cbsd.awaiting_heartbeat_response:
                # Set flag accordingly and log
                self.logger.debug(
                    f"CBSD {cbsd.serial} is awaiting heartbeat response, retrying..."
                )
                needs_heartbeat = True

                # Add a safeguard to reset if the interval allows
                elapsed_time = current_time - (cbsd.last_heartbeat_time or current_time)
                if elapsed_time.total_seconds() >= cbsd.heartbeat_interval * 1.5:
                    self.logger.warning(
                        f"CBSD {cbsd.serial} timeout for previous heartbeat, resetting flag."
                    )
                    cbsd.awaiting_heartbeat_response = False
            else:
                # Set the heartbeat interval
                # heartbeatInterval is a maximum; stay inside the 190 s missed-heartbeat watchdog.
                interval = min(cbsd.heartbeat_interval or 60, 60)

                # Handle first-time heartbeat requests
                if cbsd.last_heartbeat_time is None:
                    self.logger.debug(
                        f"CBSD {cbsd.serial} has no last heartbeat time, sending now."
                    )
                    needs_heartbeat = True
                else:
                    # Otherwise, send a heartbeat at 90% of the configured interval
                    next_heartbeat_time = cbsd.last_heartbeat_time + timedelta(
                        seconds=interval * 0.9
                    )
                    if current_time >= next_heartbeat_time:
                        self.logger.debug(
                            f"CBSD {cbsd.serial} needs a heartbeat (scheduled time reached)."
                        )
                        needs_heartbeat = True
                    else:
                        self.logger.debug(
                            f"CBSD {cbsd.serial} does not need a heartbeat yet. "
                            f"Next heartbeat scheduled at {next_heartbeat_time.isoformat()} UTC."
                        )

            if needs_heartbeat or force:
                # Now that we decided to send a heartbeat, we mark that we are awaiting a response
                cbsd.awaiting_heartbeat_response = True
                return hbt_req

        return None

    def process_resp(self, cbsd: CBSD, response_data):
        """Process the HeartbeatResponse from the SAS for the given CBSD."""

        # Handle explicit suspensions or terminations
        if cbsd.cbsd_state == CBSDState.CBSD_STATE_RELINQUISHING:
            if "operationParam" in response_data:
                # If operation param is provided, process it
                op_param = response_data["operationParam"]
                cbsd.process_operation_param(op_param)
                cbsd.op_param_provided = True
            else:
                if response_data["response"]["responseCode"] == 501:
                    # If no operation param provided and code is 501 (grant suspended), set state to GRANTED
                    cbsd.cbsd_state = CBSDState.CBSD_STATE_GRANTED
                    cbsd.block(self.hardware)

        # Handle 'functional' suspensions or terminations
        # --> represented by a lack of extension on either transmission or grant expiration times
        elif cbsd.cbsd_state in (
            CBSDState.CBSD_STATE_GRANTED,
            CBSDState.CBSD_STATE_AUTHORIZED,
        ):
            self.logger.debug(f"{cbsd}: Processing heartbeat response")

            # Verify successful heartbeat response
            if response_data["response"]["responseCode"] == 0:
                # Update transmission expiration time if possible
                if "transmitExpireTime" in response_data:
                    cbsd.transmit_expire_time = response_data["transmitExpireTime"]
                    self.logger.info(
                        f"{cbsd}: transmission expiration time extended to {cbsd.transmit_expire_time}."
                    )

                # Otherwise, move to GRANTED state and block transmission
                else:
                    self.logger.warning(
                        "No transmission expiration time in response; stopping transmission and transitioning to GRANTED."
                    )
                    cbsd.cbsd_state = CBSDState.CBSD_STATE_GRANTED
                    cbsd.block(self.hardware)

                    # Reset waiting flag
                    cbsd.awaiting_heartbeat_response = False
                    return

                # Update heartbeat interval if necessary and possible
                if "heartbeatInterval" in response_data:
                    cbsd.heartbeat_interval = response_data["heartbeatInterval"]
                    self.logger.info(
                        f"{cbsd}: heartbeat interval updated to {cbsd.heartbeat_interval} seconds."
                    )
                # Default to 60 seconds as per WINNF-TS-0016 section 8.6.1
                # -> This is only necessary if the response doesn't provide a value on the first heartbeat
                elif cbsd.heartbeat_interval is None:
                    self.logger.warning(
                        f"{cbsd}: heartbeat interval does not exist and is not provided, using default value of 60 seconds."
                    )
                    cbsd.heartbeat_interval = 60
                # Keep heartbeat interval the same
                else:
                    self.logger.info(
                        f"{cbsd}: heartbeat interval did not need to be updated."
                    )

                if "measReportConfig" in response_data:
                    cbsd.meas_report_config = response_data["measReportConfig"]

                # Handle grant renewal if necessary
                if cbsd.grant_renew:
                    if "grantExpireTime" in response_data:
                        # Update grant expiration time and reset renewal flags
                        cbsd.grant_expire_time = response_data["grantExpireTime"]
                        self.logger.info(
                            f"{cbsd}: Grant renewal approved until {cbsd.grant_expire_time}."
                        )
                        cbsd.grant_renew = False
                        cbsd.grant_renew_attempted = False
                    else:
                        # Block transmission and set state to RELINQUISHING if grant isn't renewed
                        self.logger.warning(f"{cbsd}: Grant not renewed; relinquising.")
                        cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                        cbsd.block(self.hardware)

                        # Update latest heartbeat request timestamp and reset waiting flag
                        cbsd.last_heartbeat_time = datetime.now(timezone.utc)
                        cbsd.awaiting_heartbeat_response = False
                        return

                # Update latest heartbeat request timestamp
                cbsd.last_heartbeat_time = datetime.now(timezone.utc)

                # Set CBSD state to AUTHORIZED and allow transmission
                cbsd.cbsd_state = CBSDState.CBSD_STATE_AUTHORIZED
                cbsd.allow(self.hardware)
                self.logger.info(
                    f"{cbsd} State set to AUTHORIZED; transmission allowed."
                )

            # Handle grant termination or suspension responses
            elif response_data["response"]["responseCode"] in [500, 501, 502]:
                self.logger.warning(
                    f"{cbsd}: Grant terminated or suspended with response code: {response_data['response']['responseCode']}"
                )
                cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                cbsd.block(self.hardware)

            # Handle other response codes as needed
            else:
                self.logger.error(
                    f"{cbsd}: Received error response {response_data['response']['responseCode']}"
                )
                cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                cbsd.block(self.hardware)

        # Update latest heartbeat request timestamp and reset waiting flag
        cbsd.last_heartbeat_time = datetime.now(timezone.utc)
        self.logger.debug(
            f"{cbsd}: Updated heartbeat request timestap to {cbsd.last_heartbeat_time.isoformat()}."
        )
        cbsd.awaiting_heartbeat_response = False
        self.logger.debug(f"{cbsd}: Reset waiting flag")


class Relinquishment(Message):
    """
    SAS Relinquishment request/response handler.

    Releases spectrum grant when grant expires, is suspended, or CBSD
    transitions to different spectrum. Blocks transmission during process.

    Example:
        >>> relinquishment = Relinquishment()
        >>>
        >>> # Mode 1: Explicit serial numbers
        >>> serials_to_relinquish = ["radio-001", "radio-002"]
        >>> for cbsd in Message.get_cbsds():
        ...     if cbsd.serial in serials_to_relinquish and cbsd.grant_id:
        ...         cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
        >>>
        >>> # Mode 2: Auto-process (heartbeat set RELINQUISHING state)
        >>> # Heartbeat response codes 500/501/502 automatically trigger this
        >>>
        >>> sent = relinquishment.generate_request()
        >>> if sent:
        ...     relinquishment.process_response()
        ...     # CBSDs return to REGISTERED or SPECTRUMINQUIRED state
    """

    METHOD = "relinquishmentRequest"
    PROCESSSTATE = [CBSDState.CBSD_STATE_RELINQUISHING]

    def process(self, cbsd: CBSD):
        """
        Generate relinquishment request for a CBSD.

        Creates request to release grant and blocks RF transmission.

        :param cbsd: CBSD in RELINQUISHING state
        :returns: Relinquishment request dict, or None if not ready
        """
        if cbsd.cbsd_state == CBSDState.CBSD_STATE_RELINQUISHING:
            self.logger.info(f"{cbsd}: relinquishmentRequest")
            rel_req = {"cbsdId": cbsd.cbsd_id, "grantId": cbsd.grant_id}
            # cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
            cbsd.block(self.hardware)
            return rel_req
        return None

    def process_resp(self, cbsd: CBSD, response_data):
        """
        Process relinquishment response from SAS.

        Clears grant state and returns CBSD to REGISTERED or SPECTRUMINQUIRED
        state depending on whether operationParam was provided.

        :param cbsd: CBSD that relinquished grant
        :param response_data: Relinquishment response from SAS
        """
        # if cbsd.cbsd_state == CBSDState.CBSD_STATE_RELINQUISHING:
        #     print("STATE STARTING IN RELINQUISHING")
        if response_data["cbsdId"] == cbsd.cbsd_id:
            self.logger.info(f"{cbsd}: relinquishmentRequest Response")
            cbsd.relinquish()

    def validate_cbsds(self):
        """
        Validate CBSDs awaiting relinquishment.

        If CBSD is in RELINQUISHING state but has no grantId, immediately
        calls relinquish() to complete state transition without SAS request.
        """
        for cbsd in self.cbsdlist:
            if (
                cbsd.grant_id is None
                and cbsd.cbsd_state == CBSDState.CBSD_STATE_RELINQUISHING
            ):
                cbsd.relinquish()


class Deregistration(Message):
    """
    SAS Deregistration request/response handler.

    Removes CBSD from SAS, releasing cbsdId and all associated grants.
    Blocks transmission and resets CBSD to UNREGISTERED state.

    Example:
        >>> deregistration = Deregistration()
        >>>
        >>> # Deregister specific CBSDs
        >>> serials_to_deregister = ["radio-001"]
        >>> for cbsd in Message.get_cbsds():
        ...     if cbsd.serial in serials_to_deregister and cbsd.cbsd_id:
        ...         cbsd.cbsd_state = CBSDState.CBSD_STATE_DEREGISTERING
        >>>
        >>> sent = deregistration.generate_request()
        >>> if sent:
        ...     deregistration.process_response()
        ...     # CBSDs reset to UNREGISTERED, all state cleared
        >>>
        >>> # Deregister all CBSDs (shutdown scenario)
        >>> for cbsd in Message.get_cbsds():
        ...     if cbsd.cbsd_id:
        ...         cbsd.cbsd_state = CBSDState.CBSD_STATE_DEREGISTERING
        >>> deregistration.generate_request()
        >>> deregistration.process_response()
    """

    METHOD = "deregistrationRequest"
    PROCESSSTATE = [CBSDState.CBSD_STATE_DEREGISTERING]

    def process(self, cbsd):
        """
        Generate deregistration request for a CBSD.

        If CBSD has no cbsdId, immediately transitions to UNREGISTERED
        without sending request. Otherwise creates request and blocks transmission.

        :param cbsd: CBSD in DEREGISTERING state
        :returns: Deregistration request dict, or None if no cbsdId
        """
        if cbsd.cbsd_state == CBSDState.CBSD_STATE_DEREGISTERING:
            if cbsd.cbsd_id is None:
                cbsd.cbsd_state = CBSDState.CBSD_STATE_UNREGISTERED
                return None
            self.logger.info(f"{cbsd}: deregistrationRequest")
            drg_req = {"cbsdId": cbsd.cbsd_id}
            cbsd.cbsd_state = CBSDState.CBSD_STATE_DEREGISTERING
            cbsd.block(self.hardware)
            return drg_req
        return None

    def process_resp(self, cbsd: CBSD, response_data):
        """
        Process deregistration response from SAS.

        Resets CBSD to UNREGISTERED state, clearing cbsdId, grants,
        and all operational state.

        :param cbsd: CBSD that was deregistered
        :param response_data: Deregistration response from SAS
        """
        if cbsd.cbsd_state == CBSDState.CBSD_STATE_DEREGISTERING:
            self.logger.info(f"{cbsd}: deregistrationRequest Response")
            if "cbsdId" not in response_data or response_data["cbsdId"] == cbsd.cbsd_id:
                cbsd.reset()
