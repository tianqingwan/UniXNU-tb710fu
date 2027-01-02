#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Audit two sealed PL381+ PM endpoints offline. No device or filesystem writes."""
import argparse
import json
from pathlib import Path
import re
import sys

import tb710fu_pl381_evidence as evidence


SOURCES = ("cpu", "park", "restore", "adsp", "handoff", "usb", "wcn")
CLIENT = {"park": "cpu", "restore": "cpu", "handoff": "adsp"}
RECEIPTS = ("pending", "delay", "irq_bit", "irq_idle", "timeout", "cleanup", "refused", "invalid_irq")
LOSS = ("dropped", "overflow", "overlap", "orphan", "phase_miss")
MASKS = ("active_mask", "shared_mask", "weak_mask", "normal_delta", "unknown_vcd",
         "split", "nonadjacent", "commit_s", "commit_w")
STATS = ("groups", "max_group", "bcm_sets", "oversize")
DB = ("db", "corrupt", "db_overflow")
DDR = ("MC0", "SH0", "ACV")
TEMPLATES = (0x63FD4FF5, 0x63E80FA0, 0x40000000)
COMMIT, VALID = 1 << 30, 1 << 29
EXP_LENGTH = (3, 4, 5, 7, 9, 14, 8)  # internal 6 is MM1-only
EXP_PLAN = (("MC0", 0x50000, COMMIT), ("SH0", 0x50004, COMMIT), ("ACV", 0x50068, COMMIT),
            ("xo.lvl", 0x300d0, 0), ("MM0", 0x50028, COMMIT), ("cx.lvl", 0x30000, 0),
            ("mx.lvl", 0x30010, 0))
LIMITS = ("requests_are_not_merged_votes", "no_proof_of_tcs_execution",
          "other_drivers_and_firmware_not_covered", "no_power_or_blocker_attribution")


class Unpaired(ValueError):
    """Incomplete or inconsistent observations, never a hardware diagnosis."""


def check(ok, msg):
    if not ok:
        raise Unpaired(msg)


def number(text, base=10, maximum=0xffffffff):
    check(isinstance(text, str) and re.fullmatch(r"[0-9]+" if base == 10 else r"[0-9a-fA-F]+", text)
          and len(text) <= (10 if base == 10 else 8), "bad numeric field")
    n = int(text, base)
    check(n <= maximum, "field out of range")
    return n


def hx(text):
    return number(text, 16)


def fields(raw, name):
    text = raw.get(name)
    check(isinstance(text, str) and 0 < len(text) <= 16384, "missing or truncated " + name)
    out = {}
    for part in text.split():
        k, sep, v = part.partition("=")
        check(k and sep and v and k not in out, "bad or duplicate field in " + name)
        out[k] = v
    return out


def entries(obj, prefix, count, limit):
    keys = [k for k in obj if re.fullmatch(prefix + r"\d+", k)]
    check(count <= limit and keys == [prefix + str(i) for i in range(count)],
          "missing, extra or reordered " + prefix + " rows")
    return [obj[k] for k in keys]


def cell(value, cutoff):
    if value == "-":
        return None
    ticket, word, receipt = value.split("/")
    ticket = number(ticket)
    check(0 < ticket <= cutoff and receipt in RECEIPTS, "ticket or receipt outside its snapshot")
    return dict(ticket=ticket, word=hx(word), receipt=receipt)


def advance(a, b, cutoff):
    """A frozen row is never reconstructed using a later, live value."""
    if a is None:
        check(not b or b["ticket"] > cutoff, "stale row appeared late")
        return
    check(b is not None, "lost frozen row")
    if a["ticket"] == b["ticket"]:
        check(a["word"] == b["word"] and
              (a["receipt"] == "pending" or a["receipt"] == b["receipt"]),
              "same ticket changed value or final receipt")
    else:
        check(b["ticket"] > cutoff, "stale or regressed vote")


def parse_votes(obj):
    pre, post, live = (number(obj[k]) for k in ("pre", "post", "serial"))
    check(pre <= post <= live, "vote boundary order")
    rows = {}
    closed = set()
    batches = {}
    for row in entries(obj, "v", number(obj["rows"]), 64):
        src, name, address, offset, issued, suspect, last, a, b, c = row.split(":")
        addr, offset = hx(address), number(offset)
        issued, suspect, last = map(number, (issued, suspect, last))
        check(src in SOURCES and name and (addr >> 16) in (3, 4, 5) and not addr & 3 and
              (not offset or ((addr >> 16) == 4 and offset in (4, 8))), "invalid vote key")
        check((src, addr) not in rows and 0 < issued <= live and suspect <= issued and
              bool(suspect) == bool(last), "duplicate row or invalid issue counters")
        a, b, c = cell(a, pre), cell(b, post), cell(c, live)
        check(c and last <= c["ticket"], "missing live vote or future exception")
        advance(a, b, pre)
        advance(b, c, post)
        for key, point in (("pre", a), ("post", b), ("live", c)):
            if not point:
                closed.add(key)
                continue
            check(key not in closed, "hole in frozen " + key + " rows")
            ticket = point["ticket"]
            owner, batch = batches.setdefault(ticket, (src, set()))
            batch.add(addr)
            check(owner == src and len(batch) <= 4, "invalid request batch")
            if point["receipt"] in RECEIPTS[4:]:
                check(last >= ticket, "missing exception counter")
        rows[src, addr] = dict(source=src, name=name, addr=addr, offset=offset,
                               issued=issued, suspect=suspect, last=last, pre=a, post=b, live=c)
    return rows


def parse_plan(trace):
    plan = []
    for i, line in enumerate(entries(trace, "p", number(trace["n"]), 32)):
        name, addr, vcd, unit, width, sleep, wake, source = line.split(":")
        addr, sleep, wake = map(hx, (addr, sleep, wake))
        vcd, unit, width = number(vcd, 10, 256), number(unit), number(width, 10, 65535)
        check(name and addr >> 16 in (3, 5) and not addr & 3 and
              not any(p["addr"] == addr for p in plan) and source in ("template", "active"),
              "invalid plan identity or source")
        check(addr >> 16 == 5 or vcd == 256, "non-BCM has VCD")
        plan.append(dict(index=i, name=name, addr=addr, vcd=vcd, unit=unit, width=width,
                         sleep=sleep, wake=wake, source=source))
    return plan


def recompute(plan, rows):
    """Independent replay of Tb710fuRpmhLedger.h Check::inspect."""
    calc = dict.fromkeys(MASKS + STATS, 0)
    groups = {}
    for i, p in enumerate(plan):
        bit, addr = 1 << i, p["addr"]
        bcm = addr >> 16 == 5
        if p["source"] == "active":
            calc["active_mask"] |= bit
        if bcm and p["vcd"] == 256:
            calc["unknown_vcd"] |= bit
        if p["vcd"] != 256:
            groups.setdefault(p["vcd"], []).append(i)
        clients = set()
        for (src, key), r in rows.items():
            u = r["pre"]
            if key != addr or not u:
                continue
            clients.add(CLIENT.get(src, src))
            if src in ("park", "restore"):
                continue
            if u["receipt"] != "irq_idle":
                calc["weak_mask"] |= bit
            if (p["wake"] ^ u["word"]) & (~COMMIT if bcm else -1):
                calc["normal_delta"] |= bit
        if len(clients) > 1:
            calc["shared_mask"] |= bit
    fill = 0
    for ids in groups.values():
        count = len(ids)
        calc["groups"] += 1
        calc["max_group"] = max(calc["max_group"], count)
        calc["oversize"] += int(count > 16)
        if not fill or fill + count > 16:
            calc["bcm_sets"] += 1
            fill = 0
        fill += count
        bits = sum(1 << i for i in ids)
        if ids[0] // 16 != ids[-1] // 16:
            calc["split"] |= bits
        if ids[-1] - ids[0] + 1 != count:
            calc["nonadjacent"] |= bits
        for i in ids:
            for k in ("sleep", "wake"):
                if bool(plan[i][k] & COMMIT) != (i == ids[-1]):
                    calc["commit_" + k[0]] |= 1 << i
    return calc


def boot_candidates(sample):
    """Earliest snapshot can contain disabled stale slots. Keep it separate."""
    if sample["sample"] == "0":
        check(set(sample) == {"version", "seq", "serial", "sample", *LOSS},
              "unexpected first sample payload")
        return None
    # PL387 may observe the GPU, video or camera writer before USB. These
    # live in the extended ledger, never in the legacy vote rows above.
    check(sample["sample"] == "1" and sample["source"] in
          SOURCES + ("gpu", "iris", "irisboot", "camera"), "bad first sample")
    sets = entries(sample, "t", 7, 7)
    controls = []
    for t in sets:
        mask, wait, status = map(hx, t.split("/"))
        controls.append(dict(enable=mask, wait=wait, status=status))
    slots, seen = [], set()
    for line in entries(sample, "s", number(sample["slots"]), 48):
        index, offset, bit, name, addr, word = line.split(":")
        t, slot, flag = number(index, 10, 2), number(offset, 10, 15), number(bit, 10, 1)
        check((t, slot) not in seen and (controls[t]["enable"] >> slot & 1) == flag, "bad first slot")
        seen.add((t, slot))
        addr = hx(addr)
        slots.append(dict(set=t, slot=slot, enabled=bool(flag), name=name, addr=addr, word=hx(word)))
    check(number(sample["preceding"]) <= number(sample["after"]), "first sample order")
    return dict(source=sample["source"], drv=hx(sample["drv"]), controls=controls,
                preceding=number(sample["preceding"]),
                after=number(sample["after"]), invalid=number(sample["invalid"]),
                unstable=hx(sample["unstable"]), slots=slots, enabled_count=sum(s["enabled"] for s in slots))


def grouped_plan(grade, plan, frozen):
    """PL391 exports both words by resource in WAKE slot order."""
    arcs = [("xo.lvl", 0x300d0), ("mx.lvl", 0x30010), ("cx.lvl", 0x30000)]
    if grade != 6:
        arcs.append(("mxc.lvl", 0x300a0))
    buses = dict(MC0=0x50000, SH0=0x50004, ACV=0x50068, MM0=0x50028, MM1=0x5002c)
    if grade == 5:
        buses.update(SH1=0x50008, SN0=0x50010, SN2=0x50018, CN0=0x50030, QUP1=0x50040)
    limit = len(arcs)
    check([(p["name"], p["addr"]) for p in plan[:limit]] == arcs and
          all(p["sleep"] == 0 and 0 < p["wake"] <= 15 for p in plan[:limit]), "invalid ARC prefix")
    bcm = plan[limit:]
    check({p["name"]: p["addr"] for p in bcm} == buses, "wrong bus set")
    expected = sorted(buses, key={p["name"]: p["vcd"] for p in bcm}.get)
    check([p["name"] for p in bcm] == expected, "BCM order or VCD mismatch")
    for i, p in enumerate(bcm):
        tail = i + 1 == len(bcm) or p["vcd"] != bcm[i+1]["vcd"]
        check(p["vcd"] < 255 and p["sleep"] == (COMMIT if tail else 0) and
              p["wake"] & 0xe0000000 == p["sleep"] | VALID and
              (p["name"] == "ACV" or p["wake"] & (VALID-1)), "invalid BCM commit or release")
        if p["name"] in ("MM0", "MM1"):
            check(p["vcd"] == 4, "unverified multimedia VCD")
    wake = {p["name"]: p["wake"] for p in plan}
    check(frozen == (wake["xo.lvl"], wake["MM0"] | COMMIT, wake["cx.lvl"], wake["mx.lvl"])
          and frozen[0] == 3, "frozen WAKE mismatch")


def experiment(raw, seq, plan, rows):
    """PL388 extends DDR tier 1 only. Do not infer a grade from the count."""
    cycle = fields(raw, "lpm_cycle") if "lpm_cycle" in raw else {}
    if "exp" not in cycle:
        check(not any(k.startswith("exp_") for k in cycle), "missing experiment selector")
        return None, 0
    grade = number(cycle["exp"], maximum=6)
    error = number(cycle["exp_err"])
    applied = number(cycle["exp_applied"], maximum=1)
    check(number(cycle["seq"]) == seq and applied == bool(grade and plan),
          "experiment identity or arm mismatch")
    if not plan:  # The preceding endpoint may be a cancelled or rejected trial.
        return grade, error
    check(cycle["rpmh"] == "1" and number(cycle["votes"]) == len(plan) == EXP_LENGTH[grade],
          "unexpected experiment tier or command count")
    frozen = tuple(number(cycle["exp_"+k]) for k in ("xo", "mm", "cx", "mx"))
    if grade > 3:
        grouped_plan(grade, plan, frozen)
        return grade, error
    check(frozen == tuple(p["wake"] for p in plan[3:]) + (0,)*(7-len(plan)),
          "WAKE does not match cycle snapshot")
    for i, p in enumerate(plan):
        check((p["name"], p["addr"], p["sleep"]) == EXP_PLAN[i], "wrong experiment command")
        wake = p["wake"]
        if i < 3:
            check(wake == TEMPLATES[i] if p["source"] == "template" else
                  wake & 0xe0000000 == COMMIT | VALID, "unexpected DDR WAKE")
        elif i == 3:
            usb = rows.get(("usb", p["addr"]), {})
            pre = usb.get("pre")
            check(wake == 3 and pre and pre["word"] == wake and usb["name"] == p["name"] and
                  pre["receipt"] in ("delay", "irq_idle") and not usb["suspect"], "unverified XO WAKE")
        elif i == 4:
            check(p["vcd"] == 4 and wake & 0xe0000000 == COMMIT | VALID and
                  wake & 0x1fffffff, "invalid MM0 WAKE")
        else:
            check(0 < wake <= 15, "invalid rail WAKE")
    return grade, error


def endpoint(raw, seq):
    trace, votes, boot = [fields(raw, "rpmh_" + k) for k in ("trace", "votes", "boot")]
    serials = []
    for obj in (trace, votes, boot):
        check(obj["version"] == "1" and number(obj["seq"]) == seq, "ledger version or PM sequence")
        serials.append(number(obj["serial"]))
    check(serials == sorted(serials), "live serial regression within endpoint")
    journal = fields(raw, "lpm_journal")
    check(all(number(trace[k]) == number(journal[k]) for k in ("veto", "undo")),
          "trace terminal state mismatch")
    check(all(trace[k] == votes[k] for k in ("pre", "post")), "frozen boundaries disagree")
    pre, at, post = [number(trace[k]) for k in ("pre", "at", "post")]
    check(trace["prepare"] == trace["complete"] == str(int(bool(seq))), "trace phase incomplete")
    check((not seq and not (pre or at or post)) or
          (seq and pre <= post <= serials[0] and (not at or pre <= at <= post)), "trace boundary order")
    plan = parse_plan(trace)
    check(number(trace["armed"]) == bool(plan) and (seq or not plan), "invalid armed state")
    rows = parse_votes(votes)
    check(number(trace["active"]) == sum(p["source"] == "active" for p in plan) and
          number(trace["active"]) + number(trace["template"]) == len(plan), "plan source counts")
    calculated = recompute(plan, rows)
    for k in MASKS + STATS:
        check(calculated[k] == number(trace[k], 16 if k in MASKS else 10), "ledger mismatch " + k)
    grade, error = experiment(raw, seq, plan, rows)
    return dict(trace=trace, rows=rows, plan=plan, calculated=calculated, serials=serials,
                experiment=grade, exp_error=error,
                boot=boot_candidates(boot), db={k: number(trace[k]) for k in DB},
                loss={k: [number(obj[k]) for obj in (trace, votes, boot)] for k in LOSS},
                pre=pre, at=at, post=post)


def history(old, new):
    """Rows only append. A newer current reading is allowed after post."""
    cutoff = old["serials"][1]
    check(old["serials"][-1] <= new["pre"] <= new["at"] <= new["post"], "non-monotonic tickets")
    check(list(new["rows"])[:len(old["rows"])] == list(old["rows"]), "rows dropped or reordered")
    for key, row in new["rows"].items():
        previous = old["rows"].get(key)
        advance(previous["live"] if previous else None, row["pre"], cutoff)
        if previous:
            check(all(previous[k] == row[k] for k in ("name", "offset")), "catalog label drift")
            check(all(previous[k] <= row[k] for k in ("suspect", "last", "issued")), "counter regressed")
            check((row["issued"] > previous["issued"]) ==
                  (row["live"]["ticket"] > previous["live"]["ticket"]), "issue counter mismatch")
    check(old["db"] == new["db"], "catalog changed across endpoints")
    check(old["boot"] == new["boot"], "first snapshot changed")
    loss = {}
    for key in LOSS:
        values = old["loss"][key] + new["loss"][key]
        check(values == sorted(values), "diagnostic counter regressed")
        loss[key] = values[-1] - values[0]
    return loss


def describe(old, new, tier):
    loss = history(old, new)
    issues, notes = [], []
    calc, plan = new["calculated"], new["plan"]
    cutoff, pre, at, post = old["serials"][1], new["pre"], new["at"], new["post"]
    if any(loss.values()):
        issues.append("ledger_loss")
    if any(x[0] for x in old["loss"].values()):
        notes.append("prior_ledger_loss")
    if new["db"]["corrupt"]:
        notes.append("catalog_parse_alerts_unclassified")
    if not 0 < new["db"]["db"] <= 256 or new["db"]["db_overflow"]:
        issues.append("catalog_missing_or_overflow")
    if new["boot"] is None:
        notes.append("no_first_sample")
    elif new["boot"]["invalid"] or new["boot"]["unstable"]:
        notes.append("unreliable_first_sample")
    if new["serials"][0] != new["serials"][-1] or old["serials"][0] != old["serials"][-1]:
        notes.append("live_serial_changed_between_reads")
    if at != pre:
        issues.append("requests_between_prepare_and_arm")
    if any(p["source"] == "template" for p in plan):
        notes.append("template_wake_is_not_an_observed_active_vote")
    if calc["shared_mask"] & calc["weak_mask"]:
        notes.append("historical_shared_address_with_weak_receipt")
    grade = new.get("experiment") or 0
    if len(plan) < 3 or (tier == 1 and len(plan) != EXP_LENGTH[grade]):
        issues.append("incomplete_ddr_plan")
    if new.get("exp_error") or (grade and tier != 1):
        issues.append("experiment_error_or_wrong_tier")
    if grade:
        notes.append("extended_receipts_require_pl387_compare")
    if grade <= 3 and tuple(p["name"] for p in plan[:3]) != DDR:
        issues.append("ddr_name_or_order")
    if any(calc[k] for k in ("unknown_vcd", "split", "nonadjacent", "commit_s", "commit_w", "oversize")):
        issues.append("vcd_or_commit_anomaly")
    unknown, outside, alerts = [], [], []
    for key, row in new["rows"].items():
        if "?" in row["name"]:
            unknown.append(dict(source=row["source"], addr=row["addr"]))
        if (row["last"] > cutoff or any(row[k] and row[k]["receipt"] == "pending"
                                        for k in ("pre", "post"))):
            alerts.append(dict(source=row["source"], addr=row["addr"], last_exception=row["last"]))
        if not any(p["addr"] == row["addr"] for p in plan) and row["pre"]:
            outside.append(dict(source=row["source"], addr=row["addr"], name=row["name"],
                                pre=row["pre"], post=row["post"], historical=row["pre"]["ticket"] <= cutoff))
    if unknown:
        notes.append("unresolved_or_ambiguous_names")
    if alerts:
        issues.append("pending_or_suspect_requests")
    chains = []
    historical_shared = []
    bus_outside = [r for r in outside if r["addr"] >> 16 in (3, 5) and r["pre"]["word"] and
                   (r["addr"] >> 16 == 3 or r["pre"]["word"] & VALID)]
    for i, p in enumerate(plan):
        owner_rows = [r for (src, addr), r in new["rows"].items() if addr == p["addr"]]
        p["owners"] = [dict(source=r["source"], pre=r["pre"], post=r["post"],
                            historical=bool(r["pre"] and r["pre"]["ticket"] <= cutoff))
                       for r in owner_rows]
        p["sleep_hex"], p["wake_hex"] = (f"0x{p[k]:08x}" for k in ("sleep", "wake"))
        if calc["shared_mask"] & (1 << i):
            for row in p["owners"]:
                if row["historical"] and row["source"] not in ("park", "restore"):
                    historical_shared.append(dict(resource=p["name"], source=row["source"],
                                                  ticket=row["pre"]["ticket"], receipt=row["pre"]["receipt"],
                                                  ticket_gap_to_prepare=pre-row["pre"]["ticket"],
                                                  unchanged_at_post=row["pre"] == row["post"]))
        if any(r["name"] != p["name"] for r in owner_rows):
            issues.append("catalog_row_mismatch")
        if p["name"] == "?" or (p["addr"] >> 16 == 5 and p["vcd"] == 256):
            issues.append("unresolved_plan_resource")
        if grade > 3 and p["name"] not in DDR or grade <= 3 and i >= 3:
            continue
        if p["addr"] >> 16 != 5 or (p["name"] != "ACV" and not (p["width"] and p["unit"])):
            issues.append("invalid_ddr_aux")
        if grade <= 3 and (p["sleep"] != COMMIT or
                           (p["source"] == "template" and p["wake"] != TEMPLATES[i])):
            issues.append("unexpected_ddr_payload")
        if p["source"] == "active" and not p["wake"] & VALID:
            issues.append("invalid_active_payload")
        by_src = {r["source"]: r for r in owner_rows}
        cpu = by_src.get("cpu", {}).get("pre")
        park = by_src.get("park", {}).get("pre")
        restore = by_src.get("restore", {}).get("post")
        if not cpu or not park or not restore:
            issues.append("missing_cpu_park_or_restore")
            continue
        if grade > 3:
            prior = by_src["restore"].get("pre")
            if prior and prior["ticket"] > cpu["ticket"]:
                cpu = prior
            if (p["wake"] ^ cpu["word"]) & ~COMMIT:
                issues.append("unpaired_ddr_wake")
        if not (cpu["ticket"] < park["ticket"] <= pre and park["ticket"] > cutoff and
                at < restore["ticket"] <= post):
            issues.append("stale_or_out_of_order_park_restore")
        if park["word"] != COMMIT or restore["word"] != cpu["word"]:
            issues.append("park_or_restore_payload")
        if any(s["receipt"] != "irq_idle" for s in (cpu, park, restore)):
            issues.append("unconfirmed_cpu_park_restore")
        if by_src["cpu"]["post"] != cpu and by_src["cpu"]["post"]["ticket"] <= restore["ticket"]:
            issues.append("unexpected_cpu_while_parked")
        if by_src["park"]["post"] != park:
            issues.append("park_changed_after_prepare")
        if any(r["pre"] and r["pre"]["ticket"] > park["ticket"] for r in owner_rows):
            issues.append("newer_request_after_park")
        chains.append((cpu["ticket"], park["ticket"], restore["ticket"]))
    if len(set(chains)) > 1:
        issues.append("inconsistent_cpu_batches")
    # Keep boot residues and requests visible without promoting either to a held vote.
    seen = {p["addr"] for p in plan}
    candidates = [dict(source=r["source"], name=r["name"], addr=r["addr"],
                       ticket=r["pre"]["ticket"], receipt=r["pre"]["receipt"],
                       newer_source_seen=any(x["addr"] == r["addr"] and
                                             x["pre"]["ticket"] > r["pre"]["ticket"] for x in outside))
                  for r in bus_outside]
    first = new["boot"]
    summary = dict(rows=len(new["rows"]), unknown_rows=len(unknown),
                   templates=len(plan)-number(new["trace"]["active"]),
                   historical_shared=historical_shared, nonzero_bus_or_arc_outside_plan=candidates,
                   candidate_slots_outside_plan=sum(s["addr"] not in seen for s in first["slots"])
                   if first else None, merged_demand=None, tcs_executed=None)
    if len(chains) == 3 and len(set(chains)) == 1:
        summary["cpu_tickets"] = dict(zip(("pre_normal", "park", "restore"), chains[0]))
    return dict(status="incomplete" if issues else "audited", issues=sorted(set(issues)), notes=notes,
                summary=summary,
                limits=list(LIMITS), diagnostic_delta=loss, cmd_db=new["db"], unknown_rows=unknown,
                ticket_window=dict(before=cutoff, pre=pre, at=at, post=post,
                                   after=new["serials"][1], before_serials=old["serials"],
                                   after_serials=new["serials"]),
                plan=plan, calculated=calc, unplanned_history=outside, alerts=alerts,
                boot_candidates=new["boot"])


def inspect(before, after):
    check(before["run"] == after["run"], "wrong capture pair")
    a, b = before["item"], after["item"]
    result = evidence.interpret(a, b)
    check(result["status"] == "paired", "PM " + result["status"])
    check("unavailable" not in result["rpmh_trace"], "missing or inconsistent trace")
    _, _, seq, _, _, journal, cycle = evidence.stamp(b)
    tier = number(cycle["rpmh"])
    check(tier in (1, 2, 3) and cycle["depth"] == "3" and number(journal["att"]) > 0,
          "no armed E3 transaction")
    old = endpoint(a["raw"], seq - 1)
    new = endpoint(b["raw"], seq)
    check(number(cycle["votes"]) == len(new["plan"]) and new["trace"]["armed"] == "1",
          "plan and verified TCS count disagree")
    report = describe(old, new, tier)
    report.update(seq=seq, tier=tier, pm_status=result["status"])
    return report


def audit(directory):
    try:
        before, after = (evidence.load(Path(directory), name) for name in ("before", "after"))
        return inspect(before, after)
    except (FileNotFoundError, Unpaired, KeyError) as exc:
        return dict(status="incomplete", issues=[str(exc)], limits=list(LIMITS))
    except (OSError, ValueError, TypeError, IndexError, AttributeError, RecursionError, ArithmeticError) as exc:
        return dict(status="invalid", issues=[str(exc)], limits=list(LIMITS))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="directory containing sealed before.json and after.json")
    report = audit(parser.parse_args().directory)
    print(json.dumps(report, indent=2, sort_keys=True))
    return {"audited": 0, "incomplete": 1, "invalid": 2}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
