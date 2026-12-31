#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL377. Read current sysctls with --live, or replay JSON. Never request sleep."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

NODES = ("lpm_cycle", "sleep_cpu", "sleep_residency", "sleep_evidence",
         "wake_trace", "wake_routes", "wake_spmi", "lpm_stats")
HZ = 19200000
MASK = 0xffffffff
STATES = (0, 4, 0x01000044, 0x0100c344)
VETO = ("none", "route", "alarm", "cpu_vote", "mapping", "ufs", "osi", "tcs",
        "cpu_fallback", "cancel", "poison", "cpu_off")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(key):
    value = subprocess.check_output(["/usr/sbin/sysctl", "-n", key], timeout=6, text=True).strip()
    require(value, "empty " + key)
    return value


def identity():
    return (read("kern.uuid"), hashlib.sha256(read("kern.bootsessionuuid").encode()).hexdigest())


def capture():
    kernel, session = identity()
    raw = {k: read("kern.tb710fu_" + k) for k in NODES}
    require(raw["lpm_cycle"] == read("kern.tb710fu_lpm_cycle") and
            (kernel, session) == identity(), "boot or PM cycle changed during capture")
    return dict(kernel=kernel, session=session, raw=raw)


def fields(text):
    out = {}
    for word in text.split():
        if "=" in word:
            k, v = word.split("=", 1)
            if k == "restore":  # legacy sleep_cpu repeats this unqualified name
                continue
            require(k not in out and v, "duplicate or missing " + k)
            out[k] = v
    return out


def n(d, key):
    return int(d[key], 0)


def totals(text):
    m = re.search(r"\bdeep=\(att=(\d+) pd=(\d+) inl=(\d+) err=(\d+) ", text)
    require(m, "missing cumulative PSCI counters")
    return tuple(map(int, m.groups()))


def subsystem(c, key, span):
    valid = n(c, key+"_valid")
    require(valid in (0, 1), "bad " + key + " validity")
    if not valid:
        return None
    ticks, count = n(c, key+"_ticks"), n(c, key+"_count")
    require(0 <= count <= MASK and 0 <= ticks <= span and bool(ticks) == bool(count),
            "inconsistent " + key)
    return dict(count=count, ms=round(ticks/19200, 3), percent=round(ticks*100/span, 3))


def domain(pm, ev, key, window):
    if pm[key] != "ok":
        return None
    def sample(edge):
        state, cnt, enter, leave, ticks = ev[key+edge].split(",")
        require(state == "ok" and 0 <= int(cnt) <= MASK and 0 <= int(enter) <= int(leave),
                "invalid " + key + " sample")
        return tuple(map(int, (cnt, enter, leave, ticks)))
    a, b = sample("0"), sample("1")
    count, ticks = (b[0]-a[0]) & MASK, b[3]-a[3]
    us = ticks * 1000000 // HZ
    require(count < 2**31 and 0 <= a[3] <= b[3] and 0 <= us <= window and
            a[1] <= b[1] and a[2] <= b[2] and (count or a == b) and
            (not count or (b[2] > a[2] and (b[1] == b[2] or ticks > 0))) and
            (count, ticks, us//1000, us*10000//window) ==
            tuple(n(pm, key+"_"+k) for k in ("count", "ticks", "ms", "bp")), "unpaired " + key)
    return dict(count=count, ms=us/1000, percent=n(pm, key+"_bp")/100)


def inspect(item, before, result):
    raw = item["raw"]
    c, cpu, pm, ev, tr, routes, spmi = [fields(raw[key]) for key in NODES[:-1]]
    seq = n(c, "seq")
    require(n(c, "v") == 1 and all(n(v, "v") == 2 for v in (tr, routes, spmi)), "schema mismatch")
    now = totals(raw["lpm_stats"])
    require(item["kernel"] and re.fullmatch("[0-9a-f]{64}", item["session"]), "missing boot identity")
    require(all(n(v, "seq") == seq for v in (pm, ev, tr, routes, spmi)), "PM sequence mismatch")
    result.update(seq=seq, status=pm["status"])
    if before is not None:
        require(all(before[k] == item[k] for k in ("kernel", "session")), "different boot")
        old = before["raw"]
        require(n(fields(old["lpm_cycle"]), "seq")+1 == seq, "nonadjacent baseline")
        require(not report(before)["issues"], "invalid baseline")
    if seq == 0 and pm["status"] == "init":
        require(before is None and tr["status"] == "init" and "cpu_sleep: init" == raw["sleep_cpu"]
                and ev["status"] == "init", "inconsistent baseline")
        return
    veto = n(c, "veto")
    result.update(veto=VETO[veto] if 0 <= veto < len(VETO) else veto,
                  undo=n(c, "undo"), blocked=n(c, "blocked"), fallback=pm.get("fallback"))
    require(pm["status"] == ev["status"] == "resume" and n(c, "enter") == 1,
            "no single completed wait")
    require(tr["status"] == "restored" and n(cpu, "seq") == seq,
            "stale CPU or IRQ record")
    depth, span, window = n(c, "depth"), n(c, "window_ticks"), n(pm, "window_us")
    start, end, arm, elapsed = [n(ev, k) for k in ("start", "end", "arm_start", "arm_ticks")]
    require(ev["timing"] == "ok" and n(pm, "rpmh_hz") == n(pm, "counter_hz") == HZ and
            all(n(ev, k) == HZ for k in ("start_hz", "end_hz", "arm_hz")) and
            0 < start <= arm < arm+elapsed <= end and 0 < span <= end-start and
            0 < window == (end-start)*1000000//HZ, "timing mismatch")
    counters = tuple(n(pm, k) for k in ("attempts", "powerdowns", "inline_returns", "errors"))
    att, pd, inline, err = counters
    require(0 <= depth < len(STATES) and n(ev, "requested") == STATES[depth] and
            n(pm, "psci_state") == (STATES[depth] if att else 0) and
            att == inline+pd and 0 <= err <= inline and pd in (0, 1) and
            all(0 <= x <= y <= MASK for x, y in zip(counters, now)), "PSCI mismatch")
    if before is not None:
        require(tuple((x-y) & MASK for x, y in zip(now, totals(old["lpm_stats"]))) == counters,
                "cumulative PSCI mismatch")
    wfi = n(pm, "wfi")
    path = ("psci_powerdown" if pd else "psci_then_wfi" if inline and wfi else
            "psci_inline" if inline else "wfi" if wfi else "unknown")
    require(pm["boot_path"] == path and path != "unknown" and (n(cpu, "reason") == 4) == bool(pd)
            and n(cpu, "entries") == 1 and not n(cpu, "unarmed"), "wait path mismatch")
    result.update(guest=path, depth=depth, state=("WFI", "C4", "D4", "E3")[depth], psci=counters, wait_ms=round(elapsed/19200, 3),
                  firmware_ms=round(span/19200, 3), pm_ms=window/1000)
    result["firmware"] = {k: subsystem(c, k, span) for k in ("apss", "adsp")}
    result["rpmh"] = {k: domain(pm, ev, k, window) for k in ("cxsd", "ddr", "aosd")}
    for group in ("firmware", "rpmh"):
        result["unknown"].extend(k for k, v in result[group].items() if v is None)
    source = n(tr, "confirmed")
    result.update(first_irq=n(tr, "first_irq"), final_irq=n(tr, "final_irq"), polls=n(tr, "polls"))
    # The virtual timer deadline exits directly from ArmCpu without
    # BoardTrace::confirm. Do not claim a PMIC alarm on that path.
    timer = n(cpu, "reason") == 2
    if timer:
        require(not source and n(cpu, "intid") == 27 and n(tr, "final_irq") == MASK
                and n(c, "wake_s") > 0, "unconfirmed timer")
        result["wake"] = "virtual_timer"
    else:
        require(n(cpu, "reason") in (1, 4) and 1 <= source <= 5 and
                n(cpu, "intid") == n(tr, "final_irq") == (0, 513, 513, 240, 27, 27)[source],
                "unconfirmed wake")
        result["wake"] = ("unknown", "power", "rtc", "cover", "poll_power", "poll_cover")[source]
    if not n(routes, "pdc_valid"):
        result["unknown"].append("pdc")
    if not n(spmi, "valid"):
        result["unknown"].append("spmi")
    elif source in (1, 2):
        which = "alarm" if source == 2 else "pon"
        require(n(spmi, which+"_ee") == 0 and n(spmi, which+"_irq") >= 0, "foreign wake child")
    if source == 1 and not n(c, "wake"):
        result["wake"] = "power_rt"  # direct PON RT_STS fallback
    else:
        require(n(c, "wake") == (source if source <= 2 else 0), "PMIC mismatch")
    require(n(c, "wake_s") == n(ev, "wake_after_s") and
            (not n(c, "wake_s") or (source == 2 if depth else timer)),
            "PMIC or timer mismatch")
    require(not (veto or n(c, "undo") or n(c, "blocked") or err or n(cpu, "cpu_off_failures")) and
            cpu["prepare_ddr"] == cpu["restore_ddr"] == "complete" and
            all(cpu[k] in ("cached", "written") for k in ("prepare_l3", "restore_l3")), "PM failure")
    if depth:
        require(n(c, "ok") == 1 and att and not wfi and pm["fallback"] == "none" and
                (not inline or not n(pm, "last_rc")) and
                not n(pm, "periodic") and n(ev, "spi_armed") == n(ev, "context") == n(ev, "reset_entry") == 1
                and not n(c, "osi") and (not n(c, "ufs") or not (n(c, "park") or n(c, "unpark")))
                and (depth < 3 or not n(c, "rpmh") or n(c, "votes") > 0), "deep entry or restore failed")
    else:
        require(not att and wfi and n(pm, "periodic"), "missing WFI baseline")


def report(item, before=None):
    result = dict(issues=[], unknown=[])
    try:
        inspect(item, before, result)
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError) as exc:
        result["issues"].append(str(exc))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--live", action="store_true", help="read only, print snapshot to stdout")
    src.add_argument("--file", type=Path, help="replay a saved snapshot")
    parser.add_argument("--before", type=Path, help="require adjacent samples in the same boot")
    args = parser.parse_args()
    def load(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))
    item = capture() if args.live else load(args.file)
    item["summary"] = report(item, load(args.before) if args.before else None)
    print(json.dumps(item, indent=2))
    return int(bool(item["summary"]["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
