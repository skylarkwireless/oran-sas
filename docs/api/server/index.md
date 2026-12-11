# Server modules

A request from the CLI arrives at `RoutingService.OpenConnection`. The [gRPC handler](grpc_handler.md) decodes the command and calls the [SAS handler](sas_handler.md).

- [Messages](messages.md) build SAS protocol requests and apply provider responses to device and grant state.
- [SAS client](sas_client.md) connects to the provider over HTTPS using the configured certificates.
- [Hardware](hardware.md) discovers radios, applies grants, and controls transmission for the live adapter and simulator.
- [Configuration and persistence](config_manager.md) load operator settings and save runtime state.
- [State types and utilities](utils.md) define the states used throughout the proxy.
