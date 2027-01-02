#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL388. Host replay of the A750 driver, late frames and the masked submission guard."""
import ast
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

_spec = importlib.util.spec_from_file_location(
    "pl387_gpu",Path(__file__).with_name("test_tb710fu_pl387_a750.py"))
gpu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gpu)

BUILDER = gpu.ROOT / "scripts/build-tb710fu-a750.py"
SUBMIT = os.environ.get("TB710FU_ADRENO740")
CASE = r"""
#include "Tb710fuA750Submit.h"
unsigned seq=100,cx,mx;
constexpr TbGpu::Proxy live{0x30000u,0x30010u,9,6,1,0x10101u,0x10101u,1};
void present(unsigned count,bool finish=true) {
    for (unsigned n=0;n<count;++n) {
        TbA750SubmitScope scope;
        assert(scope.entered);
        ++sub;
        tb710fu_a750_job_submitted();
        if (finish) ret=sub;
    }
}
bool advanced() {return tb710fu_a750_exp_ready(seq,&cx,&mx);}
bool seal() {return tb710fu_a750_exp_seal(seq);}
void release() {
    tb710fu_a750_exp_release(seq);
    tb710fu_a750_exp_release(seq);
    assert(!gGpuGate && !advanced());
}
void scenario() {
    reset(7); ++seq; sub=ret=5631; busyTicks=137255662;
    gGpuProxy.store(live);
    prep(seq);
    assert(tb710fu_a750_sleep_prepared() && sends==1 && !advanced());
}
"""

TIMELINE = r"""
int main() {
    for (unsigned exp=0;exp<=3;++exp) {
        scenario();
        // In flight at early WillSleep. Allow PM to finish, never allow
        // masked entry while a submit or a CP fence remains outstanding.
        present(1,false);
        assert(tb710fu_a750_sleep_prepared() && !tb710fu_a750_sleep_ready());
        ret=sub;
        // PL387-MM's 276 submitted/retired commands, followed by priority.
        for (unsigned ms=0;ms<10608;++ms) if (ms<275) present(1);
        assert(tb710fu_a750_sleep_prepared() && sub==5907 && sub==ret);
        const unsigned reads=polls, slept=quiet;
        assert(tb710fu_a750_sleep_ready());
        if (exp==3) {
            assert(seal() && advanced() && cx==9 && mx==6);
            assert(!seal() && !tb710fu_a750_exp_seal(seq+1));
            tb710fu_a750_exp_release(seq-1);
            assert(advanced() && !tb710fu_a750_exp_ready(seq-1,&cx,&mx));
            assert(!tb710fu_a750_exp_ready(seq,nullptr,&mx));
            assert(!tb710fu_a750_exp_ready(seq,&cx,&cx));
            assert(tb710fu_a750_sleep_ready());
            // Repeated inline returns before the final wake.
            for (unsigned retry=0;retry<3;++retry) assert(advanced());
            release();
        }
        assert(polls==reads && quiet==slept && sends==1 && !gGpuGate);
        resume();
        expect("phase=3 park=1 reason=0 late=276 restore=1 fatal=0");
        expect(exp==3 ? "seal=1 sealed_jobs=276 sealed_fence=5907 seal_fault=0" :
                        "seal=0 sealed_jobs=0 sealed_fence=0 seal_fault=0");
        assert(!tb710fu_a750_sleep_ready() && !seal());
    }
    scenario();
    assert(seal());
    release();
    present(3); // new frames after releasing restored clocks are allowed
    resume(); expect("late=3 "); expect("seal=1 sealed_jobs=0 sealed_fence=5631 seal_fault=0");
    scenario();
    assert(seal());
    { TbA750SubmitScope blocked; assert(!blocked.entered); }
    assert(!advanced() && !tb710fu_a750_sleep_ready());
    release();
    resume(); expect("seal_fault=1");
    scenario();
    { TbA750SubmitScope writer; assert(writer.entered); assert(!seal() && !tb710fu_a750_sleep_ready()); }
    assert(seal());
    ++sub; ++ret; // even matching numbers cannot advance under the seal
    assert(!advanced());
    release(); resume(); expect("seal_fault=1");
    scenario();
    assert(seal());
    ++gGpuJobs;
    assert(!advanced());
    release(); resume(); expect("seal_fault=1");
    scenario();
    assert(seal());
    { ResetGuard reset; assert(!advanced()); }
    assert(!advanced());
    release();
    scenario();
    assert(seal()); gSmmuGpuFault=1; assert(!advanced()); gSmmuGpuFault=0; release();
    scenario();
    assert(seal()); gCpRing.bad=true; assert(!advanced()); release();
    scenario();
    assert(seal());
    TbGpu::Park p{};
    assert(gGpuPark.read(p)); p.after.hfi=~0u; gGpuPark.store(p);
    assert(!advanced() && !tb710fu_a750_sleep_prepared()); release();
    scenario();
    assert(seal()); tb710fu_a750_sleep_bind(seq+1); assert(!advanced()); release();
    scenario();
    assert(!tb710fu_a750_exp_seal(0) && !tb710fu_a750_exp_seal(seq+1) && !gGpuGate);
    for (unsigned trial=0;trial<6;++trial) {
        gSubmit={}; sub=ret=122;
        if (trial==0) sub=123;
        if (trial==1) gSubmit.failed=true;
        if (trial==2) gSubmit.other=4;
        if (trial==3) sub=ret=0;
        if (trial==4) sub=ret=~0u;
        if (trial==5) gSubmit.readHook=[](){++gGpuJobs;};
        assert(!tb710fu_a750_sleep_ready() && !seal() && !gGpuGate);
    }
    scenario();
    gSubmit.readHook=[](){TbA750SubmitScope race;assert(!race.entered);};
    assert(!seal() && !gGpuGate);
    scenario();
    gSubmit.readHook=[](){gSubmit.readHook=nullptr;tb710fu_a750_sleep_bind(seq+1);};
    assert(!seal() && !gGpuGate);
    scenario();
    tb710fu_a750_sleep_resume(); assert(!seal() && !tb710fu_a750_sleep_prepared());
}
"""

PROXY = r"""
int main() {
    scenario();
    for (unsigned i=0;i<13;++i) {
        auto p=live;
        switch (i) {
        case 0: p.ok=0;break;
        case 1: p.cxAddr=0x30010;break;
        case 2: p.mxAddr=0x30080;break;
        case 3: p.mx=0;break;
        case 4: p.cx=0;break;
        case 5: p.mx=16;break;
        case 6: p.cx=~0u;break;
        case 7: p.irq=2;break;
        case 8: p.irq=~0u;break;
        case 9: p.st0=0x10000;break;
        case 10: p.st1=0x100;break;
        case 11: p.st0=~0u;break;
        case 12: p.st1=~0u;break;
        }
        gGpuProxy.store(p);
        cx=mx=100;
        assert(!tb710fu_a750_boot_rails(&cx,&mx) && cx==100 && mx==100);
        assert(!seal() && !gGpuGate && tb710fu_a750_sleep_ready());
    }
    gGpuProxy.store(live);
    assert(!tb710fu_a750_boot_rails(&cx,&cx) && !tb710fu_a750_boot_rails(nullptr,&mx));
    assert(tb710fu_a750_boot_rails(&cx,&mx) && cx==9 && mx==6);
    ++gGpuProxy.seq;
    assert(!tb710fu_a750_boot_rails(&cx,&mx) && !seal() && !gGpuGate);
}
"""


@unittest.skipUnless(shutil.which(gpu.CXX), "requires a host C++ compiler")
class A750Gate(unittest.TestCase):
    def build(self, tail):
        src = gpu.harness() + gpu.WORKER.split("int main()")[0] + CASE + tail
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "a750"
            args = [gpu.CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-I", str(gpu.GPU), "-x", "c++", "-", "-o", str(exe)]
            subprocess.run(args,input=src,text=True,timeout=35,check=True)
            subprocess.run([str(exe)],timeout=10,check=True)

    def test_late_and_masked_entry(self):
        self.build(TIMELINE)

    def test_dynamic_proxy_indices(self):
        self.build(PROXY)

    @unittest.skipUnless(SUBMIT, "set TB710FU_ADRENO740 to the pinned Adreno740 sources")
    def test_pinned_submit_compile_view(self):
        # Use the exact builder, preserving upstream files and mandatory
        # anchor checks. Compile the two new scopes with real driver code.
        spec = importlib.util.spec_from_file_location("builder", BUILDER)
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        main = next(n for n in ast.parse(BUILDER.read_text()).body
                    if isinstance(n,ast.FunctionDef) and n.name=="main")
        start,end = [i for i,n in enumerate(main.body) if isinstance(n,ast.Assign)
                     and isinstance(n.targets[0],ast.Name)
                     and n.targets[0].id in ("submit_source","gen_submit")]
        part = ast.Module(body=main.body[start:end+1],type_ignores=[])
        with tempfile.TemporaryDirectory() as d:
            ctx=dict(make_compile_view=builder.make_compile_view,adreno=Path(SUBMIT),out=Path(d))
            exec(compile(part,str(BUILDER),"exec"),ctx)
            view = ctx["gen_submit"].read_text()
        self.assertEqual(view.count('TbA750SubmitScope '),2)
        self.assertLess(view.index('TbA750SubmitScope tbSubmit;'),view.index('target->submitFramed('))
        self.assertLess(view.index('TbA750SubmitScope tbRecovery;'),view.index('restart(cookie,'))
        submit=view[view.index("    const bool is_ws=next_is_ws_;"):view.index("    if(!vm)vm=vm_;",view.index("TbA750SubmitScope tbSubmit;"))]
        recovery=view[view.index("    if(!restart)return kIOReturnUnsupported;"):view.index("    /* The newest fence of either ring",view.index("TbA750SubmitScope tbRecovery;"))]
        self.build("""
enum { kIOReturnBadArgument=1, kIOReturnBusy=2, kIOReturnUnsupported=3 };
int submit(unsigned *fence) {
    bool next_is_ws_=true;
""" + submit + """
    assert(is_ws);
    assert(!tb710fu_a750_sleep_ready());
    return 0;
}
int recover(bool restart) {
""" + recovery + """
    assert(!tb710fu_a750_sleep_ready());
    return 0;
}
int main() {
    scenario(); unsigned value=42;
    assert(!submit(&value) && !recover(true) && !gGpuGate);
    assert(seal());
    value=42;
    assert(submit(&value)==kIOReturnBusy && !value && recover(true)==kIOReturnBusy);
    release();
    assert(!recover(true) && !submit(&value) && !gGpuGate);
}
""")


if __name__=="__main__":
    unittest.main()
