"""Manage CBSDs and their SAS registrations, grants, and heartbeats."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from oran_sas.server.config_manager import (
    ConfigManager,
    SpectrumConfig,
    StateManager,
    get_logger,
)
from oran_sas.server.hardware import (
    Hardware,
    SpectrumGrant,
    V3Hardware,
    V3HardwareSim,
)
from oran_sas.server.messages import (
    Deregistration,
    Grant,
    Heartbeat,
    Message,
    Registration,
    Relinquishment,
    SpectrumInquiry,
)
from oran_sas.server.utils import AuthenticatedState, CBSDState


class SASHandler:
    """Coordinate SAS protocol state with live or simulated radios."""

    HEARTBEAT_FREQUENCY = 10  # seconds

    def __init__(
        self,
        config_path: str = "~/sas_config.yaml",
        hw_version: str = "v3",
        sim_config: str | None = None,
        oran_connection=None,
    ):
        """
        Initialize SAS handler.

        :param config_path: Path to SAS configuration YAML file
        :param hw_version: Hardware version ("v3" or "v3sim")
        :param sim_config: Device inventory YAML for the V3 simulator.
        :param oran_connection: OranAgentConnection instance (required for v3)
        """
        self.logger = get_logger(__name__)
        self.logger.info(f"Initializing SAS Handler with hw_version={hw_version}")
        self.oran_connection = oran_connection

        self.sim_config = Path(sim_config).expanduser() if sim_config else None
        if self.sim_config:
            self.logger.info(f"Simulator mode enabled with config: {self.sim_config}")

        config_path = str(Path(config_path).expanduser())
        self.logger.info(f"Using config file: {config_path}")

        self.config_manager = ConfigManager(config_path, create=True)
        self.config_manager.create_config_subdirectory("certs_dir", "certificates")

        self.cbsd_states = StateManager("cbsds", self.config_manager)

        self.hardware: Optional[Hardware] = None
        self._initialize_hardware(hw_version)

        Message.set_config_manager(self.config_manager)
        Message.set_cbsd_state_manager(self.cbsd_states)
        Message.set_hardware(self.hardware)

        self._load_configuration()

        # Protocol state
        self.authenticated = False
        self.last_heartbeat_time = None

    def _initialize_hardware(self, hw_version: str):
        """Select the O-RAN Agent connection or the V3 device simulator."""
        try:
            if hw_version == "v3":
                if self.oran_connection is None:
                    self.logger.error("V3 hardware requires oran_connection")
                    self.hardware = None
                else:
                    self.hardware = V3Hardware(self.oran_connection)
                    self.logger.info("Initialized V3Hardware (ORAN Agent)")

            elif hw_version == "v3sim":
                self.logger.info("Simulator mode: initializing V3HardwareSim")
                self.hardware = V3HardwareSim(self.sim_config)
                self.logger.info("V3HardwareSim initialized successfully")

            else:
                self.logger.error(f"Unknown hardware version: {hw_version}")
                self.hardware = None

        except Exception as e:
            self.logger.error(f"Failed to initialize hardware: {e}")
            self.hardware = None

    def _load_configuration(self):
        """Load configuration from ConfigManager."""
        config = self.config_manager.config

        # CBSD configuration
        self.cbsd_source_data = config.cbsds

        # SAS endpoint
        self.sas_endpoint = (
            config.sas_endpoint.model_dump() if config.sas_endpoint else {}
        )

        # Spectrum configuration
        spectrum = config.configured_spectrum
        self._configured_spectrum = spectrum
        if spectrum:
            self._configured_frequency_low = spectrum.freq_low
            self._configured_frequency_high = spectrum.freq_high
            self._configured_max_eirp = spectrum.max_eirp
            self.logger.info(
                f"Loaded spectrum config: {spectrum.freq_low / 1e6:.1f}-{spectrum.freq_high / 1e6:.1f} MHz, "
                f"{spectrum.max_eirp} dBm EIRP"
            )
        else:
            self._configured_frequency_low = None
            self._configured_frequency_high = None
            self._configured_max_eirp = None
            self.logger.warning("No spectrum configuration found")

        # Sectors configuration
        self.sectors = config.sectors if hasattr(config, "sectors") else {}

    # ==================== Core SAS Protocol Operations ====================

    def authenticate(self) -> Dict[str, Any]:
        """
        Authenticate with upstream SAS provider using TLS 1.2 mutual authentication.

        Required before any CBSD operations. Updates authenticated flag on success.

        :returns: Dict with 'authenticated' (bool) and 'timestamp' (float)
        """
        self.logger.info("Authenticating with SAS")
        Message.authenticate()
        self.authenticated = (
            Message.authenticated_state == AuthenticatedState.AUTHENTICATED
        )

        if self.authenticated:
            self.logger.info("Successfully authenticated with SAS")
        else:
            self.logger.warning("SAS authentication failed")

        return {
            "authenticated": self.authenticated,
            "timestamp": time.time(),
        }

    def register_cbsds(
        self,
        cbsd_serials: Optional[List[str]] = None,
        ues_only: bool = False,
    ) -> Dict[str, Any]:
        """
        Register CBSDs with SAS to obtain cbsd_id identifiers.

        RU devices require CPI signatures before registration. UE devices auto-register
        without signatures when ues_only=True.

        :param cbsd_serials: Optional list of serial numbers to register (None = all eligible)
        :param ues_only: If True, only register UE devices (auto-discovered from hardware)
        :returns: Dict with 'request_sent' (bool) and 'cbsd_states' (list of dicts)
        """
        self.logger.info(
            f"Processing registration requests (serials={cbsd_serials}, ues_only={ues_only})"
        )

        registration = Registration()

        # Master's behavior: Transition UNREGISTERED → SIGNED if CPI signature exists
        for cbsd in registration.cbsdlist:
            if (
                cbsd.cbsd_state == CBSDState.CBSD_STATE_UNREGISTERED
                and cbsd.reg_info.get("cpiSignatureData", None)
            ):
                cbsd.cbsd_state = CBSDState.CBSD_STATE_SIGNED
            elif (
                cbsd.cbsd_state == CBSDState.CBSD_STATE_SIGNED
                and not cbsd.reg_info.get("cpiSignatureData", None)
            ):
                cbsd.cbsd_state = CBSDState.CBSD_STATE_UNREGISTERED

        sent = registration.generate_request(ues_only=ues_only)

        if sent:
            registration.process_response()
            self.logger.info("Registration request processed")
        else:
            self.logger.debug("No registration requests to send")

        self.save_cbsd_states()

        return {
            "updated": sent,
            "cbsd_states": self.get_cbsd_states(),
            "errors": registration.errors,
        }

    def spectrum_inquiry(
        self,
        cbsd_serials: Optional[List[str]] = None,
        ues_only: bool = False,
        proceed_to_grant: bool = True,
    ) -> Dict[str, Any]:
        """
        Query SAS for available spectrum channels in CBRS band (3550-3700 MHz).

        Uses PREFERRED mode if configured_spectrum exists (single attempt with configured bandwidth).
        Otherwise uses DYNAMIC mode (tries 40/30/20/10 MHz bandwidths until success).
        Applies discovered spectrum to hardware and saves configuration.

        :param cbsd_serials: Optional list of serial numbers to inquire (None = all eligible)
        :param ues_only: If True, only inquire for UE devices (auto-registered)
        :param proceed_to_grant: If True, automatically proceed to grant request after success
        :returns: Dict with 'request_sent' (bool) and 'cbsd_states' (list of dicts)
        """
        self.logger.info(
            f"Performing spectrum inquiry (serials={cbsd_serials}, ues_only={ues_only})"
        )

        spectrum = SpectrumInquiry()

        priority_frequencies_map = self.config_manager.config.priority_frequencies

        # Check if we have configured spectrum (preferred mode)
        if self._configured_spectrum:
            self.logger.info(
                f"Using configured spectrum: {self._configured_spectrum.freq_low}-{self._configured_spectrum.freq_high} Hz"
            )

        # PREFERRED MODE: Single attempt with configured bandwidth
        if self._configured_spectrum:
            preferred_bandwidth = (
                self._configured_spectrum.freq_high - self._configured_spectrum.freq_low
            )
            self.logger.info(
                f"Preferred bandwidth: {preferred_bandwidth / 1e6:.1f} MHz"
            )

            sent = spectrum.generate_request(
                channel_bandwidth=preferred_bandwidth,
                ues_only=ues_only,
                cbsd_serials=cbsd_serials,
            )

            if sent:
                spectrum.process_response(
                    priority_frequencies_map=priority_frequencies_map,
                    bandwidth=preferred_bandwidth,
                    proceed_to_grant_request=proceed_to_grant,
                )

                # Update from inquiry results
                for cbsd in Message.get_cbsds():
                    if cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED:
                        if cbsd.low_frequency and cbsd.high_frequency:
                            self._configured_frequency_low = cbsd.low_frequency
                            self._configured_frequency_high = cbsd.high_frequency
                            self._configured_max_eirp = cbsd.max_eirp
                            self._apply_spectrum_to_hardware()
                            self._save_spectrum_config()
                            break

        # DYNAMIC MODE: Try multiple bandwidths, widest first, stepping down
        # only when the wider width yields no grantable channel.
        #
        # Each grant frequency range must be a single contiguous block
        # (WINNF-TS-0016 s8.5.1), so find_best_channel picks the widest gap-free
        # run of available (non-blacklisted) channels for the requested width.
        # We therefore attempt the widest band first and only step down when
        # nothing was actually granted at that width.
        else:
            self.logger.info("No configured spectrum, trying multiple bandwidths")
            bandwidths = [40000000, 30000000, 20000000, 10000000]

            for i, bandwidth in enumerate(bandwidths):
                sent = spectrum.generate_request(
                    channel_bandwidth=bandwidth,
                    ues_only=ues_only,
                    cbsd_serials=cbsd_serials,
                )

                # Nothing to inquire for this width (e.g. no matching devices in
                # a ues_only poll): skip quietly without logging an attempt.
                if not sent:
                    continue

                self.logger.info(f"Trying {bandwidth / 1e6:.0f} MHz bandwidth")

                spectrum.process_response(
                    priority_frequencies_map=priority_frequencies_map,
                    bandwidth=bandwidth,
                    proceed_to_grant_request=proceed_to_grant,
                )

                # When only inquiring (not granting), no channel is selected, so
                # there is nothing to step down through: one inquiry is enough.
                if not proceed_to_grant:
                    break

                # A width only counts as success when a CBSD actually obtained a
                # channel (reached SPECTRUM_INQUIRED with a real frequency).
                # Otherwise step down to the next-narrower width.
                inquired = [
                    cbsd
                    for cbsd in Message.get_cbsds()
                    if cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED
                    and cbsd.low_frequency
                    and cbsd.high_frequency
                ]
                if not inquired:
                    next_bandwidth = (
                        bandwidths[i + 1] if i + 1 < len(bandwidths) else None
                    )
                    if next_bandwidth is not None:
                        self.logger.info(
                            f"No grantable {bandwidth / 1e6:.0f} MHz channel; "
                            f"stepping down to {next_bandwidth / 1e6:.0f} MHz"
                        )
                    else:
                        self.logger.info(
                            f"No grantable {bandwidth / 1e6:.0f} MHz channel and no "
                            "narrower width remaining; no channel granted this cycle "
                            "(will retry next cycle)"
                        )
                    continue

                for cbsd in inquired:
                    low_hz = cbsd.low_frequency or 0
                    high_hz = cbsd.high_frequency or 0
                    self._configured_frequency_low = low_hz
                    self._configured_frequency_high = high_hz
                    self._configured_max_eirp = cbsd.max_eirp
                    self._apply_spectrum_to_hardware()
                    self._save_spectrum_config()
                    self.logger.info(
                        f"Configured spectrum: {low_hz / 1e6:.1f}-{high_hz / 1e6:.1f} MHz"
                    )
                break  # widest width that yielded a channel wins

            # Collapse the per-width failures into one readable summary per
            # radio, and drop errors entirely for a radio that ultimately got a
            # channel at a narrower width.
            if proceed_to_grant and spectrum.errors:
                granted_serials = {
                    cbsd.serial
                    for cbsd in Message.get_cbsds()
                    if cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED
                    and cbsd.low_frequency
                    and cbsd.high_frequency
                }
                widths = "/".join(str(int(b / 1e6)) for b in bandwidths)
                failed_serials: list[str] = []
                for err in spectrum.errors:
                    serial = err.split(":", 1)[0].strip()
                    if serial not in granted_serials and serial not in failed_serials:
                        failed_serials.append(serial)
                summaries = []
                for serial in failed_serials:
                    has_prefs = bool(
                        priority_frequencies_map
                        and priority_frequencies_map.get(serial)
                    )
                    reason = (
                        "blocked by channel preferences"
                        if has_prefs
                        else "no spectrum available"
                    )
                    summaries.append(
                        f"{serial} - no free contiguous channel at "
                        f"{widths} MHz ({reason})"
                    )
                spectrum.errors = summaries

        self.save_cbsd_states()

        return {
            "request_sent": True,
            "cbsd_states": self.get_cbsd_states(),
            "errors": spectrum.errors,
        }

    def probe_availability(self, serial: str) -> None:
        """
        Refresh last-known channel availability for a single CBSD.

        Performs a read-only 10 MHz spectrum inquiry so per-channel (10 MHz)
        availability is reported at the granularity the portal renders. Unlike
        spectrum_inquiry(), this never selects a channel or requests a grant
        (proceed_to_grant_request=False), so it leaves cbsd state and any
        existing grant untouched. Results are cached on the CBSD via
        SpectrumInquiry.process_resp and surfaced through GET_PRIORITY_FREQUENCIES.

        No-op if not authenticated or the CBSD is not registered with the SAS.

        :param serial: Serial number of the CBSD to probe
        """
        if not self.authenticated:
            self.logger.info(
                f"Availability probe skipped for {serial}: not authenticated"
            )
            return

        self.logger.info(f"Probing channel availability (read-only) for {serial}")

        spectrum = SpectrumInquiry()
        sent = spectrum.generate_request(
            channel_bandwidth=10000000,
            ues_only=False,
            cbsd_serials=[serial],
        )
        if not sent:
            # Not registered: any previously cached availability is now stale and
            # can no longer be vouched for. Clear it so the portal shows nothing
            # unavailable rather than an outdated blocked-channel list.
            cbsd = Message.get_cbsd(serial)
            if cbsd:
                cbsd.available_channels = []
            self.logger.info(
                f"Availability probe skipped for {serial}: CBSD not registered "
                "(cleared stale availability)"
            )
            return

        spectrum.process_response(
            priority_frequencies_map=self.config_manager.config.priority_frequencies,
            bandwidth=10000000,
            proceed_to_grant_request=False,
        )

        cbsd = Message.get_cbsd(serial)
        count = len(cbsd.available_channels) if cbsd else 0
        self.logger.info(
            f"Availability probe for {serial}: {count} available block(s) cached"
        )

    def request_grants(self) -> Dict[str, Any]:
        """
        Request spectrum grants from SAS to obtain transmission authorization.

        SAS assigns grant_id, grantExpireTime, and heartbeatInterval. Validates hardware
        frequencies match requested spectrum. Applies granted spectrum to hardware.

        :returns: Dict with 'request_sent' (bool) and 'cbsd_states' (list of dicts)
        """
        self.logger.info("Requesting spectrum grants")

        grant = Grant()

        # Validate hardware frequencies match
        grant.validate_cbsds()

        sent = grant.generate_request()

        if sent:
            grant.process_response()

            # Update spectrum configuration from granted values
            for cbsd in Message.get_cbsds():
                if cbsd.cbsd_state == CBSDState.CBSD_STATE_GRANTED:
                    if cbsd.low_frequency and cbsd.high_frequency:
                        self._configured_frequency_low = cbsd.low_frequency
                        self._configured_frequency_high = cbsd.high_frequency
                        self._configured_max_eirp = cbsd.max_eirp
                        self._apply_spectrum_to_hardware()
                        self._save_spectrum_config()
                        self.logger.info(
                            f"Grant received: "
                            f"{cbsd.low_frequency / 1e6:.1f}-{cbsd.high_frequency / 1e6:.1f} MHz, "
                            f"EIRP {cbsd.max_eirp} dBm"
                        )
                        break

        self.save_cbsd_states()

        return {
            "request_sent": sent,
            "cbsd_states": self.get_cbsd_states(),
            "errors": grant.errors,
        }

    def send_heartbeats(self, force: bool = False) -> Dict[str, Any]:
        """
        Send heartbeats to SAS to maintain grants (required every 60s per FCC Part 96).

        Sends at 90% of heartbeat interval (typically 54s). SAS response codes 500/501/502
        trigger automatic relinquishment. Enables hardware transmission on AUTHORIZED state.

        :param force: If True, bypass timing checks and send immediately
        :returns: Dict with 'request_sent' (bool), 'timestamp' (float), 'cbsd_states' (list)
        """
        self.logger.debug("Sending heartbeats")

        heartbeat = Heartbeat()
        sent = heartbeat.generate_request(force=force)

        if sent:
            heartbeat.process_response()
            self.last_heartbeat_time = time.time()

        self.save_cbsd_states()

        return {
            "request_sent": sent,
            "timestamp": self.last_heartbeat_time,
            "errors": heartbeat.errors,
            "cbsd_states": self.get_cbsd_states(),
        }

    def relinquish_grants(
        self,
        cbsd_serials: Optional[List[str]] = None,
        all_cbsds: bool = False,
    ) -> Dict[str, Any]:
        """
        Release spectrum grants while keeping CBSDs registered.

        Three modes: explicit serials, all_cbsds=True, or auto-process CBSDs
        already in RELINQUISHING state. Keeps cbsd_id intact unlike deregister_cbsds().

        :param cbsd_serials: Optional list of serial numbers to relinquish
        :param all_cbsds: If True, relinquish all CBSDs with active grants
        :returns: Dict with 'request_sent' (bool) and 'cbsd_states' (list)

        Example:
            >>> handler.relinquish_grants(cbsd_serials=["radio-001"])
            >>> handler.relinquish_grants(all_cbsds=True)
            >>> handler.relinquish_grants()  # Auto-process RELINQUISHING state
        """
        self.logger.info(
            f"Relinquishing grants (serials={cbsd_serials}, all_cbsds={all_cbsds})"
        )

        if cbsd_serials:
            # Explicit serials: select and transition
            cbsds_to_relinquish = [
                cbsd
                for identifier in cbsd_serials
                if (cbsd := Message.get_cbsd(identifier)) is not None
                and cbsd.grant_id is not None
            ]
            for cbsd in cbsds_to_relinquish:
                cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                self.logger.debug(f"Set {cbsd.serial} to CBSD_RELINQUISHING state")
        elif all_cbsds:
            # Explicit all: select all with grants and transition
            cbsds_to_relinquish = [
                cbsd for cbsd in Message.get_cbsds() if cbsd.grant_id is not None
            ]
            for cbsd in cbsds_to_relinquish:
                cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                self.logger.debug(f"Set {cbsd.serial} to CBSD_RELINQUISHING state")
        else:
            self.logger.debug(
                "Auto-process mode: processing CBSDs already in RELINQUISHING state"
            )

        relinquishment = Relinquishment()
        sent = relinquishment.generate_request()

        if sent:
            relinquishment.process_response()

        self.save_cbsd_states()

        return {
            "request_sent": sent,
            "cbsd_states": self.get_cbsd_states(),
            "errors": relinquishment.errors,
        }

    def deregister_cbsds(
        self,
        cbsd_serials: Optional[List[str]] = None,
        all_cbsds: bool = False,
    ) -> Dict[str, Any]:
        """
        Completely unregister CBSDs from SAS (clears cbsd_id and grant_id).

        More permanent than relinquish_grants(). Requires full re-registration cycle
        with CPI signatures for RU devices. Three modes: explicit serials, all_cbsds=True,
        or auto-process CBSDs in DEREGISTERING state (triggered by SAS response code 105).

        :param cbsd_serials: Optional list of serial numbers to deregister
        :param all_cbsds: If True, deregister all CBSDs with cbsd_id
        :returns: Dict with 'request_sent' (bool) and 'cbsd_states' (list)

        Example:
            >>> handler.deregister_cbsds(cbsd_serials=["radio-001"])
            >>> handler.deregister_cbsds(all_cbsds=True)
            >>> handler.deregister_cbsds()  # Auto-process DEREGISTERING state
        """
        self.logger.info(
            f"Deregistering CBSDs (serials={cbsd_serials}, all_cbsds={all_cbsds})"
        )

        if cbsd_serials:
            # Explicit serials: select and transition
            cbsds_to_deregister = [
                cbsd
                for identifier in cbsd_serials
                if (cbsd := Message.get_cbsd(identifier)) is not None
                and cbsd.cbsd_id is not None
            ]
            for cbsd in cbsds_to_deregister:
                cbsd.cbsd_state = CBSDState.CBSD_STATE_DEREGISTERING
                self.logger.debug(f"Set {cbsd.serial} to CBSD_DEREGISTERING state")
        elif all_cbsds:
            # Explicit all: select all registered CBSDs and transition
            cbsds_to_deregister = [
                cbsd for cbsd in Message.get_cbsds() if cbsd.cbsd_id is not None
            ]
            for cbsd in cbsds_to_deregister:
                cbsd.cbsd_state = CBSDState.CBSD_STATE_DEREGISTERING
                self.logger.debug(f"Set {cbsd.serial} to CBSD_DEREGISTERING state")
        else:
            self.logger.debug(
                "Auto-process mode: processing CBSDs already in DEREGISTERING state"
            )

        deregistration = Deregistration()
        sent = deregistration.generate_request()

        if sent:
            deregistration.process_response()

        self.save_cbsd_states()

        return {
            "request_sent": sent,
            "cbsd_states": self.get_cbsd_states(),
            "errors": deregistration.errors,
        }

    # ==================== Management Operations ====================

    def initialize(self, is_domainproxy: bool = True):
        """
        Initialize SAS handler and prepare hardware for CBRS operations.

        Configures hardware with spectrum parameters, loads CBSD definitions from config,
        and sets operational mode. Test mode limits operation to single CBSD for WinnForum
        certification testing (WINNF-TS-0122).

        :param is_domainproxy: If True, domain proxy mode (multi-CBSD); if False, test mode (single CBSD)
        """
        self.logger.info("Initializing SAS handler")

        # Configure hardware with spectrum parameters
        self._configure_hardware()

        # Load CBSDs from configuration
        Message.load_cbsds()

        # Set domain proxy mode
        if not is_domainproxy:
            Message.cbsd_test_mode()
            self.logger.info("Running in test mode")

    def load_and_discover_cbsds(self):
        """
        Load CBSD definitions from config and discover devices from hardware.

        Marks CBSDs as lost if not seen for timeout period. Enables dynamic hardware
        addition/removal without restarts.
        """
        Message.load_cbsds()

        # Trigger discovery timeout check
        for cbsd in Message.get_cbsds():
            cbsd.trigger_discovered_timeout()

    def validate_hardware_states(self):
        """
        Enforce CBSD authorization states on hardware for FCC Part 96 compliance.

        Blocks unauthorized transmission, enables authorized transmission, and detects
        missed heartbeats (>190s triggers relinquishment). Critical safety enforcement.
        """
        if not self.hardware or not self.hardware.is_hardware_alive():
            return

        current_states = self.hardware.get_device_states()

        blacklist_cbsds = []
        whitelist_cbsds = []

        def missed_hbt(last_hbt: datetime | None):
            """
            Check if CBSD missed its heartbeat deadline.

            A CBSD is considered to have missed its heartbeat if more than 190 seconds
            have elapsed since the last heartbeat was sent. This threshold accounts for:
            - Normal heartbeat interval (60s)
            - Grace period for processing delays
            - Network latency buffer

            :param last_hbt: Timestamp of last successful heartbeat, or None if never sent
            :returns: True if last heartbeat was more than 190 seconds ago, False otherwise
            """
            if last_hbt is None:
                return False

            cur_time = datetime.now(timezone.utc)
            time_since_last = (cur_time - last_hbt).total_seconds()
            return time_since_last > 190

        for cbsd in Message.get_cbsds():
            # Check if CBSD should be blocked but is allowed
            if cbsd.cbsd_state != CBSDState.CBSD_STATE_AUTHORIZED:
                if cbsd.device_dict:
                    if any(
                        device in current_states.get("good", [])
                        for _, device in cbsd.device_dict.items()
                    ):
                        blacklist_cbsds.append(cbsd)
                elif cbsd.conn_handle in current_states.get("good", []):
                    blacklist_cbsds.append(cbsd)

            # Check if CBSD should be allowed but is blocked
            elif cbsd.cbsd_state == CBSDState.CBSD_STATE_AUTHORIZED:
                if missed_hbt(cbsd.last_heartbeat_time):
                    self.logger.warning(
                        f"{cbsd.serial}: Missed heartbeat (last: {cbsd.last_heartbeat_time}), "
                        "triggering relinquishment"
                    )
                    cbsd.cbsd_state = CBSDState.CBSD_STATE_RELINQUISHING
                    continue

                if cbsd.device_dict:
                    if any(
                        device in current_states.get("blocked", [])
                        for _, device in cbsd.device_dict.items()
                    ):
                        whitelist_cbsds.append(cbsd)
                elif cbsd.conn_handle in current_states.get("blocked", []):
                    whitelist_cbsds.append(cbsd)

        # Apply state corrections
        if whitelist_cbsds:
            self.logger.info(f"Allowing transmission for {len(whitelist_cbsds)} CBSDs")
            for cbsd in whitelist_cbsds:
                cbsd.allow(self.hardware)

        if blacklist_cbsds:
            self.logger.info(f"Blocking transmission for {len(blacklist_cbsds)} CBSDs")
            for cbsd in blacklist_cbsds:
                cbsd.block(self.hardware)

    def enable_sas_mode(self):
        """
        Enable SAS mode on hardware to enforce grant-based transmission control.

        Blocks transmission by default until explicitly allowed. Sets uplink throttle to 10Hz.
        Idempotent (safe to call repeatedly).
        """
        if not self.hardware:
            return

        if not self.hardware.is_sas_mode_enabled():
            try:
                self.hardware.set_sas_mode(True)
                self.hardware.set_uplink_throttle(10)
                throttle = self.hardware.get_uplink_throttle()
                self.logger.info(
                    f"SAS mode enabled. Uplink throttle period set to {throttle}Hz"
                )
            except Exception as e:
                self.logger.warning(f"Unable to set SAS mode: {e}")

    def run_protocol_cycle(self):
        """
        Execute one complete SAS protocol cycle (runs every 10 seconds).

        Six-step cycle: hardware discovery/validation → authenticate → auto-register UEs →
        auto-inquiry UEs → auto-grant all eligible CBSDs → heartbeat maintenance.

        UE devices auto-progress through full lifecycle. RU devices require manual CPI
        signatures and operator-triggered registration/inquiry via gRPC/CLI. Errors are
        logged but don't crash server.
        """
        try:
            # Hardware and CBSD management
            if self.hardware and self.hardware.is_hardware_alive():
                self.load_and_discover_cbsds()
                self.validate_hardware_states()
                self.enable_sas_mode()
                # relinquish any RELINQUISHING CBSDs
                self.relinquish_grants()
                # deregister any DEREGISTERING CBSDs
                self.deregister_cbsds()

            # Authenticate if needed
            if not self.authenticated:
                self.authenticate()

            # Automatic SAS operations (match master's behavior)
            if self.authenticated:
                # Auto-register UE devices (not RUs - they need CPI signatures first)
                self.register_cbsds(ues_only=True)

                # Auto-inquiry for UEs that just registered
                self.spectrum_inquiry(ues_only=True)

                # Auto-grant for all eligible CBSDs (UEs + RUs that completed inquiry)
                self.request_grants()

                # Send heartbeats for granted/authorized CBSDs
                granted = [
                    c
                    for c in Message.get_cbsds()
                    if c.cbsd_state
                    in [CBSDState.CBSD_STATE_GRANTED, CBSDState.CBSD_STATE_AUTHORIZED]
                ]

                if granted:
                    self.send_heartbeats()

        except Exception as e:
            self.logger.error(f"Error in protocol cycle: {e}", exc_info=True)

    def get_cbsd_states(self) -> List[Dict[str, Any]]:
        """
        Get current CBSD states.

        :returns: List of dicts containing CBSD state information
        """
        return [
            {
                "serial": cbsd.serial,
                "handle": str(cbsd.conn_handle) if cbsd.conn_handle else None,
                "state": cbsd.cbsd_state.name if cbsd.cbsd_state else "UNKNOWN",
                "cbsd_id": cbsd.cbsd_id,
                "grant_id": cbsd.grant_id,
                "grant_expire_time": cbsd.grant_expire_time or "",
                "heartbeat_interval": cbsd.heartbeat_interval or 0,
                "discovered": cbsd.discovered,
                "low_frequency": cbsd.low_frequency,
                "high_frequency": cbsd.high_frequency,
                "max_eirp": cbsd.max_eirp,
            }
            for cbsd in Message.get_cbsds()
        ]

    def get_grant(self, serial_number: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Get current grant details for CBSDs.

        :param serial_number: Optional serial number to filter by (None = all CBSDs)
        :returns: List of dicts containing grant details
        """
        if serial_number:
            cbsd = Message.get_cbsd(serial_number)
            cbsds = [cbsd] if cbsd else []
        else:
            cbsds = list(Message.get_cbsds())

        return [
            {
                "cbsd_id": cbsd.cbsd_id or "",
                "grant_id": cbsd.grant_id or "",
                "grant_expire_time": cbsd.grant_expire_time or "",
                "heartbeat_interval": cbsd.heartbeat_interval or 0,
                "meas_report_config": cbsd.meas_report_config or [],
                "channel_type": cbsd.channel_type or "",
            }
            for cbsd in cbsds
        ]

    def get_cbsd_spectrum(self) -> List[Dict[str, Any]]:
        """
        Get spectrum information for all CBSDs.

        :returns: List of dicts containing CBSD spectrum information
        """
        return [
            {
                "serial": cbsd.serial,
                "frequency_range": {
                    "low_frequency": cbsd.low_frequency,
                    "high_frequency": cbsd.high_frequency,
                },
                "max_eirp": cbsd.max_eirp,
                "state": cbsd.cbsd_state.name if cbsd.cbsd_state else "UNKNOWN",
            }
            for cbsd in Message.get_cbsds()
        ]

    def get_cbsd_state_table(self) -> List[List[str]]:
        """
        Get CBSD states formatted as a table.

        :returns: List of lists representing table rows (first row is header)
        """
        states = [s.name for s in CBSDState]
        cbsd_states = [states]  # Header row

        for cbsd in Message.get_cbsds():
            if cbsd.discovered or not cbsd.conn_handle:
                row = [
                    cbsd.serial if cbsd.cbsd_state.name == state else ""
                    for state in states
                ]
                cbsd_states.append(row)

        return cbsd_states

    def set_cbsd_test_mode(self):
        """Set CBSD test mode (stops second CBSD for testing)."""
        self.logger.info("Setting CBSD test mode")
        Message.cbsd_test_mode()

    def configure_sectors(self, sector_map: Dict[str, List[str]]) -> Dict[str, Any]:
        """
        Configure virtual sector numbers.

        :param sector_map: Mapping of sector names to device serials
        :returns: Dict with configuration status
        """
        self.logger.info(f"Configuring sectors: {sector_map}")

        # Validate sector configuration with hardware
        if self.hardware and self.hardware.is_hardware_alive():
            valid_ref_nodes = []

            for device_info in self.hardware.discover_base_stations():
                handle = device_info.device_id
                serial = device_info.serial_number

                # Verify device is a reference node
                device_details = self.hardware.get_device_info(handle)
                if device_details and device_details.extra_info:
                    if device_details.extra_info.get("hops") == 2:
                        valid_ref_nodes.append(serial)

            self.logger.info(f"Valid reference nodes: {valid_ref_nodes}")

        # Update configuration
        self.sectors = sector_map
        self.config_manager.config.sectors = sector_map
        self.config_manager.save()

        return {"configured": True, "sectors": sector_map}

    def stop(self):
        """Stop handler and clean up resources."""
        self.logger.info("Stopping SAS handler")
        Message.stop()

    def save_cbsd_states(self):
        """Persist CBSD information to state file."""
        new_config = []

        for cbsd in Message.get_cbsds():
            try:
                reg_yaml = cbsd.reg_info_yaml

                # Persist operational state
                reg_yaml["connHandle"] = cbsd.conn_handle
                reg_yaml["cbsdId"] = cbsd.cbsd_id
                reg_yaml["cbsdState"] = cbsd.cbsd_state.name
                reg_yaml["grant"] = {
                    "grantId": cbsd.grant_id,
                    "grantExpireTime": cbsd.grant_expire_time,
                    "transmitExpireTime": cbsd.transmit_expire_time,
                    "heartbeatInterval": cbsd.heartbeat_interval,
                    "channelType": cbsd.channel_type,
                    "measReportConfig": cbsd.meas_report_config or [],
                    "lastHeartbeatTime": (
                        cbsd.last_heartbeat_time.replace(microsecond=0)
                        .isoformat()
                        .replace("+00:00", "Z")
                        if cbsd.last_heartbeat_time
                        else None
                    ),
                }
                reg_yaml["spectrum"] = {
                    "low": cbsd.low_frequency,
                    "high": cbsd.high_frequency,
                    "max_eirp": cbsd.max_eirp,
                }
                cbsd.reg_info = reg_yaml

                new_config.append(cbsd.reg_info_yaml)

            except Exception as e:
                self.logger.error(f"Error saving state for CBSD {cbsd.serial}: {e}")
                continue

        self.cbsd_states.set_state(new_config)

    # ==================== Private Helper Methods ====================

    def _configure_hardware(self):
        """Configure hardware with spectrum parameters."""
        if not self.hardware or not self.hardware.is_hardware_alive():
            self.logger.warning("Hardware not available for configuration")
            return

        self.logger.info("Configuring hardware")

        # Configure the first discovered base station.
        device_ids = []
        for device_info in self.hardware.discover_base_stations():
            device_ids.append(device_info.device_id)
            break

        if not device_ids:
            self.logger.warning("No base station devices found")
            return

        device_id = device_ids[0]

        # Configure spectrum grant if not configured
        if not self.hardware.is_configured(device_id, check_hw=True, check_phy=False):
            self.logger.info("Configuring hardware spectrum grant")
            self._apply_spectrum_to_hardware()
            self.hardware.configure_hardware(device_id)

        # Configure PHY if not configured
        if not self.hardware.is_configured(device_id, check_hw=False, check_phy=True):
            self.logger.info("Configuring hardware PHY layer")
            self.hardware.configure_phy_layer(device_id)

        # Enable SAS mode
        self.enable_sas_mode()

    def _apply_spectrum_to_hardware(self):
        """Apply spectrum configuration to hardware."""
        if not self.hardware:
            return

        if not all(
            [
                self._configured_frequency_low,
                self._configured_frequency_high,
                self._configured_max_eirp,
            ]
        ):
            self.logger.warning(
                "Incomplete spectrum configuration, skipping hardware apply"
            )
            return

        grant = SpectrumGrant(
            freq_low_hz=self._configured_frequency_low,
            freq_high_hz=self._configured_frequency_high,
            max_eirp_dbm=self._configured_max_eirp,
        )

        # Apply the grant to the first discovered base station.
        for device_info in self.hardware.discover_base_stations():
            self.logger.info(
                f"Applying spectrum grant to device {device_info.device_id}: "
                f"{grant.freq_low_hz / 1e6:.1f}-{grant.freq_high_hz / 1e6:.1f} MHz"
            )
            self.hardware.apply_spectrum_grant(device_info.device_id, grant)
            break

    def _save_spectrum_config(self):
        """Save spectrum configuration to file."""
        self.config_manager.config.configured_spectrum = SpectrumConfig(
            freq_low=self._configured_frequency_low,
            freq_high=self._configured_frequency_high,
            max_eirp=self._configured_max_eirp,
        )
        self.config_manager.save()
        self.logger.info("Spectrum configuration saved")
