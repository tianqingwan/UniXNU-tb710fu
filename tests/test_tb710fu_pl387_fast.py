# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Fault injection against the DRV2 sampling implementation."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MAIN = r"""
#include <cstdint>
#include <cstring>
#include <cassert>
#include <initializer_list>
#include "Tb710fuFastPath.h"
using namespace TbFast;
int main() {
    unsigned reg[0x2000/4]{}, reads=0, commands=0;
    auto read=[&](unsigned off){
        assert(off%4==0 && off<sizeof(reg));
        ++reads;
        if(off>=Base+0x34) ++commands;
        return reg[off/4];
    };
    const unsigned mc=0x50010,sh=0x50014;
    auto run=[&](){return capture(read,mc,sh);};
    auto &cfg=reg[3], &idle=reg[(Base+0x28)/4], &mask=reg[(Base+0x2c)/4];
    assert(run().result==Layout && reads==1);
    reg[0]=Id;
    for (unsigned bad : {0x800c7104u,0x800c9104u,0x780c8104u,0x800c8105u}) {
        cfg=bad; reads=0; assert(run().result==Layout && reads==2);
    }
    cfg=0x800c8104;
    assert(run().result==Busy);
    idle=UINT32_MAX;
    assert(run().result==BadRead);
    idle=1;
    assert(run().result==Disabled);
    mask=4;
    assert(run().result==OtherSlots);
    mask=UINT32_MAX;
    assert(run().result==BadRead && !commands);
    mask=1;
    assert(run().result==BadCommand);
    const unsigned a=(Base+0x34)/4;
    reg[a]=0x10008;reg[a+1]=mc;
    reg[a+6]=0x10108;reg[a+7]=sh;
    reg[0x40/4]=UINT32_MAX;
    commands=0;
    auto f=run(); assert(f.result==Matched && f.hit==1 && commands==6);
    mask=2;assert(run().hit==2);
    mask=3;assert(run().hit==3);
    assert(capture(read,0,sh).result==UnknownName && capture(read,mc,mc).hit==0);
    reg[a+1]=sh;assert(run().result==UnknownName && !run().hit);
    reg[a+1]=0x50024;assert(run().result==UnknownName);
    reg[a+1]=0x50015;assert(run().result==BadCommand);
    reg[a+1]=mc;
    reg[a+2]=UINT32_MAX;assert(run().result==BadCommand);
    reg[a+2]=2;
    for(unsigned offset : {0u,0x38u,0x40u,Base+0x2c,Base+0x28,Base+0x3c}){
        unsigned pass=0;
        auto race=[&](unsigned off){auto v=read(off);return off==offset && ++pass==2?v^1:v;};
        auto r=capture(race,mc,sh);
        assert(r.result==Changing && !r.hit);
    }
}
"""

class Fast(unittest.TestCase):
    def test_drift_and_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/"fast"
            subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-no-pie", "-I", str(ROOT/"package"), "-x", "c++", "-",
                            "-o", str(exe)], input=MAIN, text=True, check=True)
            subprocess.run([exe], check=True, timeout=15)


# Run the real owner including the tracing header omitted by the older mock.
# Use full DRV2 offsets here rather than computing them with production constants.
class Stages(unittest.TestCase):
    def test_tcs7_read_only_at_four_points(self):
        import test_tb710fu_lpm377 as host
        prelude = '#include "Tb710fuRpmhTrace.h"\n' + host.PRELUDE
        prelude = prelude.replace('uint32_t readWord(', 'unsigned fastReads;\nuint32_t readWord(')
        prelude = prelude.replace('return reinterpret_cast<volatile uint32_t*>(base)[off/4];',
            r'''if(base==mem(rsc) && off>=0x1f60) {
            assert((off>=0x1f80 && off<=0x1f8c) || (off>=0x1f94 && off<=0x1f9c) ||
                   (off>=0x1fac && off<=0x1fb4));
            ++fastReads;
            }
            return reinterpret_cast<volatile uint32_t*>(base)[off/4];''')
        prelude = prelude.replace('if(base==mem(rsc) && badTcs',
            'assert(base!=mem(rsc) || off<0x1f60);\n if(base==mem(rsc) && badTcs')
        body = r"""
extern "C" {
void tb710fu_rpmh_catalog(const uint8_t *,size_t){}
uint32_t tb710fu_rpmh_fast_addr(unsigned i){assert(i<2);return i?0x5005c:0x50058;}
void tb710fu_rpmh_prepare(unsigned){}
void tb710fu_rpmh_complete(unsigned,unsigned,unsigned){}
void tb710fu_rpmh_capture(unsigned,const TbRpmhPlan *,uint32_t,unsigned){}
void tb710fu_a750_sleep_bind(unsigned){}
size_t tb710fu_a750_sleep_status(char*,size_t){return 0;}
}
int main(){
    init();
    const auto l=qcom_rsc_layout(0x30200);
    assert(0xd00+7*l.tcs_stride==0x1f60 && l.cmd_stride==24 &&
           l.wait_for_cmpl==0x20 && l.control==0x24 && l.status==0x28 &&
           l.cmd_enable==0x2c && l.cmd_msgid==0x34 && l.cmd_addr==0x38 && l.cmd_data==0x3c);
    rsc[0]=0x30200;rsc[3]=0x800c8104;
    rsc[0x1f88/4]=1;rsc[0x1f8c/4]=3;
    rsc[0x1f94/4]=0x10008;rsc[0x1f98/4]=0x50058;rsc[0x1f9c/4]=0x123;
    rsc[0x1fac/4]=0x10108;rsc[0x1fb0/4]=0x5005c;rsc[0x1fb4/4]=0x456;
    auto &last=FastPath::last;
    sysctl_req req{};
    assert(!control(300015));
    tb710fu_lpm_before_sleep();
    assert(!fastReads && last.seq==gCycle.seq);
    assert(FastPath::readFast(nullptr,nullptr,0,&req)==EBUSY);
    tb710fu_lpm_enter_masked();
    assert(tb710fu_lpm_entry_ok());
    assert(fastReads==40 && last.frames[0].w.lo==86 && last.frames[1].w.lo==UINT32_MAX);
    assert(!last.frames[2].result && !last.frames[3].result);
    rsc[0x1f9c/4]=0x789;
    ticks+=15*TbSleep::Rpmh::Hz;
    ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
    finish();
    assert(fastReads==80 && last.frames[2].w.lo==UINT32_MAX && last.frames[3].w.lo==86);
    for(unsigned i=0;i<4;++i){
        auto &f=last.frames[i];
        assert(f.result==TbFast::Matched && f.hit==3 && f.w.data[0]==(i<2?0x123u:0x789u) && f.w.data[1]==0x456u);
    }
    assert(!FastPath::readFast(nullptr,nullptr,0,&req) && fastReads==80);
    assert(strstr(req.text," mc4=50058 sh5=5005c ") && strstr(req.text," f3=10,3,30200,800c8104,"));
    // The observed PL387-MM GPU veto must never inherit this run's samples.
    gpu=false;assert(!control(300060));
    tb710fu_lpm_before_sleep();tb710fu_lpm_enter_masked();
    assert(gCycle.veto==LpmGpu && !gCycle.depth && seconds==2);
    finish();
    assert(last.seq==2 && !last.mc && !last.sh && fastReads==80);
    for(auto &f:last.frames)assert(f.result==TbFast::Nothing && !f.hit);
}
"""
        host.Lpm().run_mock(prelude, host.DRIVER.split("int main(){", 1)[0] + body)


if __name__ == "__main__":
    unittest.main()
