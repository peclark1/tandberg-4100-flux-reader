# QFX capture format v1
File = "QFX1" + u32 LE header length + JSON header (tick_hz, cpu_hz, device, channels, note, host_time) + packet stream.
Packet = 0xA5, type u8, length u16 LE, payload.
| type | payload |
|---|---|
| 0x01 FLUX | u16 LE tick deltas; 0x0000 = escape, next two u16 = u32 delta (lo, hi) |
| 0x02 AUX | {u32 cyc_lo, u32 cyc_hi, u32 pin_state}[] — CPU-cycle timestamps |
| 0x04 TEXT | UTF-8 |
| 0x05 OVERRUN | u32 edges lost |
| 0x06 FLUXBASE | u64 absolute tick for following FLUX deltas |
| 0x07 CAPT16 | raw u16 capture register values, one per edge |
| 0x08 BEACON | u32 edges_total, u64 cpu_cycles, u16 live counter — every ~200 us |
CAPT16 timing is reconstructed with beacons (fluxio._resolve_capt16): exact across gaps of any length.
