# SAS protocol messages

Each message class builds a request for one stage of the CBSD lifecycle and processes the response. For example, `Registration` records the assigned CBSD ID, and `Heartbeat` processes the provider’s authorization to transmit.

::: oran_sas.server.messages
