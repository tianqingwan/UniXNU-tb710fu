#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL382 passive CDC capture and offline replay, including historical PL381 logs.

Never initiates sleep or writes to a serial port. A marker describes a guest
observation. A physical logging gap does not imply a hang, reset or collapse.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import time

import tb710fu_pl381_evidence as base
from tb710fu_pl378_report import MASK, require

STEPS = ("none precheck queue hcs_before save disable ucrdy stale_is uccs "
         "uic_result hibernate_done upmcrs refclk_off gate_mux gate_cbcr "
         "restore_cbcr restore_mux branch_ready ahb_ready refclk_on "
         "restore_ahit restore_ie hcs_after fatal_is").split()
LANES = "hc unipro rx0 rx1 tx0 ice axi aggre_axi ahb".split()
FLAGS = ("enter_sent entered refclk_off gated ahb_ready refclk_restored "
         "exit_done controls_restored hcs_after_ok uncertain rollback retry "
         "hwcg_seen fsm_on fatal").split()
DOMAINS = "apss adsp cxsd ddr aosd".split()
UFS = ("stage undo mode park unpark hcs parked gated step lane reg value "
       "expected mask exits state").split()
PREFIXES = (b"PL381 ", b"PL382 ")
ERRORS = base.ERRORS + (RecursionError,)


def checksum(data):
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & MASK
    return value


def decode_ufs(row):
    require(all(0 <= row[k] <= MASK for k in UFS), "bad UFS width")
    require(5 <= row["stage"] <= 8 and row["mode"] <= 2 and row["parked"] <= 1
            and row["gated"] <= 1 and row["step"] < len(STEPS)
            and row["lane"] < len(LANES) and row["exits"] <= 3
            and not row["state"] >> 31, "bad UFS record")
    for k in ("park", "unpark"):
        if row[k] >= 1 << 31:
            row[k] -= 1 << 32
    row.update(first_failure=STEPS[row["step"]] if row["step"] else None,
               branch=LANES[row["lane"]] if row["step"] else None,
               flags=[name for i, name in enumerate(FLAGS, 16) if row["state"] >> i & 1],
               gated_mask=row["state"] & 255, restored_mask=row["state"] >> 8 & 255,
               link_undo=bool(row["undo"] & 4))
    return row


def parse_extra(line):
    """Check exact width, checksum and field ranges before reporting values."""
    require(line[:8] in (b"PL382 U=", b"PL382 R="), "bad prefix")
    returned = line[6] == ord("R")
    require(len(line) == (360 if returned else 200) and line.endswith(b" end=382")
            and re.fullmatch(rb"[0-9a-f]+", line[8:-8])
            and checksum(line[:-16]) == int(line[-16:-8], 16), "bad extension")
    pos = 8

    def take(width=8):
        nonlocal pos
        pos += width
        return int(line[pos-width:pos], 16)

    row = dict(epoch=take(16), seq=take(), prepare=take(16), marker_sum=take())
    require(row["epoch"] and row["seq"] and row["prepare"], "bad cycle")
    if returned:
        row.update(stage=4, wake=take(), irq_bits=take(), window_ticks=take(16),
                   dispatch=take(16), inline_at=take(16), reset_at=take(16), calls=take())
        domains = row["domains"] = {}
        for name in DOMAINS:
            valid, count, ticks = take(), take(16), take(16)
            require(valid in (0, 1) and (valid or not (count or ticks)) and
                    ticks <= row["window_ticks"] and bool(count) == bool(ticks),
                    "bad domain")
            # Missing samples must not be mistaken for measured zero residency.
            domains[name] = dict(valid=bool(valid), count=count if valid else None,
                                 ticks=ticks if valid else None)
    else:
        row.update({k: take() for k in UFS})
        decode_ufs(row)
    require(pos == len(line)-16, "wrong payload width")
    return row


def marker_bytes(row):
    return ("PL381 "+" ".join(f"{k}={row[k]}" for k in base.WIRE)+" end=381").encode()


def matches(marker, extra):
    if (not marker or any(marker[k] != extra[k] for k in ("epoch", "seq", "prepare", "stage"))
            or checksum(marker_bytes(marker)) != extra["marker_sum"]):
        return False
    if extra["stage"] != 4:
        return extra["undo"] == marker["undo"]
    return (extra["calls"] == marker["att"] and
            bool(extra["dispatch"]) == bool(marker["att"]) and
            bool(extra["inline_at"]) == bool(marker["inl"]) and
            bool(extra["reset_at"]) == bool(marker["pd"]) and
            all(not extra[k] or extra[k] >= extra["dispatch"] >= extra["prepare"]
                for k in ("inline_at", "reset_at")))


class Receiver(base.Receiver):
    """Same per-record fsync as PL381. No arbitrary console data leaves the parser."""

    def feed(self, data):
        lines = (self.pending+data).split(b"\n")
        self.pending = lines.pop()
        for line in lines:
            if self.skip:
                self.skip = False
                continue
            line = line.removesuffix(b"\r")
            try:
                if line.startswith(PREFIXES[0]):
                    marker = base.parse_marker(line)
                    require(marker_bytes(marker) == line, "noncanonical marker")
                    self.record("marker", marker=marker)
                    self.accepted += 1
                elif line.startswith(PREFIXES[1]):
                    parse_extra(line)
                    self.record("extra", wire=line.decode("ascii"))
                elif any(p in line for p in PREFIXES):
                    self.record("bad_frame")
            except ValueError:
                self.record("bad_frame")
        if len(self.pending) > 1024:
            if not self.skip and any(p in self.pending for p in PREFIXES):
                self.record("bad_frame")
            self.pending, self.skip = b"", True

    def finish(self, reason):
        self.record(reason, partial=self.skip or any(p in self.pending for p in PREFIXES))


def record_stream(path, *, port=None, seconds=120, source=None):
    require((port is None) != (source is None) and 1 <= seconds <= 86400, "bad input")
    if port is not None:
        import serial
    with path.open("xb") as output:
        rec = Receiver(output)
        try:
            if source is not None:
                with source.open("rb") as stream:
                    for part in iter(lambda: stream.read(4096), b""):
                        rec.feed(part)
                rec.finish("eof")
            else:
                stream = serial.Serial(port=None, baudrate=115200, timeout=0.2)
                stream.dtr, stream.rts, stream.port = True, False, port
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
    """Select a unique attempt. An orphan never contributes to the paired result."""
    require(0 < epoch <= base.LIMIT and 0 < seq <= MASK, "bad epoch/seq")
    events, extras, issues, orphans = [], [], [], []
    started, end, previous, conflict = False, None, None, False
    with path.open("rb") as stream:
        for i, line in enumerate(stream):
            if not line.endswith(b"\n"):
                issues.append("torn_tail")
                break
            try:
                entry = base.unseal(json.loads(line))
                kind = entry["kind"]
                require(entry["i"] == i and not end, "event order")
                prior, previous = previous, None
                if not i:
                    require(kind == "start", "missing start")
                    started = True
                elif kind == "marker":
                    row = entry["marker"]
                    require(base.parse_marker(marker_bytes(row)) == row, "invalid marker")
                    if (row["epoch"], row["seq"]) == (epoch, seq):
                        previous = row
                        events.append(row)
                elif kind == "extra":
                    extra = parse_extra(entry["wire"].encode("ascii"))
                    if (extra["epoch"], extra["seq"]) == (epoch, seq):
                        if prior is None:
                            orphans.append(extra)
                            issues.append("orphan_extension")
                        elif matches(prior, extra):
                            extras.append(extra)
                        else:
                            conflict = True
                            issues.append("extension_mismatch")
                elif kind == "bad_frame":
                    issues.append("bad_frame")
                else:
                    require(kind in ("io_error", "timeout", "stopped", "eof"), "unknown event")
                    if entry["partial"]:
                        issues.append("short_frame")
                    end = kind
            except ERRORS:
                issues.append("corrupt_stream")
                break
    if not started or not end:
        issues.append("interrupted")
    report = dict(transport=end or "unknown", issues=issues, match="none", events=[],
                  returned=None, ufs=[], unpaired=orphans)
    if not events:
        return report
    first = events[0]
    for k, expected in (("prepare", prepare), ("requested", requested)):
        if ((expected is not None and first[k] != expected) or
                any(ev[k] != first[k] for ev in events)):
            conflict = True
    for a, b in zip(events, events[1:]):
        if (a["stage"] >= 6 or b["stage"] < a["stage"] or
                b["stage"] == a["stage"] != 1 or b["arm_done"] < a["arm_done"] or
                (a["steps"] & b["steps"]) != a["steps"]):
            conflict = True
    if conflict:
        report["match"] = "conflict"
        return report
    have = {e["stage"] for e in extras}
    report.update(match="candidate" if prepare is None else "correlated", events=events,
                  last_received=base.STAGE[events[-1]["stage"]],
                  missing_extensions=[e["stage"] for e in events
                                      if e["stage"] >= 4 and e["stage"] not in have],
                  returned=next((e for e in extras if e["stage"] == 4), None),
                  ufs=[e for e in extras if e["stage"] >= 5])
    return report


def journal_ufs(j):
    row = {}
    for key in UFS:
        field = key if key in ("stage", "undo", "hcs", "parked", "gated") else "ufs_"+key
        value = base.pm.n(j, field)
        if key in ("park", "unpark"):
            require(-(1 << 31) <= value < 1 << 31, "signed UFS result out of range")
            value &= MASK
        row[key] = value
    return decode_ufs(row)


def journal_matches(report, j, ufs):
    """Compare frozen fields only. Live IRQ observations and switches can change."""
    final = report["events"][-1]
    if final["stage"] >= 6 and any(final[k] != base.pm.n(j, k)
            for k in ("stage", "steps", "undo", "veto", "att", "pd", "inl", "err")):
        return False
    if report["ufs"] and ufs is not None:
        if any(ufs[k] != report["ufs"][-1][k] for k in UFS if k != "stage"):
            return False
    returned = report["returned"]
    if returned:
        for key in ("wake", "irq_bits", "window_ticks", "dispatch", "inline_at", "reset_at", "calls"):
            if returned[key] != base.pm.n(j, key):
                return False
        for name, domain in returned["domains"].items():
            for k, v in domain.items():
                if (v or 0) != base.pm.n(j, name+"_"+k):
                    return False
    return True


def recover(out, cdc=None):
    result = base.recover(out)
    if "prepare" in result:
        j = base.stamp(base.load(out, "after")["item"])[5]
        if "ufs_step" in j and base.pm.n(j, "stage") >= 5:
            result["journal_ufs"] = journal_ufs(j)
    if cdc:
        report = read_stream(cdc, result["epoch"], result["baseline_seq"]+1,
                             result.get("prepare"), result.get("requested"))
        result["cdc"] = report
        if report["match"] == "correlated":
            if not journal_matches(report, j, result.get("journal_ufs")):
                report.update(match="conflict", events=[], ufs=[], returned=None)
                report.pop("last_received", None)
                report["issues"].append("journal_mismatch")
        if report["match"] == "conflict" and result["status"] == "paired":
            result.update(status="evidence_conflict")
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
            cli.add_argument("--field", type=Path)
    cli = ops.add_parser("listen")
    cli.add_argument("--file", type=Path, required=True)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--port")
    source.add_argument("--input", type=Path)
    cli.add_argument("--seconds", type=int, default=120)
    cli = ops.add_parser("decode", help="CDC-only replay without a board filesystem")
    cli.add_argument("--cdc", type=Path, required=True)
    cli.add_argument("--epoch", type=int, required=True)
    cli.add_argument("--seq", type=int, required=True)
    cli.add_argument("--prepare", type=int)
    args = parser.parse_args(argv)
    try:
        ok = True
        if args.op == "listen":
            result = record_stream(args.file, port=args.port, source=args.input, seconds=args.seconds)
            ok = bool(result["markers"])
        elif args.op == "decode":
            result = read_stream(args.cdc, args.epoch, args.seq, args.prepare)
            ok = result["match"] in ("candidate", "correlated")
        elif args.op == "recover":
            result = recover(args.out, args.cdc)
            ok = result["status"] == "paired"
        else:
            result = base.save_endpoint(args.out, args.op, args.field)
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0 if ok else 1
    except ERRORS + (ImportError,) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
