# Multi-step CBSD registration

Use multi-step registration when the SAS provider already holds the installation
record for each Citizens Broadband Radio Service Device (CBSD). The proxy
submits a registration request over its SAS connection. The provider matches
the request to its installation record and returns a CBSD ID on success.

## Prepare the records

1. Complete the provider's installation and Certified Professional Installer
   (CPI) approval process for each device. Use the actual installation
   parameters, FCC ID, serial number and SAS account for that device.
2. Configure the domain proxy with its SAS endpoint and client credentials.
   Start the server and enter `cbsds_list` in the CLI. Match the discovered
   serial numbers to the approved records.
3. Save the approved installation parameters as `installation.json`. All
   discovered devices must share these installation values and the equipment
   FCC ID when using this helper. See the [installation file format](../scripts/sas-sign-cbsds.md).

## Submit and verify

From a shell in the checkout, set `FCC_ID` to the equipment FCC ID shared by the devices and `SAS_USER_ID` to the provider account ID,
then load the registration data into the running proxy.

```bash
uv run sas-sign-cbsds --multi-reg --installation-file installation.json --fcc-id "$FCC_ID" --user-id "$SAS_USER_ID"
```

This mode omits the local CPI signature. The current helper still opens the
file at `~/certs/cpi_privkey.key` or the path specified by `--key`.
Use `--host` and `--port` if the gRPC server is elsewhere.

In a connected CLI, inspect the prepared records, send the registration and
check the result.

```text
sas> cbsd_registration_list
sas> register
sas> states
```

Confirm the successful registration and CBSD ID with your SAS provider. For
registrations that include a locally signed CPI payload, see the
[signing command](../scripts/sas-sign-cbsds.md).
