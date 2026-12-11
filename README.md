# O-RAN SAS Domain Proxy

The domain proxy manages Citizens Broadband Radio Service Devices (CBSDs). It
exchanges registration, inquiry, grant and heartbeat messages with a Spectrum
Access System (SAS). The proxy includes a radio simulator and exposes a gRPC interface for the
interactive CLI.

## Install the Python package

The public release targets Python 3.12 through 3.14. In a virtual environment,
install the package and check the server and CLI options:

```bash
python -m pip install oran-sas
sas-server --help
sas-cli --help
```

To inspect a standalone simulator inventory, follow the
[first steps guide](https://github.com/skylarkwireless/oran-sas/blob/main/docs/getting-started/first-steps.md).

For the Docker quick start and example configuration files, clone the
[GitHub repository](https://github.com/skylarkwireless/oran-sas).

## Quick start

From the repository root, build and start the simulator with Docker Compose.
The image generates the Python gRPC bindings during the build.

```bash
docker compose up --build -d
docker compose logs -f sas-server-sim-v3
```

Once the log says `SAS Manager server started successfully`, press Ctrl-C to
leave the logs. Open the CLI with `docker compose run --rm sas-cli`.

```text
sas> cbsds_list
sas> states
sas> quit
```

The example lists three simulated radios, `PP1A000001` through `PP1A000003`.
You can inspect them without SAS credentials. The server also attempts provider
authentication, so credential or revocation-list configuration messages are expected in this setup.
Run `docker compose down` to stop it. The `sas_data` volume retains the
simulator configuration and database.

## Run from source

Use Python 3.12, 3.13 or 3.14. From the repository root, install the
package with `python -m pip install .` or set up an editable development
environment with uv. Both generate the Python gRPC bindings from the schemas.

```bash
uv sync --locked
```

For type checking, `task proto` generates type stubs alongside the Python
modules in `src/oran_sas/gen/`. To start a local simulation, follow the instructions
for a separate simulator config and state directory. [Simulator guide](docs/sim/guide.md)

To inspect a running server, use `uv run sas-cli --host localhost --port 50053`.
Type `help` to list commands. Tab completes commands, options and device
identifiers.

## Connect to live radios

Live V3 mode requires Skylark’s proprietary O-RAN Agent. This release includes
the client adapter only. If you use a different radio controller, see
[`V3Hardware`](src/oran_sas/server/hardware.py) for an example of how to
implement the proxy’s `Hardware` interface. The simulator runs independently.

Stop the simulator before starting the live server. Both use host networking
and listen on port 50053 by default. The live server connects to the O-RAN
Agent at `localhost:50051` by default.

Prepare a writable `~/sas_config.yaml` with the SAS endpoint and certificate
paths for your deployment. Configure one source for the provider’s certificate
revocation list under `certificates`: a mounted file (`crl_file`) or a URL
(`crl_url`). The repository includes an example in
[the provider configuration guide](docs/data_files/config.md). Compose mounts `~/certs` read-only and
stores the live database in the separate `sas_live_data` volume. Grant the
container user write access to the config and read access to the certificates
and private key. After the file and directory exist, check the container UID
and group with `docker compose run --rm sas-server-v3 id`.

```bash
docker compose up --build -d sas-server-v3
docker compose logs -f sas-server-v3
```

Use the CLI after the server starts. Run `docker compose stop sas-server-v3`
before restarting the simulator. To use the native server, run
`uv run sas-server --hw-version v3`. For development with host source mounted,
use `task server:dev:docker` and `task cli:dev:docker` in separate terminals.

## Development checks

```bash
task test:unit
uv run --locked ruff format --check .
uv run --locked ruff check --no-fix .
uv build
uv run --locked --group docs mkdocs build
```

The test task generates bindings and runs the standalone unit suite.
`uv build` generates the bindings for the wheel and source archive. Build
the docs from a Git checkout so MkDocs can read revision history. Its output is in `site/`. Run `task --list-all` to list available tasks. [Testing guide](docs/testing/running.md)

## Contributors

Shaheer Mirza wrote the original Python SAS client on which this project is
based. See the [full list of contributors](CONTRIBUTORS.md).

## License

Licensed under BSD-3-Clause-Open-MPI. [License text](LICENSE)
