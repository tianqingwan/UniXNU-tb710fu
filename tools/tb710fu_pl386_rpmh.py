#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Verify sealed PL386 RPMh register observations and retain earlier records as history."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import tb710fu_pl384_rpmh as votes
import tb710fu_pl385_rpmh as prior
import tb710fu_pl387_rpmh as extended
from tb710fu_pl384_rpmh import check, evidence, fields, number


RSC = set(("v snap a0 a1 a2 seen clear en0 en1 en2 en3 wait0 wait1 wait2 wait3 "
           "payload armed unwind restored").split())
TCS_WRITTEN = 1 << 11
WIRELESS = set("boot_pre boot_err boot_detail pre off on enter_err detail exit_err exit_detail".split())


def registers(raw):
    j = fields(raw, "lpm_journal")
    values = {k[4:]: number(v) for k, v in j.items() if k.startswith("rsc_")}
    if not values:
        return None
    check(set(values) == RSC and values["v"] == 1, "partial or unsupported RSC record")
    return values


def hardware(j, registers, endpoint):
    """Replay the exact readbacks. Never impute slot contents from an earlier boot sample."""
    plan = endpoint["plan"]
    if registers is None:
        return dict(status="not_recorded")
    hw = registers
    if not plan:
        check(not any(hw[k] for k in RSC if k != "v") and not endpoint["at"] and
              not (int(j.get("ready", 0)) & TCS_WRITTEN), "unexpected RSC activity without plan")
        return dict(status="no_sleep_table")
    check(hw["snap"] == 1 and number(j["ready"]) & TCS_WRITTEN and
          number(j["required"]) & TCS_WRITTEN, "missing ACTIVE observation or TCS readiness")
    active = [hw["a%d" % i] for i in range(3)]
    check(all(m <= 0xffff for m in active), "ACTIVE enable outside 16 slots")
    seen, clear = hw["seen"], hw["clear"]
    grouped = (endpoint.get("experiment") or 0) > 3
    if grouped:
        check(not clear and not endpoint["calculated"]["commit_w"], "conflicting ACTIVE or malformed VCD")
    elif endpoint.get("experiment"):
        check(not clear & ~7, "ACTIVE clear conflicts with experiment WAKE")
    slots = sum(bin(m).count("1") for m in active)
    matched = bin(seen | clear).count("1")
    bcm = sum(1 << i for i, p in enumerate(plan) if p["addr"] >> 16 == 5)
    check(seen == endpoint["calculated"]["active_mask"] and not seen & clear and
          not clear & ~bcm and matched <= slots, "ACTIVE source or clear bitmap mismatch")
    for i, p in enumerate(plan):
        bit = 1 << i
        if seen & bcm & bit:
            check(p["wake"] & votes.VALID and (grouped or p["wake"] & votes.COMMIT),
                  "ACTIVE BCM lacks VALID or normalized COMMIT")
    masks = [(1 << min(16, max(len(plan) - start, 0))) - 1 for start in (0, 16)]
    enable = [hw["en%d" % i] for i in range(4)]
    wait = [hw["wait%d" % i] for i in range(4)]
    check(enable == masks * 2 and wait == [0, 0] + masks, "sleep/wake mask or wait readback")
    checks = number(j["checks"])
    check(checks == number(j["calls"]) == number(j["att"]) > 0 and
          hw["armed"] == checks + 1 and hw["payload"] == checks + 2,
          "payload, enable or dispatch count mismatch")
    check(hw["unwind"] in (1, 2) and hw["restored"] == 15 and not number(j["undo"]),
          "incomplete TCS cleanup")
    return dict(status="readback_verified", active_enable=active, enabled_slots=slots,
                seen=seen, clear=clear, unmatched_or_duplicate_slots=slots - matched,
                enable=enable, wait=wait, payload_passes=hw["payload"], armed_passes=hw["armed"],
                unwind_attempts=hw["unwind"], restored_mask=hw["restored"])


def wifi(raw, row):
    """PL385 added per-run endpoint diagnostics. Older sources cannot attest to them."""
    status = fields(raw, "wifi_sleep_status")
    if not WIRELESS.intersection(status):
        return None
    check(WIRELESS.issubset(status), "partial Wi-Fi diagnostics")
    info = {k: number(status[k]) for k in WIRELESS}
    if row["eligible"]:
        mode = row["wifi_mode"]
        check(info["pre"] == int(mode == 2) and info["off"] == info["on"] == int(mode != 1)
              and not any(info[k] for k in ("enter_err", "exit_err", "detail", "exit_detail"))
              and not number(status["armed"]), "inconsistent Wi-Fi worker result")
        if mode == 2:
            check(info["boot_pre"] == 1 and not info["boot_err"] and not info["boot_detail"] and
                  not (number(status["pending"]) & 0x20), "unconfirmed Wi-Fi endpoint")
    return info


def requested(old, new):
    """Capture-time issue counters include writes after the frozen post sample."""
    baseline = old["serials"][1]
    changes = []
    for key, entry in new["rows"].items():
        previous = old["rows"].get(key, {})
        issued = entry["issued"] - previous.get("issued", 0)
        if not issued:
            continue
        pre, post, live = (entry[k] for k in ("pre", "post", "live"))
        observed = {x["ticket"] for x in (pre, post, live) if x and x["ticket"] > baseline}
        check(len(observed) <= issued <= new["serials"][1] - baseline, "impossible issue delta")
        changes.append(dict(source=entry["source"], addr=entry["addr"], name=entry["name"],
                            issues=issued, unobserved_intermediate=issued - len(observed),
                            pre=pre, post=post, live=live, updated_after_post=live["ticket"] > new["post"]))
    return dict(before=baseline, pre=new["pre"], armed_at_ticket=new["at"] or None, post=new["post"],
                live=new["serials"][1], changed_rows=changes)


def explain_plan(plan, hw):
    for i, p in enumerate(plan):
        if hw["status"] == "not_recorded":
            p["active_observation"] = None
        elif hw["seen"] & (1 << i):
            p["active_observation"] = "matched"
        elif hw["clear"] & (1 << i):
            p["active_observation"] = "clear_only"
        else:
            p["active_observation"] = "no_matching_enabled_write"


def pair(directory):
    return tuple(evidence.load(Path(directory), name) for name in ("before", "after"))


def inspect(directory, seen, boots, previous):
    # Keep PL385's checks for sealed identities, adjacent sequences, driver
    # restoration, stale tickets, VCD layout and independently timed counters.
    before, after = pair(directory)
    row = prior.inspect(directory, seen, boots)
    check((before, after) == pair(directory), "capture changed during replay")
    a, b = (x["item"]["raw"] for x in (before, after))
    seq = row["seq"]
    old, new = votes.endpoint(a, seq - 1), votes.endpoint(b, seq)
    j0, j1 = fields(a, "lpm_journal"), fields(b, "lpm_journal")
    first, final = registers(a), registers(b)
    check((first is None) == (final is None), "mixed journal versions")
    hardware(j0, first, old)
    hw = hardware(j1, final, new)
    if new.get("experiment") is not None:
        row["experiment"] = new["experiment"]
    if new.get("experiment"):
        check(hw["status"] == "readback_verified", "missing experiment readback")
        comparison = extended.compare(a, b, seq)
        check(comparison["status"] == "observed", "incomplete experiment receipts")
        if "wake_proof" in comparison:
            row["wake_proof"] = comparison["wake_proof"]
        row["notes"].remove("extended_receipts_require_pl387_compare")
        row["notes"].append("wake_matches_frozen_local_requests")
    session = after["item"]["session"]
    if session in previous:
        prev_seq, prior_regs, prior_frozen = previous[session]
        check((prior_regs is None) == (first is None), "RSC format changed within boot")
        if seq == prev_seq + 1:
            check(prior_regs == first and prior_frozen == frozen(old),
                  "previous cycle register or ticket mismatch")
    row["wifi_diagnostics"] = wifi(b, row)
    row["requests"] = requested(old, new)
    row["rsc"] = hw
    row["tcs_execution_ack"] = None
    row["merged_hardware_vote"] = None
    explain_plan(row.get("plan", []), hw)
    previous[session] = (seq, final, frozen(new))
    return row


def frozen(endpoint):
    # A live-only row can be appended after post. Never demand equal live data.
    return (endpoint["pre"], endpoint["at"], endpoint["post"],
            {key: (r["pre"], r["post"]) for key, r in endpoint["rows"].items() if r["post"]})


def audit(directories):
    rows, seen, boots, previous = [], set(), {}, {}
    for index, directory in enumerate(directories):
        ids, sessions = seen.copy(), boots.copy()
        try:
            row = inspect(directory, ids, sessions, previous)
        except (OSError, ArithmeticError, TypeError, ValueError, AttributeError,
                IndexError, KeyError, RecursionError) as exc:
            row = dict(status="excluded", eligible=False, reason=str(exc))
        else:
            seen, boots = ids, sessions
        rows.append(dict(index=index, **row))
    counts = Counter(r.get("rsc", {}).get("status", "excluded") for r in rows)
    status = "verified"
    if not rows or counts["excluded"]:
        status = "incomplete"
    elif counts["readback_verified"] != len(rows):
        status = "limited"
    return dict(status=status, coverage=dict(counts), rounds=rows,
                physical_groups=prior.group(rows), confirmed_blocker=None, power_change=None,
                limits=[*votes.LIMITS, "wait_mask_is_not_a_firmware_ack",
                        "live_counters_include_post_resume_writes", "cdc_policy_is_not_session_state"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", type=Path, help="before/after directories in capture order")
    report = audit(parser.parse_args().directories)
    print(json.dumps(report, indent=2, sort_keys=True))
    return {"verified": 0, "limited": 1, "incomplete": 2}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
