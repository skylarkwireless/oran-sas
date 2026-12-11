# Radio hardware

`Hardware` defines how the proxy discovers radios, applies spectrum settings, and enables or blocks transmission. Use `V3Hardware` as a reference when implementing this interface for another controller. Its live backend is Skylark’s proprietary O-RAN Agent, which this project does not supply. `V3HardwareSim` implements the same operations for simulated radios.

::: oran_sas.server.hardware
