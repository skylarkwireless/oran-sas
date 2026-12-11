# Provider certificates

To connect the domain proxy to a SAS provider, obtain a client certificate
and matching private key for your deployment. Set their paths, the provider
CA bundle, the revocation list source, and the SAS endpoint in
[`sas_config.yaml`](../data_files/config.md). You can use the filenames your
provider supplies. If your certificates are already in PEM format and your
client chain and CA bundle are ready, this completes certificate setup.

## Using the optional certificate helper

If your client and server use the same CA chain, place the client certificate
in `client.pem`, its intermediate CA in `intermediate-ca.pem`, and the root
CA in `root-ca.pem`. Run `uv run sas-certs ~/certs --validate` to assemble
`client-chain.pem` and `provider-ca.pem`. The helper needs all three inputs
before it replaces either output. Check the CA trust and expiration with
your provider. For different client and server CAs, configure the
provider-supplied bundles directly.

To install those two bundles and the matching `client.key`, run
`uv run sas-certs ~/certs --install` with write access to
`/etc/ssl/certs/` and `/etc/ssl/private/`. Use `--check` to check whether
the installed files exist.

When upgrading an existing installation, set the paths to your existing files
in `sas_config.yaml`. To continue using the optional helper, supply the input
names listed above for `--validate` or the ready-made bundles and key for
`--test` and `--install`. Obtain any new CSR using your certificate issuer's
instructions. The obsolete `--gen-csr` option has been removed.

## Test a signed registration

The command below sends the signed request to the development SAS at
`test.sas.goog`. Use test registration data for this example.

```bash
uv run sas-certs ~/certs --test --registration-file ~/signed-registration.json
```

**To register devices with the live Federated Wireless SAS**, add
`--production`. This sends the request to `spectrum-connect.federatedwireless.com`.
Earlier versions chose the destination from certificate filenames. The helper
now uses the development endpoint unless you pass `--production`.
The endpoint in `sas_config.yaml` applies only to the proxy.

Supply a JSON object with a nonempty `registrationRequest` array. Each entry
must include `cpiSignatureData` with `protectedHeader`, `encodedCpiSignedData`
and `digitalSignature`. The command succeeds when the provider accepts every
entry. Treat the signed request and response as operator data.
