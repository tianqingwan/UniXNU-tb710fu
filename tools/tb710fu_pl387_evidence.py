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
            check(hit == seen, "false address match")
        frames[label] = dict(state=STATES[state], mask=mask, matched_data=commands,
                             deadline_words=[hi, lo] if state > 2 else None)
    return frames


def observe(raw, seq, epoch, prepare):
    fastpath, gpu, stats, ddr = [fields(raw, k) for k in
        ("rpmh_fast", "gpu_sleep_status", "sleep_stats_raw", "sleep_ddr_raw")]
    for row in (fastpath, gpu, stats, ddr):
        check(row["v"] == "1" and number(row["seq"]) == seq, "cross-cycle node")
    # GPU epoch is the driver's own request counter, never the boot identity.
    for row in (fastpath, stats, ddr):
        check(row["epoch"] == str(epoch), "cross-boot node")
    for row in (stats, ddr):
        check(row["prepare"] == str(prepare) and row["stage"] == "6" and row["hz"] == "19200000"
              and row["late"] in ("none", "early", "ok"), "different sampling window")
    check(ddr["synced"] == "0", "unknown DDR synchronization contract")
    catalog = rpmh.directory(fields(raw, "rpmh_db"))["targets"]
    frames = fast(fastpath, catalog)
    keys = ("phase park reason late restore fatal proxy cx mx cx_addr mx_addr vote level timeout "
            "slumber rails").split()
    g = {k: number(gpu[k]) for k in keys}
    check(g["phase"] <= 4 and g["slumber"] == g["rails"] == 0, "unexpected GPU policy")
    g["epoch"] = gpu["epoch"]
    g["proxy_addresses_match"] = all(g[k+"_addr"] == catalog[k+".lvl"]["address"] for k in ("cx", "mx"))
    g["park_restore_reported"] = (g["phase"] == 3 and g["park"] == g["restore"] == g["vote"] == 1
                                  and g["level"] == 1 and not any(g[k] for k in ("reason", "late", "fatal", "timeout")))
    valid = set(("zero flat growth interval none clock out_of_range missing disabled map_failed "
                 "unstable duplicate active_boundary reset_or_stale").split())
    ddr_valid = set("none invalid clock layout regressed both lpm freq flat".split())
    check(all(ddr[k] in ddr_valid for k in ("pm", "delayed")), "unknown DDR result")
    check(ddr["late"] == "ok" or ddr["delayed"] == "none", "unavailable DDR late sample")
    check(stats["late"] == "ok" or stats["delayed"] == "none,none,none", "unavailable late sample")
    domain = {}
    for k in ("pm", "inner", "delayed"):
        v = stats[k].split(",")
        check(len(v) == 3 and set(v) <= valid, "bad domain vector")
        domain[k] = dict(zip(DOMAINS, v))
    return dict(gpu=g, fast=frames, shared=domain, subsystem={k: stats[k] for k in ("apss", "adsp")},
                late=stats["late"], ddr_unsynced={k: ddr[k] for k in ("pm", "delayed", "late")})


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
        votes = rpmh.compare(a["raw"], b["raw"], seq)
        result.update(status="paired", kernel=k, seq=seq, epoch=epoch, votes=votes, **report)
    except (OSError, ValueError, IndexError, KeyError, TypeError) as exc:
        result["reason"] = str(exc)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    report = audit(parser.parse_args().folder)
    print(json.dumps(report, indent=2))
    sys.exit(0 if report["status"] == "paired" else 1)
