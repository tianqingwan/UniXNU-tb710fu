#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""One attended PL378 request. The detached observer never arms or sleeps the tablet.

recover is offline, including on another machine. A missing snapshot is unknown,
never a negative reading. Only records flushed before a reboot can survive it.
"""
import argparse
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import time

import tb710fu_pl378_report as r

PREFIX = "kern.tb710fu_"
MIN_PERCENT = 40
SUDO = ("/usr/bin/sudo", "-n")
JOURNAL = "lpm_journal"
TRIAL = "lpm_trial"
# None of these string nodes require a display-driver lock.
FAST = ("lpm_cycle", "sleep_residency", "sleep_evidence", "sleep_cpu",
        "lpm_stats", "wake_trace", "wake_routes", "wake_spmi")
ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, sp.SubprocessError)


def save(out, name, data):
    """Private, atomic publication. Never signal ready on a failed data sync."""
    tmp = out / (name + ".tmp")
    with tmp.open("x", encoding="utf8") as f:
        json.dump(data, f, allow_nan=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
        if sys.platform == "darwin":
            import fcntl
            if hasattr(fcntl, "F_FULLFSYNC"):
                try:
                    fcntl.fcntl(f, fcntl.F_FULLFSYNC)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTSUP, errno.EINVAL, errno.ENOTTY):
                        raise
    os.replace(tmp, out / (name + ".json"))
    if os.name == "posix":
        fd = os.open(out, os.O_RDONLY)
        try:
            os.fsync(fd)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
        finally:
            os.close(fd)


def load(out, name):
    def unique(pairs):
        d = dict(pairs)
        r.require(len(d) == len(pairs), "duplicate JSON field")
        return d
    return json.loads((out / (name + ".json")).read_text("utf8"), object_pairs_hook=unique)


def ctl(key):
    return r.read(PREFIX + key)


def fast_reader():
    """Use the native string ABI to avoid starting sysctl processes in the hot path."""
    call = ctypes.CDLL(None, use_errno=True).sysctlbyname
    call.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                     ctypes.c_void_p, ctypes.c_size_t]
    call.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(16384)

    def read(key):
        size = ctypes.c_size_t(len(buf))
        if call((PREFIX+key).encode(), buf, ctypes.byref(size), None, 0):
            raise OSError(ctypes.get_errno(), key)
        return buf.raw[:size.value].rstrip(b"\0").decode("utf8").strip()
    return read


def battery(text):
    d = r.fields(text)
    r.require(d["source"] == "battery" and MIN_PERCENT <= r.n(d, "pct") <= 100,
              f"unplug USB and verify at least {MIN_PERCENT}% battery")


def journal(text, seq, stage):
    j = r.fields(text)
    r.require(r.n(j, "seq") == seq and r.n(j, "stage") == stage, "unexpected journal stage")
    return j


def idle(text, seq):
    s = r.fields(text)
    r.require(r.n(s, "ready") == 1 and r.n(s, "will") == seq
              and r.n(s, "phase") == (5 if seq else 0)
              and not any(r.n(s, k) for k in ("off", "setup_err")),
              "standby busy or unavailable")


def baseline(b, kernel):
    k, session, seq, c = r.header(b)
    r.require(k == kernel and seq < r.MASK, "kernel mismatch or sequence exhausted")
    raw = b["raw"]
    j = journal(raw[JOURNAL], seq, 6 if seq else 0)
    r.require(r.n(j, "open") == 1 and not any(r.n(j, f) for f in ("fault", "poison", "undo", "veto")),
              "cover closed or recovery fault")
    r.require(int(raw[TRIAL]) == 0 and not any(r.n(c, f) for f in ("undo", "blocked", "veto")),
              "pending trial or previous failure")
    idle(raw["standby_status"], seq)
    battery(raw["power"])
    s = raw["lpm_stats"]
    r.require("pmic=(rdy=1 att=0 " in s and " st=0 key=533/0 alm=536/0/0 " in s
              and re.search(r"\bspi513=2\b", s), "PMIC or IRQ 513 unavailable")
    r.require((seq or "rpmh=mapped" in raw["sleep_residency"]) and
              not r.report(b, expected_kernel=kernel)["issues"], "invalid baseline")
    return k, session, seq


def recheck(b, pending):
    k, session, seq, _ = r.header(b)
    battery(r.power())
    idle(ctl("standby_status"), seq)
    # Legacy depth/timer reflect a pending trial. PSCI itself stays disarmed until Prepare.
    for key, expected in (("cover_closed", 0), ("no_sleep", 0),
                          ("sleep_depth", pending//100000 if pending else 3),
                          ("sleep_psci_raw", 0), ("sleep_wake_after", pending%100000),
                          ("sleep_wake_irq", 1)):
        r.require(int(ctl(key), 0) == expected, "unexpected " + key)
    r.require((k, session) == r.identity() and r.n(r.fields(ctl("lpm_cycle")), "seq") == seq
              and ctl(JOURNAL) == b["raw"][JOURNAL] and int(ctl(TRIAL)) == pending,
              "boot, sleep, cover, fault or trial changed")


def record(b, **data):
    return dict(run=b["run"], kernel=b["kernel"], session=b["session"],
                utc_ns=time.time_ns(), **data)


def settled(item, b, seq):
    # The key thread may finish the LPM journal before the HasPoweredOn
    # message and sleepDrainEnd. Don't confuse the last ArmCpu phase with PM completion.
    raw = item["raw"]
    r.standby(raw, b["raw"], seq)
    return (r.fields(raw["sleep_residency"])["status"] == "resume" and raw[TRIAL] == "0"
            and r.n(r.fields(raw["sleep_drain"]), "ms") == r.n(r.fields(raw["sleep_cpu"]), "asleep_ms")
            and raw["sleep_drain"] != b["raw"]["sleep_drain"])


def observe(out, b, read):
    """Run in an independent session. No sudo, PM requests or writes to sysctls."""
    k, session, prev, _ = r.header(b)
    r.require((k, session) == r.identity() and read(JOURNAL) == b["raw"][JOURNAL],
              "observer baseline mismatch")
    save(out, "ready", record(b, pid=os.getpid()))
    deadline = time.monotonic() + 125
    seen = set()
    captures = 0
    last_error = None
    while time.monotonic() < deadline:
        if (out / "abort.json").exists():
            return
        try:
            text = read(JOURNAL)
            if text == b["raw"][JOURNAL]:
                time.sleep(.1)
                continue
            m = re.match(r"seq=(\d+) stage=(\d+)\b", text)
            if not m or int(m[1]) != prev+1 or int(m[2]) not in range(1, 8):
                save(out, "unexpected", record(b, raw={JOURNAL: text}))
                return
            stage = int(m[2])
            if stage not in seen:
                save(out, f"journal-{stage}", record(b, raw={JOURNAL: text}))
                raw, missing = {JOURNAL: text}, {}
                for key in FAST:
                    try:
                        raw[key] = read(key)
                    except ERRORS as exc:
                        missing[key] = str(exc)
                save(out, f"core-{stage}", record(b, raw=raw, missing=missing))
                seen.add(stage)
            if stage in (6, 7):
                item = r.capture()
                item.update(run=b["run"], utc_ns=time.time_ns())
                captures += 1
                # Never replace the first full observation or overwrite a valid
                # record with a later PM cycle. Preserve even malformed snapshots.
                if captures == 1:
                    save(out, "first", item)
                if r.header(item)[:3] != (k, session, prev+1):
                    save(out, "unexpected", item)
                    return
                journal(item["raw"][JOURNAL], prev+1, stage)
                save(out, "after", item)
                if stage == 7 or captures >= 8 or settled(item, b, prev+1):
                    return
        except ERRORS as exc:
            last_error = str(exc)
        time.sleep(.3)
    save(out, "timeout", record(b, error=last_error, pending=ctl(TRIAL), journal=ctl(JOURNAL)))


def watch(out):
    b = load(out, "before")
    try:
        observe(out, b, fast_reader())
    except ERRORS as exc:
        save(out, "observer-error", record(b, error=str(exc)))
        return 1
    return 0


def start(out, b):
    p = sp.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "_observe", "--out", str(out)],
                 stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, start_new_session=True)
    for _ in range(200):
        r.require(p.poll() is None, "observer exited before request")
        if (out / "ready.json").exists():
            ready = load(out, "ready")
            r.require(ready["pid"] == p.pid and ready["run"] == b["run"], "stale ready")
            return p
        time.sleep(.05)
    raise ValueError("observer not ready")


def local_console():
    r.require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0
              and os.stat("/dev/console").st_uid == os.getuid()
              and sys.stdin.isatty() and not any(os.getenv(k) for k in ("SSH_TTY", "SSH_CLIENT", "SSH_CONNECTION")),
              "run interactively at the tablet as the signed-in non-root user")


def run(args):
    r.require(args.attended and args.depth in (0, 3) and args.seconds == 15, "attended 15s only")
    local_console()
    kernel = r.uuid_text(args.kernel)
    out = args.out.absolute()
    out.mkdir(mode=0o700)  # refuse any existing file, symlink or capture directory
    b = r.capture()
    baseline(b, kernel)
    b["run"] = secrets.token_hex(16)
    save(out, "before", b)
    recheck(b, 0)
    sp.run(["/usr/bin/sudo", "-v"], check=True, timeout=120)
    encoded = args.depth*100000 + args.seconds
    armed = False
    try:
        watcher = start(out, b)
        recheck(b, 0)
        r.require(watcher.poll() is None, "observer stopped")
        save(out, "intent", record(b, trial=encoded))
        armed = True  # a timeout cannot tell us whether the write reached the kernel
        arm_time = time.monotonic()
        sp.run([*SUDO, "/usr/sbin/sysctl", "-w", f"{PREFIX}{TRIAL}={encoded}"],
               check=True, timeout=5)
        recheck(b, encoded)
        r.require(watcher.poll() is None and time.monotonic()-arm_time < 20,
                  "observer stopped or trial too old after arm")
        save(out, "request", record(b, trial=encoded))
        proc = sp.run([*SUDO, "/usr/bin/pmset", "sleepnow"], timeout=90)
        save(out, "return", record(b, rc=proc.returncode))
        proc.check_returncode()
        r.require(watcher.wait(timeout=150) == 0, "observer failed")
    except (Exception, KeyboardInterrupt):
        if not armed:
            save(out, "abort", record(b))
        else:
            print("No retry or disarm. Keep awake until the 60 s trial expires. Check trial read-only.",
                  file=sys.stderr)
        raise
    return recover(out, kernel)


def verify_journal(j, c, summary):
    deep = bool(r.n(c, "depth"))
    r.require(r.n(j, "steps") == (63 if deep else 59) and not r.n(j, "cancel"),
              "incomplete masked stages")
    keys = ["prepare", "entry"] + (["allowed"] if deep else []) + ["returned", "restored", "finished"]
    ticks = [r.n(j, key) for key in keys]
    r.require(0 < ticks[0] and ticks == sorted(ticks) and (deep or not r.n(j, "allowed")),
              "invalid journal order")
    r.require(all(r.n(j, key) == r.n(c, key) for key in ("depth", "wake", "window_ticks"))
              and tuple(r.n(j, key) for key in ("att", "pd", "inl", "err")) == tuple(summary["psci"]),
              "inconsistent journal and CPU/firmware counters")


def recover(out, kernel=None):
    """No live fallback, no mixing boots. Partial evidence remains explicitly partial."""
    result = dict(status="insufficient", report=None)
    try:
        b = load(out, "before")
        k, session, prev = baseline(b, r.uuid_text(kernel or b["kernel"]))
        r.require(re.fullmatch("[0-9a-f]{32}", b["run"]), "bad run ID")

        def same(name):
            obj = load(out, name)
            r.require(all(obj[key] == b[key] for key in ("run", "kernel", "session")),
                      "different run, kernel or boot: " + name)
            return obj

        trial = same("request")["trial"]
        r.require(trial in (15, 300015) and same("intent")["trial"] == trial, "invalid request")
        result["trial"] = trial
        if (out/"return.json").exists():
            result["pmset_rc"] = same("return")["rc"]
        for stage in range(7, 0, -1):
            name = f"journal-{stage}"
            if (out/(name + ".json")).exists():
                j = journal(same(name)["raw"][JOURNAL], prev+1, stage)
                r.require(r.n(j, "requested") == trial, "different journal request")
                result["last_observed_stage"] = stage
                break
        if (out/"timeout.json").exists():
            result["pending_at_timeout"] = same("timeout")["pending"]
        for name in ("after", "first", "core-6"):
            if not (out/(name + ".json")).exists():
                continue
            try:
                item = same(name)
                j = journal(item["raw"][JOURNAL], prev+1, 6)
                r.require(r.n(j, "requested") == trial, "different journal request")
                _, _, seq, cycle = r.header(item)
                r.require(seq == prev+1, "not the adjacent cycle")
                break
            except ERRORS as exc:
                result.setdefault("rejected", {})[name] = str(exc)
        else:
            raise ValueError("no same-boot completed observation")
        summary = r.report(item, b, expected_kernel=k)
        result.update(report=summary, source=name)
        r.require(r.n(cycle, "depth") == trial//100000 and r.n(cycle, "wake_s") == 15,
                  "observed fallback or different wait")
        r.require(name == "after" and result.get("pmset_rc") == 0 and summary["recovery"]["standby"]
                  and (summary["recovery"]["scanout"] or {}).get("driver") == "ready"
                  and not summary["issues"] and summary["paired"] and summary["status"] == "resume"
                  and summary["reset"] is not None and item["raw"][TRIAL] == "0"
                  and not any(r.n(j, x) for x in ("fault", "poison", "undo", "veto")),
                  "incomplete or failed transaction")
        verify_journal(j, cycle, summary)
        r.require((trial == 15 and summary["wake"] == "virtual_timer") or
                  (trial == 300015 and summary["rtc"] is True and summary["final_irq"] == 513),
                  "unconfirmed timed wake")
        result["status"] = "complete"
    except ERRORS as exc:
        result["error"] = str(exc)
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="action", required=True)
    for cmd in ("run", "recover", "_observe"):
        parser = sub.add_parser(cmd, allow_abbrev=False)
        parser.add_argument("--out", required=True, type=Path)
        if cmd != "_observe":
            parser.add_argument("--kernel", required=cmd == "run")
        if cmd == "run":
            parser.add_argument("--depth", required=True, type=int, choices=(0, 3))
            parser.add_argument("--seconds", required=True, type=int, choices=(15,))
            parser.add_argument("--attended", required=True, action="store_true")
    args = p.parse_args(argv)
    os.umask(0o077)
    try:
        if args.action == "_observe":
            r.require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0,
                      "observer runs under a local non-root account")
            return watch(args.out)
        result = run(args) if args.action == "run" else recover(args.out, args.kernel)
    except ERRORS as exc:
        p.error(str(exc))
    print(json.dumps(result, indent=2))
    return int(result["status"] != "complete")


if __name__ == "__main__":
    raise SystemExit(main())
