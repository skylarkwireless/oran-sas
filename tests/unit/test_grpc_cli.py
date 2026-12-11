"""Completion and presentation contracts shared with the ORAN agent CLI."""

import io
import os
import sys
from unittest.mock import Mock

import cmd2
import pytest

from oran_sas import start_grpc_cli as cli
from oran_sas.cli.grpc_client import GrpcSASClient
from oran_sas.gen import messages_pb2, sas_messages_pb2


@pytest.fixture
def app(monkeypatch):
    client = Mock(host="localhost")
    client.get_cbsd_states.return_value = [
        {"serial": "RU-B", "handle": "handle-B", "state": "GRANTED"},
        {"serial": "RU-A", "handle": "handle-A", "state": "REGISTERED"},
        {"serial": "RU-A", "handle": "", "state": "REGISTERED"},
    ]
    monkeypatch.setattr(cli, "GrpcSASClient", Mock(return_value=client))
    instance = cli.GrpcCLI(persistent_history_file="", stdout=io.StringIO())
    yield instance
    client.close()


def complete(app, line):
    start = line.rfind(" ") + 1
    result = app.complete(line[start:], line, start, len(line))
    # cmd2 uses the error field for normal argument hints when no values match.
    assert not result.error or result.error.startswith("Hint:")
    return tuple(value.rstrip() for value in result.to_strings())


@pytest.mark.parametrize(
    "line",
    [
        "inquiry RU-",
        "get_grant RU-",
        "get_priority_frequencies RU-",
        "set_priority_frequencies --serial-number RU-",
    ],
)
def test_serial_choices(app, line):
    assert complete(app, line) == ("RU-A", "RU-B")
    app.client.get_cbsd_states.assert_called_once_with(timeout=0.5)
    assert complete(app, line + "A") == ("RU-A",)
    assert app.client.get_cbsd_states.call_count == 1


@pytest.mark.parametrize("command", ["relinquish", "deregister"])
def test_identifiers_and_repeated_arguments(app, command):
    assert complete(app, f"{command} handle-") == ("handle-A", "handle-B")
    assert complete(app, f"{command} RU-A RU-") == ("RU-B",)


def test_command_flag_and_help_completion(app):
    assert complete(app, "hea") == ("heartbeat",)
    assert complete(app, "heartbeat --f") == ("--force",)
    assert complete(app, "states --h") == ("--help",)
    assert complete(app, "help hea") == ("heartbeat",)
    assert "shell" not in complete(app, "sh")
    app.client.get_cbsd_states.assert_not_called()


@pytest.mark.parametrize(
    "prefix", ["set_sectors ", "signin ID Name --key ", "cbsd_resign_data ID Name -k "]
)
def test_file_completion(app, tmp_path, prefix):
    path = tmp_path / "config.json"
    path.write_text("{}")
    assert str(path) in complete(app, prefix + str(tmp_path / "conf"))


def test_completion_failure_is_quiet_and_recovers(app, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(cli, "monotonic", lambda: now[0])
    app.client.get_cbsd_states.side_effect = RuntimeError("server unavailable")
    assert complete(app, "inquiry RU-") == ()
    assert complete(app, "inquiry RU-") == ()
    assert app.client.get_cbsd_states.call_count == 1
    now[0] += 6
    app.client.get_cbsd_states.side_effect = None
    assert complete(app, "inquiry RU-") == ("RU-A", "RU-B")
    now[0] += 6
    app.client.get_cbsd_states.side_effect = RuntimeError("server busy")
    assert complete(app, "inquiry RU-") == ("RU-A", "RU-B")
    assert not app.stdout.getvalue()


def test_refresh_removes_devices_and_states_seeds_cache(app):
    assert complete(app, "inquiry RU-") == ("RU-A", "RU-B")
    app.client.get_cbsd_states.return_value = []
    app._completion_next_refresh = 0
    assert complete(app, "inquiry RU-") == ()
    app.client.get_cbsd_states.return_value = [
        {"serial": "NEW", "handle": "NEW", "state": "GRANTED"}
    ]
    app.onecmd_plus_hooks("states")
    app.client.get_cbsd_states.reset_mock()
    assert complete(app, "inquiry N") == ("NEW",)
    app.client.get_cbsd_states.assert_not_called()
    assert "NEW" in app.stdout.getvalue()


def test_manual_serial_not_restricted_to_choices(app):
    app.client.spectrum_inquiry.return_value = []
    app.onecmd_plus_hooks("inquiry NOT-YET-DISCOVERED")
    app.client.spectrum_inquiry.assert_called_once_with(
        serial_number="NOT-YET-DISCOVERED"
    )


@pytest.mark.parametrize("command", ["quit", "exit"])
def test_exit_closes_channel(app, command):
    assert app.onecmd_plus_hooks(command)
    app.client.close.assert_called_once()


def test_registration_invalidates_completion_cache(app):
    complete(app, "inquiry RU-")
    app.client.register.return_value = []
    app.onecmd_plus_hooks("register")
    app.client.get_cbsd_states.return_value = [{"serial": "NEW", "handle": "new"}]
    assert complete(app, "inquiry N") == ("NEW",)


def test_interactive_parsers_and_framework_version(app):
    assert cmd2.__version__ == "4.2.0"
    assert app.prompt == "sas> "
    for name, parser in vars(cli.GrpcCLI).items():
        if name.endswith("_parser"):
            assert isinstance(parser, cmd2.Cmd2ArgumentParser)


def test_completion_deadline_is_only_for_lookup():
    client = GrpcSASClient.__new__(GrpcSASClient)
    client.stub = Mock()
    response = messages_pb2.ConnectionCommMsg(
        routing_message=messages_pb2.RoutingMsg(
            response=messages_pb2.ResponseMsg(
                sas_response=sas_messages_pb2.SasResponse(
                    success=True, cbsd_states=sas_messages_pb2.CBSDStatesResponse()
                )
            )
        )
    )
    client.stub.OpenConnection.side_effect = lambda *args, **kwargs: iter([response])
    assert client.get_cbsd_states(timeout=0.5) == []
    assert client.stub.OpenConnection.call_args.kwargs["timeout"] == 0.5
    assert client.get_cbsd_states() == []
    assert client.stub.OpenConnection.call_args.kwargs["timeout"] is None


def test_actual_tab_key_in_terminal():
    import pexpect

    env = dict(os.environ, PROMPT_TOOLKIT_NO_CPR="1", TERM="xterm-256color")
    code = (
        "from oran_sas.start_grpc_cli import GrpcCLI; "
        "GrpcCLI(host='localhost', persistent_history_file='').cmdloop()"
    )
    child = pexpect.spawn(
        sys.executable, ["-c", code], env=env, encoding="utf-8", timeout=15
    )
    try:
        child.expect("sas>")
        child.send("hea\t")
        child.expect("heartbeat")
        child.sendline(" --help")
        child.expect("--force")
        child.sendline("quit")
        child.expect(pexpect.EOF)
    finally:
        child.close(force=True)
    assert child.exitstatus == 0


@pytest.mark.parametrize(
    ("address", "arguments", "expected_port"),
    [
        (None, [], 50053),
        ("[::]:50153", [], 50153),
        ("[::]:50153", ["--port", "50253"], 50253),
    ],
)
def test_cli_port_default_and_overrides(monkeypatch, address, arguments, expected_port):
    if address is None:
        monkeypatch.delenv("GRPCADDRESS", raising=False)
    else:
        monkeypatch.setenv("GRPCADDRESS", address)
    monkeypatch.setattr(sys, "argv", ["sas-cli", *arguments])
    constructor = Mock()
    monkeypatch.setattr(cli, "GrpcCLI", constructor)
    cli.main()
    assert constructor.call_args.kwargs["host"] == "localhost"
    assert constructor.call_args.kwargs["port"] == expected_port
    constructor.return_value.cmdloop.assert_called_once()
