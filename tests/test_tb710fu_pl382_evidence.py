# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile the actual wire header without XNU and replay only synthetic bytes."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"tests")]
import tb710fu_pl382_evidence as ev
from test_tb710fu_pl381_evidence import marker, samples

DRIVER = r"""
#include "Tb710fuSleepUfsWire.h"
#include <stdio.h>
#include <assert.h>
struct Evidence { uint32_t step,lane,reg,value,expected,mask,exits,state; };
static unsigned writes;
static void emit(const char *bytes,size_t n) {
    assert(n<sizeof(TbSleep::SleepWirePair::bytes));
    ++writes;
    fwrite(bytes,1,n,stdout);
}
int main() {
    for (unsigned stage=1; stage<=8; ++stage) {
        TbSleep::WireLine line;
        line.field("\nPL381 epoch=",42); line.field(" seq=",1); line.field(" prepare=",1);
        line.field(" stage=",stage); line.field(" steps=",stage==8 ? 143 : (1u<<stage)-1u);
        line.field(" requested=",300015); line.field(" arm_done=",1); line.field(" depth=",3);
        line.field(" veto=",0); line.field(" ready=",3071); line.field(" known=",0);
        line.field(" awake=",0); line.field(" att=",stage>=4); line.field(" pd=",0);
        line.field(" inl=",stage>=4); line.field(" err=",0); line.field(" undo=",stage==8 ? 4 : 0);
        uint64_t d[15] = {1,2,123, 0,0,0, 1,0,0, 1,1,65536, 0,0,0};
        Evidence fail{17,8,0x24,0x80000001,0,0x80000000,2,0x0803feff};
        if (stage==4)
            TbSleep::appendReturnWire(line,emit,42,1,1,13,0xffffffff,1ULL<<40,34,1ULL<<35,0,1,d);
        else
            TbSleep::appendUfsWire(line,emit,42,1,1,stage,stage==8?4:0,2,0,stage==8?-7:0,
                                   0xffffffff,stage==8,false,stage==8?fail:Evidence{});
        assert(writes==stage);
    }
    // Largest possible parent line and largest 64-bit inputs.
    TbSleep::WireLine max;
    for (unsigned i=0;i<438;++i) max.put('!');
    uint64_t d[15];
    for (auto &x:d) x=~0ULL;
    TbSleep::appendReturnWire(max,emit,~0ULL,~0u,~0ULL,~0u,~0u,~0ULL,~0ULL,~0ULL,~0ULL,~0u,d);
    assert(writes==9);
}
"""


class Evidence382(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td)/"emit"
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-Wall", "-Wextra",
                            "-Werror", "-fno-exceptions", "-fno-rtti", "-I", str(ROOT/"package"),
                            "-x", "c++", "-", "-o", str(exe)], input=DRIVER.encode(), check=True)
            cls.raw = subprocess.check_output([str(exe)])
        lines = cls.raw.splitlines()
        cls.markers = {ev.base.parse_marker(x)["stage"]: x for x in lines if x.startswith(b"PL381 ")}
        cls.extensions = {ev.parse_extra(x)["stage"]: x for x in lines
                          if x.startswith(b"PL382 ") and b"ffffffffffffffffffffffff" not in x[:32]}
        cls.maxlen = len(lines[-1])+1

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name)
        self.cdc = self.folder/"wire.jsonl"

    def feed(self, *lines, tail=b"", reason="io_error"):
        with self.cdc.open("xb") as output:
            rec = ev.Receiver(output)
            for byte in b"".join(x+b"\r\n" for x in lines)+tail:
                rec.feed(bytes([byte]))
            rec.finish(reason)
        return ev.read_stream(self.cdc, 42, 1)

    def test_signed_first_failure_and_domains(self):
        m, e = self.markers, self.extensions
        r = self.feed(m[1], m[4], e[4], m[8], e[8])
        self.assertEqual((r["transport"], r["match"], r["issues"]), ("io_error", "candidate", []))
        self.assertEqual(r["missing_extensions"], [])
        self.assertEqual(r["returned"]["irq_bits"], 0xffffffff)
        self.assertEqual(r["returned"]["inline_at"], 1 << 35)
        self.assertEqual(r["returned"]["window_ticks"], 1 << 40)
        self.assertIsNone(r["returned"]["domains"]["adsp"]["ticks"])
        self.assertEqual(r["returned"]["domains"]["cxsd"]["ticks"], 0)
        u, = r["ufs"]
        self.assertTrue(u["link_undo"])
        self.assertEqual((u["unpark"], u["first_failure"], u["branch"]), (-7, "branch_ready", "ahb"))
        self.assertEqual((u["value"], u["mask"]), (0x80000001, 0x80000000))
        self.assertIn("retry", u["flags"])
        self.assertEqual(self.maxlen, 361)
        self.assertEqual(len(e[8])+1, 201)
        self.assertEqual(ev.read_stream(self.cdc, 42, 1, 2)["match"], "conflict")
        self.assertEqual(ev.read_stream(self.cdc, 43, 1)["match"], "none")

    def test_reject_checksum_or_mixed_parent(self):
        line = self.extensions[8]
        changed = line[:80]+(b"a" if line[80] != 97 else b"b")+line[81:]
        r = self.feed(self.markers[8], changed, tail=line[:-3])
        self.assertEqual(r["issues"], ["bad_frame", "short_frame"])
        self.assertEqual(r["ufs"], [])
        self.assertEqual(r["missing_extensions"], [8])

    def test_wrong_parent_and_cross_boot(self):
        r = self.feed(marker(stage=8, undo=4, ready=99), self.extensions[8])
        self.assertEqual(r["match"], "conflict")
        self.assertEqual(r["ufs"], [])

    def test_orphan_kept_separate(self):
        r = self.feed(marker(epoch=99), self.extensions[8])
        self.assertEqual((r["match"], r["ufs"]), ("none", []))
        self.assertEqual(r["unpaired"][0]["step"], 17)

    def test_legacy_capture_no_recovered_ufs(self):
        with self.cdc.open("xb") as output:
            rec = ev.base.Receiver(output)
            rec.feed(marker(stage=8, undo=4))
            rec.finish("stopped")
        r = ev.read_stream(self.cdc, 42, 1)
        self.assertEqual(r["missing_extensions"], [8])
        self.assertEqual(r["ufs"], [])

    def test_historical_reader_ignores_extended_serial(self):
        with self.cdc.open("xb") as output:
            rec = ev.base.Receiver(output)
            rec.feed(self.markers[8]+b"\n"+self.extensions[8]+b"\n")
            rec.finish("timeout")
        r = ev.base.read_stream(self.cdc, 42, 1)
        self.assertEqual(r["last_received"], "restore_failed")
        self.assertEqual(r["issues"], [])

    def test_offline_import_private_and_exclusive(self):
        source = self.folder/"raw"
        source.write_bytes(b"private\n"+self.markers[5]+b"\n"+self.extensions[5]+b"\n")
        ev.record_stream(self.cdc, source=source)
        self.assertNotIn(b"private", self.cdc.read_bytes())
        self.assertIsNone(ev.read_stream(self.cdc, 42, 1)["ufs"][0]["first_failure"])
        with self.assertRaises(FileExistsError):
            ev.record_stream(self.cdc, source=source)

    def test_signed_journal_and_frozen_match(self):
        raw = ev.parse_extra(self.extensions[8])
        j = {k if k in ("stage", "undo", "hcs", "parked", "gated") else "ufs_"+k:
             str(raw[k]) for k in ev.UFS}
        self.assertEqual(ev.journal_ufs(j)["unpark"], -7)
        j["ufs_lane"] = "-1"
        with self.assertRaises(ValueError):
            ev.journal_ufs(j)

    def test_frozen_domain_disagreement(self):
        r = self.feed(self.markers[4], self.extensions[4])
        returned = r["returned"]
        j = {k: str(v) for k, v in returned.items() if k != "domains"}
        for name, d in returned["domains"].items():
            j.update({name+"_"+k: str(int(v or 0)) for k, v in d.items()})
        self.assertTrue(ev.journal_matches(r, j, None))
        j["apss_ticks"] = "122"
        self.assertFalse(ev.journal_matches(r, j, None))

    def test_mismatching_board_terminal(self):
        after, before = samples(cohort=True)
        out = self.folder/"endpoints"
        after["raw"]["lpm_journal"] += " dispatch=34 inline_at=288000012 reset_at=0 calls=1"
        for kind, sample in (("before", before), ("after", after)):
            sample["raw"]["lpm_journal"] += " epoch=42"
            sample["missing"] = {}
            with patch.object(ev.base, "capture", return_value=sample):
                ev.base.save_endpoint(out, kind)
        self.feed(self.markers[8], self.extensions[8])
        r = ev.recover(out, self.cdc)
        self.assertEqual(r["status"], "evidence_conflict", r)
        self.assertEqual(r["cdc"]["match"], "conflict")


if __name__ == "__main__":
    unittest.main()
