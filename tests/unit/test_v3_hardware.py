"""Adapter contract tests; no SAS service or physical radios required."""

import asyncio
from threading import Thread
from types import SimpleNamespace

import pytest

from oran_sas.gen import oran_messages_pb2 as oran
from oran_sas.server.hardware import SpectrumGrant, V3Hardware


@pytest.fixture
def adapter():
    loop = asyncio.new_event_loop()
    thread = Thread(target=loop.run_forever)
    thread.start()
    status = oran.GnbConfigStatus(
        cells=[
            oran.GnbCellTopology(
                cell_index=1, oru_mac="aa:bb:cc:dd:ee:01", active=True
            ),
            oran.GnbCellTopology(
                cell_index=3, oru_mac="aa:bb:cc:dd:ee:03", active=True
            ),
        ],
        cell_carriers=[
            oran.GnbCellCarrier(
                cell_index=1, frequency=3600, channel_bw="20MHZ", nr_freq_band="n48"
            ),
            oran.GnbCellCarrier(
                cell_index=3, frequency=3650, channel_bw="40MHZ", nr_freq_band="n48"
            ),
        ],
        sonic_configured_orus=["RU-3"],
    )
    calls = []
    overrides = {}

    async def send(request):
        calls.append(request)
        if request.command in overrides:
            return overrides[request.command]
        if request.command == oran.GET_TRANSPORT_CONFIG:
            return oran.OranResponse(
                success=True,
                transport_config=oran.TransportConfigResponse(
                    oru_mac="AA-BB-CC-DD-EE-03"
                ),
            )
        if request.command == oran.GET_GNB_CONFIG:
            return oran.OranResponse(success=True, gnb_config_status=status)
        if request.command == oran.SET_GNB_CONFIG:
            return oran.OranResponse(
                success=True,
                gnb_config_result=oran.GnbConfigResponse(
                    services_restarted=True, configured_orus=["RU-3"]
                ),
            )
        if request.command == oran.SET_RADIO_CONFIG:
            return oran.OranResponse(
                success=True,
                radio_config_result=oran.RadioConfigResponse(activate_set=True),
            )
        raise AssertionError(request)

    hardware = V3Hardware(SimpleNamespace(_loop=loop, send_request=send))
    yield hardware, status, calls, overrides
    loop.call_soon_threadsafe(loop.stop)
    thread.join()
    loop.close()


def test_grant_uses_per_cell_gnb_configuration(adapter):
    hardware, status, calls, _ = adapter
    before = status.SerializeToString()
    assert hardware.apply_spectrum_grant(
        "RU-3", SpectrumGrant(3640000000, 3660000000, 37)
    )
    request = calls[-1]
    assert request.command == oran.SET_GNB_CONFIG
    assert request.WhichOneof("config") == "gnb_config"
    config = request.gnb_config
    assert list(config.cells) == [1, 3]
    assert config.restart_services
    assert len(config.cell_carriers) == 1
    assert config.cell_carriers[0] == oran.GnbCellCarrier(
        cell_index=3, frequency=3650, channel_bw="20MHZ", nr_freq_band="n48"
    )
    assert {field.name for field, _ in config.ListFields()} == {
        "cells",
        "cell_carriers",
        "restart_services",
    }
    assert status.SerializeToString() == before


def test_frequency_only_and_readback(adapter):
    hardware, _, calls, _ = adapter
    assert hardware.get_center_frequency("RU-3") == 3650000000
    assert hardware.set_center_frequency("RU-3", 3660000000)
    carrier = calls[-1].gnb_config.cell_carriers[0]
    assert carrier.frequency == 3660
    assert not carrier.HasField("channel_bw")
    assert not carrier.HasField("nr_freq_band")


@pytest.mark.parametrize("active", [True, False])
def test_rf_is_activate_only_without_get(adapter, active):
    hardware, _, calls, _ = adapter
    method = hardware.enable_transmission if active else hardware.disable_transmission
    assert method("RU-3")
    assert len(calls) == 1
    assert calls[0].command == oran.SET_RADIO_CONFIG
    assert calls[0].radio_config.HasField("activate")
    assert calls[0].radio_config.activate is active
    assert len(calls[0].radio_config.ListFields()) == 1


@pytest.mark.parametrize(
    "problem", ["missing", "ambiguous", "excluded", "unknown_selection", "baseline"]
)
def test_invalid_topology_or_baseline_never_writes(adapter, problem):
    hardware, status, calls, _ = adapter
    if problem == "missing":
        status.cells[1].oru_mac = "aa:bb:cc:dd:ee:04"
    elif problem == "ambiguous":
        status.cells[0].oru_mac = status.cells[1].oru_mac
    elif problem == "excluded":
        status.cells[1].active = False
    elif problem == "unknown_selection":
        status.cells[0].ClearField("active")
    else:
        status.missing_required.append("CU_NGC_LOCAL_IP")
    assert not hardware.set_center_frequency("RU-3", 3660000000)
    assert all(r.command != oran.SET_GNB_CONFIG for r in calls)


@pytest.mark.parametrize(
    "response",
    [
        oran.OranResponse(success=False, error_message="failed"),
        oran.OranResponse(success=True),
        oran.OranResponse(
            success=True,
            gnb_config_result=oran.GnbConfigResponse(
                services_restarted=False, configured_orus=["RU-3"]
            ),
        ),
        oran.OranResponse(
            success=True,
            gnb_config_result=oran.GnbConfigResponse(
                services_restarted=True, configured_orus=["RU-1"]
            ),
        ),
    ],
)
def test_configuration_failure(adapter, response):
    hardware, _, _, overrides = adapter
    overrides[oran.SET_GNB_CONFIG] = response
    assert not hardware.set_center_frequency("RU-3", 3660000000)


def test_read_failure_is_not_default_data(adapter):
    hardware, _, _, overrides = adapter
    overrides[oran.GET_GNB_CONFIG] = oran.OranResponse(
        success=False, error_message="unavailable"
    )
    assert hardware.get_center_frequency("RU-3") is None
    assert not hardware.is_configured("RU-3")


def test_configuration_evidence(adapter):
    hardware, status, _, _ = adapter
    assert hardware.is_configured("RU-3")
    status.ClearField("sonic_configured_orus")
    assert not hardware.is_configured("RU-3")


@pytest.mark.parametrize(
    "method", ["enable_transmission_multi", "disable_transmission_multi"]
)
def test_multi_attempts_all_and_reports_failure(adapter, monkeypatch, method):
    hardware, _, _, _ = adapter
    calls = []

    def operation(serial):
        calls.append(serial)
        return serial != "bad"

    monkeypatch.setattr(hardware, method.removesuffix("_multi"), operation)
    assert not getattr(hardware, method)(["bad", "good"])
    assert calls == ["bad", "good"]


def test_rf_result_must_confirm_application(adapter):
    hardware, _, _, overrides = adapter
    overrides[oran.SET_RADIO_CONFIG] = oran.OranResponse(
        success=True, radio_config_result=oran.RadioConfigResponse(activate_set=False)
    )
    assert not hardware.disable_transmission("RU-3")


def test_current_gnb_wire_tags():
    fields = oran.GnbConfigRequest.DESCRIPTOR.fields_by_name
    assert fields["restart_services"].number == 10
    assert fields["cells"].number == 21
    assert fields["cell_carriers"].number == 22


def test_sync_bridge_uses_shared_limit_and_cancels_timeout(adapter, monkeypatch):
    from oran_sas.server.oran_agent_connection import REQUEST_TIMEOUT_SECONDS

    hardware, _, _, _ = adapter

    class Pending:
        cancelled = False

        def result(self, timeout):
            assert timeout == REQUEST_TIMEOUT_SECONDS == 1800
            raise TimeoutError("configuration timed out")

        def cancel(self):
            self.cancelled = True

    pending = Pending()

    def schedule(coroutine, loop):
        coroutine.close()
        return pending

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", schedule)
    with pytest.raises(TimeoutError):
        hardware._send(oran.OranRequest(command=oran.GET_GNB_CONFIG))
    assert pending.cancelled
