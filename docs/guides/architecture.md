# Codebase architecture

The domain proxy serves two gRPC connections with different roles. It accepts
commands from the SAS CLI and connects as a client to the V3 O-RAN Agent for
radio discovery and control. A separate HTTPS client exchanges CBRS protocol
messages with the SAS provider.

## From CLI command to device state

1. `sas-cli` uses `GrpcSASClient` to send a command over the bidirectional
   `RoutingService.OpenConnection` stream. `sas-server` dispatches the SAS
   request through `SASMessageHandler`.
2. `SASHandler` coordinates discovery, registration, spectrum inquiry and
   grant management. The hardware interface routes radio operations to the
   O-RAN Agent. In `v3sim` mode, it uses the devices in the simulator YAML.
3. Protocol message handlers build requests, process SAS responses and update
   each CBSD. The SAS client uses the configured provider endpoint and TLS
   credentials. The CLI receives a gRPC response for its original command.
4. The configuration manager loads and saves YAML. The proxy persists device
   state in `state.db` beside that file, so restarting with the same config
   directory reuses the database.

The server's periodic loop discovers radios, retries authentication and
maintains eligible grants and heartbeats. Use `--no-auto-loop` to drive the
protocol from the CLI during a test. [Server API](../api/server/index.md)

## Registration and spectrum access

Registration supplies device and installation details to the SAS. The signing
helper can attach a CPI signature, or an installer can prepare a record using
the provider's multi-step procedure. A successful registration yields a
CBSD ID. A spectrum inquiry identifies available frequencies, a grant assigns
operating parameters, and heartbeat responses govern authorization to transmit.
The proxy can relinquish a grant and deregister a device.

See [multi-step registration](multi_reg.md) and the
[radio simulator guide](../sim/guide.md) for the corresponding CLI workflows.
