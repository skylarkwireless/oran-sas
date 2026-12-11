# O-RAN SAS Domain Proxy

The domain proxy connects CBRS radios to a Spectrum Access System (SAS). The
built-in simulator runs on its own. Live V3 mode requires Skylark’s proprietary
O-RAN Agent, which this project does not supply. Operators inspect device state and manage registration through
the gRPC CLI.

## Quick start

From the repository root, start the simulator and follow its logs.

```bash
docker compose up --build -d
docker compose logs -f sas-server-sim-v3
```

When the server reports that it has started, press Ctrl-C to leave the logs
and run `docker compose run --rm sas-cli`. Enter `cbsds_list` to list the
three example radios, `states` to inspect them and `quit` to exit. Stop the
simulator with `docker compose down`. [Run the simulator from source](sim/guide.md)

## Guides

- Follow the path of a command from the CLI through the proxy to the SAS or radio. [Codebase architecture](guides/architecture.md)
- Prepare a device registration using your SAS provider's installation record. [Multi-step registration](guides/multi_reg.md)
- Run local tests or prepare for SAS protocol testing. [Running tests](testing/running.md)
- Inspect Python entry points, server components and client methods. [API reference](api/index.md)
