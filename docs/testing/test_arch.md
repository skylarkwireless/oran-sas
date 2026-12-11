# Testing architecture

The unit suite exercises the domain proxy's spectrum selection, V3 hardware
adapter, gRPC client and certificate test command. Tests use simulated devices,
recorded spectrum inquiry responses and offline transports. Run them from the
repository root with `task test:unit`.

For a protocol test, the domain proxy connects to the WInnForum test SAS using
the test certificates. The operator drives the domain proxy through its gRPC
CLI and follows the selected procedure. [Running tests](running.md)
