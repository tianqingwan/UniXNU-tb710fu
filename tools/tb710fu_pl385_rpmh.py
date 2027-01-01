#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compare sealed PL383+ before/after directories in capture order, entirely offline."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import tb710fu_pl384_rpmh as votes
from tb710fu_pl384_rpmh import check, evidence, fields, number

pm = evidence.pm
SOC = ("cxsd", "ddr", "aosd")
DOMAINS = ("apss", "adsp") + SOC


def domains(raw, journal, cycle, seq):
    """Separate the masked window and the longer PM window. Only compare nested deltas."""
    residency, timing = (fields(raw, key) for key in ("sleep_residency", "sleep_evidence"))
    check(number(residency["seq"]) == number(timing["seq"]) == seq, "wrong residency cycle")
    us, elapsed = pm.timing(residency, timing)
    arm = pm.n(timing, "arm_start")
    span = pm.n(journal, "window_ticks")
    check(0 < span == pm.n(cycle, "window_ticks") <= elapsed and
          0 < pm.n(journal, "prepare") <= arm <= pm.n(journal, "entry") <=
          pm.n(journal, "returned") <= pm.n(journal, "restored") <= arm + elapsed and
          arm + span <= pm.n(journal, "returned") <= pm.n(journal, "finished") <= evidence.LIMIT,
          "journal outside wait")
    inner, outer = {}, {}
    for key in DOMAINS:
        inner[key] = pm.subsystem(journal, key, span)
        count, ticks = (pm.n(journal, key + "_" + k) for k in ("count", "ticks"))
        check(inner[key] is not None or (count == ticks == 0), "invalid sample with data")
        if inner[key] is not None:
            inner[key]["ticks"] = ticks
        if key not in SOC:
            check(all(pm.n(journal, key + suffix) == pm.n(cycle, key + suffix)
                      for suffix in ("_valid", "_count", "_ticks")), "firmware journal mismatch")
            continue
        outer[key] = pm.domain(residency, timing, key, us)
        if outer[key] is not None:
            outer[key]["ticks"] = pm.n(residency, key + "_ticks")
            check(outer[key]["count"] >= count and outer[key]["ticks"] >= ticks,
                  "masked delta exceeds PM delta")
    if any(inner[k] is None for k in ("apss", *SOC)) or None in outer.values():
        pattern = "unknown"
    elif any(inner[k]["ticks"] for k in SOC):
        pattern = "soc_residency"
    elif any(outer[k]["count"] for k in SOC):
        pattern = "soc_change_only_in_wider_window"
    elif inner["apss"]["ticks"]:
        pattern = "apss_positive_soc_flat"
    else:
        pattern = "no_apss_or_soc_delta"
    return dict(pattern=pattern, masked_ticks=span, masked=inner, pm_us=us, pm=outer)


def veto(before, after, old, new, j, c):
    """Wi-Fi can reject before TCS setup, including when the worker goes offline."""
    raw = after["raw"]
    prev, wifi = (fields(x["raw"], "wifi_sleep_status") for x in (before, after))
    gen = number(prev["gen"])
    request = (gen + 1) & pm.MASK
    check(prev["v"] == wifi["v"] == "1" and prev["online"] == "1" and not gen & 1 and
          number(wifi["gen"]) == (request + 1) & pm.MASK and number(wifi["request"]) == request and
          wifi["mode"] == "2" and (wifi["fatal"] == "1" or pm.n(wifi, "park") < 0 or
                                   number(wifi["timeout"]) == request), "unmatched Wi-Fi failure")
    res = fields(raw, "sleep_residency")
    check(j["fault"] in ("0", "4") and (wifi["fatal"] != "1" or j["fault"] == "4") and
          c["undo"] == c["blocked"] == j["wake"] == c["wake"] == "0" and
          c["park"] == c["unpark"] == "1", "unexpected fault or pre-veto activity")
    check(j["veto"] == c["veto"] == "20" and j["steps"] == "59" and c["ok"] == "0" and
          not any(pm.n(j, key) for key in ("att", "pd", "inl", "err", "allowed", "calls", "dispatch",
                                           "inline_at", "reset_at", "undo", "poison", "cancel")) and
          not (number(j["ready"]) & 2048) and c["votes"] == "0" and not new["plan"] and
          new["at"] == 0 and res["boot_path"] == "wfi" and res["fallback"] == "lpm_veto" and
          number(res["wfi"]) > 0 and not any(number(res[k]) for k in
              ("attempts", "powerdowns", "inline_returns", "errors")) and
          pm.totals(raw["lpm_stats"]) == pm.totals(before["raw"]["lpm_stats"]),
          "Wi-Fi veto contradicts TCS or dispatch")
    # history() expects an arm boundary. Collapse that interval only for its
    # ordering checks after independently verifying the absence of an arm.
    loss = votes.history(old, dict(new, at=new["pre"]))
    check(not any(loss.values()), "ledger loss during veto")
    changes = sorted({src for (src, _), row in new["rows"].items()
                      if row["post"] and row["post"]["ticket"] > old["serials"][1]})
    return dict(status="wifi_veto", eligible=False, sleep_tcs_armed=False,
                pm_fault=number(j["fault"]), wifi={k: pm.n(wifi, k) for k in
                ("mode", "phase", "online", "request", "ack", "park", "restore", "fatal")},
                sources_updated=changes, wfi=number(res["wfi"]))


def resource(p):
    """Compare normal request payloads and programmed wake data without BCM COMMIT."""
    mask = 0xffffffff ^ (votes.COMMIT if p["addr"] >> 16 == 5 else 0)
    requests = {}
    for owner in p["owners"]:
        pre = owner["pre"]
        if pre and owner["source"] not in ("park", "restore"):
            requests[owner["source"]] = dict(
                **pre, historical=owner["historical"], differs=bool((p["wake"] ^ pre["word"]) & mask),
                unchanged_at_post=pre == owner["post"])
    return dict(name=p["name"], addr=p["addr"], vcd=p["vcd"], unit=p["unit"], width=p["width"],
                source=p["source"],
                sleep=p["sleep_hex"], wake=p["wake_hex"], normal=requests)


def usb_candidate(r):
    return (r["source"] == "usb" and "?" not in r["name"] and not r["newer_sources"] and
            bool(r["word"] & votes.VALID if r["addr"] >> 16 == 5 else r["word"]))


def admitted(b, result, old, new, c):
    check(result["status"] == "paired" and number(new["trace"]["armed"]) == 1 and
          number(c["votes"]) == len(new["plan"]) and result["boundaries"]["calls"] > 0 and
          result["pm"]["cohort"]["admitted"], "no admitted E3 evidence")
    report = votes.describe(old, dict(new, plan=[p.copy() for p in new["plan"]]), number(c["rpmh"]))
    check(not report["issues"], ",".join(report["issues"]))
    wifi = result["wifi"]
    check(wifi.get("worker_finished") and wifi["mode"] in (0, 1, 2) and
          wifi["endpoint_cycle"] is not False, "unconfirmed Wi-Fi")
    drain = fields(b["raw"], "sleep_drain")
    mode = number(drain["cdc"], maximum=2)
    external = drain["ext"]
    check(external in ("0->0", "1->1", "0->1", "1->0"), "unknown supply")
    summary = report["summary"]
    outside = []
    for row in report["unplanned_history"]:
        pre = row["pre"]
        if row["addr"] >> 16 == 4:
            continue
        later = [r for r in report["unplanned_history"] if r["addr"] == row["addr"] and
                 r["pre"]["ticket"] > pre["ticket"]]
        outside.append(dict(name=row["name"], addr=row["addr"], source=row["source"],
                            historical=row["historical"], unchanged_at_post=pre == row["post"],
                            newer_sources=sorted(r["source"] for r in later), **pre))
    usb = [r["name"] for r in outside if usb_candidate(r)]
    return dict(status="admitted", eligible=True, sleep_tcs_armed=True, guest=result["pm"]["guest"],
                wifi_mode=wifi["mode"], cdc_policy=mode, external=external,
                notes=report["notes"], cmd_db=report["cmd_db"], unknown_rows=summary["unknown_rows"],
                masks={k: report["calculated"][k] for k in ("normal_delta", "active_mask",
                                                           "shared_mask", "weak_mask")},
                cpu_tickets=summary["cpu_tickets"], plan=list(map(resource, report["plan"])),
                outside_arc_bcm=outside, usb_candidates=sorted(usb),
                outside_vrm_rows=sum(r["addr"] >> 16 == 4 for r in report["unplanned_history"]))


def inspect(directory, seen, boots):
    before, after = (evidence.load(Path(directory), name) for name in ("before", "after"))
    run = before["run"]
    check(run == after["run"] and run not in seen, "unpaired or reused capture")
    a, b = before["item"], after["item"]
    kernel, session, seq, epoch, stage, j, c = evidence.stamp(b)
    baseline = evidence.stamp(a)
    check(baseline[:4] == (kernel, session, seq - 1, epoch) and baseline[4] in (0, 6) and stage == 6,
          "different boot or nonadjacent transaction")
    for item in (a, b):
        for key in ("lpm_cycle", "lpm_journal", "wifi_sleep_status"):
            fields(item["raw"], key)
    check(c["depth"] == j["depth"] == "3" and number(c["rpmh"]) in (1, 2, 3), "wrong profile")
    check(c["enter"] == "1" and (not baseline[2] or pm.n(baseline[5], "finished") < pm.n(j, "prepare")),
          "missing entry or stale transaction")
    old = votes.endpoint(a["raw"], seq - 1)
    new = votes.endpoint(b["raw"], seq)
    prior = boots.get(session)
    if prior:
        check(prior[:2] == (kernel, epoch) and seq > prior[2] and
              pm.n(j, "prepare") > prior[3] and old["serials"][0] >= prior[4],
              "repeated or reversed PM cycle")
        if seq == prior[2] + 1:
            check(prior[5] == a["raw"]["lpm_cycle"] and prior[6] == old["plan"],
                  "changed preceding cycle")
    observed = domains(b["raw"], j, c, seq)
    if j["veto"] == "20":
        row = veto(a, b, old, new, j, c)
    else:
        row = admitted(b, evidence.interpret(a, b), old, new, c)
    row.update(kernel=kernel, epoch=epoch, seq=seq, tier=number(c["rpmh"]), ufs=number(c["ufs"]),
               wake_s=number(c["wake_s"]), domains=observed)
    seen.add(run)
    boots[session] = (kernel, epoch, seq, pm.n(j, "finished"), new["serials"][-1],
                      b["raw"]["lpm_cycle"], new["plan"])
    return row


def group(rows):
    pools = {}
    for row in rows:
        if not row["eligible"]:
            continue
        keys = ("guest", "tier", "ufs", "wake_s", "wifi_mode", "cdc_policy", "external")
        identity = tuple(row[k] for k in keys)
        plan = tuple(tuple(p[k] for k in ("addr", "name", "vcd", "unit", "width",
                                               "source", "sleep", "wake"))
                     for p in row["plan"])
        pools.setdefault((identity, plan), []).append(row)
    out = []
    for cohort in pools.values():
        patterns = Counter(row["domains"]["pattern"] for row in cohort)
        first = cohort[0]
        repeated = []
        for idx, p in enumerate(first["plan"]):
            for source, normal in p["normal"].items():
                if not normal["differs"]:
                    continue
                if all(r["plan"][idx]["normal"].get(source, {}).get("differs") for r in cohort):
                    repeated.append(dict(name=p["name"], source=source))
        usb = set.intersection(*({(item["addr"], item["name"]) for item in row["outside_arc_bcm"]
                                  if usb_candidate(item)} for row in cohort))
        out.append(dict(indices=[r["index"] for r in cohort], patterns=dict(patterns),
                        apss_positive_soc_flat_repeated=patterns["apss_positive_soc_flat"] >= 2,
                        common_normal_mismatch=repeated, common_usb_candidates=sorted(name for _, name in usb),
                        templates=sum(p["source"] == "template" for p in first["plan"]),
                        active=sum(p["source"] == "active" for p in first["plan"])))
    return out


def audit(directories):
    rows, seen, boots = [], set(), {}
    for index, directory in enumerate(directories):
        try:
            row = inspect(directory, seen, boots)
        except (OSError, ArithmeticError, TypeError, ValueError, AttributeError,
                IndexError, KeyError, RecursionError) as exc:
            row = dict(status="excluded", eligible=False, reason=str(exc))
        rows.append(dict(index=index, **row))
    status = "audited"
    if not rows or any(r["status"] == "excluded" for r in rows):
        status = "incomplete"
    elif any(not r["eligible"] for r in rows):
        status = "veto_present"
    return dict(status=status, rounds=rows, groups=group(rows),
                limits=[*votes.LIMITS, "cdc_policy_is_not_session_state",
                        "different_kernels_are_not_controlled_experiments"],
                merged_demand=None, tcs_executed=None, confirmed_blocker=None, power_change=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", type=Path)
    report = audit(parser.parse_args().directories)
    print(json.dumps(report, indent=2, sort_keys=True))
    return {"audited": 0, "veto_present": 1, "incomplete": 2}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
