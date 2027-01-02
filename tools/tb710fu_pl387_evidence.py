#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Join PL387 observations. Offline only. 'paired' describes identity, not success."""
import argparse
import json
from pathlib import Path
import sys

import tb710fu_pl387_rpmh as rpmh
from tb710fu_pl387_rpmh import check, evidence, fields, hx, number

STATES = ("absent", "unmapped", "layout", "bad_read", "changing", "busy", "disabled",
          "other_slots", "bad_command", "unresolved", "matched")
TIMES = ("before_arm", "armed", "returned", "restored")
DOMAINS = ("CXSD", "DDR", "AOSD")


def fast(obj, catalog):
    mc, sh = (hx(obj[key]) for key in ("mc4", "sh5"))
    for name, address in (("MC4", mc), ("SH5", sh)):
        if address:
            check(address == catalog[name]["address"], "fast-path catalog mismatch")
    frames = {}
    for i, label in enumerate(TIMES):
        parts = obj["f"+str(i)].split(",")
        check(len(parts) == 16, "short fast sample")
        state, hit = map(number, parts[:2])
        check(state < len(STATES) and (not hit if state != 10 else 0 < hit <= 3), "bad hit mask")
        drv, cfg, hi, lo, idle, mask, wait, control, *slots = map(hx, parts[2:])
        commands = {}
        if state in (0, 1):
            check(not any((drv, cfg, hi, lo, idle, mask, wait, control, *slots)),
                  "register values without a fast-path read")
        if state == 10:
            check(drv == 0x30200 and cfg == 0x800c8104 and idle == 1 and 0 < mask <= 3
                  and wait < 65536 and max(hi, control) < 0xffffffff and mc and sh and mc != sh,
                  "unverified layout or names")
            seen = 0
            for j in range(2):
                if mask & (1 << j):
                    msg, addr, data = slots[3*j:3*j+3]
                    bit = 1 if addr == mc else 2 if addr == sh else 0
                    check(bit and not seen & bit and msg in (0x10008, 0x10108)
                          and data < 0xffffffff, "bad command or duplicate")
                    commands["MC4" if bit == 1 else "SH5"] = hex(data)
                    seen |= bit
                else:
                    check(not any(slots[3*j:3*j+3]), "data from a disabled command slot")
            check(hit == seen, "false address match")
        frames[label] = dict(state=STATES[state], mask=mask, matched_data=commands,
                             deadline_words=[hi, lo] if state >= 5 else None)
    return frames


def ticks(s):
    check(0 < len(s) <= 20 and s.isascii() and s.isdecimal() and int(s) < 1 << 64,
          "bad DDR clock")
    return int(s)


def ddr_kind(rows, name, count, duration):
    if 0xffffffff in (name, count) or duration == (1 << 64)-1:
        return "S"
    freq = bool(name >> 16)
    if name not in (0xd4, 0xd3, 0x11, 0xd0) and not (freq and name & 0xffe0 == 0x100):
        return "U"
    if sum(key == name or bool(freq and key >> 16 and key & 0xffff == name & 0xffff)
           for key, _, _ in rows) != 1:
        return "D"
    return "F" if freq else "L"


def ddr_image(ddr, key):
    value = ddr[key]
    data, flags = ddr.get(key+"_rows"), ddr.get(key+"_flags")
    if value == "none":
        check(not data and not flags, "rows without a DDR image")
        return dict(at=0, status="none", known={})
    clock, status, magic, count = value.split(",")
    at, size = ticks(clock), number(count)
    out = dict(at=at, status=status, known={}, magic=hx(magic), count=size)
    if status not in ("ok", "partial"):
        # PL387 rejected entire images containing even one unsupported row.
        check(not data and not flags and status in ("magic", "size", "map_failed", "unstable",
              "unsupported", "duplicate", "sentinel"), "unverified DDR image")
        return out
    check(at and out["magic"] == 0xa1157a75 and 1 <= size <= 20 and data, "bad DDR header")
    rows = []
    for raw in data.split("/"):
        name, n, duration = raw.split(",")
        check(0 < len(duration) <= 16 and all(c in "0123456789abcdefABCDEF" for c in duration),
              "bad DDR duration")
        rows.append((hx(name), hx(n), int(duration, 16)))
    check(len(rows) == size, "DDR row count")
    expected = "".join(ddr_kind(rows, *row) for row in rows)
    partial = bool(set(expected) - set("FL"))
    check((status == "partial") == partial and flags == (expected if partial else None),
          "DDR row classification")
    out["flags"] = expected
    out["quarantined"] = []
    for mark, (key, count, duration) in zip(expected, rows):
        if mark in "FL":
            out["known"][hex(key)] = dict(kind=mark, count=count, ticks=duration)
        else:
            out["quarantined"].append(dict(kind=mark, name=hex(key), count=count, ticks=duration))
    return out


def ddr_delta(a, b):
    if not a["at"] or not b["at"]:
        return "none"
    if any(item["status"] not in ("ok", "partial") for item in (a, b)):
        return "invalid"
    if b["at"] <= a["at"]:
        return "clock"
    if not a["known"] or not b["known"]:
        return "invalid"
    if len(a["known"]) != len(b["known"]):
        return "layout"
    motion = set()
    for name, before in a["known"].items():
        after = b["known"].get(name)
        if not after:
            return "layout"
        if any(after[key] < before[key] for key in ("count", "ticks")):
            return "regressed"
        if after != before:
            motion.add(before["kind"])
    prefix = "partial_" if any(r["status"] == "partial" for r in (a, b)) else ""
    return prefix+("both" if len(motion) == 2 else "freq" if "F" in motion else "lpm" if motion else "flat")


def ddr_report(ddr):
    check(ddr["synced"] == "0", "unknown DDR synchronization contract")
    check(ddr["late"] == "ok" or ddr["delayed"] == "none", "unavailable DDR late sample")
    report = {k: ddr[k] for k in ("pm", "delayed", "late")}
    # Some PL387 summaries contain only labels. Never accept a PL388
    # partial comparison without the matching raw evidence.
    if not any(k in ddr or k+"_flags" in ddr or k+"_rows" in ddr for k in "pfl"):
        valid = set("none invalid clock layout regressed both lpm freq flat".split())
        check(all(ddr[k] in valid for k in ("pm", "delayed")), "unknown DDR result")
        return report
    images = {k: ddr_image(ddr, k) for k in "pfl"}
    check((ddr["late"] == "ok") == bool(images["l"]["at"]), "DDR delayed row state")
    for field, p, q in (("pm", "p", "f"), ("delayed", "f", "l")):
        check(ddr[field] == ddr_delta(images[p], images[q]), "DDR comparison disagrees with rows")
    report["images"] = images
    return report


def observe(raw, seq, epoch, prepare):
    fastpath, gpu, stats, ddr = [fields(raw, k) for k in
        ("rpmh_fast", "gpu_sleep_status", "sleep_stats_raw", "sleep_ddr_raw")]
    for row in (fastpath, gpu, stats, ddr):
        check((row["v"] == "1" or row is gpu and row["v"] == "2") and
              number(row["seq"]) == seq, "cross-cycle node or unsupported version")
    # GPU epoch is the driver's own request counter, never the boot identity.
    for row in (fastpath, stats, ddr):
        check(row["epoch"] == str(epoch), "cross-boot node")
    for row in (stats, ddr):
        check(row["prepare"] == str(prepare) and row["stage"] == "6" and row["hz"] == "19200000"
              and row["late"] in ("none", "early", "ok"), "different sampling window")
    catalog = rpmh.directory(fields(raw, "rpmh_db"))["targets"]
    frames = fast(fastpath, catalog)
    keys = ("phase park reason late restore fatal proxy cx mx cx_addr mx_addr vote level timeout "
            "slumber rails").split()
    g = {k: number(gpu[k]) for k in keys}
    check(g["phase"] <= 4 and g["slumber"] == g["rails"] == 0, "unexpected GPU policy")
    g["epoch"] = gpu["epoch"]
    g["proxy_addresses_match"] = all(g[k+"_addr"] == catalog[k+".lvl"]["address"] for k in ("cx", "mx"))
    g["version"] = number(gpu["v"])
    g["park_restore_reported"] = (g["phase"] == 3 and g["park"] == g["restore"] == g["vote"] == 1
                                  and g["level"] == 1 and not any(g[k] for k in ("reason", "fatal", "timeout"))
                                  and (g["version"] == 2 or not g["late"]))
    if g["version"] == 2:
        # Late work is diagnostic on the default path. A healthy seal
        # excludes new work while held. Frames can resume after release,
        # before the end of the longer GPU ticket interval.
        g.update({k: number(gpu[k]) for k in ("seal", "sealed_jobs", "sealed_fence", "seal_fault")})
        check(g["seal"] <= 1 and g["seal_fault"] <= 1, "invalid GPU seal flags")
        g["seal_confirmed"] = bool(g["seal"] and not g["seal_fault"] and
                                   g["sealed_fence"] and g["sealed_jobs"] <= g["late"])
    valid = set(("zero flat growth interval none clock out_of_range missing disabled map_failed "
                 "unstable duplicate active_boundary reset_or_stale").split())
    auxiliary = ddr_report(ddr)
    check(stats["late"] == "ok" or stats["delayed"] == "none,none,none", "unavailable late sample")
    domain = {}
    for k in ("pm", "inner", "delayed"):
        v = stats[k].split(",")
        check(len(v) == 3 and set(v) <= valid, "bad domain vector")
        domain[k] = dict(zip(DOMAINS, v))
    return dict(gpu=g, fast=frames, shared=domain, subsystem={k: stats[k] for k in ("apss", "adsp")},
                late=stats["late"], ddr_unsynced=auxiliary)


def audit(folder):
    result = dict(status="incomplete", confirmed_blocker=None,
                  limits=["endpoint_pair_only", "no_effective_vote_or_execution_proof",
                          "no_power_measurement", "no_rail_shutdown_inference"])
    try:
        old, new = [evidence.load(folder, x) for x in ("before", "after")]
        a, b = old["item"], new["item"]
        kernel, boot, n, epoch, stage0, _, _ = evidence.stamp(a)
        k, s, seq, ep, stage, j, c = evidence.stamp(b)
        check(old["run"] == new["run"] and (kernel, boot, n+1, epoch) == (k, s, seq, ep)
              and stage0 in (0, 6, 7) and stage == 6, "not adjacent finished endpoints")
        check(c["ok"] == "1" and c["enter"] == "1" and c["depth"] == "3" and c["rpmh"] == "1"
              and j["depth"] == "3" and all(j[x] == "0" for x in ("veto", "undo", "poison", "err", "fault")),
              "requires clean E3 tier 1 return")
        report = observe(b["raw"], seq, epoch, evidence.pm.n(j, "prepare"))
        experiment = number(c.get("exp", "0"))
        check(experiment <= 3, "unknown experiment")
        if experiment == 3:
            g = report["gpu"]
            check(g.get("seal_confirmed") and g["park_restore_reported"] and
                  g["proxy"] == 1 and g["proxy_addresses_match"], "experiment 3 GPU seal")
        votes = rpmh.compare(a["raw"], b["raw"], seq)
        result.update(status="paired", kernel=k, seq=seq, epoch=epoch, experiment=experiment,
                      votes=votes, **report)
    except (OSError, ValueError, IndexError, KeyError, TypeError) as exc:
        result["reason"] = str(exc)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    report = audit(parser.parse_args().folder)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["status"] == "paired" else 1)
