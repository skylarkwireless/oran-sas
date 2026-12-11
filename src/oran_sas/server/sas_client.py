from __future__ import annotations

import contextlib
import ssl
import tempfile

import httpx
import requests
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from oran_sas.server.config_manager import ConfigManager

APPROVED_CIPHERS = ":".join(
    [
        "AES128-GCM-SHA256",
        "AES256-GCM-SHA384",
        "ECDHE-ECDSA-AES128-GCM-SHA256",
        "ECDHE-ECDSA-AES256-GCM-SHA384",
        "ECDHE-RSA-AES128-GCM-SHA256",
    ]
)


class SASClient:
    """
    HTTP client for SAS provider communication with certificate-based authentication.

    Manages TLS 1.2 connection with mutual authentication, certificate validation,
    and CRL (Certificate Revocation List) checking per CBRS security requirements.

    Loads certificates and revocation information from configured paths or URLs.
    """

    def __init__(self, config_manager: ConfigManager):
        """
        Initialize SAS client with configuration and build SSL context.

        Loads certificates, establishes TLS context, and validates CRLs
        from SAS provider certificates.

        :param config_manager: ConfigManager with SAS endpoint and certificate paths
        """
        self.config_manager = config_manager
        sas_endpoint = config_manager.config.sas_endpoint
        self.server_addr = sas_endpoint.host
        self.server_port = sas_endpoint.port

        self.context = self.build_context()

    @contextlib.contextmanager
    def client(self) -> httpx.Client:
        """
        Provide configured httpx.Client for SAS API requests.

        Creates client with TLS context, certificate authentication, and
        proper base URL from configuration. Use as context manager to ensure
        proper connection cleanup.

        :yields: Configured httpx.Client ready for SAS requests

        Example:
            >>> sasclient = SASClient(config_manager)
            >>> with sasclient.client() as client:
            ...     response = client.post(
            ...         "/v1.2/registration",
            ...         json={"registrationRequest": [...]},
            ...         headers={"Content-Type": "application/json"},
            ...     )
            ...     if response.status_code == 200:
            ...         data = response.json()
        """
        self.context = self.build_context()
        with httpx.Client(
            base_url=f"https://{self.server_addr}:{self.server_port}",
            verify=self.context,
            timeout=5,
        ) as client:
            yield client

    def build_context(self):
        """Load client credentials and a CRL before any SAS TLS handshake."""
        certificates = self.config_manager.config.certificates
        if bool(certificates.crl_file) == bool(certificates.crl_url):
            raise ValueError(
                "Configure exactly one of certificates.crl_file or crl_url"
            )

        client_cert = self.config_manager.resolve_cert_path("client_cert")
        client_key = self.config_manager.resolve_cert_path("client_key")
        server_cert = self.config_manager.resolve_cert_path("server_cert")

        missing_certs = []
        if not client_cert.is_file():
            missing_certs.append(f"client_cert: {client_cert}")
        if not client_key.is_file():
            missing_certs.append(f"client_key: {client_key}")
        if not server_cert.is_file():
            missing_certs.append(f"server_cert: {server_cert}")

        if missing_certs:
            raise Exception(
                "Required certificates not found:\n  " + "\n  ".join(missing_certs)
            )

        context = ssl.SSLContext(ssl.PROTOCOL_TLSv1_2)
        context.verify_mode = ssl.CERT_REQUIRED
        context.set_ciphers(APPROVED_CIPHERS)
        context.load_verify_locations(cafile=server_cert)
        context.load_cert_chain(certfile=client_cert, keyfile=client_key)

        if certificates.crl_file:
            context.load_verify_locations(
                cafile=self.config_manager.resolve_cert_path("crl_file")
            )
        else:
            with requests.get(certificates.crl_url, timeout=10) as response:
                response.raise_for_status()
                data = response.content
            if data.lstrip().startswith(b"-----BEGIN X509 CRL-----"):
                crl = x509.load_pem_x509_crl(data)
            else:
                crl = x509.load_der_x509_crl(data)
            with tempfile.NamedTemporaryFile() as crl_file:
                crl_file.write(crl.public_bytes(serialization.Encoding.PEM))
                crl_file.flush()
                context.load_verify_locations(cafile=crl_file.name)

        context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
        return context
