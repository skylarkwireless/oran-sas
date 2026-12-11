import json
import sys
from pathlib import Path
from unittest.mock import Mock

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from oran_sas.scripts import sign_cbsds

SITE = Path(__file__).resolve().parents[2] / "docs/testing/dreg2-installation.json"
COMMAND = ["sas-sign-cbsds", "--fcc-id", "TEST-FCC-ID", "--user-id", "test"]


@pytest.mark.parametrize("multi_reg", [False, True])
def test_registrations_use_installation_file(tmp_path, monkeypatch, multi_reg):
    # Use two devices to check the submitted installation for the entire batch.
    client = Mock()
    client.get_cbsds.return_value = [{"serial_number": s} for s in ["one", "two"]]
    monkeypatch.setattr(sign_cbsds, "GrpcSASClient", Mock(return_value=client))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "cpi.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    argv = COMMAND + ["--installation-file", str(SITE), "--key", str(key_path)]
    argv += (
        ["--multi-reg"] if multi_reg else ["--cpi-id", "cpi", "--cpi-name", "Installer"]
    )
    monkeypatch.setattr(sys, "argv", argv)
    sign_cbsds.main()

    # Verify the signed payload against the public key and each submitted serial.
    (rows,) = client.set_cbsd_registrations.call_args.args
    expected_installation = json.loads(SITE.read_text())
    assert [row["cbsdSerialNumber"] for row in rows] == ["one", "two"]
    for row in rows:
        assert row["installationParam"] == expected_installation
        if multi_reg:
            assert "cpiSignatureData" not in row
        else:
            sig = row["cpiSignatureData"]
            token = ".".join(
                sig[k]
                for k in ("protectedHeader", "encodedCpiSignedData", "digitalSignature")
            )
            payload = jwt.decode(token, key.public_key(), algorithms=["RS256"])
            assert payload["installationParam"] == row["installationParam"]
            assert payload["cbsdSerialNumber"] == row["cbsdSerialNumber"]


@pytest.mark.parametrize(
    "content",
    [
        None,
        "",
        "[]",
        "{}",
        '{"latitude":',
        json.dumps(json.loads(SITE.read_text()) | {"latitude": 91}),
        json.dumps(json.loads(SITE.read_text()) | {"indoorDeployment": "false"}),
        json.dumps(json.loads(SITE.read_text()) | {"heightType": "unknown"}),
    ],
)
def test_invalid_installation_precedes_discovery(
    tmp_path, monkeypatch, capsys, content
):
    site = tmp_path / "installation.json"
    argv = COMMAND + ["--multi-reg"]
    if content is not None:
        site.write_text(content)
        argv.extend(["--installation-file", str(site)])
    monkeypatch.setattr(sys, "argv", argv)
    client = Mock()
    monkeypatch.setattr(sign_cbsds, "GrpcSASClient", client)

    with pytest.raises(SystemExit) as error:
        sign_cbsds.main()
    assert error.value.code == 2
    assert "--installation-file" in capsys.readouterr().err
    client.assert_not_called()
