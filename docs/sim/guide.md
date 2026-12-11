# Run the radio simulator

V3 simulation replaces the O-RAN Agent with an in-process model of the radios.
The gRPC server, client, database and SAS provider connection use the same code
as a live deployment. Device discovery works without a SAS endpoint. Registration
and grants require a provider or a SAS test harness.

## Start a local server

From the repository root, install the locked dependencies and generate the
gRPC bindings. Keep simulator state in a separate directory. This example
uses a loopback SAS endpoint so authentication stays local.

```bash
uv sync --locked
task proto
sim_dir=$(mktemp -d)
cat > "$sim_dir/sas_config.yaml" <<'YAML'
sas_endpoint:
  host: localhost
  port: 9000
YAML
uv run sas-server --hw-version v3sim --sim-config config/device_sim_v3.yaml \
  --config "$sim_dir/sas_config.yaml" --no-auto-loop
```

The server attempts SAS authentication during initialization. Missing
credentials or an unavailable test endpoint can produce an authentication
error while the gRPC service still starts. `--no-auto-loop` disables the
periodic protocol cycle. Wait for `SAS Manager server started successfully`
before connecting.

## Inspect the radios

In a second terminal, run `uv run sas-cli` from the same checkout.

```text
sas> cbsds_list
sas> states
sas> quit
```

The bundled hardware config defines these devices. To change them, pass a
different YAML file to `--sim-config`.

```yaml
devices:
  - serial: PP1A000001
  - serial: PP1A000002
  - serial: PP1A000003
```

Stop the server with Ctrl-C. To resume the same simulation, restart it with
the same config path. The proxy stores device state in `state.db` beside
that config.

## Exercise the SAS protocol

Set `sas_endpoint` and the certificate paths in the proxy config for your
test provider. The radio inventory stays in the separate `--sim-config` file.
Prepare registration data for the simulated serials before issuing `register`
and `inquiry`. Check `states` after each operation. A spectrum inquiry reports
available frequencies. Grant and heartbeat responses determine authorization.

For CPI signing and provider-assisted registration, see the
[signing command](../scripts/sas-sign-cbsds.md) and
[multi-step registration guide](../guides/multi_reg.md).
