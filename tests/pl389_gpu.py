#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Replay actual PL389 A1 and PL388 PM/submit code with deterministic GMU I/O.

PL388 did not capture the OOB operation or GX status at the masked boundary.
Only votes, HFI health, fences and late jobs come from the original board.
The CLEAR, IFPC, ACK, fence-control and recovery responses are injected.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "gpu388", Path(__file__).with_name("test_tb710fu_pl388_a750.py"))
old = importlib.util.module_from_spec(spec)
spec.loader.exec_module(old)
gpu = old.gpu

# Sequence, early fence, early busy, total late jobs, masked closure when
# measured, wake fence. These are the PL388 final cd44767 four-round receipt.
FACTS = [
    (1, 5350, 97962697, 273, 0, 5623),
    (2, 8108, 167135543, 322, 0, 8430),
    (3, 11181, 251767094, 111, 0, 11292),
    (4, 14010, 322858010, 274, 14280, 14284),
]

FAKE = r"""
#include "GpuPowerBoard.h"
static_assert(GPB_CC_GX_GDSCR==0x905cu && GPB_CC_GX_CFG_GDSCR==0x9060u);
constexpr unsigned kGxCfgGdsc=GPB_CC_GX_CFG_GDSCR;
constexpr uint64_t kGpuCcBase=0x03d90000, kGpuCcBytes=0x9800;
constexpr unsigned REG_GMU_AO_AHB_FENCE_CTRL=0x23b10;
constexpr unsigned REG_GMU_HOST2GMU_INTR_SET=0x1f994, REG_GMU_GMU2HOST_INTR_CLR=0x1f991;
constexpr unsigned up=GPB_GX_POWER_UP_COMPLETE, down=GPB_GX_POWER_DOWN_COMPLETE;
constexpr unsigned outSet=1u<<30, outClear=1u<<31, incoming=1u<<31;
unsigned gReachedStage=9;
bool gGraphicsLive=true;
enum {ShengGmuGpu};
struct {struct {unsigned bytes;} windows[1];} gGmuMmio{{{65536}}};
struct Fake {
    unsigned gx=up, fence=0, reads=0, ackAt=1, turns=0;
    unsigned starts=0, stops=0, clearAck=0, writes=0, order=0;
    unsigned map=0, unmap=0;
    uint64_t ticks=0;
    bool failMap=false, noBase=false, loseGx=false, lostSet=false;
    bool stuckAck=false, fatalAck=false, failClear=false, failSet=false;
    bool failW1C=false, badPost=false, freezeClock=false, noFence=false;
    bool staleWake=false, conflict=false, earlyResume=false;
} io;
struct IOMemoryMap {
    uintptr_t getVirtualAddress() {return io.noBase ? 0 : 123;}
    void release() {++io.unmap;}
} fakeMap;
#define OSSafeReleaseNULL(m) do { if (m) { (m)->release(); (m)=nullptr; } } while (0)
IOMemoryMap *mapMmio(uint64_t address,uint64_t length,bool writable=false) {
    assert(!writable && address==kGpuCcBase && length==kGpuCcBytes);
    ++io.map;
    return io.failMap ? nullptr : &fakeMap;
}
uint32_t mmioRead32(uintptr_t base,unsigned offset) {
    assert(base==123 && offset==0x9060);
    ++io.reads;
    if (io.badPost && io.reads==2) return UINT32_MAX;
    return io.gx;
}
int hfiCoreWrite32(uint32_t reg,uint32_t value) {
    ++io.writes;
    if (reg==REG_GMU_GMU2HOST_INTR_CLR) {
        assert(value==incoming);
        ++io.clearAck;
        io.order=io.order*10+3;
        if (io.failW1C) return 1;
        if (!io.stuckAck) regs[3]&=~incoming;
        return 0;
    }
    assert(reg==REG_GMU_HOST2GMU_INTR_SET);
    assert(gGpuGate && gGpuOobBlock==kGpuOobAway);
    if (value==outClear) {
        ++io.stops;
        io.order=io.order*10+1;
        if (io.loseGx) io.gx=down;
        if (io.staleWake) regs[3]|=incoming;
        if (io.conflict) { TbA750SubmitScope race; assert(!race.entered); }
        if (io.earlyResume) tb710fu_a750_sleep_resume();
        return io.failClear;
    }
    assert(value==outSet && !(regs[3]&incoming));
    ++io.starts;
    io.order=io.order*10+2;
    if (io.lostSet) io.gx=down;
    else io.gx=up;
    if (io.noFence) io.fence=1;
    return io.failSet;
}
bool specialRead(unsigned key,uint32_t &out) {
    if (key==REG_GMU_AO_AHB_FENCE_CTRL) {
        out=io.fence;
        return true;
    }
    if (key==REG_GMU_GMU2HOST_INTR_INFO && io.starts && ++io.turns==io.ackAt) {
        regs[3]|=incoming;
        if (io.fatalAck) regs[3]|=SHENG_GMU_CM3_FATAL_MASK;
    }
    return false;
}
namespace TbA1 {
inline uint64_t ticks() {return io.freezeClock ? 0 : (io.ticks+=48);}
"""

RUN = r"""
struct Snap {unsigned number, initial, busy, late, sealed, wake;};
static constexpr Snap baseline[]={FACTS};
using namespace TbA1;
void checkStatus(const char *key) {
    char buf[512];
    int n=tb710fu_a750_oob_status(buf,sizeof(buf));
    assert(n>0 && size_t(n)==strlen(buf));
    if (!strstr(buf,key)) {fprintf(stderr,"%s not in %s\n",key,buf); assert(false);}
}
void leg(unsigned serial) {
    reset(1);
    seq=serial;
    io={};
    sub=ret=5350;
    gGpuProxy.store({196608,196624,7,7,1,65793,65793,1});
    prep(seq);
}
bool arm() {return tb710fu_a750_oob_prepare(seq);}
bool active() {return tb710fu_a750_oob_ready(seq)==1;}
bool finish() {return tb710fu_a750_oob_finish(seq);}
bool unseal() {return tb710fu_a750_exp_release(seq);}

void realVotes() {
    checkStatus("a_seq=0 ");
    for (const auto &s:baseline) {
        reset(1); io={}; seq=s.number; sub=ret=s.initial; busyTicks=s.busy;
        gGpuProxy.store({196608,196624,7,7,1,65793,65793,1});
        prep(seq);
        assert(arm() && !arm() && !active() && !io.writes && !io.reads);
        // The last cycle has a measured masked closure. For the others
        // conservatively drain all measured late jobs before the seal.
        const auto jobs=s.sealed ? s.sealed-s.initial : s.late;
        present(jobs);
        io.loseGx=seq%2;
        io.earlyResume=true;
        io.ackAt=5;
        assert(seal() && advanced() && cx==7 && mx==7 && active());
        assert(gGpuSleepAck && !gGpuRelease);
        assert(io.stops==1 && !io.starts && !io.clearAck && io.reads==2);
        assert(!tb710fu_a750_oob_ready(seq+1) && !tb710fu_a750_oob_finish(seq+1));
        assert(!tb710fu_a750_exp_release(seq+1));
        assert(!seal() && active() && !io.starts);
        const auto before=polls;
        for (unsigned i=0;i<5;++i)
            assert(advanced() && active() && tb710fu_a750_sleep_ready());
        assert(before==polls && io.reads==2 && !io.starts && sends==1);
        assert(unseal() && !gGpuGate && !active() && !unseal());
        assert(io.order==123 && !gGpuOobBlock && !gGpuWakeFault);
        assert(io.stops==1 && io.starts==1 && io.clearAck==1 && !regs[3]);
        assert(e.gxBefore==up && e.gxFinal==up &&
               e.gxAfter==(io.loseGx ? down : up) && e.gxWake==e.gxAfter);
        present(s.late-jobs);
        assert(sub==s.wake && ret==s.wake && finish() && finish() && io.unmap==1);
        assert(!arm()); // one transaction per epoch
        resume();
        expect("phase=3 park=1 reason=0");
        expect("restore=1 fatal=0");
        expect("seal_fault=0");
        checkStatus("a_phase=6 a_err=0 a_undo=0 a_done=1");
        checkStatus("a_clear=1 a_set=1 a_ack=1 a_ack_clear=1 a_stale=0");
    }
}

void cancellation() {
    leg(5);
    assert(!tb710fu_a750_oob_prepare(0) && !tb710fu_a750_oob_prepare(seq+1));
    assert(arm() && finish() && !io.writes && !io.reads && io.unmap==1 && !arm());
    checkStatus("a_phase=7 ");
    resume();
    // A following PL388 tier 3 must not inherit A1.
    leg(6);
    assert(seal() && advanced() && !active() && unseal() && !io.writes && !io.map);
    resume();
    leg(7);
    assert(arm() && seal() && finish() && !gGpuGate && io.order==123);
    assert(!unseal() && finish() && io.unmap==1);
    resume();
    leg(8);
    assert(arm() && !tb710fu_a750_exp_seal(seq+1) && !gGpuGate);
    {TbA750SubmitScope writer; assert(writer.entered && !seal());}
    assert(!io.writes && finish()); resume();
    for (unsigned i=0;i<4;++i) {
        leg(10+i);
        io.failMap=i==0;
        io.noBase=i==1;
        if (i==2) gGraphicsLive=false;
        if (i==3) gReachedStage=6;
        assert(!arm() && !io.writes && !io.reads && !mapping && finish());
        if (i==1) assert(io.unmap==1);
        gGraphicsLive=true; gReachedStage=9;
        resume();
    }
    for (unsigned i=0;i<7;++i) {
        leg(20+i); assert(arm());
        if (i==0) io.gx=down;
        if (i==1) io.gx=UINT32_MAX;
        if (i==2) io.fence=1;
        if (i==3) {regs[3]=incoming; io.stuckAck=true;}
        if (i==4) regs[2]=SHENG_GMU_AO_FATAL_MASK;
        if (i==5) present(1,false);
        if (i==6) gSubmit.other=1;
        assert(!seal() && !gGpuGate && !io.stops && !io.starts && finish() && !active());
        regs[2]=regs[3]=0; ret=sub; gSubmit.other=0;
        resume();
    }
    for (unsigned i=0;i<3;++i) {
        leg(30+i); assert(arm());
        io.failClear=i==0;
        io.badPost=i==1;
        io.conflict=i==2;
        assert(!seal() && !active() && !gGpuGate && !gGpuOobBlock && !gGpuWakeFault);
        assert(io.order==123 && !unseal() && finish());
        resume();
    }
    leg(41); assert(arm()); regs[3]=incoming;
    assert(seal() && unseal() && finish() && io.order==3123 && e.stale==1);
    resume();
    leg(42); assert(arm()); io.staleWake=true;
    assert(seal() && unseal() && finish() && io.order==1323 && e.stale==1);
    resume();
    leg(43); assert(arm() && seal());
    {TbA750SubmitScope refused; assert(!refused.entered);}
    assert(!advanced() && !unseal() && !gGpuGate && io.order==123 && finish());
    resume();
    expect("seal_fault=1");
    char small[10];
    assert(!tb710fu_a750_oob_status(small,sizeof(small)) && !tb710fu_a750_oob_status(nullptr,512));
}

void lost(unsigned fault) {
    leg(51);
    assert(arm());
    io.loseGx=true;
    if (fault==10) {
        io.failClear=true;
        io.ackAt=0;
        assert(!seal() && tb710fu_a750_oob_ready(seq)<0);
    } else assert(seal() && active());
    switch(fault) {
        case 1: io.ackAt=0; break;
        case 2: io.lostSet=true; break;
        case 3: io.fatalAck=true; break;
        case 4: io.noFence=true; break;
        case 5: io.failSet=true; break;
        case 6: io.failW1C=true; break;
        case 7: io.stuckAck=true; regs[3]=incoming; break;
        case 8: io.freezeClock=true; io.ackAt=0; break;
        case 9: ++gGpuSleepEpoch; break;
        case 10: break;
        default: assert(false);
    }
    assert(!unseal() && !active() && !advanced());
    assert(tb710fu_a750_oob_ready(seq)==-1);
    const auto accesses=io.writes;
    assert(!unseal() && !finish() && !finish() && io.unmap==1);
    assert(io.starts<=1 && io.writes==accesses && gGpuGate && gGpuWakeFault);
    assert(!gGmuMmio.windows[ShengGmuGpu].bytes && gGpuOobBlock==kGpuOobLost);
    assert(e.polls<=4096 && e.elapsed<=kBudget+1024 && e.undo && e.phase==Isolated);
    const auto hold=gGpuSleepAck;
    tb710fu_a750_sleep_resume(); tb710fu_a750_sleep_prepare();
    TbA750SubmitScope refused;
    assert(!refused.entered && !arm() && !tb710fu_a750_sleep_ready());
    assert(gGpuSleepAck==hold && !gGpuRelease && io.writes==accesses);
    checkStatus("a_phase=8 ");
}
int main(int argc,char **argv) {
    if (argc==1) {realVotes(); cancellation();}
    else lost(argv[1][1] ? 10u : unsigned(argv[1][0]-'0'));
}
"""

def source():
    # Same worker, ring, submit guard and masked PM functions as PL388.
    body = gpu.harness()
    anchor = "int hfiCoreRead32(unsigned key, uint32_t &out) {"
    assert body.count(anchor)==1
    body = body.replace(anchor, "bool specialRead(unsigned, uint32_t &);\n" +
                        anchor + "\n    if (specialRead(key,out)) return 0;")
    facts = ",".join("{" + ",".join(map(str, row)) + "}" for row in FACTS)
    return (body + gpu.WORKER.split("int main()")[0] + old.CASE + FAKE +
            gpu.section("constexpr uint32_t kSet = 1u << 30, kClear",
                        'extern "C" void tb710fu_a750_sleep_prepare(void)') +
            RUN.replace("FACTS", facts))


class A1(unittest.TestCase):
    def test_host_oob(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "pl389-oob"
            args = [gpu.CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-I", str(gpu.GPU), "-x", "c++", "-", "-o", str(exe)]
            subprocess.run(args, input=source(), text=True, timeout=35, check=True)
            # Isolation is terminal. Launch each such case from a fresh boot.
            for arg in [""] + [str(i) for i in range(1,11)]:
                with self.subTest(fault=arg):
                    subprocess.run([str(exe)] + ([arg] if arg else []), timeout=8, check=True)

    def test_builder_symbols(self):
        text = old.BUILDER.read_text()
        for op in ("prepare", "finish", "ready", "status"):
            self.assertIn("'_tb710fu_a750_oob_"+op+"'", text)
        self.assertIn("GPB_CC_GX_CFG_GDSCR", gpu.SRC)
        self.assertIn("kGpuOobLost) break;", gpu.SRC)

    @unittest.skipUnless(os.environ.get("PL388_CAPTURE_ROOT"), "requires local PL388 captures")
    def test_original_receipts(self):
        root = Path(os.environ["PL388_CAPTURE_ROOT"]) / "PL388-收口实测-20270102"
        for row, case in zip(FACTS, ["default", "one", "two", "three"]):
            raw = json.loads((root/case/"after.json").read_text(encoding="utf8"))["data"]["item"]["raw"]
            f = dict(kv.split("=",1) for kv in raw["gpu_sleep_status"].split())
            self.assertEqual(tuple(map(int,(f["seq"],f["fence"].split(",")[0],f["busy"].split(",")[0],
                                            f["late"],f["sealed_fence"],f["wake_fence"].split(",")[1]))),row)
            self.assertEqual([f[k] for k in ("cx_addr","mx_addr","cx","mx","irq","st0","st1")],
                             ["196608","196624","7","7","1","65793","65793"])
            self.assertTrue(all(f[x]=="0,1,0,0" for x in ("pre","post","resume")))
            self.assertTrue(all(f[x]=="1" for x in ("park","restore","vote","level","bw","from")))
            self.assertEqual(f["fence"],f"{row[1]},{row[1]}")
            self.assertEqual(f["busy"],f"{row[2]},{row[2]}")
            self.assertEqual(f["wake_fence"],f"1,{row[-1]},{row[-1]}")
            if row[4]: self.assertEqual(int(f["sealed_jobs"]),row[4]-row[1])


if __name__ == "__main__":
    unittest.main()
