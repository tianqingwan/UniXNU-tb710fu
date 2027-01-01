#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL381 passive CDC recorder, isolated PM endpoints and offline replay.

No sleep requests, serial writes, sysctl changes or device-side polling.
A CDC marker proves receipt on the host. It cannot prove a CPU reset.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

import tb710fu_pl378_once as once
import tb710fu_pl378_report as pm

EXTRA = ("wifi_sleep_status", "rpmh_trace", "rpmh_votes", "rpmh_boot")
# Optional on older kernels. Read the extended ledger after the boot snapshot.
PL387 = ("rpmh_extra", "rpmh_db", "rpmh_fast", "gpu_sleep_status", "sleep_stats_raw", "sleep_ddr_raw")
WIRE = ("epoch seq prepare stage steps requested arm_done depth veto ready known awake "
        "att pd inl err undo").split()
STAGE = ("initial", "prepare", "entry", "allowed", "returned", "restored",
         "finished", "cancelled", "restore_failed")
LIMIT = (1 << 64) - 1
ERRORS = once.ERRORS + (IndexError,)


def fingerprint(obj):
    raw = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def seal(obj):
    return dict(data=obj, sha256=fingerprint(obj))


def unseal(obj):
    pm.require(set(obj) == {"data", "sha256"} and fingerprint(obj["data"]) == obj["sha256"],
               "record checksum mismatch")
    return obj["data"]


def stamp(item):
    kernel, session, seq, cycle = pm.header(item)
    j = pm.fields(item["raw"]["lpm_journal"])
    epoch, stage = pm.n(j, "epoch"), pm.n(j, "stage")
    pm.require(0 < epoch <= LIMIT and 0 <= stage < len(STAGE) and
               seq == pm.n(j, "seq") and bool(stage) == bool(seq),
               "bad journal stamp")
    if seq:
        pm.require(0 < pm.n(j, "prepare") <= LIMIT, "invalid prepare tick")
    return kernel, session, seq, epoch, stage, j, cycle


def field_command(directory, tool, *args):
    return json.loads(subprocess.check_output([str((directory/tool).resolve()), *args],
                                              timeout=12, text=True))


def capture(field=None):
    """Take one endpoint. The slow optional battery read is inside the PM fences."""
    item = pm.capture()
    kernel, session, _, _, _, _, _ = stamp(item)
    for key in EXTRA + PL387:
        try:
            item["raw"][key] = once.ctl(key)
        except ERRORS as exc:
            item["missing"][key] = type(exc).__name__
    if field:
        try:
            power = field_command(field, "tb710fu-check", "--power")
            boot = pm.uuid_text(pm.read("kern.bootsessionuuid"))
            pm.require(pm.uuid_text(power["boot"]) == boot and
                       pm.uuid_text(power["kernel"]) == kernel, "wrong power identity")
            item["field"] = power
        except ERRORS as exc:
            item["missing"]["field"] = type(exc).__name__
    pm.require(once.ctl("lpm_cycle") == item["raw"]["lpm_cycle"] and
               (kernel, session) == pm.identity(), "cycle or boot changed")
    return item


def load(out, name):
    obj = unseal(once.load(out, name))
    pm.require(obj["schema"] == 381 and obj["kind"] == name and
               re.fullmatch("[0-9a-f]{32}", obj["run"]), "wrong record type")
    return obj


def save_endpoint(out, kind, field=None):
    """Exclusive reservation by mkdir for baseline or O_EXCL for the second endpoint."""
    if kind == "before":
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
        run = secrets.token_hex(16)
    else:
        before = load(out, "before")
        run = before["run"]
        pm.require(not (out/"after.json").exists(), "after already saved")
    item = capture(field)
    kernel, session, seq, epoch, stage, j, _ = stamp(item)
    if kind == "before":
        pm.require(stage in (0, 6, 7) and seq < pm.MASK and
                   not any(pm.n(j, k) for k in ("poison", "fault", "undo")),
                   "busy, exhausted sequence or recovery fault")
    else:
        # A failed reader can retry. Once reserved, never replace an earlier endpoint.
        with (out/"after.reserved").open("x"):
            pass
    obj = dict(schema=381, kind=kind, run=run, item=item)
    once.save(out, kind, seal(obj))
    if kind == "after" and field:
        old = before["item"]
        if stamp(old)[:4] == (kernel, session, seq-1, epoch) and "field" in old and "field" in item:
            for name, sample in (("power-start", old), ("power-end", item)):
                once.save(out, name, sample["field"])
            try:
                interval = field_command(field, "tb710fu-compare", "--idle",
                                         str(out/"power-start.json"), str(out/"power-end.json"))
                pm.require(interval["type"] == "battery-interval" and
                           pm.uuid_text(interval["kernel"]) == kernel, "wrong interval")
            except ERRORS as exc:
                interval = {"unavailable": type(exc).__name__}
            once.save(out, "interval", seal(dict(schema=381, kind="interval", run=run,
                      start=fingerprint(old), end=fingerprint(item), result=interval)))
    return dict(saved=kind, kernel=kernel, seq=seq, stage=STAGE[stage], epoch=epoch,
                run=run, missing=item.get("missing", {}))


def parse_marker(line):
    """Reject partial, duplicate, non-numeric, out-of-range or mixed console lines."""
    parts = line.split(b" ")
    pm.require(len(parts) == len(WIRE)+2 and parts[0] == b"PL381" and
               parts[-1] == b"end=381", "bad frame")
    data = {}
    for part in parts[1:-1]:
        m = re.fullmatch(rb"([a-z_]+)=([0-9]{1,20})", part)
        pm.require(m, "bad frame word")
        key, value = m[1].decode("ascii"), int(m[2])
        pm.require(key in WIRE and key not in data and
                   value <= (LIMIT if key in ("epoch", "prepare") else pm.MASK),
                   "bad frame field")
        data[key] = value
    step = data["stage"]
    pm.require(0 < step < len(STAGE) and data["seq"] and data["epoch"] and data["prepare"] and
               0 < data["steps"] < (1 << step) and data["steps"] & (1 << (step-1)) and
               data["steps"] & 1 and data["arm_done"] <= 1 and data["depth"] <= 3 and
               data["known"] <= 7 and not data["awake"] & ~data["known"] and
               data["att"] == data["pd"]+data["inl"] and data["err"] <= data["inl"],
               "bad marker")
    return data


class Receiver:
    """Retain only the bounded numeric marker, never unrelated console payload."""

    def __init__(self, output):
        self.output, self.pending = output, b""
        self.index, self.accepted = 0, 0
        self.skip = False
        self.record("start")

    def record(self, kind, **values):
        body = dict(kind=kind, i=self.index, received_ns=time.time_ns(), **values)
        self.output.write(json.dumps(seal(body), separators=(",", ":")).encode()+b"\n")
        self.output.flush()
        os.fsync(self.output.fileno())
        self.index += 1

    def feed(self, data):
        parts = (self.pending+data).split(b"\n")
        self.pending = parts.pop()
        for part in parts:
            if self.skip:
                self.skip = False
                continue
            if b"PL381 " not in part:
                continue
            try:
                values = parse_marker(part.removesuffix(b"\r"))
            except ValueError:
                self.record("bad_frame")
            else:
                self.record("marker", marker=values)
                self.accepted += 1
        if len(self.pending) > 1024:
            if not self.skip and b"PL381 " in self.pending:
                self.record("bad_frame")
            self.pending, self.skip = b"", True

    def finish(self, reason):
        self.record(reason, partial=b"PL381 " in self.pending or self.skip)


def record_stream(path, *, port=None, seconds=120, source=None):
    pm.require((port is None) != (source is None) and 1 <= seconds <= 86400, "bad input")
    if port is not None:
        import serial  # optional dependency only for the external PC
    with path.open("xb") as output:
        rec = Receiver(output)
        try:
            if port is None:
                with source.open("rb") as stream:
                    for part in iter(lambda: stream.read(4096), b""):
                        rec.feed(part)
                rec.finish("eof")
            else:
                # No commands, polls or retries across disconnections. A new device
                # enumerating on this port must go into a separate evidence file.
                stream = serial.Serial(port=None, baudrate=115200, timeout=0.2)
                stream.dtr = True
                stream.rts = False
                stream.port = port
                stream.open()
                with stream:
                    deadline = time.monotonic()+seconds
                    while time.monotonic() < deadline:
                        rec.feed(stream.read(min(4096, max(1, stream.in_waiting))))
                rec.finish("timeout")
        except KeyboardInterrupt:
            rec.finish("stopped")
        except OSError:
            rec.finish("io_error")
            raise
    return dict(markers=rec.accepted, file=str(path))


def read_stream(path, epoch, seq, prepare=None, requested=None):
    """Retain a verified prefix on truncation. A candidate alone never changes PM status."""
    events, issues = [], []
    end, started = None, False
    with path.open("rb") as stream:
        for i, line in enumerate(stream):
            if not line.endswith(b"\n"):
                issues.append("torn_tail")
                break
            try:
                entry = unseal(json.loads(line))
                kind = entry["kind"]
                pm.require(entry["i"] == i and not end, "event order")
                if i == 0:
                    pm.require(kind == "start", "missing start")
                    started = True
                elif kind == "marker":
                    row = entry["marker"]
                    framed = "PL381 "+" ".join(f"{k}={v}" for k, v in row.items())+" end=381"
                    pm.require(parse_marker(framed.encode()) == row, "bad marker")
                    if row["epoch"] == epoch and row["seq"] == seq:
                        events.append(row)
                elif kind == "bad_frame":
                    issues.append(kind)
                else:
                    pm.require(kind in ("io_error", "stopped", "eof", "timeout"), "unknown end")
                    if entry["partial"]:
                        issues.append("short_frame")
                    end = kind
            except ERRORS:
                issues.append("corrupt_stream")
                break
    if not started or not end:
        issues.append("interrupted")
    report = dict(transport=end or "unknown", issues=issues, match="none", events=[])
    if not events:
        return report
    first = events[0]
    conflict = any(event["prepare"] != first["prepare"] or
                   event["requested"] != first["requested"] for event in events)
    if (conflict or (prepare is not None and first["prepare"] != prepare) or
            (requested is not None and first["requested"] != requested)):
        report["match"] = "conflict"
        return report
    for earlier, later in zip(events, events[1:]):
        if (later["stage"] < earlier["stage"] or earlier["stage"] >= 6 or
                later["arm_done"] < earlier["arm_done"] or
                (later["stage"] == earlier["stage"] and later["stage"] != 1) or
                (later["steps"] & earlier["steps"]) != earlier["steps"]):
            report["match"] = "conflict"
            return report
    report.update(events=events, last_received=STAGE[events[-1]["stage"]],
                  match="candidate" if prepare is None else "correlated")
    return report


def boundaries(j, summary):
    """Check all three driver stamps against the same ArmCpu attempt window."""
    dispatch, inline, reset, calls = (pm.n(j, k) for k in
                                      ("dispatch", "inline_at", "reset_at", "calls"))
    att, pd, inl, errors = summary["psci"]
    pm.require(calls == att and not errors and bool(inline) == bool(inl) and
               bool(reset) == bool(pd), "boundary counters disagree")
    if att:
        pm.require(0 < pm.n(j, "allowed") <= dispatch <= pm.n(j, "returned") and
                   all(dispatch <= tick <= pm.n(j, "returned") for tick in (inline, reset)
                       if tick) and not (inline and reset and reset < inline),
                   "boundary outside the admitted wait")
    else:
        pm.require(not dispatch, "unexpected dispatch")
    return dict(dispatch=dispatch, first_inline=inline, first_reset=reset, calls=calls)


def wifi_evidence(old, raw):
    """Match a single notifier generation. Completion does not imply RF connectivity."""
    # The historical CPU parser deliberately drops repeated "restore" fields.
    # This ABI has a single authoritative restore code. Preserve and validate it.
    converted = [pm.fields(re.sub(r"\brestore=", "worker_restore=", x["wifi_sleep_status"]))
                 for x in (old, raw)]
    start, end = converted
    end["restore"] = end["worker_restore"]
    generation, now = pm.n(start, "gen"), pm.n(end, "gen")
    request = (generation+1) & pm.MASK
    pm.require(pm.n(start, "v") == pm.n(end, "v") == 1 and
               pm.n(start, "online") == pm.n(end, "online") == 1 and
               0 <= generation <= pm.MASK and not generation & 1 and
               now == (request+1) & pm.MASK and pm.n(end, "request") == request,
               "wireless generation unavailable or nonadjacent")
    info = {k: pm.n(end, k) for k in ("mode", "phase", "park", "restore", "fatal", "steps")}
    done = (pm.n(end, "ack") == request and pm.n(end, "timeout") != request and
            info["phase"] == 4 and not (info["park"] or info["restore"] or info["fatal"]))
    info.update(request=request, worker_finished=done, endpoint_cycle=None)
    if info["mode"] == 2:
        info["endpoint_cycle"] = done and info["steps"] == 1023
    return info


def rpmh_evidence(old, raw, seq, j):
    """Only correlate the frozen pre/post cells. Live writes can continue between reads."""
    before, trace, votes = [pm.fields(x) for x in
                            (old["rpmh_trace"], raw["rpmh_trace"], raw["rpmh_votes"])]
    pm.require(all(pm.n(x, "version") == 1 for x in (before, trace, votes)) and
               pm.n(before, "seq") == seq-1 and pm.n(trace, "seq") == pm.n(votes, "seq") == seq and
               pm.n(trace, "prepare") == pm.n(trace, "complete") == 1 and
               all(pm.n(trace, k) == pm.n(votes, k) for k in ("pre", "post")) and
               all(pm.n(trace, k) == pm.n(j, k) for k in ("veto", "undo")), "RPMh phase mismatch")
    info = {k: pm.n(trace, k) for k in ("armed", "n", "active", "template")}
    pm.require(info["active"] + info["template"] == info["n"] <= 32 and
               info["armed"] == bool(info["n"]), "incomplete plan")
    # These diagnostics describe coverage only. Never infer whether a domain collapsed.
    for key in ("shared_mask", "weak_mask", "unknown_vcd", "split", "commit_s", "commit_w"):
        info[key] = int(trace[key], 16)
    loss = ("dropped", "overflow", "overlap", "orphan", "phase_miss")
    delta = {k: pm.n(trace, k)-pm.n(before, k) for k in loss}
    pm.require(min(delta.values()) >= 0, "RPMh counters regressed")
    info["diagnostic_delta"] = delta
    return info


def interpret(before, after):
    k0, s0, seq, epoch, _, _, _ = stamp(before)
    kernel, session, now, boot, stage, j, cycle = stamp(after)
    result = dict(status="incomplete", after_sequence=now, after_stage=STAGE[stage],
                  kernel_changed=kernel != k0, boot_changed=session != s0)
    if session != s0:
        result.update(status="new_boot", new_boot_empty=not now)
        return result
    if kernel != k0 or epoch != boot:
        result.update(status="identity_conflict")
        return result
    if now != seq+1:
        result.update(status="unchanged" if now == seq else "nonadjacent")
        return result
    result.update(prepare=pm.n(j, "prepare"), journal_veto=pm.n(j, "veto"),
                  prepared=pm.n(j, "prepared"), open_at_read=pm.n(j, "open"),
                  restore_fault=pm.n(j, "fault"), requested=pm.n(j, "requested"))
    for name, decoder in (("wifi", lambda: wifi_evidence(before["raw"], after["raw"])),
                          ("rpmh_trace", lambda: rpmh_evidence(before["raw"], after["raw"], now, j))):
        try:
            result[name] = decoder()
        except ERRORS as exc:
            result[name] = {"unavailable": str(exc)}
    if stage == 8 or any(pm.n(j, k) for k in ("fault", "poison", "undo")):
        result["status"] = "recovery_fault"
    elif stage == 7:
        result["status"] = "cancelled"
    elif stage == 6:
        if result["journal_veto"] or pm.n(cycle, "veto"):
            result["status"] = "vetoed"
            return result
        summary = pm.report(after, before, expected_kernel=k0)
        result["pm"] = summary
        try:
            pm.require(summary["guard"] and summary["cohort"] and
                       summary["paired"] and not summary["issues"] and
                       summary["recovery"]["pm"] == "clean" and not pm.n(j, "rc"),
                       "incomplete PM or recovery evidence")
            once.verify_journal(j, cycle, summary)
            result["boundaries"] = boundaries(j, summary)
            # Context-retaining guest requests cannot establish a reset-vector
            # resume, even if a raw cumulative counter happens to be non-zero.
            if summary["reset"]:
                request = pm.n(pm.fields(after["raw"]["sleep_evidence"]), "requested")
                pm.require(request & (1 << 30), "context-loss request missing")
        except ERRORS as exc:
            result["reason"] = str(exc)
            summary["reset"] = None
        else:
            result["status"] = "paired"
    return result


def recover(out, cdc=None):
    before = load(out, "before")
    start = before["item"]
    kernel, _, seq, epoch, _, _, _ = stamp(start)
    result = dict(status="missing_after", kernel=kernel, baseline_seq=seq, epoch=epoch,
                  run=before["run"])
    if (out/"after.json").exists():
        after = load(out, "after")
        pm.require(before["run"] == after["run"], "different run")
        result.update(interpret(start, after["item"]))
        if result["status"] == "paired" and (out/"interval.json").exists():
            power = load(out, "interval")
            pm.require(power["run"] == before["run"] and power["start"] == fingerprint(start)
                       and power["end"] == fingerprint(after["item"]), "stale interval")
            result["whole_interval"] = power["result"]
    elif (out/"after.reserved").exists() or (out/"after.tmp").exists():
        result["status"] = "interrupted_after"
    if cdc:
        result["cdc"] = read_stream(cdc, epoch, seq+1, result.get("prepare"), result.get("requested"))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    ops = parser.add_subparsers(dest="op", required=True)
    for name in ("before", "after", "recover"):
        cli = ops.add_parser(name)
        cli.add_argument("--out", type=Path, required=True)
        if name == "recover":
            cli.add_argument("--cdc", type=Path)
        else:
            cli.add_argument("--field", type=Path, help="trusted tb710fu-field binary directory")
    capture_cli = ops.add_parser("listen")
    capture_cli.add_argument("--file", type=Path, required=True)
    source = capture_cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--port")
    source.add_argument("--input", type=Path, help="offline import of existing CDC serial log")
    capture_cli.add_argument("--seconds", type=int, default=120)
    args = parser.parse_args(argv)
    try:
        if args.op == "listen":
            result = record_stream(args.file, port=args.port, source=args.input, seconds=args.seconds)
        elif args.op == "recover":
            result = recover(args.out, args.cdc)
        else:
            result = save_endpoint(args.out, args.op, args.field)
        print(json.dumps(result, indent=2, allow_nan=False))
        if args.op == "recover" and result["status"] != "paired":
            return 1
        if args.op == "listen" and not result["markers"]:
            return 1
        return 0
    except ERRORS + (ImportError, RecursionError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
