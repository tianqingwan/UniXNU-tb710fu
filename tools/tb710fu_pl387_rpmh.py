#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Read sealed endpoints only. No hardware operations or effective-vote inference."""
import argparse
import json
from pathlib import Path
import sys

import tb710fu_pl384_rpmh as legacy
from tb710fu_pl384_rpmh import check, entries, evidence, fields, hx, number

WATCH = ("MC4", "SH5", "cx.lvl", "mx.lvl", "xo.lvl", "mxc.lvl", "mmcx.lvl",
         "MC0", "SH0", "ACV", "CN0", "SN2", "MM0", "MM1", "ldob15", "ldoi3")
RECEIPT = dict(gpu="irq_cmd", iris="irq_idle_cmd", irisboot="irq_idle_cmd", camera="irq_idle")
FAIL = ("timeout", "cleanup", "refused", "invalid_irq")
BASE = {"version", "seq", "serial", *legacy.LOSS}
LIMITS = ("last_record_per_source_address", "no_firmware_or_other_drv_visibility",
          "local_checks_are_not_aggregate_votes", "catalog_presence_is_not_a_fast_path_vote")


def directory(obj):
    check(obj["ready"] == "1", "command database not available")
    stats = {k: number(obj[k]) for k in ("db", "corrupt", "db_overflow", "bounds", "type", "alignment", "aux")}
    check(0 < stats["db"] <= 256 and stats["corrupt"] == sum(stats[x] for x in
          ("bounds", "type", "alignment", "aux")), "catalog counts")
    check(number(obj["targets"]) == len(WATCH), "catalog target count")
    result = {}
    incomplete = bool(stats["bounds"] or stats["db_overflow"])
    for key, line in zip(WATCH, entries(obj, "d", len(WATCH), len(WATCH))):
        name, state, raw, unit, width, vcd, hits, aliases = line.split(":")
        addr = hx(raw)
        unit, width, vcd, hits, aliases = map(number, (unit, width, vcd, hits, aliases))
        check(name == key and state in ("missing", "ok", "alias", "bad_name", "bad_aux", "incomplete")
              and width <= 65535 and vcd <= 256 and aliases <= stats["db"], "catalog field")
        check((state == "incomplete") == incomplete, "inconsistent directory bounds")
        if not incomplete:
            check((state == "missing") == (hits == 0), "catalog presence")
        if hits != 1:
            check(not (addr or unit or width or aliases) and vcd == 256, "invented address")
        if state in ("ok", "alias", "bad_aux"):
            kind = 4 if key.startswith("ldo") else 3 if key.endswith(".lvl") else 5
            check(hits == 1 and addr >> 16 == kind and addr % 4 == 0 and aliases > 0 and
                  (state == "alias") == (aliases > 1), "invalid resource identity")
            if kind == 5 and state != "alias":
                good = bool(unit and (width or name in ("CN0", "ACV", "MM1")) and vcd < 255)
                check(good == (state == "ok"), "invalid BCM metadata")
            if kind != 5:
                check(not unit and not width and vcd == 256 and state != "bad_aux", "unexpected metadata")
        result[name] = dict(status=state, candidate=addr or None, hits=hits, address_matches=aliases,
                            address=addr if state == "ok" else None, unit=unit, width=width,
                            vcd=None if vcd == 256 else vcd)
    known = [v["address"] for v in result.values() if v["address"]]
    check(len(set(known)) == len(known), "duplicate verified address")
    return dict(stats=stats, targets=result)


def parse_rows(obj, plan):
    pre, post, serial = (number(obj[k]) for k in ("pre", "post", "serial"))
    check((pre, post) == (plan["pre"], plan["post"]) and serial >= plan["serials"][-1],
          "extension out of order")
    rows, closed, batches = {}, set(), {}
    for r in plan["rows"].values():
        for pt in ("pre", "post", "live"):
            if r[pt]:
                batches[r[pt]["ticket"]] = (r["source"], set())
    for raw in entries(obj, "v", number(obj["rows"]), 64):
        src, name, ad, off, issued, suspect, last, p, q, z, x, y, w = raw.split(":")
        addr = hx(ad)
        off, issued, suspect, last = map(number, (off, issued, suspect, last))
        check(src in RECEIPT and name and (src, addr) not in rows and addr >> 16 in (3, 4, 5)
              and not addr % 4 and (not off or (addr >> 16 == 4 and off in (4, 8)))
              and 0 < issued <= serial and suspect <= issued and bool(suspect) == bool(last),
              "bad extended request")
        row = dict(source=src, name=name, addr=addr, offset=off, issued=issued, suspect=suspect, last=last)
        rows[src, addr] = row
        for key, cutoff, attempted, ack in (("pre", pre, p, x), ("post", post, q, y), ("live", serial, z, w)):
            if attempted == "-":
                check(ack == "-" and key != "live", "ack without request")
                closed.add(key)
                row[key] = row[key + "_checked"] = None
                continue
            ticket, word, receipt = attempted.split("/")
            ticket, word = number(ticket), hx(word)
            check(key not in closed and 0 < ticket <= cutoff and
                  receipt in (*FAIL, "pending", RECEIPT[src]), "bad extension receipt or cutoff")
            check(receipt not in FAIL or last >= ticket, "missing failed-attempt counter")
            row[key] = dict(ticket=ticket, word=word, receipt=receipt)
            done = None
            if ack != "-":
                at, val = ack.split("/")
                at, val = number(at), hx(val)
                check(0 < at <= ticket and (at < ticket or val == word), "invalid check history")
                done = dict(ticket=at, word=val, receipt=RECEIPT[src])
            row[key + "_checked"] = done
            check((receipt == RECEIPT[src]) == bool(done and done["ticket"] == ticket),
                  "check and request disagree")
            for stamp in (ticket, done["ticket"] if done else ticket):
                owner, group = batches.setdefault(stamp, (src, set()))
                group.add(addr)
                check(owner == src and len(group) <= 4, "conflicting source or batch")
        check(last <= row["live"]["ticket"], "future exception")
        for suffix in ("", "_checked"):
            legacy.advance(row["pre" + suffix], row["post" + suffix], pre)
            legacy.advance(row["post" + suffix], row["live" + suffix], post)
    return dict(rows=rows, pre=pre, post=post, serial=serial)


def decode(raw, seq):
    base = legacy.endpoint(raw, seq)
    obj, db = (fields(raw, k) for k in ("rpmh_extra", "rpmh_db"))
    for x in (obj, db):
        check(x["version"] == "1" and number(x["seq"]) == seq, "wrong extension sequence")
    check(number(obj["serial"]) <= number(db["serial"]), "directory read predates votes")
    meta = directory(db)
    check(base["db"] == {k: meta["stats"][k] for k in legacy.DB}, "catalog disagrees with trace")
    extra = parse_rows(obj, base)
    check(not any(number(x[k]) for x in (obj, db) for k in legacy.LOSS),
          "dropped, overlapping or incomplete accounting")
    return base, extra, meta, number(db["serial"])


def verify_wake(base, extra, db):
    """Check PL388 WAKE against this trial's frozen local requests, never live data."""
    grade = base.get("experiment")
    if not grade:
        return
    check(base["plan"] and not base["exp_error"], "failed or unapplied experiment")
    wanted = {"xo.lvl": {"usb"}, "MM0": {"camera"}, "cx.lvl": {"gpu"}, "mx.lvl": {"gpu"}}
    gpu_ticket = None
    for p in base["plan"]:
        name, addr = p["name"], p["addr"]
        target = db["targets"][name]
        check(target["address"] == addr and (target["unit"], target["width"], target["vcd"]) ==
              (p["unit"], p["width"], None if p["vcd"] == 256 else p["vcd"]),
              "experiment catalog or metadata mismatch")
        if name not in wanted:
            continue
        sources = set()
        for table in (base, extra):
            for (source, key), row in table["rows"].items():
                pre = row["pre"]
                if key != addr or not pre:
                    continue
                check(not row["suspect"] and row["name"] == name and source not in sources,
                      "suspect or conflicting experiment request")
                sources.add(source)
                if source != "usb":
                    check(pre == row.get("pre_checked"), "unchecked experiment request")
                if name == "mx.lvl" and source == "camera":
                    check(pre["word"] <= p["wake"], "MX below camera request")
                    continue
                check(source in wanted[name] and pre["word"] == p["wake"],
                      "experiment WAKE disagrees with frozen request")
                if source == "gpu":
                    check(gpu_ticket in (None, pre["ticket"]), "GPU rails from different batches")
                    gpu_ticket = pre["ticket"]
        check(wanted[name] <= sources, "missing experiment WAKE request")


def compare(a, b, seq):
    old, before, db0, latest = decode(a, seq - 1)
    new, after, db, _ = decode(b, seq)
    check(db0 == db and latest <= after["pre"], "catalog changed or stale baseline")
    check(old["boot"] == new["boot"], "first sample changed")
    if new.get("experiment"):
        check(not any(legacy.history(old, new).values()), "experiment ledger loss")
        verify_wake(new, after, db)
    rows, prior = after["rows"], before["rows"]
    check(list(rows)[:len(prior)] == list(prior), "address history dropped or reordered")
    by_addr = {}
    for r in (*new["rows"].values(), *rows.values()):
        if r["pre"]:
            by_addr.setdefault(r["addr"], []).append(r["source"])
    problems = []
    for k, row in rows.items():
        prev = prior.get(k, {})
        for suf in ("", "_checked"):
            legacy.advance(prev.get("live" + suf), row["pre" + suf], before["serial"])
        if prev:
            check(all(prev[x] == row[x] for x in ("name", "offset")) and
                  all(prev[x] <= row[x] for x in ("issued", "last", "suspect")), "history changed")
        issues = row["issued"] - prev.get("issued", 0)
        changed = row["live"]["ticket"] > before["serial"]
        check(bool(issues) == changed and issues <= after["serial"] - before["serial"],
              "request counter inconsistent with live vote")
        if row["name"] in db["targets"]:
            resolved = db["targets"][row["name"]]["address"]
            check(not resolved or resolved == row["addr"] - row["offset"], "target address mismatch")
        row.update(attempts_in_read_window=issues, historical_at_pre=bool(row["pre"] and
                   row["pre"]["ticket"] <= before["serial"]), sources_at_pre=by_addr.get(row["addr"], []))
        if row["last"] > before["serial"] or any(row[p] and row[p]["receipt"] != RECEIPT[row["source"]]
                                                 for p in ("pre", "post", "live")):
            problems.append([row["source"], row["addr"]])
    observed = sorted({k[0] for k in rows})
    # An address match comes from a unique directory lookup only. In particular
    # the original software GPU proxy target (0x180) is not a DRV2 level index.
    targets = db["targets"]
    for key, target in targets.items():
        addr = target["address"]
        target["in_table"] = any(p["addr"] == addr for p in new["plan"]) if addr else None
        target["pre_sources"] = by_addr.get(addr, []) if addr else None
        if key in ("cx.lvl", "mx.lvl"):
            checked = rows.get(("gpu", addr), {}).get("pre_checked")
            wake = next((p["wake"] for p in new["plan"] if p["addr"] == addr), None)
            target.update(gpu_checked=checked, programmed_wake=wake,
                          differs_from_checked=checked["word"] != wake if checked and wake is not None else None)
    return dict(status="incomplete" if problems or not observed else "observed", seq=seq,
                catalog=db, extended_sources=observed, unseen_sources=sorted(set(RECEIPT)-set(observed)),
                issues=problems, records=list(rows.values()), limits=list(LIMITS), confirmed_blocker=None)


def audit(folder):
    try:
        before, after = (evidence.load(Path(folder), x) for x in ("before", "after"))
        a, b = before["item"], after["item"]
        ka, sa, n, ea, _, _, _ = evidence.stamp(a)
        kb, sb, seq, eb, stage, _, _ = evidence.stamp(b)
        check(before["run"] == after["run"] and (ka, sa, ea, n+1) == (kb, sb, eb, seq) and
              stage == 6, "different session, non-adjacent or unfinished sleep")
        j = fields(b["raw"], "lpm_journal")
        check(not any(number(j[k]) for k in ("fault", "poison", "veto", "undo")), "failed PM transaction")
        return compare(a["raw"], b["raw"], seq)
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        return dict(status="incomplete", reason=str(exc), confirmed_blocker=None, limits=list(LIMITS))


def main(argv=None):
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("folder", type=Path)
    result = audit(arg.parse_args(argv).folder)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "observed" else 1


if __name__ == "__main__":
    sys.exit(main())
