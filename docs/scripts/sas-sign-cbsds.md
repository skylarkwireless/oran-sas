# Prepare CBSD registrations

`sas-sign-cbsds` reads the devices discovered by a running Domain Proxy, prepares one registration record per device, and writes the records back through gRPC. Enter `register` at the `sas-cli` prompt when you are ready to submit the records to the SAS provider.

Pass the FCC ID printed on the equipment with `--fcc-id` and the installation JSON path with `--installation-file`. Both inputs are required in both modes. Use this command when every discovered device shares the FCC ID and installation parameters. For different installations, submit per-device records with `GrpcSASClient.set_cbsd_registrations()`.

Supply one JSON object containing the fields below. Use JSON numbers for coordinates, height and antenna settings, and a JSON boolean for indoor deployment. The [simulator fixture](../testing/dreg2-installation.json) shows the format using synthetic values.

| Field | Value |
| --- | --- |
| `latitude`, `longitude` | WGS84 coordinates in decimal degrees |
| `height`, `heightType` | Height in meters and its reference, `AGL` or `AMSL` |
| `indoorDeployment` | `true` for indoor or `false` for outdoor |
| `antennaAzimuth`, `antennaDowntilt`, `antennaBeamwidth` | Antenna heading, downtilt and beamwidth in degrees |
| `antennaGain` | Antenna gain in dBi |

## Local CPI signing

Supply your SAS account ID and the name and ID of the Certified Professional Installer (CPI). Pass the CPI private key with `--key`. Set `FCC_ID` to the equipment FCC ID for the example below.

```bash
uv run sas-sign-cbsds --installation-file installation.json --fcc-id "$FCC_ID" --user-id "$SAS_USER_ID" --cpi-id "$SAS_CPI_ID" \
  --cpi-name "$SAS_CPI_NAME" --key ~/certs/cpi_privkey.key
```

You can also export `SAS_USER_ID`, `SAS_CPI_ID`, and `SAS_CPI_NAME` and omit the corresponding flags. An explicit flag takes precedence. The helper connects to `localhost:50053` by default. Use `--host` and `--port` to select another proxy.

## Provider pre-registration

Use `--multi-reg` for devices that were pre-registered through the provider portal. This mode writes registration records without a local CPI signature and requires the SAS account ID. The current command still opens the key file, so the path selected by `--key` must be readable. See [multi-step registration](../guides/multi_reg.md).
