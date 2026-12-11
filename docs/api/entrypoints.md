# Console commands

Installing the package provides four commands. From a source checkout, prefix each command with `uv run`.

| Command | Purpose |
| --- | --- |
| `sas-server` | Run the Domain Proxy. Select `--hw-version v3sim` for simulated radios or `v3` for a live O-RAN Agent. |
| `sas-cli` | Connect to a running proxy. Use `states` to inspect device state or `help` to list commands. |
| [`sas-sign-cbsds`](../scripts/sas-sign-cbsds.md) | Prepare registration data for devices discovered by the proxy. |
| [`sas-certs`](../scripts/sas-certs.md) | Prepare certificate bundles and test a signed registration against a provider. |

The server listens on port 50053 by default. Use `sas-server --port PORT` and `sas-cli --host HOST --port PORT` to select another port. Run either command with `--help` for its options.

## Server entry point

::: oran_sas.start_grpc_server

## Interactive client entry point

::: oran_sas.start_grpc_cli
