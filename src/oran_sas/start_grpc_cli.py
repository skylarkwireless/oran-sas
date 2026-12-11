#!/usr/bin/env python3

import argparse
import os
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

import cmd2
from cmd2 import plugin
from rich.console import Console
from rich.table import Table
from rich.text import Text

from oran_sas.cli.grpc_client import DEFAULT_SAS_PORT, GrpcSASClient

HISTORY_FILE = Path("~/.cli_data/.sas_cli_history").expanduser()


class GrpcCLI(cmd2.Cmd):
    def __init__(
        self,
        host: str = "localhost",
        port: int = DEFAULT_SAS_PORT,
        config_path: str = "~/sas_config.yaml",
        insecure: bool = True,
        *args,
        **kwargs,
    ):
        kwargs.setdefault("persistent_history_file", str(HISTORY_FILE))
        kwargs.setdefault("allow_cli_args", False)
        super().__init__(*args, **kwargs)
        self._console = Console(file=self.stdout)
        self.hidden_commands.extend(
            [
                "alias",
                "edit",
                "macro",
                "run_pyscript",
                "run_script",
                "set",
                "shell",
                "shortcuts",
            ]
        )
        self.client = GrpcSASClient(
            host=host,
            port=port,
            config_path=config_path,
            insecure=insecure,
        )
        self.host = self.client.host
        self.port = port
        self.id = self.name = None
        self.private_key = None
        self.cpi_jwt = None
        self._completion_cbsds: list[dict[str, str]] = []
        self._completion_next_refresh = 0.0
        self.register_cmdfinalization_hook(self._invalidate_completion_cache)

        tls_mode = "INSECURE" if insecure else "TLS"
        self.intro = f"SAS Manager CLI — Type help for available commands.\nTarget: {self.host}:{port} ({tls_mode})"
        self.prompt = "sas> "

    def _print_table(self, rows, headers=None, showindex=False):
        """Render tables with the same Rich presentation as the agent CLI."""
        table = Table(show_header=headers is not None)
        if showindex:
            table.add_column("#", style="dim")
        for header in headers or [""] * max((len(row) for row in rows), default=0):
            table.add_column(str(header), overflow="fold")
        for index, row in enumerate(rows):
            values = ([str(index)] if showindex else []) + [
                "" if value is None else str(value) for value in row
            ]
            table.add_row(*(Text(value) for value in values))
        self._console.print(table)

    def _invalidate_completion_cache(
        self, data: plugin.CommandFinalizationData
    ) -> plugin.CommandFinalizationData:
        if data.statement is not None and data.statement.command in {
            "start",
            "reset",
            "register",
            "deregister",
            "set_sectors",
            "cbsd_resign_data",
            "set_cbsd_test_mode",
        }:
            self._completion_next_refresh = 0.0
        return data

    def _completion_devices(self) -> list[dict[str, str]]:
        """Refresh suggestions briefly; retain cached choices if the server is busy."""
        if monotonic() >= self._completion_next_refresh:
            try:
                self._completion_cbsds = self.client.get_cbsd_states(timeout=0.5)
            except Exception:
                # Completion must not print RPC errors or prevent manual input.
                pass
            finally:
                self._completion_next_refresh = monotonic() + 5.0
        return self._completion_cbsds

    def serial_provider(self) -> cmd2.Choices:
        return cmd2.Choices.from_values(
            sorted({d["serial"] for d in self._completion_devices() if d.get("serial")})
        )

    def identifier_provider(self) -> cmd2.Choices:
        return cmd2.Choices.from_values(
            sorted(
                {
                    d[key]
                    for d in self._completion_devices()
                    for key in ("serial", "handle")
                    if d.get(key) and d[key] not in {"None", "[unknown handle]"}
                }
            )
        )

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    def do_quit(self, _):
        """Exit the CLI"""
        self.client.close()
        return True

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    def do_exit(self, _):
        """Exit the CLI"""
        self.client.close()
        return True

    signin_parser = cmd2.Cmd2ArgumentParser()
    signin_parser.add_argument("id")
    signin_parser.add_argument("name")
    signin_parser.add_argument(
        "-k",
        "--key",
        required=True,
        type=Path,
        completer=cmd2.Cmd.path_complete,
        help="Path to your private key",
    )

    @cmd2.with_argparser(signin_parser)
    @cmd2.with_category("CPI Commands")
    def do_signin(self, args):
        """CPI Signin"""
        private_key = Path(args.key).expanduser().resolve().read_bytes()
        self.name = args.name
        self.id = args.id
        self.private_key = private_key

        self.prompt = f"sas ({args.name})> "

        self.poutput(f"Signed in as {args.name} ({args.id})")

    @cmd2.with_argparser(signin_parser)
    @cmd2.with_category("CPI Commands")
    def do_cbsd_resign_data(self, args):
        """Gets CBSDs from sas-server config and regenerates cpiSignatureData fields given CPI input"""
        import jwt

        privkey = Path(args.key).expanduser().resolve().read_text(encoding="utf-8")

        try:
            regs = [
                cbsd
                for cbsd in self.client.get_cbsds()
                if cbsd.get("installationParam", None) is not None
            ]

            professional_installer_data = {
                "cpiId": args.id,
                "cpiName": args.name,
                "installCertificationTime": datetime.now(tz=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
            }

            for reg in regs:
                cpi_signed_data = {
                    "fccId": reg["fccId"],
                    "cbsdSerialNumber": reg["cbsdSerialNumber"],
                    "installationParam": reg["installationParam"],
                    "professionalInstallerData": professional_installer_data,
                }
                encoded_jwt = jwt.encode(cpi_signed_data, privkey, algorithm="RS256")
                if isinstance(encoded_jwt, bytes):
                    encoded_jwt = encoded_jwt.decode("utf-8")

                protected_header, encoded_cpi_signed_data, digital_signature = (
                    encoded_jwt.split(".")
                )
                reg["cpiSignatureData"] = {
                    "protectedHeader": protected_header,
                    "encodedCpiSignedData": encoded_cpi_signed_data,
                    "digitalSignature": digital_signature,
                }

            result = self.client.set_cbsd_registrations(regs)
            self.poutput(f"SUCCESS - Signed {len(result)} CBSD(s)")
        except Exception as e:
            self.perror(f"CBSD resign data failed: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("CPI Commands")
    def do_cbsds_list(self, _):
        """List all CBSDs"""
        cbsds = self.client.get_cbsds()

        headers = [
            "Serial Number",
            "State",
            "User ID",
            "FCC ID",
            "CPI Certified",
        ]
        table = []

        for cbsd in cbsds:
            table.append(
                [
                    cbsd.get("serial_number", cbsd.get("cbsdSerialNumber", "")),
                    cbsd.get("state", cbsd.get("cbsdState", "")),
                    cbsd.get("user_id", cbsd.get("userId", "")),
                    cbsd.get("fcc_id", cbsd.get("fccId", "")),
                    cbsd.get("cpi_certified", "cpiSignatureData" in cbsd),
                ]
            )

        self._print_table(table, headers=headers, showindex=True)

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("CBSD Operations")
    def do_states(self, _):
        """Get CBSD states"""
        states = self.client.get_cbsd_states()
        self._completion_cbsds = states
        self._completion_next_refresh = monotonic() + 5.0
        headers = ["Serial", "Handle", "State"]
        table = [[s["serial"], s["handle"], s["state"]] for s in states]
        self._print_table(table, headers=headers)

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("CBSD Operations")
    def do_spectrum(self, _):
        """Get CBSD spectrum allocations"""
        spectrums = self.client.get_cbsd_spectrum()
        headers = ["Serial", "Low Freq", "High Freq", "Max EIRP", "State"]
        table = [
            [
                s["serial"],
                s["frequency_range"]["low_frequency"],
                s["frequency_range"]["high_frequency"],
                s["max_eirp"],
                s["state"],
            ]
            for s in spectrums
        ]
        self._print_table(table, headers=headers)

    do_get_cbsd_spectrum = do_spectrum

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_authenticate(self, _):
        """Authenticate with SAS"""
        try:
            self.client.authenticate()
            self.poutput("Authentication successful")
        except Exception as e:
            self.perror(f"Authentication failed: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_register(self, _):
        """Register CBSDs with SAS"""
        try:
            results = self.client.register()
            headers = ["Serial", "CBSD ID", "State"]
            table = [[serial, cbsd_id, state] for serial, cbsd_id, state in results]
            self._print_table(table, headers=headers)
        except Exception as e:
            self.perror(f"Registration failed: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_cbsd_registration_list(self, _):
        """List all CBSD registrations in a compact table format."""
        try:
            registrations = self.client.get_cbsd_registrations()

            if not registrations:
                self.poutput("No CBSD registrations found.")
                return

            compact_headers = [
                "Serial Number",
                "Handle",
                "State",
                "Grant ID",
                "Freq Range (GHz)",
                "EIRP",
                "Last HB",
            ]

            def format_registration(registrations: list[dict]) -> list[list]:
                """
                Convert list of CBSD registration dicts into table rows.

                Args:
                    registrations: List of registration dicts from get_cbsd_registrations()

                Returns:
                    List of rows, where each row is a list matching compact_headers
                """
                table = []

                for reg in registrations:
                    # Extract basic info
                    serial = reg.get("cbsdSerialNumber", "N/A")
                    handle = reg.get("connHandle", "N/A")
                    state = reg.get("cbsdState", "N/A").replace("CBSD_", "")

                    # Extract grant info
                    grant = reg.get("grant", {})
                    grant_id = grant.get("grantId") or "None"
                    if isinstance(grant_id, str) and len(grant_id) > 12:
                        grant_id = grant_id[:12] + "..."

                    # Extract spectrum info
                    spectrum = reg.get("spectrum", {})
                    low_freq = spectrum.get("low")
                    high_freq = spectrum.get("high")

                    if low_freq and high_freq:
                        freq_range = f"{low_freq / 1e9:.3f}-{high_freq / 1e9:.3f}"
                    else:
                        freq_range = "Not allocated"

                    eirp = spectrum.get("max_eirp", "N/A")

                    # Extract last heartbeat time
                    last_hb_str = grant.get("lastHeartbeatTime")
                    if last_hb_str:
                        try:
                            last_hb_dt = datetime.fromisoformat(
                                last_hb_str.replace("Z", "+00:00")
                            )
                            last_hb = last_hb_dt.strftime("%Y-%m-%d %H:%M:%S")
                        except (ValueError, AttributeError):
                            last_hb = "Invalid"
                    else:
                        last_hb = "Never"

                    row = [serial, handle, state, grant_id, freq_range, eirp, last_hb]
                    table.append(row)

                return table

            table = format_registration(registrations)
            self._print_table(table, headers=compact_headers)

        except Exception as e:
            self.perror(f"Failed to get CBSD registration info: {e}")

    inquiry_parser = cmd2.Cmd2ArgumentParser()
    inquiry_parser.add_argument(
        "serial_number",
        choices_provider=serial_provider,
        nargs="?",
        default=None,
        help="CBSD serial number (omit for all CBSDs)",
    )

    @cmd2.with_argparser(inquiry_parser)
    @cmd2.with_category("SAS Operations")
    def do_inquiry(self, args):
        """Perform spectrum inquiry"""
        try:
            result = self.client.spectrum_inquiry(serial_number=args.serial_number)
            if isinstance(result, list) and len(result) > 0:
                if isinstance(result[0], tuple):
                    headers = ["Low Freq", "High Freq", "State"]
                    table = [[low, high, state] for low, high, state in result]
                else:
                    headers = ["Low Freq", "High Freq"]
                    table = [[r["lowFrequency"], r["highFrequency"]] for r in result]
                self._print_table(table, headers=headers)
        except Exception as e:
            self.perror(f"Spectrum inquiry failed: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_grant(self, _):
        """Request spectrum grants"""
        try:
            results = self.client.grant()
            headers = ["Grant ID", "Expire Time", "HB Interval", "State"]
            table = [
                [grant_id, expire, interval, state]
                for grant_id, expire, interval, state in results
            ]
            self._print_table(table, headers=headers)
        except Exception as e:
            self.perror(f"Grant request failed: {e}")

    get_grant_parser = cmd2.Cmd2ArgumentParser()
    get_grant_parser.add_argument(
        "serial_number",
        choices_provider=serial_provider,
        nargs="?",
        default=None,
        help="CBSD serial number (omit for all CBSDs)",
    )

    @cmd2.with_argparser(get_grant_parser)
    @cmd2.with_category("SAS Operations")
    def do_get_grant(self, args):
        """Get grant details for CBSDs"""
        try:
            results = self.client.get_grant(args.serial_number)
            headers = [
                "CBSD ID",
                "Grant ID",
                "Expire Time",
                "HB Interval",
                "Channel Type",
                "Meas Report Config",
            ]
            table = [
                [
                    r["cbsd_id"],
                    r["grant_id"],
                    r["grant_expire_time"],
                    r["heartbeat_interval"],
                    r["channel_type"],
                    ", ".join(r["meas_report_config"]) or "None",
                ]
                for r in results
            ]
            self._print_table(table, headers=headers)
        except Exception as e:
            self.perror(f"Get grant failed: {e}")

    heartbeat_parser = cmd2.Cmd2ArgumentParser()
    heartbeat_parser.add_argument(
        "--force", action="store_true", help="Force heartbeat for all CBSDs"
    )

    @cmd2.with_argparser(heartbeat_parser)
    @cmd2.with_category("SAS Operations")
    def do_heartbeat(self, args):
        """Send heartbeat to SAS"""
        try:
            results = self.client.heartbeat(force=args.force)
            self.poutput(f"Heartbeat results: {', '.join(results)}")
        except Exception as e:
            self.perror(f"Heartbeat failed: {e}")

    relinquish_parser = cmd2.Cmd2ArgumentParser()
    relinquish_parser.add_argument(
        "identifiers",
        choices_provider=identifier_provider,
        nargs="*",
        help="CBSD identifiers (omit for all CBSDs)",
    )

    @cmd2.with_argparser(relinquish_parser)
    @cmd2.with_category("SAS Operations")
    def do_relinquish(self, args):
        """Relinquish spectrum grants"""
        try:
            results = self.client.relinquish(*args.identifiers)
            self.poutput(f"Relinquish results: {', '.join(results)}")
        except Exception as e:
            self.perror(f"Relinquish failed: {e}")

    deregister_parser = cmd2.Cmd2ArgumentParser()
    deregister_parser.add_argument(
        "identifiers",
        choices_provider=identifier_provider,
        nargs="*",
        help="CBSD identifiers (omit for all CBSDs)",
    )

    @cmd2.with_argparser(deregister_parser)
    @cmd2.with_category("SAS Operations")
    def do_deregister(self, args):
        """Deregister CBSDs from SAS"""
        try:
            results = self.client.deregister(*args.identifiers)
            self.poutput(f"Deregister results: {', '.join(results)}")
        except Exception as e:
            self.perror(f"Deregister failed: {e}")

    set_priority_frequencies_parser = cmd2.Cmd2ArgumentParser()
    set_priority_frequencies_parser.add_argument(
        "--preferred",
        type=str,
        help='JSON array of preferred frequency ranges, e.g. \'[{"low_frequency": 3550000000, "high_frequency": 3560000000}]\'',
    )
    set_priority_frequencies_parser.add_argument(
        "--mandatory",
        type=str,
        help='JSON array of mandatory frequency ranges, e.g. \'[{"low_frequency": 3550000000, "high_frequency": 3560000000}]\'',
    )
    set_priority_frequencies_parser.add_argument(
        "--blacklisted",
        type=str,
        help='JSON array of blacklisted frequency ranges (never granted), e.g. \'[{"low_frequency": 3550000000, "high_frequency": 3590000000}, {"low_frequency": 3610000000, "high_frequency": 3700000000}]\'',
    )
    set_priority_frequencies_parser.add_argument(
        "--serial-number",
        choices_provider=serial_provider,
        type=str,
        required=True,
        help="Target CBSD serial number",
    )

    @cmd2.with_argparser(set_priority_frequencies_parser)
    @cmd2.with_category("SAS Operations")
    def do_set_priority_frequencies(self, args):
        """Set priority frequency ranges (preferred, mandatory, and blacklisted)"""
        import json

        try:
            preferred = json.loads(args.preferred) if args.preferred else []
            mandatory = json.loads(args.mandatory) if args.mandatory else []
            blacklisted = json.loads(args.blacklisted) if args.blacklisted else []

            result = self.client.set_priority_frequencies(
                preferred_frequencies=preferred,
                mandatory_frequencies=mandatory,
                blacklisted_frequencies=blacklisted,
                serial_number=args.serial_number,
            )
            if result["success"]:
                self.poutput(
                    f"Priority frequencies set successfully for {args.serial_number}"
                )
                self._display_priority_frequencies(result["priorities"])
            else:
                self.perror(f"Failed: {result['message']}")
        except json.JSONDecodeError as e:
            self.perror(f"Invalid JSON input: {e}")
        except Exception as e:
            self.perror(f"Failed to set priority frequencies: {e}")

    get_priority_frequencies_parser = cmd2.Cmd2ArgumentParser()
    get_priority_frequencies_parser.add_argument(
        "serial_number",
        choices_provider=serial_provider,
        nargs="?",
        default=None,
        help="CBSD serial number to query (omit to show all devices)",
    )

    @cmd2.with_argparser(get_priority_frequencies_parser)
    @cmd2.with_category("SAS Operations")
    def do_get_priority_frequencies(self, args):
        """Get current priority frequency ranges"""
        try:
            if args.serial_number:
                result = self.client.get_priority_frequencies(
                    serial_number=args.serial_number
                )
                if result:
                    self.poutput(f"Priority frequencies for {args.serial_number}:")
                    self._display_priority_frequencies(result)
                else:
                    self.poutput(
                        f"No priority frequencies configured for {args.serial_number}"
                    )
            else:
                # Query each known CBSD
                found = False
                cbsds = self.client.list_cbsds()
                for serial, _discovered in cbsds:
                    result = self.client.get_priority_frequencies(serial_number=serial)
                    if result:
                        if found:
                            self.poutput("")
                        self.poutput(f"{serial}:")
                        self._display_priority_frequencies(result)
                        found = True

                if not found:
                    self.poutput("No priority frequencies configured")
        except Exception as e:
            self.perror(f"Failed to get priority frequencies: {e}")

    def _display_priority_frequencies(self, priorities: dict):
        """Display priority frequencies in a formatted table."""
        if priorities.get("preferred_frequencies"):
            self.poutput("Preferred Frequencies:")
            headers = ["Low Freq (GHz)", "High Freq (GHz)"]
            table = [
                [
                    f"{fr['low_frequency'] / 1e9:.3f}",
                    f"{fr['high_frequency'] / 1e9:.3f}",
                ]
                for fr in priorities["preferred_frequencies"]
            ]
            self._print_table(table, headers=headers)

        if priorities.get("mandatory_frequencies"):
            self.poutput("Mandatory Frequencies:")
            headers = ["Low Freq (GHz)", "High Freq (GHz)"]
            table = [
                [
                    f"{fr['low_frequency'] / 1e9:.3f}",
                    f"{fr['high_frequency'] / 1e9:.3f}",
                ]
                for fr in priorities["mandatory_frequencies"]
            ]
            self._print_table(table, headers=headers)

        if priorities.get("blacklisted_frequencies"):
            self.poutput("Blacklisted Frequencies:")
            headers = ["Low Freq (GHz)", "High Freq (GHz)"]
            table = [
                [
                    f"{fr['low_frequency'] / 1e9:.3f}",
                    f"{fr['high_frequency'] / 1e9:.3f}",
                ]
                for fr in priorities["blacklisted_frequencies"]
            ]
            self._print_table(table, headers=headers)

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_get_cbsd_state_table(self, _):
        """Get CBSD state table"""
        try:
            table = self.client.get_cbsd_state_table()
            if table:
                self._print_table(table)
            else:
                self.poutput("No CBSD states available")
        except Exception as e:
            self.perror(f"Failed to get CBSD state table: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_start(self, _):
        """Start SAS Manager"""
        try:
            self.client.start(is_domainproxy=True)
            self.poutput("SAS Manager started successfully")
        except Exception as e:
            self.perror(f"Failed to start SAS Manager: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_reset(self, _):
        """Reset SAS Manager (deregister all CBSDs)"""
        try:
            self.client.reset()
            self.poutput("SAS Manager reset successfully")
        except Exception as e:
            self.perror(f"Failed to reset SAS Manager: {e}")

    @cmd2.with_argparser(cmd2.Cmd2ArgumentParser())
    @cmd2.with_category("SAS Operations")
    def do_set_cbsd_test_mode(self, _):
        """Set CBSD to test mode (disable second CBSD for non-dual proxy tests)"""
        try:
            self.client.set_cbsd_test_mode()
            self.poutput("True")
        except Exception as e:
            self.perror(f"Failed to set CBSD test mode: {e}")

    set_sectors_parser = cmd2.Cmd2ArgumentParser()
    set_sectors_parser.add_argument(
        "sector_config",
        type=Path,
        completer=cmd2.Cmd.path_complete,
        help="Path to JSON file with sector configuration",
    )

    @cmd2.with_argparser(set_sectors_parser)
    @cmd2.with_category("SAS Operations")
    def do_set_sectors(self, args):
        """Set sector configuration from JSON file"""
        try:
            import json

            config_path = Path(args.sector_config).expanduser().resolve()
            with open(config_path) as f:
                sector_map = json.load(f)
            self.client.set_sectors(sector_map)
            self.poutput("Sectors configured successfully")
        except Exception as e:
            self.perror(f"Failed to set sectors: {e}")


def main():
    parser = argparse.ArgumentParser(description="gRPC SAS CLI")
    parser.add_argument(
        "--host",
        default="localhost",
        help="gRPC server host (default: localhost)",
    )

    def _default_port() -> int:
        addr = os.environ.get("GRPCADDRESS", "")
        if ":" in addr:
            try:
                return int(addr.rsplit(":", 1)[1])
            except ValueError:
                pass
        return DEFAULT_SAS_PORT

    parser.add_argument(
        "--port",
        type=int,
        default=_default_port(),
        help=f"gRPC server port (default: from GRPCADDRESS env or {DEFAULT_SAS_PORT})",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="~/sas_config.yaml",
        help="SAS configuration file for certificates (default: ~/sas_config.yaml)",
    )
    parser.add_argument(
        "--secure",
        action="store_true",
        help="Enable TLS with certificates (default: insecure for internal communication)",
    )
    args = parser.parse_args()

    cli = GrpcCLI(
        host=args.host,
        port=args.port,
        config_path=args.config,
        insecure=not args.secure,
    )
    cli.cmdloop()


if __name__ == "__main__":
    main()
