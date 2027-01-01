#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""One read-only macOS snapshot. No power requests, audio streams, event logs or files."""
import argparse
import ctypes as ct
import hashlib
import json
import plistlib
import re
import subprocess
import sys
import time
from uuid import UUID
from xml.parsers.expat import ExpatError

SETTINGS = ("sleep displaysleep disksleep standby standbydelay standbydelayhigh standbydelaylow "
            "powernap tcpkeepalive ttyskeepawake proximitywake womp networkoversleep "
            "lowpowermode highpowermode powermode hibernatemode autopoweroff acwake lidwake").split()
ASSERTIONS = ("BackgroundTask ApplePushServiceTask UserIsActive PreventUserIdleDisplaySleep "
              "PreventSystemSleep ExternalMedia PreventUserIdleSystemSleep NetworkClientActive "
              "InternalPreventSleep InternalPreventDisplaySleep").split()
PROFILES = {"Battery Power": "battery", "AC Power": "ac", "UPS Power": "ups"}
OWNERS = {"coreaudiod", "powerd", "caffeinate", "bluetoothd", "sharingd", "WindowServer",
          "apsd", "mDNSResponder", "backupd"}
PMSET = "/usr/bin/pmset"
SYSCTL = "/usr/sbin/sysctl"


def number(n, maximum=0xffffffff):
    return n if type(n) is int and 0 <= n <= maximum else None


def flag(v):
    return v if type(v) is bool else None


def signed(v):
    # The top-level IOKit number is 32 bits. BatteryData also has a 64-bit mirror.
    if type(v) is not int:
        return None
    if (1 << 64) - (1 << 31) <= v < 1 << 64:
        v -= 1 << 64
    if 1 << 31 <= v < 1 << 32:
        v -= 1 << 32
    return v if -100000 <= v <= 100000 else None


def profiles(text, query):
    out = {}
    active = None
    for line in text.splitlines():
        line = line.strip()
        if line.endswith(":"):
            label = line[:-1]
            active = None
            if query == "live" and label == "Currently in use":
                active = "current"
            elif query == "custom":
                active = PROFILES.get(label)
            elif query == "cap" and label.startswith("Capabilities for "):
                active = PROFILES.get(label[17:])
            if active:
                out[active] = {}
        elif active:
            match = re.fullmatch(r"(\w+)(?:\s+([0-9]{1,9})(?:\s+\(.*\))?)?", line)
            if match and match[1] in SETTINGS:
                if query == "cap":
                    out[active][match[1]] = True
                elif match[2]:
                    out[active][match[1]] = int(match[2])
    if query == "cap":
        return {key: sorted(row) for key, row in out.items() if row}
    return {key: row for key, row in out.items() if row}


def assertions(text):
    flags, owners = {}, {}
    kernel, section = None, None
    for line in text.splitlines():
        line = line.strip()
        if line == "Assertion status system-wide:":
            section = "summary"
        elif line == "Listed by owning process:":
            section = "owners"
        elif line.startswith("No kernel assertions"):
            kernel, section = False, None
        elif line.startswith("Kernel Assertions:"):
            kernel, section = True, None
        elif section == "summary":
            m = re.fullmatch(r"(\w+)\s+([01])", line)
            if m and m[1] in ASSERTIONS:
                flags[m[1]] = int(m[2])
        elif section == "owners":
            m = re.match(r"pid\s+\d+\(([^)]+)\):\s+\[[^]]+\]\s+(?:[\d:]+\s+)?(\w+)\b", line)
            if m and m[2] in ASSERTIONS:
                owner = m[1] if m[1] in OWNERS else "other"
                counts = owners.setdefault(m[2], {})
                counts[owner] = counts.get(owner, 0) + 1
    audio = sum(owners.get(k, {}).get("coreaudiod", 0) for k in
                ("PreventUserIdleSystemSleep", "PreventSystemSleep", "InternalPreventSleep"))
    return dict(system=flags, owners=owners, kernel_present=kernel,
                audio_sleep_holds_seen=audio if owners else None)


def wake_activity(stats, sched):
    counts = {}
    for line in stats.splitlines():
        m = re.fullmatch(r"\s*(Sleep|Dark Wake|User Wake|Wake) Count:\s*(\d{1,10})\s*", line, re.I)
        if m:
            counts[m[1].lower().replace(" ", "_")] = int(m[2])
    # Requests are plans, not evidence of actual wake events.
    slots, targets, scheduled = set(), set(), {}
    rows = wake_rows = parsed = 0
    for line in sched.splitlines():
        m = re.match(r"^\s*\[(\d{1,8})\]\s+(wakeorpoweron|wake|poweron|sleep|shutdown|restart)\b",
                     line, re.I)
        if not m:
            continue
        rows += 1
        slot, key = int(m[1]), m[2].lower()
        if slot in slots:
            continue
        slots.add(slot)
        scheduled[key] = scheduled.get(key, 0) + 1
        if key in ("wake", "wakeorpoweron"):
            wake_rows += 1
            target = re.match(r"\s+at\s+(\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\s+\d{1,2}:\d{2}:\d{2}"
                              r"(?:\s+[AP]M)?)(?=\s|$)", line[m.end():], re.I)
            if target:
                parsed += 1
                targets.add(target[1])
    return dict(pmset_counts=counts or None, scheduled_seen=scheduled or None,
                scheduled_duplicate_indices=rows - len(slots) if rows else None,
                scheduled_distinct_wake_times=len(targets) if wake_rows and parsed == wake_rows else None)


def session(raw):
    # Match tb710fu_pl378_report.identity without emitting the raw UUID.
    value = raw.strip()
    if not re.fullmatch(rb"[0-9a-fA-F-]{36}", value):
        return None
    text = value.decode("ascii")
    try:
        u = UUID(text)
    except ValueError:
        return None
    return hashlib.sha256(value).hexdigest() if u.int and str(u) == text.lower() else None


def kv(text, keys):
    out = {}
    for key in keys.split():
        nums = re.findall(r"(?:^|\s)" + key + r"=(-?[0-9]{1,20})(?=\s|$)", text)
        if len(nums) == 1:
            out[key] = int(nums[0])
    return out


def pm_cycle(first, last, trace):
    journal = kv(last, "seq stage depth ready veto wake known awake fault undo att pd inl err arm_done")
    wake = kv(trace, "v seq entry first_irq final_irq confirmed polls rejected")
    stable = first == last and bool(first) and "seq" in journal and "stage" in journal
    restored = "status=restored" in trace.split() and wake.get("v") == 2
    # The trace sequence belongs to the input driver. Never join on seq alone.
    return dict(journal=journal or None, journal_unchanged=stable if first and last else None,
                audio_parked_bit=bool(journal["ready"] & 8) if journal.get("seq") and
                "ready" in journal and stable else None,
                audio_recovery_fault=bool(journal["fault"] & 2) if "fault" in journal else None,
                wake_trace=wake if restored and wake.get("seq") else None)


def clocks():
    if sys.platform != "darwin":
        return None
    try:
        lib = ct.CDLL("/usr/lib/libSystem.B.dylib")
        tb = (ct.c_uint32 * 2)()
        if lib.mach_timebase_info(ct.byref(tb)) or not all(tb):
            return None
        lib.mach_continuous_time.restype = lib.mach_absolute_time.restype = ct.c_uint64
        return tuple(t * tb[0] // (tb[1] * 1000000)
                     for t in (lib.mach_continuous_time(), lib.mach_absolute_time()))
    except (OSError, AttributeError):
        return None


def sample_age(row, now):
    wall = number(row.get("Tb710fuPowerSampleContinuousMs"), 2**53)
    awake = number(row.get("Tb710fuPowerSampleAwakeMs"), 2**53)
    if not now or not wall or not awake:
        return None, None
    age, up = now[0] - wall, now[1] - awake
    return age, 0 <= age <= 90000 and up >= 0 and abs(age - up) <= 2


def endpoint(d, batt, now):
    result = {}
    sources = re.findall(r"(?m)^Now drawing from '(Battery Power|AC Power|UPS Power)'\s*$", batt)
    source = PROFILES[sources[0]] if len(sources) == 1 else None
    data = d.get("BatteryData")
    gauge = data if type(data) is dict else {}
    # Do not use top-level AppleRawCurrentCapacity: it can survive a failed GET.
    remaining = number(gauge.get("RemainingCapacity"), 100000)
    full = number(gauge.get("FullChargeCapacity"), 100000)
    mv = number(d.get("Voltage"), 30000)
    ma = signed(d.get("InstantAmperage", d.get("Amperage")))
    nested = signed(gauge.get("InstantAmperage"))
    valid = flag(d.get("Tb710fuBatteryPowerValid"))
    net = valid is True and ma is not None and bool(mv) and (
        "InstantAmperage" not in gauge or nested == ma)
    age, fresh = sample_age(d, now)
    cycle = number(d.get("Tb710fuPowerCycle"))
    notices = number(d.get("Tb710fuNotifyUsbCount"))
    result["battery"] = dict(valid=valid, cycle=cycle, age_ms=age, fresh=fresh,
                             remaining_mah=remaining, full_mah=full,
                             percent=number(gauge.get("StateOfCharge"), 100),
                             mv=mv if net else None, ma=ma if net else None,
                             net_mw=round(mv * ma / 1000, 3) if net else None)
    status = number(d.get("Tb710fuUsbInputStatus"), 6)
    word = number(d.get("Tb710fuUcsiStatus"))
    role = None
    if flag(d.get("Tb710fuUcsiStatusValid")) and word is not None:
        role = ("source" if word & (1 << 20) else "sink") if word & (1 << 19) else "disconnected"
    flags = [flag(d.get(k)) for k in ("ExternalConnected", "AppleRawExternalConnected", "IsCharging")]
    input_valid = flag(d.get("Tb710fuUsbInputPowerValid"))
    input_mv = number(d.get("Tb710fuUsbInputVoltageMv"), 60000)
    input_ma = number(d.get("Tb710fuUsbInputCurrentMa"), 20000)
    measured = input_valid and status == 6 and role not in ("source", "disconnected") and input_mv and input_ma
    result["supply"] = dict(pmset=source, external=flags[0], raw_external=flags[1], charging=flags[2],
                            role=role, status=status, usb_events=notices, input_valid=input_valid,
                            input_mw=round(input_mv * input_ma / 1000, 3) if measured else None)
    if (source in ("ac", "ups") or any(flags) or role in ("source", "sink") or
            status in (2, 3, 4, 5, 6) or input_valid or (net and ma > 0)):
        state = "external_or_usb"
    elif fresh is False:
        state = "stale_or_crossed_sleep"
    elif (fresh and cycle and net and notices is not None and source == "battery" and
          flags == [False] * 3 and input_valid is False and role == "disconnected" and
          status in (0, 1) and full and remaining is not None and remaining <= full):
        state = "battery_candidate"
    else:
        state = "unknown"
    result["endpoint"] = state
    return result


def running_flags():
    """Only ask whether default devices run in ANY process. No audio capture or IDs."""
    lib = ct.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    u32 = ct.c_uint32
    read = lib.AudioObjectGetPropertyData
    read.argtypes = (u32, ct.c_void_p, u32, ct.c_void_p, ct.POINTER(u32), ct.POINTER(u32))
    read.restype = ct.c_int32

    def get(obj, prop):
        address = (u32 * 3)(int.from_bytes(prop, "big"), int.from_bytes(b"glob", "big"), 0)
        size, value = u32(4), u32()
        if not read(obj, address, 0, None, ct.byref(size), ct.byref(value)) and size.value == 4:
            return value.value
        return None

    for prop in (b"dIn ", b"dOut"):
        obj = get(1, prop)
        busy = get(obj, b"gone") if obj else None
        yield str(busy) if busy in (0, 1) else "-"


def capture():
    missing = []

    def read(key, *args):
        try:
            raw = subprocess.check_output(args, timeout=4, stdin=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, env={"LC_ALL": "C", "LANG": "C"})
            if len(raw) <= 1024 * 1024:
                return raw
        except (subprocess.SubprocessError, OSError):
            pass
        missing.append(key)
        return b""

    def sysctl(name, suffix=""):
        return read(name + suffix, SYSCTL, "-n", "kern.tb710fu_" + name).decode("ascii", "replace").strip()

    boot = session(read("boot_start", SYSCTL, "-n", "kern.bootsessionuuid"))
    first = sysctl("lpm_journal", "_start")
    text = {k: read(k, PMSET, "-g", k).decode("utf8", "replace")
            for k in ("cap", "custom", "live", "assertions", "stats", "sched", "batt")}
    settings = {k: profiles(text[k], k) or None for k in ("cap", "custom", "live")}
    held = assertions(text["assertions"])
    # Isolate HAL access to keep the timeout effective even if coreaudiod is wedged.
    raw = read("hal", sys.executable, "-I", "-B", __file__, "--hal-flags").strip()
    audio = [None, None]
    if re.fullmatch(rb"[01-] [01-]", raw):
        audio = [None if v == b"-" else v == b"1" for v in raw.split()]
    source = read("ioreg", "/usr/sbin/ioreg", "-a", "-r", "-c", "Tb710fuBattery", "-d", "1")
    row = {}
    try:
        rows = plistlib.loads(source)
        if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
            row = rows[0]
    except (ValueError, TypeError, OverflowError, plistlib.InvalidFileException, ExpatError):
        pass
    if not row:
        missing.append("battery_row")
    now = clocks()
    utc = time.time_ns() // 1000000
    power = endpoint(row, text["batt"], now)
    trace = sysctl("wake_trace")
    cycle = pm_cycle(first, sysctl("lpm_journal"), trace)
    end_boot = session(read("boot_end", SYSCTL, "-n", "kern.bootsessionuuid"))
    same = boot == end_boot if boot and end_boot else None
    snapshot = dict(utc_ms=utc, session=boot if same else None, boot_unchanged=same,
                    continuous_ms=now[0] if now else None, awake_ms=now[1] if now else None)
    if (cycle["journal_unchanged"] is not True or not same) and power["endpoint"] == "battery_candidate":
        power["endpoint"] = "unverified_cycle"
    return dict(schema=382, snapshot=snapshot, settings=settings, assertions=held,
                audio=dict(default_input_running=audio[0], default_output_running=audio[1]),
                wake=wake_activity(text["stats"], text["sched"]), pm=cycle, **power,
                missing=missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--hal-flags", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("macOS required")
    if args.hal_flags:
        print(*running_flags())
    else:
        print(json.dumps(capture(), sort_keys=True, indent=2 if args.pretty else None,
                         separators=None if args.pretty else (",", ":")))


if __name__ == "__main__":
    main()
