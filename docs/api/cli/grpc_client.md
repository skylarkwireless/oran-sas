# Python gRPC client

`GrpcSASClient` sends commands to a running Domain Proxy. This example queries the local simulator on the default gRPC port and closes the channel when finished.

```python
from oran_sas.cli.grpc_client import GrpcSASClient

client = GrpcSASClient(host="localhost", port=50053)
try:
    for device in client.get_cbsd_states():
        print(device["serial"], device["state"])
finally:
    client.close()
```

::: oran_sas.cli.grpc_client
