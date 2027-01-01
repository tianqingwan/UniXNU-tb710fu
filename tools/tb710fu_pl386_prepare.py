#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Attribute PM waits in completed attended captures. Only --collect reads Darwin logs."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import UUID

import tb710fu_pl385_prepare as base
from tb710fu_pl378_report import require

MS = base.MS
SECOND = base.SECOND
STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3,9})\s")
POWER = ("Received kIOMessageSystemWillSleep", "Entering Sleep state due to",
         "com.apple.powermanagement.darkwakelinger")
PUSH = "com.apple.apsd-login"
RESP = "PM response took"
ROOT = "PMRD:"


def windows(spans):
    """Intervals in the same clock only. Duplicate coverage is not additional delay."""
    union = extra = 0
    stop = None
    for a, b in sorted(spans):
        require(a <= b, "negative interval")
        shared = 0 if stop is None else max(0, min(stop, b)-a)
        extra += shared
        union += b-a-shared
        stop = b if stop is None else max(stop, b)
    return dict(union_ms=round(union, 6), duplicate_coverage_ms=round(extra, 6))


def attribute(wall, pmrd, assertions, powerd):
    """Use local timestamps relative to the unambiguous WillSleep, not CDC receive times."""
    will = wall["will_sleep_utc_ns"]
    lower, upper = wall["priority_bounds_ms"]
    missing = []

    def events(lines):
        for line in lines:
            match = STAMP.match(line)
            if match:
                t = (base.utc(match[1], wall["utc_offset"])-will)/MS
                if 0 <= t <= upper:
                    yield t, line

    def anchor(lines):
        return {(t, str(UUID(s.split("UUID: ")[1].split()[0])))
                for t, s in events(lines) if POWER[0] in s and "UUID: " in s}

    ref = anchor(powerd)
    require(len(ref) == 1 and next(iter(ref))[0] == 0, "ambiguous WillSleep UUID")
    linked = anchor(assertions)
    require(not linked or linked == ref, "different assertion transaction")
    if not linked:
        missing.append("assertion_uuid")
    pushes = {}
    if linked:
        for t, line in events(assertions):
            m = re.search(r'Process apsd\.(\d+) (Created|Released) InteractivePushServiceTask '
                          r'"com\.apple\.apsd-login".*?\bid:(\d+)', line)
            if m:
                slot = pushes.setdefault((m[1], m[3]), {})
                require(m[2] not in slot or slot[m[2]] == t, "conflicting push timestamp")
                slot[m[2]] = t
    releases = []
    for (pid, ident), entry in pushes.items():
        if "Released" in entry:
            a, b = entry.get("Created"), entry["Released"]
            require(a is None or a <= b, "push release before creation")
            releases.append(dict(id=ident, pid=pid, created_ms=a, released_ms=b))
    if not releases:
        missing.append("apsd_release")
    records = sorted(set(events(pmrd)))
    starts = [t for t, s in records if "PMRD: === START (ON_STATE->SLEEP_STATE," in s]
    require(len(starts) <= 1, "ambiguous system sleep transition")
    start = starts[0] if starts else None
    edges, blocked = [], []
    if start is not None:
        for t, s in records:
            if t > start:
                break
            if "System sleep prevented by kPMCPUAssertion" in s:
                blocked.append(t)
            match = re.search(r"PMRD: assertionsUser (0x[0-9a-fA-F]+)->(0x[0-9a-fA-F]+)", s)
            if match:
                a, b = (int(x, 16) & 1 for x in match.groups())
                if a != b:
                    edges.append((a, b, t))
    else:
        missing.append("pmrd_sleep_start")
    cpu = None
    if [(a, b) for a, b, _ in edges] == [(0, 1), (1, 0)]:
        cpu = [edges[0][2], edges[1][2]]
        if not any(cpu[0] <= t <= cpu[1] for t in blocked):
            missing.append("cpu_prevention_in_window")
    else:
        missing.append("single_cpu_window")
    spans = wall["intervals_ms"]
    linger = [v for k, v in spans.items() if k.startswith("linger_")]
    if len(linger) != 1:
        missing.append("single_linger")
    acks = [v for k, v in spans.items() if k.startswith("powerd_ack_")]
    late = [v for v in acks if start is not None and v[1] >= start
            and lower-1 <= v[1] <= upper and v[0] >= start-2]
    # A short early response is not evidence of the final powerd ACK.
    if len(late) != 1:
        missing.append("single_transition_ack")
    result = dict(missing=missing, sleep_start_ms=start, cpu_ms=cpu, blocked_ms=blocked,
                  apsd=releases, linger_ms=linger, powerd_ack_ms=acks,
                  transition_ack_ms=late[0] if len(late) == 1 else None,
                  coverage=windows([*linger, *acks] + ([cpu] if cpu else [])))
    if cpu:
        result.update(cpu_duration_ms=cpu[1]-cpu[0], clear_to_start_ms=start-cpu[1])
        if len(linger) == 1:
            result["clear_minus_linger_end_ms"] = cpu[1]-linger[0][1]
        for push in releases:
            push["release_minus_clear_ms"] = push["released_ms"]-cpu[1]
    return result


def report(folder, logs=None, strict=False):
    row = base.analyze(folder)
    roots = [folder.parent] + ([logs] if logs and logs != folder.parent else [])

    def lines(path):
        return path.read_text(encoding="utf-8-sig").splitlines()

    bundle = next((root for root in roots if all((root/f).is_file()
                  for f in base.LOGS[:2])), None)
    require(bundle is not None, "need matching pmset.txt and powerd.txt")
    pmset, powerd, slow = [lines(bundle/f) if (bundle/f).is_file() else [] for f in base.LOGS]
    if row["wall"] is None:
        def time_of(name):
            return base.evidence.once.load(folder, name)["utc_ns"]
        row["wall"] = base.wall_report((pmset, powerd, slow), time_of("request"),
                                       time_of("observer/first"), time_of("observer/journal-armed"),
                                       row["ticks"])
    wall = row["wall"]
    require("priority_bounds_ms" in wall, "missing board priority bounds")
    pmrd = [s for root in roots for f in root.glob("pmrd.txt") for s in lines(f)]
    assertions = [s for root in roots for f in root.glob("assertions*.txt") for s in lines(f)]
    result = attribute(wall, pmrd, assertions, powerd)
    if not any(wall["client_max_ms_excluded_from_union"].values()):
        result["missing"].append("pmset_ack_summary")
    require(not strict or not result["missing"], "missing evidence: " + ", ".join(result["missing"]))
    result["summary_max_ms_not_added"] = wall["client_max_ms_excluded_from_union"]
    result["priority_bounds_ms"] = wall["priority_bounds_ms"]
    result["will_sleep_utc_ns"] = wall["will_sleep_utc_ns"]
    return row, result


def compare(rows):
    require(len({r["run"] for r in rows}) == len(rows), "duplicate run")
    require(len({(r["epoch"], r["kernel"], r["seq"]) for r in rows}) == len(rows),
            "duplicate transaction")
    pairs = []
    for i, a in enumerate(rows):
        for j, b in enumerate(rows[i+1:], i+1):
            check = base.compare(a, b)
            if a["seq"] != b["seq"]:
                check["exclusions"].append("order")
            if check["exclusions"]:
                check.update(comparable=False, delta_ms={})
            pairs.append(dict(indices=[i, j], **check))
    modes = {r["wifi"] for r in rows}
    shared = set.intersection(*({r["seq"] for r in rows if r["wifi"] == m} for m in modes))
    return dict(mode_order_confounded=len(modes) > 1 and not shared, pairs=pairs)


def capture(folder, out):
    """One bounded, post-resume read on the recording Mac, never a live observer."""
    require(sys.platform == "darwin", "collection requires the recording Mac")
    row = base.analyze(folder)
    req = base.evidence.once.load(folder, "request")
    require(base.evidence.pm.identity() == (row["kernel"], req["session"]), "wrong boot")
    a = req["utc_ns"] // SECOND
    b = base.evidence.once.load(folder, "observer/first")["utc_ns"] // SECOND
    require(a <= b <= a+180 and not out.exists(), "need short capture and a fresh directory")

    def stamp(second):
        return datetime.fromtimestamp(second).strftime("%Y-%m-%d %H:%M:%S")

    def read(*args):
        return subprocess.run(args, capture_output=True, text=True, errors="replace",
                              check=True, timeout=45).stdout.splitlines()

    pred = " OR ".join('eventMessage CONTAINS "' + v + '"' for v in (*POWER, ROOT, RESP, PUSH))
    events = read("/usr/bin/log", "show", "--style", "compact", "--info", "--debug",
                  "--start", stamp(a-1), "--end", stamp(b+2), "--predicate", pred)
    selected = {
        "pmrd.txt": [s for s in events if ROOT in s and any(k in s for k in
                     ("assertionsUser", "kPMCPUAssertion", "ON_STATE->SLEEP_STATE"))],
        "assertions.txt": [s for s in events if PUSH in s or POWER[0] in s],
        "slow-acks.txt": [s for s in events if RESP in s],
        "powerd.txt": [s for s in events if "powerd[" in s and any(v in s for v in POWER)],
        "pmset.txt": [s for s in read("/usr/bin/pmset", "-g", "log")
                      if stamp(a) <= s[:19] <= stamp(b) and
                      ("Entering Sleep state" in s or "Client Acks" in s)]
    }
    out.mkdir(mode=0o700)
    for name, content in selected.items():
        with (out/name).open("x", encoding="utf8") as f:
            f.writelines(s+"\n" for s in content)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rounds", type=Path, nargs="+")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--logs", type=Path, help="supplemental evidence directory")
    group.add_argument("--collect", type=Path, help="read local logs into a fresh directory")
    parser.add_argument("--strict", action="store_true", help="require all attribution markers")
    args = parser.parse_args(argv)
    try:
        if args.collect:
            require(len(args.rounds) == 1, "collect one completed round")
            capture(args.rounds[0], args.collect)
        results = [report(d, args.logs or args.collect, args.strict) for d in args.rounds]
        rows = [r for r, _ in results]
        groups = compare(rows)
        for pair in groups["pairs"]:
            if any(results[i][1]["missing"] for i in pair["indices"]):
                pair.update(comparable=False, delta_ms={})
                pair["exclusions"].append("missing_evidence")
        keys = "seq wifi kernel epoch boot_path fallback veto fault ms".split()
        print(json.dumps(dict(rounds=[dict(**{k: r[k] for k in keys}, timing=t)
                                      for r, t in results], **groups), indent=2))
    except base.evidence.ERRORS as error:
        print("PM attribution failed: " + str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
