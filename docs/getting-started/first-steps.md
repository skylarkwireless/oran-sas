# Try the installed package

With `oran-sas` installed in a Python virtual environment, you can try device
discovery without a checkout, radio hardware, or SAS provider credentials.
In an empty directory, create an inventory for one example radio and a proxy
configuration that uses a local SAS endpoint:

```sh
cat > devices.yaml <<'YAML'
devices:
  - serial: demo-radio-1
YAML
cat > sas_config.yaml <<'YAML'
sas_endpoint:
  host: localhost
  port: 9000
YAML
sas-server --hw-version v3sim --sim-config devices.yaml --config sas_config.yaml --no-auto-loop
```

Leave the server running. Open a second terminal with the same virtual
environment active, run `sas-cli`, and enter `cbsds_list`. You should see
`demo-radio-1`. Enter `quit` to leave the CLI and press Ctrl-C in the server
terminal to stop it. Missing provider credentials are expected during this
discovery-only exercise.

To exchange SAS messages, configure a test harness or your provider's endpoint
and certificates. [Provider configuration](../data_files/config.md)
