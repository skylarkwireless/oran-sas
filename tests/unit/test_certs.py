import json
import ssl
import sys
from functools import partial
from unittest.mock import Mock

import httpx
import pytest

from oran_sas.scripts import certs


def test_missing_registration_file_argument_exits_with_usage_error(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(sys, "argv", ["sas-certs", "--test", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        certs.main()
    assert exc.value.code == 2
    assert "--registration-file" in capsys.readouterr().err


@pytest.mark.parametrize(
    "status, codes, success",
    [(200, [0], True), (403, [], False), (200, [103], False), (200, [], False)],
)
@pytest.mark.parametrize(
    "flags, host",
    [
        ([], "test.sas.goog"),
        (["--production"], "spectrum-connect.federatedwireless.com"),
    ],
)
def test_registration_exit_status_and_request(
    monkeypatch, tmp_path, status, codes, success, flags, host
):
    # Use fake signature fields so the test never needs a CPI signing key.
    payload = {
        "registrationRequest": [
            {
                "cpiSignatureData": {
                    "protectedHeader": "header",
                    "encodedCpiSignedData": "payload",
                    "digitalSignature": "signature",
                }
            }
        ]
    }
    registration = tmp_path / "registration.json"
    registration.write_text(json.dumps(payload))
    # A provider CA in the directory must never select production.
    (tmp_path / "InstaCBRSRootCAv2.crt").touch()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sas-certs",
            str(tmp_path),
            "--test",
            "--registration-file",
            str(registration),
            *flags,
        ],
    )

    # Replace socket and certificate I/O while exercising real HTTP serialization.
    context = Mock()
    monkeypatch.setattr(certs.ssl, "SSLContext", Mock(return_value=context))
    monkeypatch.setattr(certs.socket, "socket", Mock())
    monkeypatch.setattr(certs, "get_cert", Mock())
    monkeypatch.setattr(certs, "get_crl", Mock(return_value=None))
    monkeypatch.setattr(certs, "get_peer_cert", Mock(return_value=None))
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            status,
            json={
                "registrationResponse": [
                    {"response": {"responseCode": code}} for code in codes
                ]
            },
        )

    client = partial(httpx.Client, transport=httpx.MockTransport(respond))
    monkeypatch.setattr(certs.httpx, "Client", client)

    # The command requires both HTTP success and a successful SAS response.
    if success:
        certs.main()
    else:
        with pytest.raises(SystemExit) as exc:
            certs.main()
        assert exc.value.code != 0

    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == f"https://{host}/v1.2/registration"
    assert json.loads(request.content) == payload
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


@pytest.mark.parametrize("contents", ["{", '{"registrationRequest": [{}]}'])
def test_invalid_registration_rejected_before_connecting(
    monkeypatch, tmp_path, contents
):
    # Both malformed JSON and unsigned requests must fail locally.
    registration = tmp_path / "request.json"
    registration.write_text(contents)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sas-certs",
            str(tmp_path),
            "--test",
            "--registration-file",
            str(registration),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        certs.main()
    assert exc.value.code == 1


def test_missing_ca_preserves_existing_bundles(monkeypatch, tmp_path):
    # A missing input must fail before either existing bundle is replaced.
    (tmp_path / "client.pem").write_text("client")
    (tmp_path / "intermediate-ca.pem").write_text("intermediate")
    for name in ("client-chain.pem", "provider-ca.pem"):
        (tmp_path / name).write_text("existing")
    monkeypatch.setattr(sys, "argv", ["sas-certs", str(tmp_path), "--validate"])

    with pytest.raises(SystemExit) as exc:
        certs.main()
    assert exc.value.code == 1
    for name in ("client-chain.pem", "provider-ca.pem"):
        assert (tmp_path / name).read_text() == "existing"


def test_bundle_assembly(monkeypatch, tmp_path):
    # Separate PEM blocks even when inputs omit the trailing newline.
    for name in ("client", "intermediate-ca", "root-ca"):
        (tmp_path / f"{name}.pem").write_text(name)
    monkeypatch.setattr(sys, "argv", ["sas-certs", str(tmp_path), "--validate"])
    certs.main()

    assert (
        tmp_path / "client-chain.pem"
    ).read_text() == "client\nintermediate-ca\nroot-ca\n"
    assert (tmp_path / "provider-ca.pem").read_text() == "intermediate-ca\nroot-ca\n"


@pytest.mark.parametrize("separate_identity", [False, True])
def test_grpc_credentials_survive_config_save(monkeypatch, tmp_path, separate_identity):
    import yaml

    from oran_sas import start_grpc_server
    from oran_sas.cli.grpc_client import GrpcSASClient
    from oran_sas.server.config_manager import ConfigManager

    # Record distinct bytes for each role so a CA cannot become the identity.
    fields = ["client_cert", "client_key", "server_cert", "server_key"]
    if separate_identity:
        fields += ["grpc_server_cert", "grpc_ca"]
    paths = {}
    for field in fields:
        path = tmp_path / field
        path.write_bytes(field.encode())
        paths[field] = str(path)
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({"certificates": paths}))
    ConfigManager(config).save()

    # Exercise the same credential loaders the server and CLI use with --secure.
    server = Mock()
    client = Mock()
    monkeypatch.setattr(start_grpc_server.grpc, "ssl_server_credentials", server)
    monkeypatch.setattr(start_grpc_server.grpc, "ssl_channel_credentials", client)
    start_grpc_server.load_server_credentials(str(config))
    GrpcSASClient._load_client_credentials(config)

    identity = b"grpc_server_cert" if separate_identity else b"server_cert"
    assert server.call_args.args[0] == [(b"server_key", identity)]
    assert client.call_args.kwargs["root_certificates"] == (
        b"grpc_ca" if separate_identity else b"client_cert"
    )
