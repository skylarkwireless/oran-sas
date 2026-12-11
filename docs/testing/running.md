# Running tests

## Unit tests

From the repository root, run:

```bash
task test:unit
```

The task generates the gRPC bindings, installs the locked test dependencies,
and runs pytest. The JUnit report is written to `test-report.xml`.

## WInnForum D.REG.2 with two simulated CBSDs

This procedure exercises multi-step registration over mutual TLS with the
official CBSD harness (release 1.0.0.3). Two V3 simulated devices register
through one domain proxy.
RF power measurements require physical radios and lab equipment.
[Official harness source](https://github.com/Wireless-Innovation-Forum/Citizens-Broadband-Radio-Service-Device/tree/774165ec7d846239aa049e56bd5d09b60a369d1c)

### Prepare the harness

Use a test host with Git, uv, Task, Python 3.12, OpenSSL 3 or later, and Docker
with Linux/amd64 support. Run these commands from the domain proxy repository
in a POSIX shell. Keep this shell open for the domain proxy commands below.

```sh
uv sync --locked --group test
task proto
DP="$PWD/.venv/bin"
CASE=$(mktemp -d)
cp docs/testing/dreg2-installation.json "$CASE/installation.json"
cd "$CASE"
git clone https://github.com/Wireless-Innovation-Forum/Citizens-Broadband-Radio-Service-Device.git upstream
git -C upstream checkout --detach 774165ec7d846239aa049e56bd5d09b60a369d1c
cp -R upstream/CBRS_Mock_SAS_Python_Master/cbrsPython-master harness
```

Generate a short-lived test CA and separate leaf certificates for the SAS and
domain proxy. Include the loopback address in the server certificate for this local test.

```sh
umask 077
openssl req -new -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Test CA' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout ca.key -out ca.pem
for role in server client; do
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=Test-$role" -keyout "$role.key" -out "$role.csr"
  printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature,keyEncipherment' \
    'authorityKeyIdentifier=keyid,issuer' 'subjectKeyIdentifier=hash' "extendedKeyUsage=${role}Auth" > "$role.ext"
  if [ "$role" = server ]; then printf '%s\n' 'subjectAltName=IP:127.0.0.1,DNS:localhost' >> "$role.ext"; fi
  openssl x509 -req -in "$role.csr" -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 -extfile "$role.ext" -out "$role.pem"
done
openssl verify -x509_strict -CAfile ca.pem server.pem client.pem
```

Create an empty certificate revocation list (CRL) signed by the test CA.
The proxy checks it before connecting to the harness.

```sh
touch ca-index.txt
cat > crl.cnf <<'EOF'
[ca]
default_ca = test_ca
[test_ca]
database = ca-index.txt
certificate = ca.pem
private_key = ca.key
default_md = sha256
default_crl_days = 2
EOF
openssl ca -gencrl -config crl.cnf -out ca.crl.pem
```

Set `hostIp` in `harness/Configuration/conf.xml` to `0.0.0.0` so the container
can receive connections. Keep the default port (5000) and certificate filenames.
The Docker port mapping below exposes the harness on host loopback only.

```sh
cp server.pem harness/certificates/sas_certificate.pem
cp server.key harness/certificates/sas_private_key.key
cp ca.pem harness/certificates/rootCA_certificate.pem
cp harness/certificates/cpicert.pem harness/certificates/cpi_certificate.pem

docker run -d --platform linux/amd64 --name dreg2 -p 127.0.0.1:15000:5000 python:2.7.18-buster sleep infinity
docker cp harness dreg2:/harness
docker cp upstream/requirements.txt dreg2:/requirements.txt
docker exec dreg2 python -m pip install -r /requirements.txt
```

Start the harness in a second terminal. Enter `WINNF.FT.D.REG.2` without the
CSV extension, then `no` at the optional log-folder prompt. Leave it running.

```sh
docker exec -it -w /harness dreg2 python -u cbrsPython/controllers/StartOfProject.py
```

### Register the simulated devices

In the first shell, create the configurations below. The serials come from
`Configuration/CBSDconfig/cbsdc1.xml` and `cbsdc2.xml` in the harness.
The fresh case directory also holds the domain proxy's state database.
Run on an isolated test host because the gRPC server listens on all interfaces.

```sh
cat > devices.yaml <<'YAML'
devices:
  - serial: D823956047
  - serial: D823634126
YAML
cat > config.yaml <<YAML
sas_endpoint: {host: 127.0.0.1, port: 15000}
certificates:
  client_cert: "$CASE/client.pem"
  client_key: "$CASE/client.key"
  server_cert: "$CASE/ca.pem"
  crl_file: "$CASE/ca.crl.pem"
YAML

"$DP/sas-server" --hw-version v3sim --config "$CASE/config.yaml" --sim-config "$CASE/devices.yaml" \
  --port 50053 --no-auto-loop > dp.log 2>&1 &
dp_pid=$!
```

Sign the registrations with the synthetic installation fixture, test installer details and the matching public
harness **test** CPI key. Wait for the gRPC server to accept connections, then install the registrations.

```sh
"$DP/python" - <<'PYTHON'
import grpc

with grpc.insecure_channel("localhost:50053") as channel:
    grpc.channel_ready_future(channel).result(timeout=25)
PYTHON
"$DP/sas-sign-cbsds" --host localhost --port 50053 --user-id public-test --fcc-id TEST-FCC-ID \
  --installation-file "$CASE/installation.json" --cpi-id test-cpi --cpi-name 'Simulated Installer' --key harness/certificates/UUT/CPI/cpicertprivkey.key

"$DP/python" - <<'PYTHON'
from oran_sas.cli.grpc_client import GrpcSASClient

client = GrpcSASClient(host="localhost", port=50053)
try:
    assert len(client.get_cbsd_registrations()) == 2
    client.reset()
    rows = client.register()
    print(rows)
    assert len(rows) == 2 and all(row[2] == "CBSD_STATE_REGISTERED" for row in rows)
finally:
    client.close()
PYTHON
```

### Record the result

The harness asks whether each CBSD transmitted RF. In this simulator-only
setup, enter `n` at the CBSD1 prompt and `n` at the CBSD2 prompt. At the
separate comments prompt, record that the run used simulated devices and
physical RF was not measured. Wait for the harness to print
`WINNF.FT.D.REG.2 is - passed`. From the first shell, save its text log
before stopping the processes:

```sh
docker cp dreg2:/harness/Logs/LogsPerTest ./case-logs
kill "$dp_pid"
docker rm -f dreg2
```
