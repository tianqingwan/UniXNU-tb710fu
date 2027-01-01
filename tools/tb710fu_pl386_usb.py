#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read sealed PM endpoints only. No device I/O, sleep requests or policy changes."""
import argparse
import json
from pathlib import Path
import re

import tb710fu_pl385_rpmh as rpmh
from tb710fu_pl384_rpmh import check, evidence, fields, number

pm = evidence.pm
once = evidence.once
USB = {"usb_v", "seq", "session", "keep", "park", "resumed", "batt_seq", "batt_ok"}
PROFILE = ("kernel", "guest", "wake_s", "wifi_mode", "tier", "ufs", "plan", "wake_mask")
FAILURES = (ValueError, OSError, KeyError, ArithmeticError, AttributeError, TypeError,
            IndexError, RecursionError)


def pair(text, low=0, high=0xffffffff):
    parts = text.split("->")
    check(len(parts) == 2 and all(re.fullmatch(r"-?[0-9]{1,10}", x) for x in parts),
          "invalid endpoint pair")
    values = list(map(int, parts))
    check(all(low <= x <= high for x in values), "endpoint outside range")
    return values


def power(raw):
    p = fields(raw, "power")
    check(p["source"] in ("ac", "battery") and number(p["pct"]) <= 100
          and re.fullmatch(r"[0-9]{1,16}", p["utc"]) and int(p["utc"]) > 0,
          "unknown power source or sample")
    return p


def baseline(item):
    kernel, session, seq, epoch, stage, j, c = evidence.stamp(item)
    raw = item["raw"]
    check(not item["missing"] and stage == (6 if seq else 0) and j["open"] == "1"
          and raw["lpm_trial"] == "0", "incomplete or busy baseline")
    check(not any(pm.n(j, k) for k in ("fault", "veto", "undo", "poison", "cancel"))
          and not any(pm.n(c, k) for k in ("blocked", "veto", "undo")), "prior failure")
    once.idle(raw["standby_status"], seq)
    once.guarded_baseline(raw)
    if seq:
        once.verify_pl383_ufs(j, c)
    w = fields(raw, "wifi_sleep_status")
    check(w["v"] == w["online"] == w["boot_pre"] == "1" and
          not any(number(w[k]) for k in ("boot_err", "boot_detail", "armed", "park", "restore",
                                          "fatal", "enter_err", "exit_err", "detail", "exit_detail"))
          and number(w["gen"]) == 2*seq and number(w["phase"]) == (4 if seq else 0)
          and number(w["ack"]) == number(w["request"]) == max(0, 2*seq-1)
          and (not seq or w["timeout"] != w["request"]), "wireless baseline unavailable")
    if seq:
        wifi(raw, number(w["mode"]))
    p = power(raw)
    # sleep_drain in before.json belongs to the preceding cycle, never the next one.
    return dict(kernel=kernel, seq=seq, source=p["source"], percent=number(p["pct"]),
                current_session=None, current_policy=None, clearance_to_sleep=None)


def classify(d, seq, supplies):
    """Reconstruct decisions, without equating host publication, VBUS and power."""
    policy = number(d["cdc"], maximum=2)
    external = pair(d["ext"], -1, 1)
    ms = number(d["ms"])
    check(ms and len(supplies) == 2 and
          int(supplies[1]["utc"]) - int(supplies[0]["utc"]) >= ms,
          "invalid power sample interval")
    sources = [x["source"] for x in supplies]
    reason = []
    out = dict(policy=policy, pmset=sources, ext=external, ms=ms, issues=reason, session=None,
               action=None, owner_released=None, refresh=None, soc_delta_pp=None,
               cable_present=None, usb_power=None, current_ma=None, energy_change=None)
    if sources[0] != sources[1] or external != [int(s == "ac") for s in sources]:
        reason.append("supply_changed_or_disagrees")
    if not USB.intersection(d):
        reason.append("legacy_no_session_or_action")
        return out
    check(USB.issubset(d) and d["usb_v"] == "1" and number(d["seq"]) == seq,
          "partial, stale or unsupported USB evidence")
    a, b = pair(d["session"], -1)
    keep = number(d["keep"], maximum=1)
    check(d["park"] in ("-1", "0", "1", "2", "3") and d["resumed"] in ("-1", "0", "1"),
          "unknown park or resume code")
    park = int(d["park"])
    out.update(session=[None if x < 0 else x for x in (a, b)], keep=bool(keep), park=park,
               owner_released={"-1": None, "0": False, "1": True}[d["resumed"]])
    if min(a, b) < 0:
        reason.append("session_unavailable")
    if (policy != 2 or a >= 0) and keep != int(policy == 1 or (policy == 2 and a > 0)):
        reason.append("policy_decision_conflict")
    if keep and park == 0:
        out["action"] = "kept"
        if a != b:
            reason.append("session_changed_while_kept")
    elif not keep and park == 1:
        out["action"] = "park_confirmed"
        if a == 0 and b > 0:
            reason.append("host_appeared")
        elif a > 0 and b == 0:
            reason.append("host_return_unconfirmed")
    else:
        out["action"] = {2: "not_needed_or_no_worker", 3: "park_failed", -1: "unknown"}.get(park)
        reason.append("park_unconfirmed_or_conflicting")
    if not out["owner_released"]:
        reason.append("sleep_ownership_unconfirmed")
    valid = pair(d["batt_ok"], 0, 1)
    start, end = pair(d["batt_seq"])
    soc = pair(d["soc"], -1, 100)
    mv = pair(d["mv"], -1, 0x7fffffff)
    pair(d["ma"], -0x80000000, 0x7fffffff)
    if valid != [1, 1] or not start or end < start or -1 in external or min(soc) < 0 or min(mv) <= 0:
        reason.append("battery_sample_invalid")
    else:
        out["refresh"] = "unchanged" if end == start else "advanced"
        if end > start and sources == ["battery", "battery"] and external == [0, 0]:
            out["soc_delta_pp"] = soc[1] - soc[0]
    return out


def wifi(raw, mode):
    w = fields(raw, "wifi_sleep_status")
    check(mode in (0, 2) and w["boot_pre"] == w["off"] == w["on"] == "1"
          and number(w["pre"]) == int(mode == 2) and number(w["steps"]) == (1023 if mode else 0)
          and not any(number(w[k]) for k in ("boot_err", "boot_detail", "armed", "enter_err",
                                              "detail", "exit_err", "exit_detail"))
          and not number(w["msi"], maximum=65535) & 1
          and not number(w["pending"], maximum=65534) & 0x2f, "wireless cycle incomplete")


def inspect(path):
    before, after = (evidence.load(path, name) for name in ("before", "after"))
    check(before["run"] == after["run"], "mixed run")
    a, b = before["item"], after["item"]
    baseline(a)
    k, session, seq, epoch, stage, j, c = evidence.stamp(b)
    check(not b["missing"] and evidence.stamp(a)[:4] == (k, session, seq-1, epoch)
          and stage == 6 and c["depth"] == j["depth"] == "3" and c["ok"] == "1"
          and j["open"] == "1" and b["raw"]["lpm_trial"] == "0", "unpaired or refused E3")
    pm_result = evidence.interpret(a, b)
    check(pm_result["status"] == "paired" and pm_result["pm"]["rtc"]
          and pm_result["pm"]["final_irq"] == 513 and j["wake"] == "2", "not a clean RTC wake")
    once.verify_capture(b["raw"], a["raw"], j, c, pm_result["pm"])
    first, last = a["raw"], b["raw"]
    usb = classify(fields(last, "sleep_drain"), seq, [power(first), power(last)])
    # The older RPMh parser accepts binary endpoints only. Attribute an
    # unavailable cache to the battery path before it rejects the ext pair.
    check(-1 not in usb["ext"], "battery_cache_unavailable")
    old, new = rpmh.votes.endpoint(first, seq-1), rpmh.votes.endpoint(last, seq)
    result = rpmh.admitted(b, pm_result, old, new, c)
    wifi(last, result["wifi_mode"])
    domains = rpmh.domains(last, j, c, seq)
    issues = list(usb["issues"])
    if number(j["requested"]) != 300000 + number(c["wake_s"]) or not number(c["wake_s"]):
        issues.append("unexpected_rtc_profile")
    if domains["pattern"] == "unknown":
        issues.append("unknown_soc_residency")
    plan = [[p[key] for key in ("addr", "name", "source", "unit", "width", "vcd", "sleep", "wake")]
            for p in result["plan"]]
    profile = dict(kernel=k, guest=result["guest"], wake_s=number(c["wake_s"]),
                   wifi_mode=result["wifi_mode"], tier=number(c["rpmh"]), ufs=number(c["ufs"]),
                   wake_mask=fields(last, "wake_trace")["mask"], plan=evidence.fingerprint(plan))
    return dict(status="observed", seq=seq, profile=profile, usb=usb, eligible=not issues,
                issues=issues, domains=domains, historical_usb_candidates=result["usb_candidates"],
                _boot=(session, epoch), _run=before["run"], _start=first["lpm_cycle"],
                _end=last["lpm_cycle"], _wifi_in=first["wifi_sleep_status"],
                _wifi_out=last["wifi_sleep_status"], _prepare=pm.n(j, "prepare"),
                _finished=pm.n(j, "finished"))


def compare(left, right):
    issues = []
    if not left["eligible"] or not right["eligible"]:
        issues.append("ineligible_round")
    if left.get("status") != "observed" or right.get("status") != "observed":
        return dict(status="excluded", issues=issues)
    if left["_boot"] != right["_boot"] or left["_run"] == right["_run"] or (
            left["seq"] + 1 != right["seq"] or left["_finished"] >= right["_prepare"] or
            left["_end"] != right["_start"] or left["_wifi_out"] != right["_wifi_in"]):
        issues.append("discontinuous_pair")
    issues.extend("different_" + k for k in PROFILE if left["profile"][k] != right["profile"][k])
    if issues:
        return dict(status="excluded", issues=issues)
    x, y = left["usb"], right["usb"]
    changes = [key for key in ("policy", "action") if x[key] != y[key]]
    if x["pmset"][0] != y["pmset"][0]:
        changes.append("supply")
    if bool(x["session"][0]) != bool(y["session"][0]):
        changes.append("host_session")
    axes = set(changes) - {"action"}
    if not axes or axes == {"policy"} and "action" not in changes:
        return dict(status="excluded", issues=["no_behavioral_contrast"], changes=changes)
    if "host_session" not in axes and x["session"][1] != y["session"][0]:
        return dict(status="excluded", issues=["different_host_generation"], changes=changes)
    # Compare shares, not raw ticks, across unequal RTC preparation times.
    delta = {}
    for key in rpmh.DOMAINS:
        def share(r):
            d = r["domains"]
            v = d["masked"][key]
            return None if v is None else 100*v["ticks"]/d["masked_ticks"]
        a, b = share(left), share(right)
        delta[key] = None if None in (a, b) else round(b-a, 5)
    return dict(status="contrast" if len(axes) == 1 else "mixed", changes=changes,
                masked_delta_pp=delta, issues=[])


def audit(paths):
    rows = []
    for path in paths:
        try:
            row = inspect(Path(path))
        except FAILURES as exc:
            row = dict(status="excluded", eligible=False,
                       issues=[str(exc) if isinstance(exc, (ValueError, KeyError)) else type(exc).__name__])
        rows.append(row)
    pairs = [compare(x, y) for x, y in zip(rows, rows[1:])]
    valid = bool(rows) and all(r["eligible"] for r in rows) and all(
        p["status"] == "contrast" for p in pairs)
    return dict(status="eligible" if valid else "incomplete",
                rounds=[{k: v for k, v in r.items() if not k.startswith("_")} for r in rows],
                adjacent=pairs, confirmed_blocker=None, power_change=None, whole_soc_sleep=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", type=Path, help="sealed round directories in order")
    parser.add_argument("--baseline", action="store_true", help="inspect before.json only")
    args = parser.parse_args()
    if args.baseline:
        if len(args.directories) != 1:
            parser.error("--baseline takes one directory")
        try:
            result = dict(status="baseline_only",
                          **baseline(evidence.load(args.directories[0], "before")["item"]))
        except FAILURES as exc:
            result = dict(status="incomplete", issue=str(exc) if isinstance(exc, ValueError)
                          else type(exc).__name__)
    else:
        result = audit(args.directories)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] != "incomplete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
