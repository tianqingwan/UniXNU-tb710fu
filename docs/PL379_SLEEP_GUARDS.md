# PL379 sleep checks

## Scope

PL378 booted on B. One attended, open-cover 15-second E3 attempt ended with a black screen and manual recovery. Only preparation was captured. The last instruction, wake source and physical residency remain unknown. Repeat hardware trials are on hold.

The hypothesis is that a valid Prepare can go stale during display shutdown, storage parking, vote programming or an inline return. The shortest offline check injects one change at each boundary, verifies that the next PSCI request is vetoed and inspects the actual rollback and evidence. A successful host check establishes only those software properties.

Merge `e2b8b07` combines `b688073` with board dev `7103b17` from base `e01cf32`. The merge retains the local power profiles, tagged CPU and GPU handoff, dual-link display verification and sticky fault latch. It includes the upstream lit-only GPU frame windows, serialized CPU votes, per-wake backlight ownership, input and pen changes, physical panel retry, sensors, camera and platform series through 0056. No change to the local B-slot marker or firmware selection.

## Entry and exit

- The ordinary open-cover policy stays E3, UFS 2 and RPMh 1. The guest request stays `0x0100c344`. The context-loss bit is clear. No automatic escalation. Untimed E3 does not claim an alarm. A timed WFI control uses the virtual timer.
- Check key routing and pending state before UFS park. Check all five driver conditions, secondary CPU status, the current RSC payload and the physical wake path again before **each** PSCI attempt. An inline return cannot reuse a previous pass. An already pending SPI 513 forces the fallback path, where the board can still consume the event. Keep isolated 513 out of both the WFI enable mask and the restore mask.
- A timed alarm must match the current owner, child enable, channel enable, trigger, latch, comparator and clock. With a one-second RTC resolution, a single remaining count gives no positive lower bound on entry time. Require at least two counts and a consistent 19.2 MHz counter interval. This does not move the deadline or guarantee that the RTC will fire.
- Resolve active RPMh values only from stable, enabled commands. Equal duplicates count once. Reject conflicting commands. Unobserved values use the existing boot template afresh. `wake_known` and `wake_template` describe the sources, without proving actual restored voltages. Verify CONTROL, message, address, data, completion and enable masks, including on re-entry.
- Verify UFS host and control readbacks. A failed restore latches the failure for the boot. Do not issue another cycle's EXIT from a stale park snapshot. This detects several failures but does not quarantine root I/O. A healthy HCS alone cannot demonstrate a healthy filesystem.

## Reading a capture

The existing PL378-named tools also read PL379. Use `python3 tools/tb710fu_pl378_once.py recover --out <existing-record-directory>` for offline replay. No live request is necessary. Keep the original directory intact. The attended path requires the new guard fields and the expected UFS/RPMh and PMIC routing profile. A historical or partial capture can still be inspected.

| Field | Interpretation |
| --- | --- |
| `guard=1`, `arm_done`, `armed_rc` | Stage 1 is refreshed in place after alarm setup. The original Prepare time and PSCI baseline are preserved. A timed arm requires done 1 and result 0. The observer saves a separate `journal-armed.json` if scheduled in time. |
| `rtc_start`, `rtc_now`, `rtc_goal` | Counter at arm, most recent check and target in whole RTC seconds. Zero can mean that the alarm was never set. |
| `checks`, `reject` | Number of final checks and wake veto detail. 0 means no wake-specific rejection, 1 route, 2 ownership, 3 child interrupt, 4 comparator, 5 clock, 6 insufficient time, 7 drift. Inspect the primary `veto` separately. |
| `irq_bits` | Accumulated PIC observations. Bit 0 is PON, bit 1 alarm, bit 2 an unreadable status or extra child. A timed RTC confirmation requires exactly 2 plus a matching wake trace. |
| `stage`, `failed_at` | 1 Prepare, 2 masked entry, 3 final LPM gate passed at least once, 4 returned, 5 restored, 6 finished, 7 cancelled, 8 failed rollback or restore. Stage 3 alone cannot prove a PSCI call. Stage 8 never advances to 5 or 6. |
| `hcs`, `parked`, `gated` | Final UFS status and outstanding work. Check `undo` and `poison` too. Bits 0–5 indicate votes, OSI, UFS, RTC, RSC deadline and key acknowledgement. |

The journal is volatile. The observer can only preserve samples it actually saw and flushed. No new use of ramoops, PMIC scratch registers, boot markers or on-disk writes in the masked owner. Key and RTC share SPI 513. The bounded WFI fallback requires a running CPU. It cannot rescue a PSCI request that never returns.

## Verification boundary

Run the host suite and replay `tests/check_tb710fu_lpm_wait.py` against the pinned ArmCpu source with and without `--sanitize`. The MMIO tests use the real sleep owner and mocked hardware. The ArmCpu harness transforms the pinned source. Neither exercises the physical platform.

Before any new device trial, independently establish recovery and a capture channel that survives the actual recovery path. Require separate authorization. For a guest power-down verdict, correlate a context-losing request, reset-vector return, PSCI power-down delta, confirmed wake and recovery in one boot and PM cycle. Report APSS, ADSP, CXSD, DDR, AOSD and energy measurements separately. `complete` describes the capture only.
