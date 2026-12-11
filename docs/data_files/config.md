# Configure the SAS provider

By default, the domain proxy reads `~/sas_config.yaml`. The starter points to
`localhost:9000` for a local SAS test endpoint. To connect to a provider,
set its hostname, port and paths to files available to the server process.

```yaml
sas_endpoint:
  host: sas.example.org
  port: 443

certificates:
  client_cert: ~/certs/client-chain.pem
  client_key: ~/certs/client.key
  server_cert: ~/certs/provider-ca.pem
  crl_file: ~/certs/provider.crl.pem
```

For the outbound SAS connection, `client_cert` contains your client certificate
chain, `client_key` is its matching private key, and `server_cert` contains
the CA certificates used to verify the provider. Configure exactly one
certificate revocation list source: a local `crl_file` or a `crl_url`.

When upgrading from a release with a built-in provider hostname or certificate
filenames, set those values explicitly to continue using that deployment.
Existing explicit filenames and CRL URLs continue to work. To use a URL with
the starter configuration, replace the entire `crl_file` line with `crl_url`.

For `sas-server --secure`, set `certificates.grpc_server_cert` to the gRPC
server's certificate chain and `certificates.server_key` to its matching
private key. The certificate must permit TLS server authentication and
include the CLI's target hostname or IP address in its subject alternative
names. For `sas-cli --secure`, set `certificates.grpc_ca` to the CA bundle
that issued the gRPC server certificate. The CLI also loads the configured
client certificate and key. Existing configurations that omit these new
fields use `server_cert` for the gRPC server identity and `client_cert`
for the CLI's trusted roots.
