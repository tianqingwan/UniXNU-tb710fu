#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read PL379 state or replay PL377–379 JSON. Never change settings or request sleep.

A clean decode is not a sleep verdict. Guest reset, firmware residency, IRQ
confirmation and peripheral observations are intentionally separate.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from uuid import UUID

from tb710fu_pl377_report import (HZ, MASK, NODES as CORE, STATES, VETO as VETO377, domain,
                                 fields, n, read, require, subsystem, totals)

VETO = VETO377 + ("display", "lid", "context", "expired", "gpu", "audio", "adsp", "cohort", "wifi")
# Never substitute journal cut-points for the PM or firmware windows.
NODES = CORE + ("lpm_journal", "lpm_trial", "sleep_scanout", "standby_status",
                "touch_status", "panel_status", "sleep_drain", "power")
BAD = (ValueError, KeyError, TypeError, AttributeError, OverflowError)


def uuid_text(s):
    u = UUID(s)
    require(u.int and str(u) == s.lower(), "bad UUID")
    return str(u).upper()


def identity():
    boot = read("kern.bootsessionuuid")
    uuid_text(boot)
    return uuid_text(read("kern.uuid")), hashlib.sha256(boot.encode()).hexdigest()


def power():
    text = subprocess.check_output(["/usr/bin/pmset", "-g", "batt"], text=True, timeout=4)
    sources = re.findall(r"Now drawing from '(Battery|AC|UPS) Power'", text)
    values = re.findall(r"(?<!\d)(\d{1,3})%", text)
    require(len(sources) == len(values) == 1 and int(values[0]) <= 100, "ambiguous power")
    return f"source={sources[0].lower()} pct={int(values[0])} utc={time.time_ns()//1000000}"


def capture():
    kernel, session = identity()
    raw, missing = {}, {}
    for key in NODES:
        try:
            if key == "power":
                raw[key] = power()
            else:
                group = "hw" if key == "panel_status" else "kern"
                raw[key] = read(group + ".tb710fu_" + key)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            missing[key] = type(exc).__name__
    if "lpm_cycle" in raw:
        require(raw["lpm_cycle"] == read("kern.tb710fu_lpm_cycle"), "PM cycle changed")
    require((kernel, session) == identity(), "boot changed")
    return dict(kernel=kernel, session=session, raw=raw, missing=missing)


def header(item):
    kernel = uuid_text(item["kernel"])
    session = item["session"]
    require(re.fullmatch("[0-9a-f]{64}", session), "bad session hash")
    c = fields(item["raw"]["lpm_cycle"])
    seq = n(c, "seq")
    require(n(c, "v") == 1 and 0 <= seq <= MASK, "bad cycle")
    return kernel, session, seq, c


def node(raw, key, seq):
    d = fields(raw[key])
    require(n(d, "seq") == seq, "sequence mismatch")
    if key.startswith("wake_"):
        require(n(d, "v") == 2, "schema mismatch")
    return d


def pair(item, before, expected, r):
    kernel, session, seq, c = header(item)
    if expected is not None:
        require(kernel == uuid_text(expected), "wrong kernel UUID")
    r.update(seq=seq, status="init" if not seq else "incomplete")
    if before is not None:
        pk, ps, prev, _ = header(before)
        require((pk, ps) == (kernel, session), "different kernel or boot")
        require(prev + 1 == seq, "nonadjacent baseline")
        for key in ("sleep_evidence", "sleep_residency"):
            d = node(before["raw"], key, prev)
            require(d["status"] == ("resume" if prev else "init"), "incomplete baseline")
        r["paired"] = True
    return c


def timing(pm, ev):
    start, end, arm, elapsed = [n(ev, k) for k in ("start", "end", "arm_start", "arm_ticks")]
    window = n(pm, "window_us")
    require(pm["status"] == ev["status"] == "resume" and ev["timing"] == "ok" and
            n(pm, "counter_hz") == n(pm, "rpmh_hz") == HZ and
            all(n(ev, k) == HZ for k in ("start_hz", "end_hz", "arm_hz")) and
            0 < start <= arm < arm+elapsed <= end < 2**64 and
            0 < window == (end-start)*1000000//HZ, "bad PM window")
    for name, ticks in (("pre_us", arm-start), ("arm_us", elapsed), ("post_us", end-arm-elapsed)):
        if name in ev:
            require(n(ev, name) == ticks*1000000//HZ, "bad " + name)
    return window, elapsed


def guest(raw, old, cpu, pm, ev, depth, r):
    require(pm["status"] == ev["status"] == "resume" and n(cpu, "entries") == 1
            and not n(cpu, "unarmed"), "not a single wait")
    counters = tuple(n(pm, k) for k in ("attempts", "powerdowns", "inline_returns", "errors"))
    att, pd, inline, err = counters
    now = totals(raw["lpm_stats"])
    require(all(0 <= x <= y <= MASK for x, y in zip(counters, now)) and
            att == inline+pd and 0 <= err <= inline and pd in (0, 1), "bad PSCI totals")
    if old is not None:
        previous = totals(old["lpm_stats"])
        require(all(x <= MASK for x in previous) and
                tuple(x-y for x, y in zip(now, previous)) == counters, "PSCI delta mismatch")
    wfi, periodic = n(pm, "wfi"), n(pm, "periodic")
    path = ("psci_powerdown" if pd else "psci_then_wfi" if inline and wfi else
            "psci_inline" if inline else "wfi" if wfi else "unknown")
    require(0 <= depth < len(STATES) and n(ev, "requested") == STATES[depth] and
            n(pm, "psci_state") == (STATES[depth] if att else 0) and
            (not att or depth) and (not pd or not (err or wfi)) and
            (n(cpu, "reason") == 4) == bool(pd) and 0 <= wfi <= MASK and
            pm["boot_path"] == path and path != "unknown", "wait path mismatch")
    r.update(guest=path, psci=counters, wfi=wfi, periodic=periodic)
    if att:
        require(n(ev, "context") == n(ev, "reset_entry") == n(ev, "spi_armed") == 1,
                "missing PSCI prerequisites")
    if inline:
        require(bool(n(pm, "last_rc")) == bool(err), "inline return mismatch")
    if old is not None:
        r["reset"] = bool(pd)
    require(not err and (not depth or (att and not wfi and not periodic and pm["fallback"] == "none"))
            and (depth or (wfi and periodic)), "PSCI error or fallback")


def pmic_stats(text):
    """Require a single PMIC block. The version is not a PDC enable readback."""
    blocks = re.findall(r"\bpmic=\(([^()]*)\)", text)
    require(len(blocks) == 1 and re.findall(r"\bspi513=(\S+)", text) == ["2"],
            "missing, ambiguous or pending SPI 513")
    pmic = fields(blocks[0])
    require(n(pmic, "rdy") == 1 and not n(pmic, "att") and not n(pmic, "st") and
            0x30200 <= n(pmic, "pdc") < MASK and pmic["key"] == "533/0" and
            pmic["alm"] == "536/0/0", "PMIC not armed, storm or wrong APID/owner")
    return pmic


def check_route(routes, spmi):
    # wake_routes prints PDC config with %x, without a 0x prefix. This board
    # uses per-pin enable bit 3 and level-high trigger 4, unlike older banked PDCs.
    cfg = routes["pdc1"]
    require(n(routes, "pdc_valid") == 1 and re.fullmatch(r"[a-fA-F0-9]{1,8}", cfg)
            and int(cfg, 16) & 15 == 12 and n(routes, "gic513") == 2,
            "unverified PDC or pending/disabled SPI 513")
    require(n(spmi, "valid") == 1 and n(spmi, "pon_irq") == 533 and n(spmi, "alarm_irq") == 536
            and not n(spmi, "pon_ee") and not n(spmi, "alarm_ee"), "unverified SPMI routes")


def wake(raw, cpu, ev, c, tr, routes, spmi, r):
    seconds, depth, source = n(c, "wake_s"), n(c, "depth"), n(tr, "confirmed")
    reason, irq = n(cpu, "reason"), n(cpu, "intid")
    r.update(first_irq=n(tr, "first_irq"), final_irq=n(tr, "final_irq"), polls=n(tr, "polls"))
    require(tr["status"] == "restored" and seconds == n(ev, "wake_after_s") and
            0 <= seconds <= 86400, "stale wake record")
    if r["guard"]:
        pmic = pmic_stats(raw["lpm_stats"])
        require(n(pmic, "w") == n(c, "wake"), "PMIC wake mismatch")
    if reason == 2:
        require(irq == 27 and not source and n(tr, "final_irq") == MASK and not n(c, "wake"),
                "unconfirmed timer")
        r.update(wake="virtual_timer", rtc=False)
        require(not depth and seconds, "timer instead of PMIC")
        return
    require(reason in (1, 4) and 1 <= source <= 5 and
            irq == n(tr, "final_irq") == (0, 513, 513, 240, 27, 27)[source], "unconfirmed wake")
    confirmed = ("unknown", "power", "rtc", "cover", "poll_power", "poll_cover")[source]
    if source == 1 and not n(c, "wake"):
        confirmed = "power_rt"
    else:
        require(n(c, "wake") == (source if source <= 2 else 0), "PMIC mismatch")
    if source in (1, 2):
        check_route(routes, spmi)
        name, expected = ("alm", "536/0/0") if source == 2 else ("key", "533/0")
        require(re.findall(r"\b"+name+r"=([^\s)]+)", raw["lpm_stats"]) == [expected],
                "missing, ambiguous or mismatched child APID")
    r.update(wake=confirmed, rtc=source == 2)
    require((source == 2) == bool(seconds and depth), "unexpected timed wake")


def restore(c, cpu, r):
    failed = (n(c, "undo") or n(c, "blocked") or cpu["restore_ddr"] != "complete" or
              cpu["restore_l3"] not in ("cached", "written") or
              (n(c, "depth") and n(c, "ufs") and n(c, "park") == 0 and n(c, "unpark")))
    if failed:
        r["recovery"]["pm"] = "failed"
        raise ValueError("restore failed or blocked")
    r["recovery"]["pm"] = "clean" if not n(c, "veto") else "unwound"
    require(not n(c, "veto") and not n(cpu, "cpu_off_failures") and
            cpu["prepare_ddr"] == "complete" and cpu["prepare_l3"] in ("cached", "written") and
            (not n(c, "depth") or (n(c, "ok") == 1 and not n(c, "osi") and
             (not n(c, "ufs") or not n(c, "park")) and
             (n(c, "depth") < 3 or not n(c, "rpmh") or n(c, "votes") > 0))), "entry veto or failure")


GATES = ("LidOpen", "DisplayStopped", "GpuParked", "AudioParked", "CpuVoted",
         "CoresOff", "PowerRouted", "AlarmVerified", "StorageParked", "OsiEnabled",
         "AdspRest", "TcsWritten")
CAUSE = {"wifi": "WifiEndpoint", "lid": "LidOpen", "display": "DisplayStopped", "gpu": "GpuParked",
         "audio": "AudioParked", "cpu_vote": "CpuVoted", "cpu_off": "CoresOff",
         "route": "PowerRouted", "alarm": "AlarmVerified", "ufs": "StorageParked",
         "osi": "OsiEnabled", "adsp": "AdspRest", "tcs": "TcsWritten"}


def participation(raw, seq, r):
    """Only interpret the matched final journal. Its counters have separate windows."""
    text = raw.get("lpm_journal", "")
    if not re.search(r"\b(?:prepared|required|ready|known|awake)=", text):
        return
    j = fields(text)
    if n(j, "stage") != 6:
        return
    require(n(j, "seq") == seq and n(j, "depth") == r["depth"], "journal cycle mismatch")

    def mask(key, bits):
        value = j[key]
        require(re.fullmatch("[0-9]+", value) and int(value) < 1 << bits, "bad " + key)
        return int(value)

    def names(value):
        return [name for i, name in enumerate(GATES) if value & (1 << i)]

    prepared = mask("prepared", 5)
    required, ready = mask("required", len(GATES)), mask("ready", len(GATES))
    known, awake = mask("known", 3), mask("awake", 3)
    veto = n(j, "veto")
    require(0 <= veto < len(VETO) and VETO[veto] == r["veto"], "journal veto mismatch")
    admitted = bool(n(j, "steps") & 4)
    # A veto records the first rejected condition. Later conditions may
    # never have been evaluated and are not independent causes.
    smem = {name: "unknown" if not known & bit else "awake" if awake & bit else "asleep"
            for name, bit in (("wpss", 1), ("adsp", 2), ("soccp", 4))}
    r["cohort"] = dict(prepared=names(prepared), required=names(required), ready=names(ready),
                       drivers_unprepared=names(required & 31 & ~prepared),
                       admitted=admitted, unconfirmed=names(required & ~ready), smem=smem,
                       veto=VETO[veto], blocker=CAUSE.get(VETO[veto], VETO[veto]) if veto else None)
    fault = mask("fault", 3) if "fault" in j else 0
    r["cohort"]["restore_faults"] = [x for bit, x in ((1, "display"), (2, "audio"), (4, "wifi")) if fault & bit]
    require(not fault, "driver recovery failure")
    require(not (awake & ~known), "awake without SMEM sample")
    require(not (ready & 1024) or smem["adsp"] == "asleep", "missing ADSP proof")
    if admitted or n(j, "allowed") or (r["depth"] and not veto):
        require(admitted and r["depth"] > 0 and n(j, "allowed") > 0,
                "invalid admission stage")
        # Mirror takeTrial() on actual admission only: a preflight veto
        # deliberately preserves the requested gates while reverting to WFI.
        expected = 127
        if r["wake_s"]:
            expected |= 128
        if r["ufs"] or (r["depth"] == 3 and r["tier"] == 3):
            expected |= 256
        if r["depth"] >= 2:
            expected |= 512
        if r["depth"] == 3 and r["tier"]:
            expected |= 2048
            # PL388 retains the DDR base tier and adds ADSP readiness for
            # each optional experiment. Earlier journals have no selector.
            if r["tier"] >= 2 or r.get("experiment"):
                expected |= 1024
        require(required == expected and prepared == 31 and not (required & ~ready),
                "admitted without required gates")


def guarded_cycle(raw, c, r):
    """Decode guard v1 without promoting historical or partial records."""
    if "lpm_journal" not in raw:
        return
    j = fields(raw["lpm_journal"])
    if "guard" not in j:
        r["unknown"].append("guard")
        return
    require(n(j, "guard") == 1 and n(j, "seq") == r["seq"], "wrong guard or sequence")
    keys = ("stage", "arm_done", "armed_rc", "rtc_start", "rtc_now", "rtc_goal", "checks",
            "reject", "failed_at", "hcs", "parked", "gated", "irq_bits")
    g = r["guard"] = {key: n(j, key) for key in keys}
    require(g["stage"] == 6 and not any(g[k] for k in ("failed_at", "parked", "gated", "reject")),
            "incomplete or failed recovery")
    require(r["cohort"] and not any(n(j, k) for k in ("fault", "poison", "undo", "veto"))
            and n(j, "open") == 1, "missing cohort or unsafe final status")
    require(n(j, "requested") == r["depth"]*100000+r["wake_s"] and
            n(j, "wake") == n(c, "wake"), "journal request or wake mismatch")
    if r["depth"] and r["ufs"]:
        require(0 < g["hcs"] < MASK and g["hcs"] & 11 == 11, "UFS link not restored")
    if r["depth"] == 3 and r["wake_s"]:
        grade = r.get("experiment", 0)
        require(grade in range(4) and (not grade or r["wake_s"] in (60, 1800)) and
                (r["tier"], r["ufs"], n(c, "votes")) == (1, 2, (3, 4, 5, 7)[grade]),
                "unexpected E3 vote profile")
        if "exp" in c or "exp_applied" in c or "exp_err" in c:
            require(n(c, "exp") == grade and n(c, "exp_applied") == int(bool(grade)) and
                    not n(c, "exp_err"), "incomplete experiment")
        require(g["irq_bits"] == 2, "RTC child missing, ambiguous or unreadable")
        require(g["arm_done"] == 1 and not g["armed_rc"] and
                1 <= g["rtc_start"] <= g["rtc_now"] <= g["rtc_goal"]-2 and
                g["rtc_start"] + r["wake_s"] == g["rtc_goal"] <= MASK and
                1 <= g["checks"] == n(j, "att") <= MASK, "invalid RTC arm or final checks")


def scanout(raw, old):
    # GOP and input mode counters have their own epochs. Only compare GOP
    # with GOP. Never infer that the actual pixels were seen by the user.
    text = raw["sleep_scanout"]
    suspend, resume = text.split(" | ", 1)
    ok = suspend.startswith("sus dcs28=1 sc=1 ") and resume.startswith("res dcs29=1 sc=1 ")
    if " seq=" not in resume and " prepared=" not in resume:
        return dict(driver="legacy_ok" if ok else "failed", paired=False)
    def metrics(s):
        pairs = re.findall(r"\b(seq|prepared|ready|faults|tries|ack28|ack29)=([^\s]+)", s)
        require(len(dict(pairs)) == len(pairs), "duplicate scanout field")
        return {k: int(v) for k, v in pairs}
    a = metrics(resume)
    paired = False
    if old is not None:
        b = metrics(old["sleep_scanout"])
        require(b["seq"]+1 == a["seq"], "stale GOP record")
        paired = True
    require(set(a) == {"seq","prepared","ready","faults","tries","ack28","ack29"}, "partial scanout")
    ok = ok and a["prepared"] == a["ready"] == 1 and a["ack28"] == a["ack29"] == 3
    return dict(driver="ready" if ok else "failed", paired=paired, **a)


def standby(raw, old, seq):
    s = fields(raw["standby_status"])
    require(n(s, "v") == n(s, "ready") == 1 and n(s, "will") == seq and
            not n(s, "setup_err") and n(s, "phase") == 5 and not n(s, "off") and
            n(s, "reason") == n(fields(raw["sleep_cpu"]), "reason"), "invalid PM stage or backlight")
    if old is not None:
        b = fields(old["standby_status"])
        require(n(b, "will")+1 == seq and n(s, "cancel") == n(b, "cancel") and
                all(n(s, k) == n(b, k)+1 for k in ("entries", "restores", "powered")),
                "missing PM completion")
    return dict(off=n(s, "off"), reason=n(s, "reason"), powered=n(s, "powered"))


def progress(raw, old, key, counters):
    a, b = fields(raw[key]), fields(old[key])
    require(all(0 <= n(b, k) <= n(a, k) for k in counters), "counter reset")
    return {name: n(a, name) - n(b, name) for name in counters}


def battery(raw, old, elapsed):
    # Only kernel sleepDrainBegin/End straddle this exact PM transition.
    # pmset samples bracket it but also include ordinary awake time.
    b, a = fields(old["power"]), fields(raw["power"])
    require(a["source"] == b["source"] == "battery" and
            all(0 <= n(i, "pct") <= 100 for i in (a, b)), "external or invalid power")
    d = fields(raw["sleep_drain"])
    ms = n(d, "ms")
    require(raw["sleep_drain"] != old["sleep_drain"] and d["ext"] == "0->0" and
            0 < ms == elapsed//19200 == n(fields(raw["sleep_cpu"]), "asleep_ms")
            and n(a, "utc")-n(b, "utc") >= ms, "stale or external drain")
    start, end = map(int, d["soc"].split("->"))
    mv0, mv1 = map(int, d["mv"].split("->"))
    require(0 <= min(start, end) <= max(start, end) <= 100 and min(mv0, mv1) > 0, "invalid battery")
    return dict(ms=ms, start_percent=start, end_percent=end, change_pp=end-start)


def report(item, before=None, *, expected_kernel=None):
    """Return independently validated evidence; None denotes unavailable data."""
    recovery = dict(pm="unknown", scanout=None, standby=None, touch=None, panel=None)
    r = dict(issues=[], unknown=[], paired=False, status="invalid", guest=None, reset=None,
             wake=None, rtc=None, battery=None, recovery=recovery, cohort=None, guard=None,
             firmware=dict(apss=None, adsp=None), rpmh=dict(cxsd=None, ddr=None, aosd=None))

    def check(key, test):
        try:
            return test()
        except BAD as exc:
            r["issues"].append(f"{key}: {exc}")
            return None

    c = check("identity", lambda: pair(item, before, expected_kernel, r))
    if c is None:
        return r
    raw, old, seq = item["raw"], before["raw"] if before is not None else None, r["seq"]
    data = {}
    for key in CORE[1:-1]:
        if not seq and key == "sleep_cpu":
            check(key, lambda: require(raw[key] == "cpu_sleep: init", "bad initial CPU sample"))
        else:
            data[key] = check(key, lambda: node(raw, key, seq)) or {}
    pm, ev, cpu = data["sleep_residency"], data["sleep_evidence"], data.get("sleep_cpu", {})
    tr = data["wake_trace"]
    if not seq:
        check("init", lambda: require(pm["status"] == ev["status"] == tr["status"] == "init"
              and not any(totals(raw["lpm_stats"])) and not any(n(c, k) for k in ("blocked", "undo", "veto", "enter")),
              "inconsistent baseline"))
        return r

    r.update(status=pm.get("status", "incomplete"), fallback=pm.get("fallback"))
    if not r["paired"]:
        r["unknown"].append("baseline")
    for k in ("veto", "undo", "blocked", "depth", "rpmh", "ufs", "wake_s", "enter"):
        value = check(k, lambda: n(c, k))
        r["tier" if k == "rpmh" else k] = value
    if r["veto"] in range(len(VETO)):
        r["veto"] = VETO[r["veto"]]
    if r["depth"] in range(len(STATES)):
        r["state"] = ("WFI", "C4", "D4", "E3")[r["depth"]]
    if "exp" in c:
        r["experiment"] = check("exp", lambda: n(c, "exp"))
    check("cohort", lambda: participation(raw, seq, r))
    check("guard", lambda: guarded_cycle(raw, c, r))
    if r["undo"] or r["blocked"] or (r["guard"] or {}).get("stage") == 8:
        recovery["pm"] = "failed"
    if r["enter"] != 1:
        r["issues"].append("no completed wait")
        return r
    if old is not None:
        check("baseline CPU", lambda: node(old, "sleep_cpu", seq-1) if seq > 1 else
              require(old["sleep_cpu"] == "cpu_sleep: init", "stale CPU sample"))
    check("guest", lambda: guest(raw, old, cpu, pm, ev, r["depth"], r))
    check("wake", lambda: wake(raw, cpu, ev, c, tr, data["wake_routes"], data["wake_spmi"], r))
    check("pm", lambda: restore(c, cpu, r))
    if (r["guard"] or {}).get("stage") == 8:
        recovery["pm"] = "failed"
    window = check("timing", lambda: timing(pm, ev))
    if window:
        us, elapsed = window
        r.update(pm_ms=us/1000, wait_ms=round(elapsed/19200, 3))
        span = check("firmware", lambda: n(c, "window_ticks"))
        if span is not None and 0 < span <= elapsed:
            r["firmware_ms"] = round(span/19200, 3)
            for key in r["firmware"]:
                r["firmware"][key] = check(key, lambda: subsystem(c, key, span))
        else:
            r["issues"].append("bad firmware window")
        for key in r["rpmh"]:
            r["rpmh"][key] = check(key, lambda: domain(pm, ev, key, us))
    for group in ("rpmh", "firmware"):
        r["unknown"].extend(k for k, v in r[group].items() if v is None)

    if "sleep_scanout" in raw:
        recovery["scanout"] = check("scanout", lambda: scanout(raw, old))
        if (recovery["scanout"] or {}).get("driver") == "failed":
            r["issues"].append("scanout recovery failed")
        elif r["guard"] and (recovery["scanout"] or {}).get("faults"):
            r["issues"].append("scanout reported faults")
    if "standby_status" in raw:
        recovery["standby"] = check("standby", lambda: standby(raw, old, seq))
    if old is not None:
        for group, key, counters in (("touch", "touch_status", ("frames", "delivered", "hid_failures")),
                                     ("panel", "panel_status", ("direct", "retired", "mapfail"))):
            if key in raw and key in old:
                recovery[group] = check(group, lambda: progress(raw, old, key, counters))
                if (recovery[group] or {}).get(counters[-1]):
                    r["issues"].append(group + " errors increased")
                if r["guard"] and recovery[group] and not recovery[group][counters[0]]:
                    r["issues"].append(group + " progress unconfirmed")
        if window and recovery["standby"] and "sleep_drain" in raw and "power" in raw:
            try:
                r["battery"] = battery(raw, old, elapsed)
            except BAD as exc:
                r["battery_unavailable"] = str(exc)
    r["unknown"].extend(k for k in ("scanout", "standby", "panel", "touch") if recovery[k] is None)
    r["unknown"].extend(k for k in ("battery", "reset", "wake", "rtc", "guest") if r[k] is None)
    return r


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--live", action="store_true", help="read sysctls and battery status")
    src.add_argument("--file", type=Path, help="replay a snapshot")
    parser.add_argument("--before", type=Path, help="require matching boot and adjacent PM sequence")
    parser.add_argument("--kernel", help="require this build UUID")
    args = parser.parse_args()

    def load(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    item = capture() if args.live else load(args.file)
    item["summary"] = report(item, load(args.before) if args.before else None, expected_kernel=args.kernel)
    print(json.dumps(item, indent=2))
    return int(bool(item["summary"]["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
