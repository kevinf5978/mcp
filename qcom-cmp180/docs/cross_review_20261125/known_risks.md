# Known risks (primary agent only — NOT sent to reviewer)

1. Server exit / agent closed → QMSL disconnect: whether DUT keeps transmitting in FTM is unverified (bench).
2. CMP180 web GUI in remote mode may lock or stop updating (cf. CMW SYST:DISP:UPD ON) — unverified.
3. After SCPI config, web GUI may not switch to the measured application/view — unverified.
4. Web GUI login / authentication requirement unknown.
5. PyInstaller exe antivirus false positives in enterprise environments.
6. QMSL API differences across DLL versions; exe bitness must match DLL.
7. WLAN KW option name unknown.
8. library1 filename matching: naming rule coverage, and number of frames per library waveform needed to compute PER (packet_count = frames × repetitions).
9. Concurrent access: two agents / two server instances to the same DUT or CMP180.
10. Long tool calls (generation, many packets) vs agent tool-call timeouts.
11. Opening the default browser from a stdio server process may be blocked in sandboxed agents.
12. Path loss / expected nominal power / trigger settings not yet in tool parameters.

## Facts found while reviewer runs (winiqsim2-mcp docs)
- WLAN play options: CMP-KW350 (a/b/g/n/p/ac), KW351 (ax), KW352 (be), KW353 (bn) — CMP180_LOOPBACK_SCPI_20261112.md:342. Whether 11ax needs KW350+KW351: not found (:349).
- After loading, `SOURce:GPRF:GEN1:ARB:FILE:OPTion?` returns required options; missing option → reliability 23 (:349).
- CMP-KW101 on-instrument waveform creator: WinIQSIM2 command set over raw socket port 5124 (:103) → possible fallback without PC-side WinIQSIM2 (user decision).
