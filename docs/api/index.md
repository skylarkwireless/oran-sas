# Domain Proxy API

The Domain Proxy manages Citizens Broadband Radio Service Devices (CBSDs) on behalf of a Spectrum Access System (SAS) user. It sends registration requests, spectrum inquiries, grant requests, and heartbeats to the SAS provider over HTTPS. Applications control the proxy through its separate gRPC interface.

Start with the [console commands](entrypoints.md) to run the server and inspect simulated radios. To integrate an application, use the [Python gRPC client](cli/grpc_client.md). To follow what happens to a request inside the proxy, see the [server modules](server/index.md).
