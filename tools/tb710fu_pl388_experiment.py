#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Review a sealed PL388 round offline. No device access or trial authorization."""
import argparse
import json
from pathlib import Path
import sys

import tb710fu_pl386_rpmh as readback
import tb710fu_pl387_evidence as joined
from tb710fu_pl384_rpmh import check, fields, number

HZ = 19200000


def review(row, pair, cycle, j, gpu):
    level = number(cycle["exp"], maximum=3)
    bit = 1 << level
    check(row["eligible"] and row["seq"] == pair["seq"] and row["epoch"] == pair["epoch"]
          and row["kernel"] == pair["kernel"] and level == pair["experiment"], "identity mismatch")
    check(row["tier"] == 1 and row["ufs"] == 2 and row["wake_s"] in (60, 1800)
          and j["requested"] == str(300000 + row["wake_s"]) and j["open"] == "1"
          and j["irq_bits"] == cycle["wake"] == j["wake"] == "2", "different E3 or RTC profile")
    check(j["priority_hook"] == "1" and
          0 < int(j["handoff_at"]) <= int(j["priority_at"]) <= int(j["masked_at"]) <= int(j["dispatch"])
          and 0 < number(j["calls"]) == number(j["pd"]) + number(j["inl"])
          and (int(j["inline_at"]) or int(j["reset_at"])), "partial dispatch timeline")
    check(all(cycle[k] == "0" for k in ("park", "unpark", "blocked", "exp_err")) and
          cycle["exp_applied"] == str(int(bool(level))) and
          number(cycle["exp_pass"]) & bit, "incomplete recovery or experiment")
    if level:
        check(row["external"] == "0->0" and row["cdc_policy"] == 2, "unplugged trial required")
    check(row["wifi_diagnostics"] is not None and row["rsc"]["status"] == "readback_verified"
          and pair["votes"]["status"] == "observed" and
          len(row["plan"]) == (3, 4, 5, 7)[level], "missing endpoint, ledger or table")
    g = pair["gpu"]
    check(g["version"] == 2 and g["park_restore_reported"] and gpu["faults"] == "0"
          and not g["seal_fault"], "GPU not restored")
    if level == 3:
        check(g["seal_confirmed"] and g["proxy_addresses_match"] and g["proxy"] == 1
              and g["cx"] == number(cycle["exp_cx"]) and g["mx"] == number(cycle["exp_mx"])
              and number(cycle["exp_zero"]) & 6 == 6 and not number(cycle["exp_changed"]) & 6,
              "GPU seal, boot rails or previous trials")
    else:
        check(not any(g[k] for k in ("seal", "sealed_jobs", "sealed_fence")), "unexpected GPU seal")
    domains = row["domains"]
    check(domains["masked_ticks"] >= HZ * row["wake_s"] // 2, "shortened round")
    check(pair["late"] == pair["ddr_unsynced"]["late"] == "ok", "missing delayed read")
    check(pair["subsystem"]["apss"] == "ok" and domains["masked"]["apss"] is not None
          and domains["masked"]["apss"]["ticks"] > 0, "missing APSS residency")
    # ADSP can already be asleep when the masked interval starts. Preserve
    # that unknown delta independently of the shared-domain comparison.
    check(bool(number(j["known"]) & 2) and not number(j["awake"]) & 2
          if level else True, "unknown ADSP state at entry")
    quiet = True
    for name in joined.DOMAINS:
        for key, area in (("inner", "masked"), ("pm", "pm"), ("delayed", None)):
            label = pair["shared"][key][name]
            check(label in ("flat", "zero", "growth"), "unclassified " + key + "/" + name)
            if area:
                counters = domains[area][name.lower()]
                check(counters is not None and bool(counters["ticks"]) == bool(counters["count"])
                      == (label == "growth"), "delta disagreement " + key + "/" + name)
            quiet &= label != "growth"
    if quiet and level:
        check(number(cycle["exp_zero"]) & bit and not number(cycle["exp_changed"]) & bit,
              "conflicting current or historical change")
    return dict(status="comparable", level=level, seq=row["seq"], kernel=row["kernel"],
                seconds=row["wake_s"], guest=row["guest"], all_windows_flat=quiet,
                domains=domains, subsystem=pair["subsystem"], windows=pair["shared"], external=row["external"],
                tcs7={k: v["state"] for k, v in pair["fast"].items()},
                gpu_late=g["late"], plan=row["plan"], merged_vote=None, power_w=None,
                manual_checks=["screen", "touch", "storage", "network", "battery_endpoints"])


def audit(folder):
    try:
        before, after = readback.pair(folder)
        row = readback.inspect(folder, set(), {}, {})
        pair = joined.audit(folder)
        check(pair["status"] == "paired", pair.get("reason", "unpaired"))
        check((before, after) == readback.pair(folder), "changed capture")
        raw = after["item"]["raw"]
        return review(row, pair, *(fields(raw, k) for k in
                                  ("lpm_cycle", "lpm_journal", "gpu_sleep_status")))
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, OSError, ArithmeticError) as e:
        return dict(status="incomplete", reason=str(e), all_windows_flat=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    report = audit(parser.parse_args().folder)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["status"] == "comparable" else 1)
