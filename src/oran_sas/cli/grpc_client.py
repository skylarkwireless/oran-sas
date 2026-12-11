from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import grpc
import yaml

from oran_sas.gen import messages_pb2, sas_messages_pb2, tower_agent_pb2_grpc

DEFAULT_SAS_PORT = 50053


class GrpcSASClient:
    """Client for SAS Manager using message-based routing over RoutingService.

    Sends SasRequest messages wrapped in RoutingMsg through the bidirectional
    RoutingService.OpenConnection stream.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = DEFAULT_SAS_PORT,
        config_path: Path | str = Path.home() / "sas_config.yaml",
        insecure: bool = True,
    ):
        self.host = host
        self.port = port

        if insecure:
            self.channel = grpc.insecure_channel(f"{host}:{port}")
        else:
            credentials = self._load_client_credentials(config_path)
            self.channel = grpc.secure_channel(f"{host}:{port}", credentials)

        self.stub = tower_agent_pb2_grpc.RoutingServiceStub(self.channel)

    @staticmethod
    def _load_client_credentials(config_path: Path | str) -> grpc.ChannelCredentials:
        """Load mTLS credentials from config file and certificate paths."""
        config_path_obj = Path(config_path).expanduser()
        with config_path_obj.open() as f:
            config = yaml.safe_load(f)

        certs = config.get("certificates", {})

        default_cert_paths = [
            Path("/etc/ssl/certs/client-chain.pem"),
            Path.home() / "certs" / "client-chain.pem",
        ]
        default_key_paths = [
            Path("/etc/ssl/private/client.key"),
            Path.home() / "certs" / "client.key",
        ]

        if cert_path_str := certs.get("client_cert"):
            client_cert_path = Path(cert_path_str).expanduser()
        else:
            client_cert_path = next(
                (p for p in default_cert_paths if p.exists()), default_cert_paths[1]
            )

        if key_path_str := certs.get("client_key"):
            client_key_path = Path(key_path_str).expanduser()
        else:
            client_key_path = next(
                (p for p in default_key_paths if p.exists()), default_key_paths[1]
            )

        client_cert = client_cert_path.read_bytes()
        client_key = client_key_path.read_bytes()

        # Existing shared bundles also contain the CA trusted by the CLI.
        grpc_ca = certs.get("grpc_ca")
        trusted_ca = Path(grpc_ca).expanduser().read_bytes() if grpc_ca else client_cert
        return grpc.ssl_channel_credentials(
            root_certificates=trusted_ca,
            certificate_chain=client_cert,
            private_key=client_key,
        )

    def close(self):
        """Close the gRPC channel."""
        self.channel.close()

    # ---- Transport layer ----

    def _send_sas_request(
        self, sas_request: sas_messages_pb2.SasRequest, *, timeout: float | None = None
    ) -> sas_messages_pb2.SasResponse:
        """Send a SasRequest through the RoutingService stream and return the SasResponse."""
        msg_id = str(uuid.uuid4())

        requests = [
            messages_pb2.ConnectionCommMsg(
                message_id="open",
                open_connection=messages_pb2.OpenConnection(),
            ),
            messages_pb2.ConnectionCommMsg(
                message_id=msg_id,
                routing_message=messages_pb2.RoutingMsg(
                    to=["sasdp"],
                    sender=["cli"],
                    message_id=msg_id,
                    request=messages_pb2.RequestMsg(sas_request=sas_request),
                ),
            ),
            messages_pb2.ConnectionCommMsg(
                message_id="close",
                close_connection=messages_pb2.CloseConnection(),
            ),
        ]

        responses = self.stub.OpenConnection(iter(requests), timeout=timeout)
        for response in responses:
            if response.WhichOneof("content") == "routing_message":
                routing = response.routing_message
                if routing.WhichOneof("payload") == "response":
                    resp = routing.response
                    content_type = resp.WhichOneof("content")
                    if content_type == "sas_response":
                        return resp.sas_response
                    elif content_type == "response_error":
                        raise RuntimeError(
                            f"Server error: {resp.response_error.error_message}"
                        )

        raise RuntimeError("No response received from server")

    def _make_request(
        self, command: int, *, timeout: float | None = None, **kwargs
    ) -> sas_messages_pb2.SasResponse:
        """Build a SasRequest with the given command and optional params, then send it."""
        return self._send_sas_request(
            sas_messages_pb2.SasRequest(command=command, **kwargs), timeout=timeout
        )

    # ---- Monitoring / state queries ----

    def get_cbsd_states(self, *, timeout: float | None = None) -> list[dict[str, Any]]:
        """Get CBSD operational states."""
        resp = self._make_request(sas_messages_pb2.GET_CBSD_STATES, timeout=timeout)
        if not resp.success or not resp.HasField("cbsd_states"):
            raise RuntimeError(resp.error_message or "No CBSD states returned")
        return [
            {"serial": s.serial, "handle": s.handle, "state": s.state}
            for s in resp.cbsd_states.cbsd_states
        ]

    def get_cbsd_state_table(self) -> list[list[str]]:
        """Get CBSD state information as table rows."""
        resp = self._make_request(sas_messages_pb2.GET_CBSD_STATE_TABLE)
        return [list(row.values) for row in resp.cbsd_state_table.rows]

    def get_cbsd_spectrum(self) -> list[dict[str, Any]]:
        """Get CBSD spectrum assignments."""
        resp = self._make_request(sas_messages_pb2.GET_CBSD_SPECTRUM)
        return [
            {
                "serial": s.serial,
                "frequency_range": {
                    "low_frequency": s.frequency_range.low_frequency,
                    "high_frequency": s.frequency_range.high_frequency,
                },
                "max_eirp": s.max_eirp,
                "state": s.state,
            }
            for s in resp.cbsd_spectrum.cbsd_spectrums
        ]

    def list_cbsds(self) -> list[tuple[str, bool]]:
        """List all CBSDs with discovery status."""
        resp = self._make_request(sas_messages_pb2.LIST_CBSDS)
        return [(cbsd.serial, cbsd.discovered) for cbsd in resp.list_cbsds.cbsds]

    def get_priority_frequencies(
        self, serial_number: str | None = None
    ) -> dict[str, list[dict[str, float | None]]] | None:
        """Get priority frequency ranges configuration."""
        resp = self._make_request(
            sas_messages_pb2.GET_PRIORITY_FREQUENCIES,
            get_priority_frequencies_params=sas_messages_pb2.SasGetPriorityFrequenciesParams(
                serial_number=serial_number or ""
            ),
        )
        pf = resp.priority_frequencies
        if (
            pf.preferred_frequencies
            or pf.mandatory_frequencies
            or pf.blacklisted_frequencies
        ):
            result = {
                "preferred_frequencies": [
                    {
                        "low_frequency": fr.low_frequency,
                        "high_frequency": fr.high_frequency,
                    }
                    for fr in pf.preferred_frequencies
                ],
                "mandatory_frequencies": [
                    {
                        "low_frequency": fr.low_frequency,
                        "high_frequency": fr.high_frequency,
                    }
                    for fr in pf.mandatory_frequencies
                ],
                "blacklisted_frequencies": [
                    {
                        "low_frequency": fr.low_frequency,
                        "high_frequency": fr.high_frequency,
                    }
                    for fr in pf.blacklisted_frequencies
                ],
            }
            return result
        return None

    # ---- Lifecycle actions ----

    def start(self, is_domainproxy: bool = True):
        """Start SAS Manager operations."""
        self._make_request(
            sas_messages_pb2.START,
            start_params=sas_messages_pb2.SasStartParams(is_domainproxy=is_domainproxy),
        )

    def reset(self):
        """Reset SAS Manager state."""
        self._make_request(sas_messages_pb2.RESET)

    def authenticate(self):
        """Authenticate with upstream SAS provider."""
        self._make_request(sas_messages_pb2.AUTHENTICATE)

    def set_cbsd_test_mode(self):
        """Set CBSD to test mode."""
        self._make_request(sas_messages_pb2.SET_CBSD_TEST_MODE)

    def register(self, ues_only: bool = False) -> list[tuple[str, str, str]]:
        """Register CBSDs with SAS."""
        resp = self._make_request(
            sas_messages_pb2.REGISTER,
            register_params=sas_messages_pb2.SasRegisterParams(ues_only=ues_only),
        )
        return [
            (r.serial, r.cbsd_id, r.cbsd_state) for r in resp.register_result.results
        ]

    def spectrum_inquiry(
        self,
        proceed_to_grant_request: bool = True,
        ues_only: bool = False,
        serial_number: str | None = None,
    ):
        """Perform spectrum inquiry with SAS."""
        params = sas_messages_pb2.SasSpectrumInquiryParams(
            proceed_to_grant_request=proceed_to_grant_request, ues_only=ues_only
        )
        if serial_number is not None:
            params.serial_number = serial_number
        resp = self._make_request(
            sas_messages_pb2.SPECTRUM_INQUIRY,
            spectrum_inquiry_params=params,
        )
        si = resp.spectrum_inquiry_result
        if si.HasField("available_spectrum"):
            return [
                {"lowFrequency": r.low_frequency, "highFrequency": r.high_frequency}
                for r in si.available_spectrum.frequency_ranges
            ]
        elif si.HasField("assigned_spectrum"):
            return [
                (a.low_frequency, a.high_frequency, a.cbsd_state)
                for a in si.assigned_spectrum.assignments
            ]
        return None

    def grant(self) -> list[tuple[str, str, int, str]]:
        """Request spectrum grants from SAS."""
        resp = self._make_request(sas_messages_pb2.GRANT)
        return [
            (r.grant_id, r.grant_expire_time, r.heartbeat_interval, r.cbsd_state)
            for r in resp.grant_result.results
        ]

    def get_grant(self, serial_number: str | None = None) -> list[dict[str, Any]]:
        """Get current grant details for CBSDs."""
        params = sas_messages_pb2.SasGetGrantParams()
        if serial_number is not None:
            params.serial_number = serial_number
        resp = self._make_request(
            sas_messages_pb2.GET_GRANT,
            get_grant_params=params,
        )
        return [
            {
                "cbsd_id": r.cbsd_id,
                "grant_id": r.grant_id,
                "grant_expire_time": r.grant_expire_time,
                "heartbeat_interval": r.heartbeat_interval,
                "meas_report_config": list(r.meas_report_config),
                "channel_type": r.channel_type,
            }
            for r in resp.get_grant.results
        ]

    def heartbeat(self, force: bool = False) -> list[str]:
        """Send heartbeat messages to SAS."""
        resp = self._make_request(
            sas_messages_pb2.HEARTBEAT,
            heartbeat_params=sas_messages_pb2.SasHeartbeatParams(force=force),
        )
        return list(resp.heartbeat_result.cbsd_states)

    def relinquish(self, *identifiers: str) -> list[str]:
        """Relinquish spectrum grants for specified CBSDs."""
        resp = self._make_request(
            sas_messages_pb2.RELINQUISH,
            relinquish_params=sas_messages_pb2.SasRelinquishParams(
                identifiers=list(identifiers)
            ),
        )
        return list(resp.relinquish_result.cbsd_states)

    def deregister(self, *identifiers: str) -> list[str]:
        """Deregister CBSDs from SAS."""
        resp = self._make_request(
            sas_messages_pb2.DEREGISTER,
            deregister_params=sas_messages_pb2.SasDeregisterParams(
                identifiers=list(identifiers)
            ),
        )
        return list(resp.deregister_result.cbsd_states)

    # ---- Configuration ----

    def set_sectors(self, sector_map: dict[str, list[str]]):
        """Set sector mapping for CBSDs."""
        self._make_request(
            sas_messages_pb2.SET_SECTORS,
            set_sectors_params=sas_messages_pb2.SasSetSectorsParams(
                sector_map={
                    vsn: sas_messages_pb2.DeviceList(devices=devices)
                    for vsn, devices in sector_map.items()
                }
            ),
        )

    def set_priority_frequencies(
        self,
        preferred_frequencies: list[dict[str, float | None]] | None = None,
        mandatory_frequencies: list[dict[str, float | None]] | None = None,
        blacklisted_frequencies: list[dict[str, float | None]] | None = None,
        serial_number: str | None = None,
    ) -> dict[str, Any]:
        """Set priority frequency ranges (preferred, mandatory, and blacklisted)."""
        preferred_protos = [
            sas_messages_pb2.FrequencyRange(
                low_frequency=fr.get("low_frequency"),
                high_frequency=fr.get("high_frequency"),
            )
            for fr in (preferred_frequencies or [])
        ]
        mandatory_protos = [
            sas_messages_pb2.FrequencyRange(
                low_frequency=fr.get("low_frequency"),
                high_frequency=fr.get("high_frequency"),
            )
            for fr in (mandatory_frequencies or [])
        ]
        blacklisted_protos = [
            sas_messages_pb2.FrequencyRange(
                low_frequency=fr.get("low_frequency"),
                high_frequency=fr.get("high_frequency"),
            )
            for fr in (blacklisted_frequencies or [])
        ]

        params = sas_messages_pb2.SasSetPriorityFrequenciesParams(
            preferred_frequencies=preferred_protos,
            mandatory_frequencies=mandatory_protos,
            blacklisted_frequencies=blacklisted_protos,
        )
        if serial_number is not None:
            params.serial_number = serial_number

        resp = self._make_request(
            sas_messages_pb2.SET_PRIORITY_FREQUENCIES,
            set_priority_frequencies_params=params,
        )

        spf = resp.set_priority_frequencies
        return {
            "priorities": self._priority_params_to_dict(spf.priorities),
            "success": spf.success,
            "message": spf.message,
            "serial_number": spf.serial_number
            if spf.HasField("serial_number")
            else None,
        }

    # ---- Registration / CPI workflow ----

    def get_cbsds(self, *identifiers: str) -> list[dict[str, Any]]:
        """Get CBSD device information by identifiers."""
        resp = self._make_request(
            sas_messages_pb2.GET_CBSDS,
            get_cbsds_params=sas_messages_pb2.SasGetCBSDsParams(
                identifiers=list(identifiers)
            ),
        )
        return [
            {
                "serial_number": cbsd.serial_number,
                "state": cbsd.state,
                "user_id": cbsd.user_id,
                "fcc_id": cbsd.fcc_id,
                "cpi_certified": cbsd.cpi_certified,
            }
            for cbsd in resp.get_cbsds.cbsds
        ]

    def get_cbsd_registrations(self, *identifiers: str) -> list[dict[str, Any]]:
        """Get CBSD registration information by identifiers."""
        resp = self._make_request(
            sas_messages_pb2.GET_CBSD_REGISTRATIONS,
            get_cbsd_registrations_params=sas_messages_pb2.SasGetCBSDRegistrationsParams(
                serial_numbers=list(identifiers)
            ),
        )
        results = []
        for reg in resp.get_cbsd_registrations.registrations:
            d = self._registration_to_dict(reg.registration)
            if reg.cpi_signed_data:
                d["cpiSignedData"] = json.loads(reg.cpi_signed_data)
            results.append(d)
        return results

    def set_cbsd_registrations(
        self,
        reg_infos: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Set CBSD registrations via single call."""
        entries = []
        for r in reg_infos:
            entry = sas_messages_pb2.CBSDRegistrationEntry(
                registration=self._dict_to_registration(r),
            )
            if sig := r.get("cpiSignatureData"):
                if isinstance(sig, dict) and all(
                    k in sig
                    for k in (
                        "protectedHeader",
                        "encodedCpiSignedData",
                        "digitalSignature",
                    )
                ):
                    entry.cpi_signature_data = f"{sig['protectedHeader']}.{sig['encodedCpiSignedData']}.{sig['digitalSignature']}"
                else:
                    entry.cpi_signature_data = json.dumps(sig)
            entries.append(entry)

        resp = self._make_request(
            sas_messages_pb2.SET_CBSD_REGISTRATIONS,
            set_cbsd_registrations_params=sas_messages_pb2.SetCBSDRegistrationsRequest(
                registrations=entries,
            ),
        )

        results = []
        for entry in resp.set_cbsd_registrations.registrations:
            d = self._registration_to_dict(entry.registration)
            if entry.cpi_signature_data:
                d["cpiSignatureData"] = json.loads(entry.cpi_signature_data)
            results.append(d)
        return results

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

    @classmethod
    def _registration_to_dict(
        cls, reg: sas_messages_pb2.CBSDRegistration
    ) -> dict[str, Any]:
        """Convert typed CBSDRegistration to SAS-protocol dict (camelCase keys)."""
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
    def _priority_params_to_dict(params) -> dict[str, Any]:
        """Convert proto SasSetPriorityFrequenciesParams to dict."""
        return {
            "preferred_frequencies": [
                {"low_frequency": fr.low_frequency, "high_frequency": fr.high_frequency}
                for fr in params.preferred_frequencies
            ],
            "mandatory_frequencies": [
                {"low_frequency": fr.low_frequency, "high_frequency": fr.high_frequency}
                for fr in params.mandatory_frequencies
            ],
            "blacklisted_frequencies": [
                {"low_frequency": fr.low_frequency, "high_frequency": fr.high_frequency}
                for fr in params.blacklisted_frequencies
            ],
        }
