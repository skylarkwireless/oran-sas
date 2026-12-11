#!/usr/bin/env python3

from __future__ import annotations

import json
import shutil
import socket
import ssl
import tempfile
from argparse import ArgumentParser, RawTextHelpFormatter
from datetime import datetime, timezone
from pathlib import Path
from pprint import pprint

import httpx
import requests
from cryptography import x509
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtensionOID

INSTALL_PATHS = (
    Path("/etc/ssl/certs/client-chain.pem"),
    Path("/etc/ssl/certs/provider-ca.pem"),
    Path("/etc/ssl/private/client.key"),
)


def get_cert(cert_path):
    c_data = None
    with Path(cert_path).open("rb") as local_certfile:
        c_data = local_certfile.read()

    return x509.load_pem_x509_certificate(c_data, backend=default_backend())


def get_crl(
    cert_pem: x509.Certificate,
) -> x509.CertificateRevocationList | None:
    crl: x509.CertificateRevocationList = None

    if expiration := cert_pem.not_valid_after.replace(tzinfo=timezone.utc):
        if expiration <= datetime.now(timezone.utc):
            raise Exception(f"Certificate expired on '{expiration}")

    try:
        distribution_points = cert_pem.extensions.get_extension_for_oid(
            ExtensionOID.CRL_DISTRIBUTION_POINTS,
        )

    except:
        print("No CRL Distribution Points found")

    else:
        for dist_point in distribution_points.value:
            for full_name in dist_point.full_name:
                crl_url = full_name.value

                with requests.get(crl_url, timeout=10) as response:
                    crl = x509.load_der_x509_crl(response.content, default_backend())

    return crl


def get_peer_cert(
    ssl_connection: ssl.SSLSocket,
) -> x509.CertificateRevocationList | None:
    cert_der = ssl_connection.getpeercert(True)
    cert_pem = ssl.DER_cert_to_PEM_cert(cert_der)
    server_cert = x509.load_pem_x509_certificate(
        cert_pem.encode("ascii"), backend=default_backend()
    )

    return get_crl(server_cert)


def test_auth(certs_dir: Path, provider: str, registration: dict) -> None:
    """Submit a signed registration batch to the selected SAS over mutual TLS.

    Each requested CBSD must receive a successful registration response.
    The request can register devices with the provider.
    """
    server_port = 443

    approved_ciphers = ":".join(
        [
            "AES128-GCM-SHA256",
            "AES256-GCM-SHA384",
            "ECDHE-ECDSA-AES128-GCM-SHA256",
            "ECDHE-ECDSA-AES256-GCM-SHA384",
            "ECDHE-RSA-AES128-GCM-SHA256",
        ]
    )

    endpoints = {
        "dev": "test.sas.goog",
        "prod": "spectrum-connect.federatedwireless.com",
    }
    server_addr = endpoints[provider]

    client_cert = certs_dir / "client-chain.pem"
    client_key = certs_dir / "client.key"
    server_ca = certs_dir / "provider-ca.pem"

    context = ssl.SSLContext(ssl.PROTOCOL_TLSv1_2)
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    context.set_ciphers(approved_ciphers)
    context.load_verify_locations(cafile=server_ca)
    context.load_cert_chain(certfile=client_cert, keyfile=client_key)

    conn = context.wrap_socket(
        socket.socket(socket.AF_INET), server_hostname=server_addr
    )
    conn.connect((server_addr, server_port))

    crls = []
    if server_ca:
        remote_server_cert = get_cert(server_ca)
        if (_crl := get_crl(remote_server_cert)) is not None:
            crls.append(_crl)

    if (_crl := get_peer_cert(conn)) is not None:
        crls.append(_crl)

    if crls:
        crlname = None
        with tempfile.NamedTemporaryFile(delete=False) as _file:
            crlname = _file.name

            for _crl in crls:
                _file.write(_crl.public_bytes(serialization.Encoding.PEM))

        if crlname:
            context.verify_flags = ssl.VERIFY_CRL_CHECK_LEAF
            context.load_verify_locations(cafile=crlname)

    with httpx.Client(
        base_url=f"https://{server_addr}:{server_port}",
        verify=context,
        timeout=5,
    ) as client:
        # Submit the operator's signed payload using the verified TLS context.
        response = client.post("/v1.2/registration", json=registration)
        response.raise_for_status()
        body = response.json()
        results = body["registrationResponse"]

        # The SAS reports a separate result for every CBSD in the batch.
        if not isinstance(results, list) or len(results) != len(
            registration["registrationRequest"]
        ):
            raise ValueError("Incomplete SAS registration response")
        for result in results:
            code = result["response"]["responseCode"]
            if type(code) is not int or code != 0:
                raise ValueError(f"SAS registration failed with response code {code}")
        print(f"received: {body}")


def test_endpoint(arguments):
    """Submit the signed request file to the operator-selected SAS endpoint."""
    certs_dir: Path = arguments.certs_dir.expanduser().resolve()

    # Validate the request envelope and CPI signature fields before connecting.
    registration = json.loads(arguments.registration_file.read_text(encoding="utf-8"))
    registration_requests = (
        registration.get("registrationRequest")
        if isinstance(registration, dict)
        else None
    )
    if not isinstance(registration_requests, list) or not registration_requests:
        raise ValueError("Expected a nonempty registrationRequest array")
    for request in registration_requests:
        signature = (
            request.get("cpiSignatureData") if isinstance(request, dict) else None
        )
        if not isinstance(signature, dict) or not all(
            isinstance(signature.get(key), str) and signature[key]
            for key in ("protectedHeader", "encodedCpiSignedData", "digitalSignature")
        ):
            raise ValueError("Each registration request requires CPI signature data")
    provider = "prod" if arguments.production else "dev"
    test_auth(certs_dir, provider, registration)


def install_certs(arguments):
    certs_dir: Path = arguments.certs_dir.expanduser().resolve()
    if arguments.validate:
        # Read every required PEM before replacing either existing bundle.
        blocks = []
        for name in ("client.pem", "intermediate-ca.pem", "root-ca.pem"):
            path = certs_dir / name
            data = path.read_bytes().strip()
            if not data:
                raise ValueError(f"Empty certificate input: {path}")
            blocks.append(data + b"\n")

        (certs_dir / "client-chain.pem").write_bytes(b"".join(blocks))
        (certs_dir / "provider-ca.pem").write_bytes(b"".join(blocks[1:]))

    if arguments.install:
        # Check all sources before changing any installed credential.
        for dst in INSTALL_PATHS:
            src = certs_dir / dst.name
            if not src.is_file() or not src.stat().st_size:
                raise ValueError(f"Missing or empty credential: {src}")

        for dst in INSTALL_PATHS:
            # Stage credentials privately and replace each destination atomically.
            with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as output:
                staged = Path(output.name)
                try:
                    with (certs_dir / dst.name).open("rb") as source:
                        shutil.copyfileobj(source, output)
                    output.flush()
                    if dst.suffix == ".pem":
                        staged.chmod(0o644)
                    staged.replace(dst)
                finally:
                    staged.unlink(missing_ok=True)


def main():
    parser = ArgumentParser(
        description="Assemble, install and test certificates",
        formatter_class=RawTextHelpFormatter,
    )
    parser.add_argument(
        "certs_dir",
        type=Path,
        nargs="?",
        default=Path.home() / "certs",
        help="The directory containing the certificates (default: ~/certs)",
    )

    parser.add_argument(
        "-t",
        "--test",
        action="store_true",
        help="Submit a signed registration to the SAS using the supplied certificates",
    )

    parser.add_argument(
        "--production",
        action="store_true",
        help="Send --test to the live Federated Wireless SAS (default: test.sas.goog)",
    )
    parser.add_argument(
        "--registration-file",
        type=Path,
        metavar="PATH",
        help="Signed SAS registration request JSON (required with --test)",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help=(
            "Assemble PEM files in the certificate directory (overwrites outputs).\n"
            "  Inputs: client.pem, intermediate-ca.pem, root-ca.pem.\n"
            "  Outputs: client-chain.pem and provider-ca.pem.\n"
            "  --install and --test also require client.key."
        ),
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Install the certificates and key to (/etc/ssl/certs/ and /etc/ssl/private/)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check for installed certificates",
    )

    args = parser.parse_args()

    if args.production and not args.test:
        parser.error("--production requires --test")
    if args.test and args.registration_file is None:
        parser.error("--test requires --registration-file PATH")

    if args.check:
        installed = {}
        for path in INSTALL_PATHS:
            try:
                installed[str(path)] = path.is_file()
            except PermissionError:
                installed[str(path)] = "Cannot check without access"
        pprint(installed)
    else:
        if args.validate or args.install:
            try:
                install_certs(args)
            except (OSError, ValueError) as exc:
                parser.exit(1, f"Certificate setup failed: {exc}\n")
        if args.test:
            try:
                test_endpoint(args)
            except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
                parser.exit(1, f"Registration test failed: {exc}\n")

    print("Done!")


if __name__ == "__main__":
    main()
