from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from oran_sas.gen import messages_pb2, sas_messages_pb2
from oran_sas.server.config_manager import (
    FrequencyRangeConfig,
    PriorityFrequenciesConfig,
    get_logger,
)
from oran_sas.server.messages import Message
from oran_sas.server.sas_handler import SASHandler
from oran_sas.server.utils import CBSDState


class SASMessageHandler:
    """Message-based handler for SAS Domain Proxy.

    Dispatches incoming SasRequest messages (via RoutingMsg) to the appropriate
    handler method based on SasCommand, and returns a ResponseMsg containing
    a SasResponse.
    """

    def __init__(
        self,
        config: str = "~/sas_config.yaml",
        hw_version: str = "v3",
        sim_config: str | None = None,
        oran_connection=None,
    ):
        self.logger = get_logger(__name__)
        self.oran_connection = oran_connection

        self.handler = SASHandler(
            config_path=config,
            hw_version=hw_version,
            sim_config=sim_config,
            oran_connection=oran_connection,
        )

        self.handler.initialize(is_domainproxy=True)
        self.handler.authenticate()

        self._auto_task = None
        self._shutdown = False

    # ---- Auto loop (unchanged) ----

    async def start_auto_loop(self):
        """Start the automatic CBSD discovery and management loop"""
        if self._auto_task is None:
            self._auto_task = asyncio.create_task(self._run_auto_loop())
            self.logger.info("Started automatic CBSD discovery and management loop")

    async def stop_auto_loop(self):
        """Stop the automatic protocol cycle"""
        self._shutdown = True
        if self._auto_task:
            self._auto_task.cancel()
            try:
                await self._auto_task
            except asyncio.CancelledError:
                pass
            self._auto_task = None

    async def _run_auto_loop(self):
        """Background task for automatic CBSD management"""
        loop = asyncio.get_running_loop()
        while not self._shutdown:
            try:
                await loop.run_in_executor(None, self.handler.run_protocol_cycle)
            except Exception as e:
                self.logger.error(f"Error in auto loop: {e}")
            await asyncio.sleep(self.handler.HEARTBEAT_FREQUENCY)

    # ---- Message dispatch ----

    def handle_message(
        self, routing_msg: messages_pb2.RoutingMsg
    ) -> messages_pb2.ResponseMsg:
        """Dispatch a RoutingMsg to the appropriate command handler.

        Returns a ResponseMsg containing a SasResponse (or ResponseError on failure).
        """
        sas_request = routing_msg.request.sas_request

        try:
            handler_fn = self._COMMAND_HANDLERS.get(sas_request.command)
            if handler_fn is None:
                return messages_pb2.ResponseMsg(
                    sas_response=sas_messages_pb2.SasResponse(
                        request=sas_request,
                        success=False,
                        error_message=f"Unknown SAS command: {sas_request.command}",
                    )
                )
            sas_response = handler_fn(self, sas_request)
        except Exception as e:
            self.logger.error(f"Error handling SAS command {sas_request.command}: {e}")
            sas_response = sas_messages_pb2.SasResponse(
                request=sas_request,
                success=False,
                error_message=str(e),
            )

        return messages_pb2.ResponseMsg(sas_response=sas_response)

    # ---- Monitoring / state queries (0-9) ----

    def _handle_get_cbsd_states(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        states = self.handler.get_cbsd_states()
        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            cbsd_states=sas_messages_pb2.CBSDStatesResponse(
                cbsd_states=[
                    sas_messages_pb2.CBSDState(
                        serial=state["serial"],
                        handle=str(state["handle"])
                        if state["handle"] is not None
                        else "",
                        state=state["state"].name
                        if hasattr(state["state"], "name")
                        else str(state["state"]),
                    )
                    for state in states
                ]
            ),
        )

    def _handle_get_cbsd_state_table(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        table = self.handler.get_cbsd_state_table()
        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            cbsd_state_table=sas_messages_pb2.CBSDStateTableResponse(
                rows=[sas_messages_pb2.StringList(values=row) for row in table]
            ),
        )

    def _handle_get_cbsd_spectrum(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        spectrums = self.handler.get_cbsd_spectrum()
        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            cbsd_spectrum=sas_messages_pb2.CBSDSpectrumResponse(
                cbsd_spectrums=[
                    sas_messages_pb2.CBSDSpectrum(
                        serial=spec["serial"],
                        frequency_range=sas_messages_pb2.FrequencyRange(
                            low_frequency=spec["frequency_range"]["low_frequency"],
                            high_frequency=spec["frequency_range"]["high_frequency"],
                        ),
                        max_eirp=spec["max_eirp"],
                        state=spec["state"].name
                        if hasattr(spec["state"], "name")
                        else str(spec["state"]),
                    )
                    for spec in spectrums
                ]
            ),
        )

    def _handle_list_cbsds(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        result = [(cbsd.serial, cbsd.discovered) for cbsd in Message.get_cbsds()]
        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            list_cbsds=sas_messages_pb2.ListCBSDsResponse(
                cbsds=[
                    sas_messages_pb2.CBSDListItem(serial=serial, discovered=discovered)
                    for serial, discovered in result
                ]
            ),
        )

    def _handle_get_priority_frequencies(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.get_priority_frequencies_params
        if not params.serial_number:
            return sas_messages_pb2.SasResponse(
                request=request,
                success=False,
                error_message="serial_number is required",
                priority_frequencies=sas_messages_pb2.PriorityFrequenciesResponse(),
            )
        serial = params.serial_number
        pf_dict = self.handler.config_manager.config.priority_frequencies
        priority_config = pf_dict.get(serial)

        # Refresh last-known availability so the portal can grey out blocked
        # channels on Load, before the operator selects preferences or starts
        # a transmission. Read-only: no grant, no CBSD state change.
        try:
            self.handler.probe_availability(serial)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(f"availability probe failed for {serial}: {exc}")

        cbsd = Message.get_cbsd(serial)
        available_frequencies = [
            sas_messages_pb2.FrequencyRange(low_frequency=low, high_frequency=high)
            for (low, high) in (cbsd.available_channels if cbsd else [])
        ]

        if priority_config:
            result = sas_messages_pb2.PriorityFrequenciesResponse(
                preferred_frequencies=[
                    sas_messages_pb2.FrequencyRange(
                        low_frequency=fr.low_frequency,
                        high_frequency=fr.high_frequency,
                    )
                    for fr in priority_config.preferred_frequencies
                ],
                mandatory_frequencies=[
                    sas_messages_pb2.FrequencyRange(
                        low_frequency=fr.low_frequency,
                        high_frequency=fr.high_frequency,
                    )
                    for fr in priority_config.mandatory_frequencies
                ],
                blacklisted_frequencies=[
                    sas_messages_pb2.FrequencyRange(
                        low_frequency=fr.low_frequency,
                        high_frequency=fr.high_frequency,
                    )
                    for fr in priority_config.blacklisted_frequencies
                ],
                available_frequencies=available_frequencies,
            )
        else:
            result = sas_messages_pb2.PriorityFrequenciesResponse(
                available_frequencies=available_frequencies,
            )

        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            priority_frequencies=result,
        )

    # ---- Lifecycle actions (10-19) ----

    def _handle_start(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.start_params
        self.handler.initialize(is_domainproxy=params.is_domainproxy)
        return sas_messages_pb2.SasResponse(request=request, success=True)

    def _handle_reset(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        Message.stop()
        self.handler.save_cbsd_states()
        return sas_messages_pb2.SasResponse(request=request, success=True)

    def _handle_authenticate(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        self.handler.authenticate()
        return sas_messages_pb2.SasResponse(request=request, success=True)

    def _handle_register(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.register_params
        result = self.handler.register_cbsds(ues_only=params.ues_only)
        cbsd_states = result.get("cbsd_states", [])
        register_response = sas_messages_pb2.RegisterResponse(
            results=[
                sas_messages_pb2.CBSDRegistrationResult(
                    cbsd_id=state.get("cbsd_id", ""),
                    cbsd_state=state.get("state", ""),
                    serial=state.get("serial", ""),
                )
                for state in cbsd_states
            ]
        )
        errors = result.get("errors", [])
        return sas_messages_pb2.SasResponse(
            request=request,
            success=not errors,
            error_message="; ".join(errors) if errors else "",
            register_result=register_response,
        )

    def _handle_spectrum_inquiry(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.spectrum_inquiry_params
        serial = params.serial_number if params.HasField("serial_number") else None
        cbsd_serials = [serial] if serial else None
        result = self.handler.spectrum_inquiry(
            cbsd_serials=cbsd_serials,
            ues_only=params.ues_only,
            proceed_to_grant=params.proceed_to_grant_request,
        )
        cbsd_states = result.get("cbsd_states", [])

        inquiry_result = sas_messages_pb2.SasSpectrumInquiryResult()
        if cbsd_states:
            assignments = [
                sas_messages_pb2.CBSDSpectrumAssignment(
                    low_frequency=state["low_frequency"],
                    high_frequency=state["high_frequency"],
                    cbsd_state=state.get("state", ""),
                )
                for state in cbsd_states
                if state.get("low_frequency") and state.get("high_frequency")
            ]
            if assignments:
                inquiry_result = sas_messages_pb2.SasSpectrumInquiryResult(
                    assigned_spectrum=sas_messages_pb2.AssignedSpectrumResponse(
                        assignments=assignments
                    )
                )

        errors = result.get("errors", [])
        return sas_messages_pb2.SasResponse(
            request=request,
            success=not errors,
            error_message="; ".join(errors) if errors else "",
            spectrum_inquiry_result=inquiry_result,
        )

    def _handle_grant(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        result = self.handler.request_grants()
        cbsd_states = result.get("cbsd_states", [])
        errors = result.get("errors", [])
        return sas_messages_pb2.SasResponse(
            request=request,
            success=not errors,
            error_message="; ".join(errors) if errors else "",
            grant_result=sas_messages_pb2.SasGrantResult(
                results=[
                    sas_messages_pb2.GrantResult(
                        grant_id=state.get("grant_id", ""),
                        grant_expire_time=state.get("grant_expire_time", ""),
                        heartbeat_interval=state.get("heartbeat_interval", 0),
                        cbsd_state=state.get("state", ""),
                    )
                    for state in cbsd_states
                ]
            ),
        )

    def _handle_heartbeat(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.heartbeat_params
        result = self.handler.send_heartbeats(force=params.force)
        cbsd_states = result.get("cbsd_states", [])
        state_names = [state.get("state", "") for state in cbsd_states]
        errors = result.get("errors", [])
        return sas_messages_pb2.SasResponse(
            request=request,
            success=not errors,
            error_message="; ".join(errors) if errors else "",
            heartbeat_result=sas_messages_pb2.SasHeartbeatResult(
                cbsd_states=state_names
            ),
        )

    def _handle_relinquish(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.relinquish_params
        cbsd_serials = list(params.identifiers) if params.identifiers else None
        all_cbsds = cbsd_serials is None
        result = self.handler.relinquish_grants(
            cbsd_serials=cbsd_serials, all_cbsds=all_cbsds
        )
        cbsd_states = result.get("cbsd_states", [])
        state_names = [state.get("state", "") for state in cbsd_states]
        errors = result.get("errors", [])
        return sas_messages_pb2.SasResponse(
            request=request,
            success=not errors,
            error_message="; ".join(errors) if errors else "",
            relinquish_result=sas_messages_pb2.SasRelinquishResult(
                cbsd_states=state_names
            ),
        )

    def _handle_deregister(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.deregister_params
        cbsd_serials = list(params.identifiers) if params.identifiers else None
        all_cbsds = cbsd_serials is None
        result = self.handler.deregister_cbsds(
            cbsd_serials=cbsd_serials, all_cbsds=all_cbsds
        )
        cbsd_states = result.get("cbsd_states", [])
        state_names = [state.get("state", "") for state in cbsd_states]
        errors = result.get("errors", [])
        return sas_messages_pb2.SasResponse(
            request=request,
            success=not errors,
            error_message="; ".join(errors) if errors else "",
            deregister_result=sas_messages_pb2.SasDeregisterResult(
                cbsd_states=state_names
            ),
        )

    def _handle_get_grant(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.get_grant_params
        serial = params.serial_number if params.HasField("serial_number") else None
        results = self.handler.get_grant(serial)
        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            get_grant=sas_messages_pb2.GetGrantResponse(
                results=[
                    sas_messages_pb2.GetGrantResult(
                        cbsd_id=r.get("cbsd_id", ""),
                        grant_id=r.get("grant_id", ""),
                        grant_expire_time=r.get("grant_expire_time", ""),
                        heartbeat_interval=r.get("heartbeat_interval", 0),
                        meas_report_config=r.get("meas_report_config", []),
                        channel_type=r.get("channel_type", ""),
                    )
                    for r in results
                ]
            ),
        )

    # ---- Configuration commands (20-29) ----

    def _handle_set_cbsd_test_mode(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        self.handler.set_cbsd_test_mode()
        return sas_messages_pb2.SasResponse(request=request, success=True)

    def _handle_set_sectors(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.set_sectors_params
        sector_map = {
            vsn: list(device_list.devices)
            for vsn, device_list in params.sector_map.items()
        }
        self.handler.configure_sectors(sector_map)
        return sas_messages_pb2.SasResponse(request=request, success=True)

    def _handle_set_priority_frequencies(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.set_priority_frequencies_params
        if not params.HasField("serial_number"):
            return sas_messages_pb2.SasResponse(
                request=request,
                success=False,
                error_message="serial_number is required",
            )
        serial = params.serial_number

        preferred = [
            FrequencyRangeConfig(
                low_frequency=fr.low_frequency
                if fr.HasField("low_frequency")
                else None,
                high_frequency=fr.high_frequency
                if fr.HasField("high_frequency")
                else None,
            )
            for fr in params.preferred_frequencies
        ]
        mandatory = [
            FrequencyRangeConfig(
                low_frequency=fr.low_frequency
                if fr.HasField("low_frequency")
                else None,
                high_frequency=fr.high_frequency
                if fr.HasField("high_frequency")
                else None,
            )
            for fr in params.mandatory_frequencies
        ]
        blacklisted = [
            FrequencyRangeConfig(
                low_frequency=fr.low_frequency
                if fr.HasField("low_frequency")
                else None,
                high_frequency=fr.high_frequency
                if fr.HasField("high_frequency")
                else None,
            )
            for fr in params.blacklisted_frequencies
        ]

        pf_dict = self.handler.config_manager.config.priority_frequencies
        if not preferred and not mandatory and not blacklisted:
            pf_dict.pop(serial, None)
        else:
            pf_dict[serial] = PriorityFrequenciesConfig(
                preferred_frequencies=preferred,
                mandatory_frequencies=mandatory,
                blacklisted_frequencies=blacklisted,
            )
        self.handler.config_manager.save()

        response_params = self._build_priority_params_proto(pf_dict.get(serial))
        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            set_priority_frequencies=sas_messages_pb2.SetPriorityFrequenciesResponse(
                priorities=response_params,
                success=True,
                message="Priority frequencies set successfully",
                serial_number=serial,
            ),
        )

    # ---- Registration / CPI workflow (30-39) ----

    def _handle_get_cbsds(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.get_cbsds_params
        cbsds = []
        if params.identifiers:
            for identifier in params.identifiers:
                if cbsd := Message.get_cbsd(identifier):
                    cbsds.append(cbsd)
        else:
            cbsds = list(Message.get_cbsds())

        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            get_cbsds=sas_messages_pb2.GetCBSDsResponse(
                cbsds=[
                    sas_messages_pb2.CBSDDetails(
                        serial_number=cbsd.serial,
                        state=cbsd.cbsd_state.name
                        if hasattr(cbsd.cbsd_state, "name")
                        else str(cbsd.cbsd_state),
                        user_id=cbsd.reg_info.get("userId", ""),
                        fcc_id=cbsd.reg_info.get("fccId", ""),
                        cpi_certified=bool(cbsd.reg_info.get("cpiSignatureData")),
                    )
                    for cbsd in cbsds
                ]
            ),
        )

    def _handle_get_cbsd_registrations(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.get_cbsd_registrations_params
        cbsds = []
        if params.serial_numbers:
            for serial in params.serial_numbers:
                if cbsd := Message.get_cbsd(serial):
                    cbsds.append(cbsd)
        else:
            cbsds = list(Message.get_cbsds())

        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            get_cbsd_registrations=sas_messages_pb2.GetCBSDRegistrationsResponse(
                registrations=[
                    sas_messages_pb2.CBSDRegistrationWithSignedData(
                        registration=self._dict_to_registration(cbsd.reg_info),
                        cpi_signed_data=json.dumps(
                            cbsd.reg_info.get("cpiSignedData", {})
                        ),
                    )
                    for cbsd in cbsds
                ]
            ),
        )

    def _handle_set_cbsd_registrations(
        self, request: sas_messages_pb2.SasRequest
    ) -> sas_messages_pb2.SasResponse:
        params = request.set_cbsd_registrations_params
        for entry in params.registrations:
            reg_dict = self._registration_entry_to_dict(entry)
            cbsd = Message.get_cbsd(reg_dict["cbsdSerialNumber"])
            cbsd.reg_info = reg_dict

        self.handler.save_cbsd_states()

        return sas_messages_pb2.SasResponse(
            request=request,
            success=True,
            set_cbsd_registrations=sas_messages_pb2.SetCBSDRegistrationsResponse(
                success=True,
            ),
        )

    # ---- Command dispatch table ----

    _COMMAND_HANDLERS = {
        # Monitoring (0-9)
        sas_messages_pb2.GET_CBSD_STATES: _handle_get_cbsd_states,
        sas_messages_pb2.GET_CBSD_STATE_TABLE: _handle_get_cbsd_state_table,
        sas_messages_pb2.GET_CBSD_SPECTRUM: _handle_get_cbsd_spectrum,
        sas_messages_pb2.LIST_CBSDS: _handle_list_cbsds,
        sas_messages_pb2.GET_PRIORITY_FREQUENCIES: _handle_get_priority_frequencies,
        # Lifecycle (10-19)
        sas_messages_pb2.START: _handle_start,
        sas_messages_pb2.RESET: _handle_reset,
        sas_messages_pb2.AUTHENTICATE: _handle_authenticate,
        sas_messages_pb2.REGISTER: _handle_register,
        sas_messages_pb2.SPECTRUM_INQUIRY: _handle_spectrum_inquiry,
        sas_messages_pb2.GRANT: _handle_grant,
        sas_messages_pb2.HEARTBEAT: _handle_heartbeat,
        sas_messages_pb2.RELINQUISH: _handle_relinquish,
        sas_messages_pb2.DEREGISTER: _handle_deregister,
        sas_messages_pb2.GET_GRANT: _handle_get_grant,
        # Configuration (20-29)
        sas_messages_pb2.SET_CBSD_TEST_MODE: _handle_set_cbsd_test_mode,
        sas_messages_pb2.SET_SECTORS: _handle_set_sectors,
        sas_messages_pb2.SET_PRIORITY_FREQUENCIES: _handle_set_priority_frequencies,
        # Registration / CPI workflow (30-39)
        sas_messages_pb2.GET_CBSDS: _handle_get_cbsds,
        sas_messages_pb2.GET_CBSD_REGISTRATIONS: _handle_get_cbsd_registrations,
        sas_messages_pb2.SET_CBSD_REGISTRATIONS: _handle_set_cbsd_registrations,
    }

    # ---- Enum lookup tables for proto <-> SAS-protocol dict conversion ----

    _RADIO_TECH_TO_STR = {
        sas_messages_pb2.RADIO_TECHNOLOGY_E_UTRA: "E_UTRA",
        sas_messages_pb2.RADIO_TECHNOLOGY_FAROS: "FAROS",
        sas_messages_pb2.RADIO_TECHNOLOGY_NR: "NR",
    }
    _RADIO_TECH_FROM_STR = {v: k for k, v in _RADIO_TECH_TO_STR.items()}

    _CBSD_CATEGORY_TO_STR = {
        sas_messages_pb2.CBSD_CATEGORY_A: "A",
        sas_messages_pb2.CBSD_CATEGORY_B: "B",
    }
    _CBSD_CATEGORY_FROM_STR = {v: k for k, v in _CBSD_CATEGORY_TO_STR.items()}

    _HEIGHT_TYPE_TO_STR = {
        sas_messages_pb2.HEIGHT_TYPE_AGL: "AGL",
        sas_messages_pb2.HEIGHT_TYPE_AMSL: "AMSL",
    }
    _HEIGHT_TYPE_FROM_STR = {v: k for k, v in _HEIGHT_TYPE_TO_STR.items()}

    _MEAS_CAP_TO_STR = {
        sas_messages_pb2.MEAS_CAPABILITY_RECEIVED_POWER_WITHOUT_GRANT: "RECEIVED_POWER_WITHOUT_GRANT",
        sas_messages_pb2.MEAS_CAPABILITY_RECEIVED_POWER_WITH_GRANT: "RECEIVED_POWER_WITH_GRANT",
    }
    _MEAS_CAP_FROM_STR = {v: k for k, v in _MEAS_CAP_TO_STR.items()}

    _GROUP_TYPE_TO_STR = {
        sas_messages_pb2.GROUP_TYPE_INTERFERENCE_COORDINATION: "INTERFERENCE_COORDINATION",
    }
    _GROUP_TYPE_FROM_STR = {v: k for k, v in _GROUP_TYPE_TO_STR.items()}

    # ---- Proto <-> dict conversion helpers ----

    @classmethod
    def _registration_entry_to_dict(
        cls, entry: sas_messages_pb2.CBSDRegistrationEntry
    ) -> dict[str, Any]:
        """Convert typed CBSDRegistrationEntry to SAS-protocol dict (camelCase keys)."""
        reg = entry.registration
        result: dict[str, Any] = {
            "cbsdSerialNumber": reg.cbsd_serial_number,
            "userId": reg.user_id,
            "fccId": reg.fcc_id,
            "callSign": reg.call_sign,
        }
        if reg.HasField("air_interface"):
            result["airInterface"] = {
                "radioTechnology": cls._RADIO_TECH_TO_STR.get(
                    reg.air_interface.radio_technology, ""
                )
            }
        if reg.cbsd_category != sas_messages_pb2.CBSD_CATEGORY_UNSPECIFIED:
            result["cbsdCategory"] = cls._CBSD_CATEGORY_TO_STR.get(
                reg.cbsd_category, ""
            )
        if reg.meas_capability:
            result["measCapability"] = [
                cls._MEAS_CAP_TO_STR.get(mc, "") for mc in reg.meas_capability
            ]
        if reg.HasField("installation_param"):
            ip = reg.installation_param
            result["installationParam"] = {
                "latitude": ip.latitude,
                "longitude": ip.longitude,
                "height": ip.height,
                "heightType": cls._HEIGHT_TYPE_TO_STR.get(ip.height_type, ""),
                "indoorDeployment": ip.indoor_deployment,
                "antennaAzimuth": ip.antenna_azimuth,
                "antennaDowntilt": ip.antenna_downtilt,
                "antennaBeamwidth": ip.antenna_beamwidth,
                "antennaGain": ip.antenna_gain,
            }
        if reg.grouping_param:
            result["groupingParam"] = [
                {
                    "groupId": gp.group_id,
                    "groupType": cls._GROUP_TYPE_TO_STR.get(gp.group_type, ""),
                }
                for gp in reg.grouping_param
            ]
        if entry.cpi_signature_data:
            # SAS API expects three separate fields per WinnForum spec
            # JWT format: header.payload.signature
            jwt_parts = entry.cpi_signature_data.split(".")
            if len(jwt_parts) == 3:
                result["cpiSignatureData"] = {
                    "protectedHeader": jwt_parts[0],
                    "encodedCpiSignedData": jwt_parts[1],
                    "digitalSignature": jwt_parts[2],
                }
            else:
                result["cpiSignatureData"] = {
                    "encodedCpiSignedData": entry.cpi_signature_data
                }
        return result

    @classmethod
    def _dict_to_registration(
        cls, d: dict[str, Any]
    ) -> sas_messages_pb2.CBSDRegistration:
        """Convert SAS-protocol dict (camelCase) to typed CBSDRegistration."""
        kwargs: dict[str, Any] = {
            "cbsd_serial_number": d.get("cbsdSerialNumber", ""),
            "user_id": d.get("userId", ""),
            "fcc_id": d.get("fccId", ""),
            "call_sign": d.get("callSign", ""),
        }
        if ai := d.get("airInterface"):
            kwargs["air_interface"] = sas_messages_pb2.AirInterface(
                radio_technology=cls._RADIO_TECH_FROM_STR.get(
                    ai.get("radioTechnology", ""),
                    sas_messages_pb2.RADIO_TECHNOLOGY_UNSPECIFIED,
                )
            )
        if cat := d.get("cbsdCategory"):
            kwargs["cbsd_category"] = cls._CBSD_CATEGORY_FROM_STR.get(
                cat, sas_messages_pb2.CBSD_CATEGORY_UNSPECIFIED
            )
        if mc_list := d.get("measCapability"):
            kwargs["meas_capability"] = [
                cls._MEAS_CAP_FROM_STR.get(
                    mc, sas_messages_pb2.MEAS_CAPABILITY_UNSPECIFIED
                )
                for mc in mc_list
            ]
        if ip := d.get("installationParam"):
            kwargs["installation_param"] = sas_messages_pb2.InstallationParam(
                latitude=ip.get("latitude", 0.0),
                longitude=ip.get("longitude", 0.0),
                height=ip.get("height", 0.0),
                height_type=cls._HEIGHT_TYPE_FROM_STR.get(
                    ip.get("heightType", ""), sas_messages_pb2.HEIGHT_TYPE_UNSPECIFIED
                ),
                indoor_deployment=ip.get("indoorDeployment", False),
                antenna_azimuth=ip.get("antennaAzimuth", 0.0),
                antenna_downtilt=ip.get("antennaDowntilt", 0.0),
                antenna_beamwidth=ip.get("antennaBeamwidth", 0.0),
                antenna_gain=ip.get("antennaGain", 0.0),
            )
        if gp_list := d.get("groupingParam"):
            kwargs["grouping_param"] = [
                sas_messages_pb2.GroupingParam(
                    group_id=gp.get("groupId", ""),
                    group_type=cls._GROUP_TYPE_FROM_STR.get(
                        gp.get("groupType", ""), sas_messages_pb2.GROUP_TYPE_UNSPECIFIED
                    ),
                )
                for gp in gp_list
            ]
        return sas_messages_pb2.CBSDRegistration(**kwargs)

    @staticmethod
    def _build_priority_params_proto(
        config: PriorityFrequenciesConfig | None,
    ) -> sas_messages_pb2.SasSetPriorityFrequenciesParams:
        """Convert PriorityFrequenciesConfig to proto SasSetPriorityFrequenciesParams."""
        if config is None:
            return sas_messages_pb2.SasSetPriorityFrequenciesParams()
        return sas_messages_pb2.SasSetPriorityFrequenciesParams(
            preferred_frequencies=[
                sas_messages_pb2.FrequencyRange(
                    low_frequency=fr.low_frequency,
                    high_frequency=fr.high_frequency,
                )
                for fr in config.preferred_frequencies
            ],
            mandatory_frequencies=[
                sas_messages_pb2.FrequencyRange(
                    low_frequency=fr.low_frequency,
                    high_frequency=fr.high_frequency,
                )
                for fr in config.mandatory_frequencies
            ],
            blacklisted_frequencies=[
                sas_messages_pb2.FrequencyRange(
                    low_frequency=fr.low_frequency,
                    high_frequency=fr.high_frequency,
                )
                for fr in config.blacklisted_frequencies
            ],
        )
