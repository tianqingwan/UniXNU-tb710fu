# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL384 direct-screen gesture validation, without a device or a sleep request."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"tests")]
import tb710fu_pl384_swipe as w
from test_tb710fu_pl378_once import samples


def status(recovered=True, **values):
    v = dict(mode=1, seq=1, frames=200, raw_contacts=20, contacts=19, delivered=15, hid_failures=0,
             fw_addon=1, fw_stops=1, fw_loads=1, fw_ok=1, fw_cause=1, fw_rc=0,
             fw_reset=161, fw_page=0x125800, fw_stage=0, fw_attempt=1, fw_ms=112)
    if not recovered:
        v.update(frames=50, fw_stops=0, fw_loads=0, fw_ok=0, fw_cause=0,
                 fw_reset=0, fw_page=0, fw_attempt=0, fw_ms=0)
    v.update(values)
    return " ".join(f"{k}={n}" for k, n in v.items())


class Swipe(unittest.TestCase):
    def setUp(self):
        self.old = status(False)
        self.clean = dict(frames=400, raw_contacts=39, contacts=37, delivered=29)

    def test_delivery(self):
        for page in (0x125800, 0x11c400):
            a = w.assess(self.old, status(fw_page=page), status(fw_page=page, **self.clean))
            self.assertEqual(a["status"], "delivered")
            self.assertEqual(a["delta"]["delivered"], 14)

    def test_empty_frames_filter_and_hid(self):
        for k, values in [("frames", {}), ("raw_contacts", dict(frames=5672)),
                          ("contacts", dict(frames=234, raw_contacts=32)),
                          ("delivered", dict(frames=235, raw_contacts=33, contacts=28))]:
            r = w.assess(self.old, status(), status(**values))
            self.assertEqual(r["first_missing"], k)
            self.assertEqual(r["status"], "no_progress")

    def test_no_stale_success(self):
        for k, bad in dict(fw_stage=3, fw_ok=0, fw_loads=2, fw_cause=5, fw_reset=160, fw_rc=-1,
                           fw_stops=0, fw_page=0, fw_addon=0, mode=2, hid_failures=1).items():
            with self.subTest(k=k), self.assertRaises(ValueError):
                w.assess(self.old, status(**{k: bad}), status(**{k: bad}, **self.clean))
        for k, bad in dict(seq=2, frames=0, contacts=18, fw_ms=114, fw_reset=176).items():
            with self.subTest(k=k), self.assertRaises(ValueError):
                w.assess(self.old, status(), status(**{**self.clean, k: bad}))

    def test_malformed(self):
        for text in ("frames=10", status()+" contacts=10", status(mode=0x100000001)):
            with self.assertRaises(ValueError):
                w.assess(text, status(), status(**self.clean))

    def test_collection_and_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"trial"
            end, start = samples(cohort=True)
            for name, sample in (("before", start), ("after", end)):
                sample["raw"]["lpm_journal"] += " epoch=42"
                sample["raw"]["touch_status"] = self.old if name == "before" else status()
                with patch.object(w.e, "capture", return_value=sample):
                    w.e.save_endpoint(out, name)
            key, _, _ = w.endpoint(out)
            values = iter([status(), status(**self.clean)])
            def read(k):
                return next(values) if k == "touch_status" else end["raw"][k]
            with patch.object(w.e.pm, "identity", return_value=(key["kernel"], key["session"])), \
                    patch.object(w.e.once, "ctl", side_effect=read), patch.object(w.time, "sleep"):
                obj = w.collect(out, 6)
                self.assertEqual(w.replay(out, obj)["status"], "delivered")
            obj["data"]["key"]["epoch"] += 1
            for bad in (obj, w.e.seal(obj["data"])):
                with self.assertRaises(ValueError):
                    w.replay(out, bad)


if __name__ == "__main__":
    unittest.main()
