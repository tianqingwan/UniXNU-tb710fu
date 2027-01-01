#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check direct-touch delivery in a separate attended window after PM resume."""
import argparse
import json
from pathlib import Path
import sys
import time

import tb710fu_pl381_evidence as e

require = e.pm.require
COUNTERS = ("frames", "raw_contacts", "contacts", "delivered", "hid_failures")
WAKE = ("fw_addon", "fw_stops", "fw_loads", "fw_ok", "fw_cause",
        "fw_rc", "fw_reset", "fw_page", "fw_stage", "fw_attempt", "fw_ms")


def counters(text):
    row = e.pm.fields(text)
    keys = ("seq", "mode") + COUNTERS + WAKE
    require(all(k in row for k in keys), "incomplete PL384 touch status")
    values = {key: e.pm.n(row, key) for key in keys}
    require(all((-2**31 if k == "fw_rc" else 0) <= v <= 0xffffffff
                for k, v in values.items()), "invalid touch counter")
    return values


def assess(old, first, last):
    """Refuse a stale wake, changing mode, retry, or counter reset."""
    a, b, c = map(counters, (old, first, last))
    require(a["mode"] == b["mode"] == c["mode"] == 1 and
            a["seq"] == b["seq"] == c["seq"], "need unchanged direct-touch mode")
    require(all(a[k] <= b[k] <= c[k] for k in COUNTERS), "counter regression")
    delta = {k: c[k]-b[k] for k in COUNTERS}
    require(delta["hid_failures"] == 0 and c["hid_failures"] == a["hid_failures"],
            "HID submission failed")
    require(all(b[k] == c[k] for k in WAKE), "touch recovery changed during swipe")
    require(a["fw_addon"] == b["fw_addon"] == 1 and
            all(b[k] == a[k]+1 for k in ("fw_stops", "fw_loads", "fw_ok")) and
            b["fw_cause"] == 1 and b["fw_rc"] == b["fw_stage"] == 0 and
            0xa1 <= b["fw_reset"] <= 0xaf and b["fw_page"] in (0x125800, 0x11c400),
            "missing clean scanout-triggered NT36532 restart")
    missing = next((k for k in COUNTERS[:-1] if not delta[k]), None)
    return dict(status="no_progress" if missing else "delivered", first_missing=missing,
                delta=delta, wake={k: b[k] for k in WAKE})


def endpoint(out):
    old, new = (e.load(out, k) for k in ("before", "after"))
    prev, now = old["item"], new["item"]
    k, s, q, epoch, stage, j, _ = e.stamp(now)
    pk, ps, pq, pe, _, _, _ = e.stamp(prev)
    require(old["run"] == new["run"] and (k, s, epoch, q-1) == (pk, ps, pe, pq),
            "mismatched endpoints")
    require(stage == 6 and e.pm.n(j, "depth") == 3 and
            not any(e.pm.n(j, v) for v in ("veto", "undo", "fault", "poison")) and
            j["open"] == "1", "need a completed open-cover E3 cycle")
    return dict(kernel=k, session=s, epoch=epoch, seq=q, prepare=e.pm.n(j, "prepare"),
                run=new["run"]), prev["raw"]["touch_status"], now["raw"]["lpm_cycle"]


def collect(out, seconds):
    key, old, cycle = endpoint(out)
    counters(old)
    def sample():
        require(e.pm.identity() == (key["kernel"], key["session"]) and
                e.once.ctl("lpm_cycle") == cycle, "boot or PM cycle changed")
        text = e.once.ctl("touch_status")
        j = e.pm.fields(e.once.ctl("lpm_journal"))
        require(all(e.pm.n(j, k) == key[k] for k in ("seq", "epoch", "prepare")) and
                j["stage"] == "6" and j["fault"] == "0" and j["open"] == "1" and
                e.once.ctl("lpm_cycle") == cycle and
                e.pm.identity() == (key["kernel"], key["session"]), "unstable sample")
        return text
    first = sample()
    print("请现在用手指滑动屏幕，保持开盖，不要切换输入模式。", file=sys.stderr, flush=True)
    time.sleep(seconds)
    return e.seal(dict(key=key, first=first, last=sample()))


def replay(out, record):
    key, old, _ = endpoint(out)
    data = e.unseal(record)
    require(data["key"] == key, "different swipe session")
    return assess(old, data["first"], data["last"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op", choices=("collect", "replay"))
    parser.add_argument("out", type=Path, help="directory containing before.json and after.json")
    parser.add_argument("--seconds", type=int, default=15, choices=range(5, 61), metavar="5..60")
    args = parser.parse_args()
    try:
        path = args.out / "swipe.json"
        if args.op == "collect":
            require(not path.exists(), "swipe already recorded")
            data = collect(args.out, args.seconds)
            with path.open("x", encoding="utf8") as f:
                json.dump(data, f, indent=2)
        result = replay(args.out, json.loads(path.read_bytes()))
    except e.ERRORS as ex:
        result = dict(status="insufficient", issue=str(ex))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "delivered" else 1


if __name__ == "__main__":
    raise SystemExit(main())
