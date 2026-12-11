import sys
from unittest.mock import Mock

import pytest

from oran_sas.scripts import sign_cbsds
from oran_sas.server.messages import CBSDState, Registration


def test_signing_requires_fcc_id(monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "argv", ["sas-sign-cbsds", "--multi-reg", "--user-id", "test"]
    )
    with pytest.raises(SystemExit) as error:
        sign_cbsds.main()
    assert error.value.code == 2
    assert "--fcc-id" in capsys.readouterr().err


def test_registration_requires_device_fcc_id():
    device = Mock(cbsd_state=CBSDState.CBSD_STATE_SIGNED)
    device.reg_info = {"cbsdSerialNumber": "radio-1", "userId": "test"}
    request = Mock()

    assert Registration.process(request, device) is None
    device.reg_info["fccId"] = "TEST-FCC-ID"
    assert Registration.process(request, device) == device.reg_info
