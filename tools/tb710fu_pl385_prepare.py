#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read-only comparison of attended PL383+ sleep preparation records."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

import tb710fu_pl381_evidence as evidence
from tb710fu_pl378_report import HZ, fields, n, node, require, timing

EXT = "maps_at rtc_at armed_at handoff_at priority_hook priority_at masked_at".split()
LOGS = ("pmset.txt", "powerd.txt", "slow-acks.txt")
MS = 1_000_000
SECOND = 1000 * MS


def duration(ticks):
    return round(ticks * 1000 / HZ, 6)


def counter_report(raw, seq, j, cycle):
    ev = node(raw, "sleep_evidence", seq)
    pm = node(raw, "sleep_residency", seq)
    _, elapsed = timing(pm, ev)
    start, arm, end = (n(ev, k) for k in ("start", "arm_start", "end"))
    for key in ("depth", "veto", "wake", "undo", "window_ticks"):
        require(n(cycle, key) == n(j, key), "cycle differs: " + key)
    depth, seconds = divmod(n(j, "requested"), 100000)
    require(depth == n(j, "depth") and 0 <= depth <= 3 and
            seconds == n(ev, "wake_after_s") == n(cycle, "wake_s"), "wrong trial")
    for key, other in zip(("att", "pd", "inl", "err"),
                          ("attempts", "powerdowns", "inline_returns", "errors")):
        require(n(j, key) == n(pm, other) >= 0, "counter mismatch: " + key)
    calls, veto = n(j, "calls"), n(j, "veto")
    path, fallback = pm["boot_path"], pm["fallback"]
    require(0 <= calls == n(j, "att") and n(j, "arm_done") == 1, "partial attempt")
    if not calls:
        require(path == "wfi" and not any(n(j, k) for k in
                ("dispatch", "pd", "inl", "err", "inline_at", "reset_at")) and
                (not depth or (veto and fallback != "none")), "ambiguous WFI")
    else:
        require(n(j, "allowed") and n(j, "dispatch") and
                (path != "wfi" or fallback != "none"), "missing PSCI boundary")
    require(path in ("psci_inline", "psci_powerdown", "psci_then_wfi", "wfi"), "invalid CPU path")
    if path == "psci_inline":
        require(n(j, "inl") and n(j, "inline_at") and not n(j, "pd"), "no inline return")
    stamps = {k: n(j, k) for k in ("prepare", "entry", "returned", "restored", "finished")}
    stamps.update(start=start, arm_start=arm, arm_end=arm+elapsed, end=end)
    split = any(k in j for k in EXT)
    if split:
        require(all(k in j for k in EXT), "partial preparation timestamps")
        stamps.update({k: n(j, k) for k in EXT if k != "priority_hook"})
        require(n(j, "priority_hook") in (0, 1) and
                (not stamps["priority_at"] or n(j, "priority_hook")), "unregistered priority")
    chain = ["start", "prepare"]
    if split:
        chain += ["maps_at"] + (["rtc_at"] if stamps["rtc_at"] else [])
        chain += ["armed_at", "handoff_at"] + (["priority_at"] if stamps["priority_at"] else [])
    chain += ["arm_start"] + (["masked_at"] if split else []) + ["entry"]
    for k in ("allowed", "dispatch"):
        if n(j, k):
            stamps[k] = n(j, k)
            chain.append(k)
    chain += ["returned", "restored", "arm_end", "end", "finished"]
    require(all(0 < stamps[a] <= stamps[b] <= evidence.LIMIT for a, b in zip(chain, chain[1:])),
            "timestamps out of order")
    require(n(j, "steps") == (63 if n(j, "allowed") else 59) and
            not n(j, "cancel") and not n(j, "failed_at"), "not a finished cycle")
    for k in ("inline_at", "reset_at"):
        if n(j, k):
            require(n(j, "dispatch") <= n(j, k) <= stamps["returned"], "bad PSCI return")
    rtc = depth > 0 and seconds > 0 and n(j, "armed_rc") == 0
    if rtc:
        require((not split or stamps["rtc_at"]) and
                n(j, "rtc_goal") - n(j, "rtc_start") == seconds, "invalid RTC goal")
    segments = {a+".."+b: stamps[b]-stamps[a] for a, b in zip(chain, chain[1:])}
    require(sum(segments.values()) == stamps["finished"]-start, "timing does not close")
    totals = dict(pre=arm-start, prepare_entry=stamps["entry"]-stamps["prepare"],
                  arm_entry=stamps["entry"]-arm, arm=elapsed, post=end-arm-elapsed)
    if split:
        totals.update(board=stamps["handoff_at"]-stamps["prepare"],
                      pm_to_arm=arm-stamps["handoff_at"])
        if stamps["rtc_at"]:
            totals["rtc_program"] = stamps["armed_at"]-stamps["rtc_at"]
        if stamps["priority_at"]:
            totals.update(notify=stamps["priority_at"]-stamps["handoff_at"],
                          priority_arm=arm-stamps["priority_at"])
    if calls:
        totals["entry_dispatch"] = stamps["dispatch"]-stamps["entry"]
    return dict(ticks=stamps, adjacent_ticks=segments, hz=HZ,
                ms={k: duration(v) for k, v in totals.items()},
                pre_us=(arm-start)*1000000//HZ, priority_hook=n(j, "priority_hook") if split else None,
                rtc_armed=rtc, requested=n(j, "requested"), boot_path=path,
                fallback=fallback, calls=calls, veto=veto, fault=n(j, "fault"),
                undo=n(j, "undo"), poison=n(j, "poison"), wake=n(j, "wake"),
                irq_bits=n(j, "irq_bits"), rpmh=n(cycle, "rpmh"), ufs=n(cycle, "ufs"))


def utc(text, zone):
    base = datetime.strptime(text[:19]+zone, "%Y-%m-%d %H:%M:%S%z")
    return int(base.timestamp()) * SECOND + int((text[20:]+"000000000")[:9])


def only(rows, label):
    require(len(rows) == 1, "missing or ambiguous " + label)
    return rows[0]


def wall_report(lines, request, first, armed, ticks):
    # Only pmset has an explicit UTC offset. Bind its sleep row to the
    # request/observer window before interpreting the local unified logs.
    pmset, powerd, slow = lines
    rows = []
    for line in pmset:
        m = re.match(r"^([\d-]+ [\d:]+) ([+-]\d{4})\s+(.*)", line)
        if m:
            t = utc(m[1], m[2])
            if request-SECOND < t <= first:
                rows.append((t, m[2], m[3]))
    sec, zone, entry = only([r for r in rows if re.match(r"Sleep\s+Entering Sleep ", r[2])],
                            "pmset sleep")
    require(all(r[1] == zone for r in rows), "time zone changed")
    reason = entry.split("due to '", 1)[1].split("'")[0]

    def local(source):
        for line in source:
            m = re.match(r"^([\d-]+ [\d:]+\.\d{3,9})\s", line)
            if m:
                t = utc(m[1], zone)
                if request-MS < t <= first:
                    yield t, line

    pw = list(local(powerd))
    will = only([t for t, s in pw if "Received kIOMessageSystemWillSleep" in s], "WillSleep")
    enter, line = only([(t, s) for t, s in pw if "Entering Sleep state due to" in s], "powerd sleep")
    require(will <= enter and sec <= enter < sec+SECOND and
            ("due to '"+reason+"'") in line, "unmatched sleep reason or time")
    pairs = {}
    for t, line in pw:
        m = re.search(r'(Created|TimedOut|Released) InternalPreventSleep '
                      r'"com\.apple\.powermanagement\.darkwakelinger".*?\bid:(\d+)', line)
        if m:
            slot = pairs.setdefault(m[2], {})
            event = "start" if m[1] == "Created" else "end"
            require(event not in slot, "duplicate linger edge")
            slot[event] = t
    intervals = {}
    for ident, pair in pairs.items():
        require(set(pair) == {"start", "end"} and will <= pair["start"] <= pair["end"] <= enter,
                "unpaired linger assertion")
        intervals["linger_"+ident] = (pair["start"], pair["end"])
    responses = set()
    for t, line in local(slow):
        m = re.search(r"PM response took (\d+) ms \((\d+), powerd\)", line)
        if m:
            responses.add((t, int(m[1]), m[2]))
    for i, (t, ms, _) in enumerate(sorted(responses)):
        require(will-2*MS <= t-ms*MS <= t, "out-of-window powerd response")
        intervals["powerd_ack_"+str(i)] = (t-ms*MS, t)
    # pmset summaries have no precise start. Keep slow clients out of
    # the union and collapse repeats (e.g. DarkWake and full wake).
    clients = {"PM": {}, "Kernel": {}}
    for t, _, line in rows:
        m = re.match(r"(PM|Kernel) Client Acks\s+Delays to Sleep notifications:", line)
        if m and t >= sec:
            for client, ms in re.findall(r"\[([^\]]+) is slow\((\d+) ms\)\]", line):
                group = clients[m[1]]
                group[client] = max(group.get(client, 0), int(ms))
    gaps, overlap, union = [], 0, 0
    cursor = min([will] + [a for a, _ in intervals.values()])
    for a, b in sorted(intervals.values()):
        if a > cursor:
            gaps.append([cursor-will, a-will])
        overlap += max(0, min(cursor, b)-a)
        union += max(0, b-max(cursor, a))
        cursor = max(cursor, b)
    limits = {}
    if ticks.get("priority_at") and armed:
        # Bounds, never a wall-time conversion of the counter epoch.
        lo = request + (ticks["priority_at"]-ticks["start"])*SECOND//HZ
        hi = armed + ((ticks["priority_at"]-ticks["armed_at"])*SECOND+HZ-1)//HZ
        hi = min(hi, first - (ticks["end"]-ticks["priority_at"])*SECOND//HZ)
        require(lo <= hi, "clock disagreement")
        limits["priority_bounds_ms"] = [(lo-will)/MS, (hi-will)/MS]
    return dict(utc_offset=zone, reason=reason, will_sleep_utc_ns=will,
                entering_ms=(enter-will)/MS, intervals_ms={k: [(a-will)/MS, (b-will)/MS]
                for k, (a, b) in intervals.items()}, union_ms=union/MS, overlap_ms=overlap/MS,
                gaps_before_or_between_ms=[[a/MS, b/MS] for a, b in gaps],
                client_max_ms_excluded_from_union=clients, **limits)


def analyze(folder, require_logs=False):
    folder = Path(folder)
    before, after = (evidence.load(folder, kind) for kind in ("before", "after"))
    run = after["run"]
    k, s, prev, epoch, stage, old, _ = evidence.stamp(before["item"])
    kernel, session, seq, boot, state, j, cycle = evidence.stamp(after["item"])
    require(before["run"] == run and (k, s, epoch, prev+1) == (kernel, session, boot, seq)
            and stage in (0, 6) and state == 6 and n(j, "prepare") > n(old, "prepare"),
            "bad boot or transaction")
    raw = after["item"]["raw"]
    result = counter_report(raw, seq, j, cycle)

    def record(name):
        d = evidence.once.load(folder, name)
        require((d["run"], d["kernel"], d["session"]) == (run, kernel, session)
                and type(d["utc_ns"]) is int and d["utc_ns"] > 0, "bad " + name)
        return d

    intent, req, ret, first = map(record, ("intent", "request", "return", "observer/first"))
    require(intent["trial"] == req["trial"] == result["requested"] and
            intent["wifi"] == req["wifi"] and ret["rc"] == 0 and
            intent["utc_ns"] <= req["utc_ns"] <= ret["utc_ns"] and
            req["utc_ns"] < first["utc_ns"], "bad request")
    observed = fields(first["raw"]["lpm_journal"])
    require(all(observed[key] == j[key] for key in j if key not in ("fault", "open")),
            "first sample belongs to another transaction")
    armed = None
    if (folder/"observer/journal-armed.json").exists():
        arm = record("observer/journal-armed")
        aj = fields(arm["raw"]["lpm_journal"])
        keys = ["epoch", "seq", "prepare", "requested", "arm_done", "armed_rc", "rtc_goal"]
        if result["priority_hook"] is not None:
            keys += ["maps_at", "rtc_at", "armed_at", "priority_hook"]
        armed = arm["utc_ns"]
        require(n(aj, "stage") == 1 and all(aj[key] == j[key] for key in keys)
                and req["utc_ns"] <= armed <= first["utc_ns"], "armed sample mismatch")
    wifi = fields(raw["wifi_sleep_status"])
    require(n(wifi, "mode") == req["wifi"], "Wi-Fi request differs")
    sources = [fields(item["item"]["raw"]["power"])["source"] for item in (before, after)]
    result.update(run=run, kernel=k, epoch=epoch, seq=seq, wifi=req["wifi"], wall=None,
                  sources=sources, wifi_fatal=n(wifi, "fatal"), wifi_online=n(wifi, "online"))
    paths = [folder.parent/f for f in LOGS]
    if all(p.is_file() for p in paths):
        lines = [p.read_text(encoding="utf-8-sig").splitlines() for p in paths]
        result["wall"] = wall_report(lines, req["utc_ns"], first["utc_ns"], armed, result["ticks"])
    if require_logs:
        require(result["wall"] and any(key.startswith("powerd_ack_") for key in
                result["wall"]["intervals_ms"]), "missing powerd response or logs")
    return result


def compare(a, b):
    require(a["run"] != b["run"], "same run twice")
    reasons = [k for k in ("requested", "wifi", "rpmh", "ufs", "boot_path", "fallback", "wake",
                           "rtc_armed", "irq_bits", "sources")
               if a[k] != b[k]]
    for r in (a, b):
        if len(set(r["sources"])) != 1:
            reasons.append("power_source_changed")
        if (any(r[k] for k in ("fault", "veto", "undo", "poison", "wifi_fatal"))
                or not r["wifi_online"] or r["fallback"] != "none"):
            reasons.append("fallback_or_fault")
            break
    return dict(comparable=not reasons, exclusions=reasons,
                delta_ms={k: round(b["ms"][k]-a["ms"][k], 6)
                          for k in a["ms"] if k in b["ms"]} if not reasons else {})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rounds", nargs="+", type=Path, help="attended capture directory, baseline first")
    parser.add_argument("--require-logs", action="store_true", help="require paired wall logs and powerd ACK")
    args = parser.parse_args(argv)
    try:
        rows = [analyze(p, args.require_logs) for p in args.rounds]
        comparisons = [compare(rows[0], row) for row in rows[1:]]
        print(json.dumps(dict(rounds=rows, versus_first=comparisons), indent=2))
    except evidence.ERRORS as error:
        print("Invalid sleep timing evidence: " + str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
