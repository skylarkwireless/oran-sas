#!/usr/bin/env python3

import argparse
import os
from datetime import datetime, timezone
from pathlib import Path
from pprint import pprint
from typing import Literal

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from oran_sas.cli.grpc_client import GrpcSASClient

DEFAULT_KEY_PATH = Path.home() / "certs" / "cpi_privkey.key"
WINNFORUM_KEY_PATH = Path.home() / "sas_certs" / "cpicertprivkey.key"


class InstallationParam(BaseModel):
    """Category B installation fields supported by the proxy's gRPC interface."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    height: float = Field(ge=0, le=1000)
    heightType: Literal["AGL", "AMSL"]
    indoorDeployment: bool

    # Antenna angles and gain use the ranges in the harness CPI schema.
    antennaAzimuth: float = Field(ge=0, le=359)
    antennaDowntilt: float = Field(ge=-90, le=90)
    antennaGain: float = Field(ge=-127, le=128)
    antennaBeamwidth: float = Field(ge=0, le=360)


def main():
    """Set registrations for discovered CBSDs from an operator-supplied installation file.

    Local signing adds CPI signature data to each registration. With
    --multi-reg, the SAS vendor portal supplies the CPI data.
    """
    parser = argparse.ArgumentParser(description="Sign CBSDs with CPI credentials")
    parser.add_argument(
        "--winnforum",
        action="store_true",
        help="Use WinnForum test harness key path (~/sas_certs/cpicertprivkey.key)",
    )
    parser.add_argument(
        "--multi-reg",
        action="store_true",
        help="CBSDs must be pre-registered (or ready) in the SAS vendor portal and CPI-signed via the vendor's database.",
    )
    parser.add_argument(
        "--fcc-id",
        required=True,
        type=str.strip,
        help="Equipment FCC ID for all devices in this batch",
    )
    parser.add_argument(
        "--installation-file",
        required=True,
        type=Path,
        help="JSON file containing the installationParam object shared by all devices",
    )
    parser.add_argument("--host", default="localhost", help="gRPC server host")
    parser.add_argument(
        "--key",
        type=Path,
        help="CPI private key path (read in both local and --multi-reg modes)",
    )

    def _default_port() -> int:
        addr = os.environ.get("GRPCADDRESS", "")
        if ":" in addr:
            try:
                return int(addr.rsplit(":", 1)[1])
            except ValueError:
                pass
        return 50053

    parser.add_argument(
        "--port",
        type=int,
        default=_default_port(),
        help="gRPC server port (default: from GRPCADDRESS env or 50053)",
    )
    parser.add_argument(
        "--user-id",
        default=os.environ.get("SAS_USER_ID"),
        help="SAS user ID (default: $SAS_USER_ID)",
    )
    parser.add_argument(
        "--cpi-id",
        default=os.environ.get("SAS_CPI_ID"),
        help="CPI ID (default: $SAS_CPI_ID)",
    )
    parser.add_argument(
        "--cpi-name",
        default=os.environ.get("SAS_CPI_NAME"),
        help="CPI name (default: $SAS_CPI_NAME)",
    )
    args = parser.parse_args()
    if not args.fcc_id:
        parser.error("--fcc-id must not be blank")
    if not args.user_id:
        parser.error("--user-id (or SAS_USER_ID) is required")
    if not args.multi_reg and not (args.cpi_id and args.cpi_name):
        parser.error(
            "--cpi-id and --cpi-name (or SAS_CPI_ID/SAS_CPI_NAME) are required unless --multi-reg"
        )

    # Validate the installation before opening a key or connecting to the proxy.
    try:
        installation = InstallationParam.model_validate_json(
            args.installation_file.read_bytes()
        ).model_dump()
    except (OSError, ValidationError) as error:
        parser.error(f"--installation-file: {error}")

    cpi_private_key_path = args.key or (
        WINNFORUM_KEY_PATH if args.winnforum else DEFAULT_KEY_PATH
    )
    print(f"Using CPI private key: {cpi_private_key_path}")

    # Discover the CBSDs that will receive registrations.
    client = GrpcSASClient(host=args.host, port=args.port)
    cbsd_serials = [device["serial_number"] for device in client.get_cbsds()]

    # Every discovered CBSD receives the same RF and site parameters.
    registrations = [
        {
            "airInterface": {"radioTechnology": "E_UTRA"},
            "callSign": "",
            "cbsdCategory": "B",
            "cbsdSerialNumber": cbsd_serial,
            "fccId": args.fcc_id,
            "measCapability": [
                "RECEIVED_POWER_WITH_GRANT",
            ],
            "userId": args.user_id,
            "installationParam": installation,
            "groupingParam": [
                {
                    "groupId": args.user_id,
                    "groupType": "INTERFERENCE_COORDINATION",
                },
            ],
        }
        for cbsd_serial in cbsd_serials
    ]
    pprint(registrations)

    cpi_private_key = (
        cpi_private_key_path.expanduser().resolve().read_text(encoding="utf-8")
    )

    # Sign each CBSD's installation data when using local CPI credentials.
    if not args.multi_reg:
        professional_installer_data = {
            "cpiId": args.cpi_id,
            "cpiName": args.cpi_name,
            "installCertificationTime": datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        }

        for registration in registrations:
            cpi_signed_data = {
                "fccId": registration["fccId"],
                "cbsdSerialNumber": registration["cbsdSerialNumber"],
                "installationParam": registration["installationParam"],
                "professionalInstallerData": professional_installer_data,
            }
            encoded_jwt = jwt.encode(
                cpi_signed_data,
                cpi_private_key,
                algorithm="RS256",
            )
            if isinstance(encoded_jwt, bytes):
                encoded_jwt = encoded_jwt.decode("utf-8")

            protected_header, encoded_cpi_signed_data, digital_signature = (
                encoded_jwt.split(".")
            )
            registration["cpiSignatureData"] = {
                "protectedHeader": protected_header,
                "encodedCpiSignedData": encoded_cpi_signed_data,
                "digitalSignature": digital_signature,
            }

    # Send the complete batch to the domain proxy.
    registration_results = client.set_cbsd_registrations(registrations)
    pprint(registration_results)


if __name__ == "__main__":
    main()
