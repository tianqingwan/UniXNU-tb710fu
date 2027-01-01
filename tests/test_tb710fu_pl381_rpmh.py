"""PL381 production RPMh ledger, including the three sysctl wire formats.

Use real command layout, C API and formatter with synthetic SM8650 registers.
The fixture doesn't perform hardware access or simulate a physical collapse.
"""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

PKG = Path(__file__).resolve().parents[1] / "package"

PRELUDE = r"""
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cerrno>
#include <cstdlib>
#include <string>
#include <thread>
#include "Tb710fuRpmhLedger.h"
struct sysctl_oid {};
struct sysctl_req { void *newptr; std::string out; };
bool failAlloc=false;
void *IOMallocData(size_t n){ return failAlloc ? nullptr : malloc(n); }
void IOFreeData(void *p,size_t){ free(p); }
int SYSCTL_OUT(sysctl_req *r, const char *b, size_t n) {
    assert(n && n<=16384 && n==strlen(b)+1); r->out=b; return 0;
}
#define SYSCTL_PROC(prefix,oid,name,flags,ptr,arg,reader,kind,help) \
static int name(sysctl_req &req){return reader(nullptr,ptr,arg,&req);}
"""

CASES = r"""
static void groups() {
    Catalog db={};
    Ledger l={};
    // 17 BCMs, VCD 5 appears on both sides of a TCS boundary.
    TbRpmhPlan plan[17]={};
    for (unsigned i=0; i<17; ++i) {
        plan[i]={0x50000u+i*4u,0x40000000u,0x60000001u};
        db.resources[i].addr=plan[i].addr; db.resources[i].vcd=i<14 ? 1 : 5;
    }
    db.count=17;
    l.prepare(42);
    l.capture(41,plan,0,17);
    l.capture(42,plan,1u<<17,17);
    assert(l.phaseMiss==2 && !l.armed);
    l.capture(42,plan,1u<<16,17);
    Check c={}; c.inspect(l,&db);
    assert(c.groups==2 && c.largest==14 && c.packedSets==2 && c.split==0x1c000u);
    assert(!c.noncontiguous && c.active==1 && !c.unknown && !c.tooBig);
    assert(c.commitSleep==0xdfffu && c.commitWake==c.commitSleep);
    db.resources[15].vcd=2;
    Check gaps={}; gaps.inspect(l,&db); assert(gaps.noncontiguous==0x14000u);
    for(auto &r: db.resources) r.vcd=5;
    Check large={}; large.inspect(l,&db); assert(large.tooBig==1);
    Check noDb={}; noDb.inspect(l,nullptr); assert(noDb.unknown==0x1ffffu);
    l.finish(42,0,0); l.prepare(43);
    assert(!l.armed && !l.planCount && !l.known);
    l.finish(43,13,0); assert(l.veto==13 && !l.armed);
    // 32 is a valid count. Avoid a 32-bit shift by 32.
    TbRpmhPlan full[32]={};
    l.prepare(44); l.capture(44,full,~0u,32);
    Check f={}; f.inspect(l,nullptr); assert(f.active==32);
}

static void bootAndDatabase(){
    sysctl_req out={};
    assert(!tb710fu_rpmh_boot(out) && out.out.find("sample=0")!=std::string::npos);
    const unsigned drv=3<<16;
    const auto ly=qcom_rsc_layout(drv);
    uint32_t memory[16384]={}; memory[0]=drv;
    for (unsigned t=0;t<7;++t) memory[(0xd00+t*ly.tcs_stride+ly.status)/4]=1;
    memory[(0xd00+ly.cmd_enable)/4]=2;
    for (unsigned i=0; i<2; ++i) {
        const auto b=0xd00+ly.cmd_stride*i;
        memory[(b+ly.cmd_msgid)/4]=0x10108;
        memory[(b+ly.cmd_addr)/4]=0x50000;
        memory[(b+ly.cmd_data)/4]=0x60004001u+i;
    }
    First torn={}; unsigned reads=0;
    torn.sample(TbRpmhUsb,[&](unsigned off){
        assert(!(off&3u) && off<sizeof(memory));
        if (off==0xd00+ly.cmd_data && ++reads==2) return 7u;
        return memory[off/4];
    });
    assert(torn.unstable==1 && torn.count==1);
    tb710fu_rpmh_first(TbRpmhCpu,uintptr_t(memory));
    memory[0]=~0u; tb710fu_rpmh_first(TbRpmhUsb,uintptr_t(memory));
    assert(initial.count==2 && initial.source==TbRpmhCpu);
    assert(initial.slots[0].enabled==0 && initial.slots[1].enabled==1);
    uint8_t b[200]={};
    auto put=[&](unsigned at,uint32_t value){memcpy(b+at,&value,4);};
    put(4,QCOM_CMD_DB_MAGIC); put(8,5); put(12,24|(1<<16));
    memcpy(b+144,"MC0",3); put(160,0x50000); put(164,8);
    put(168,4000); put(172,8|(3<<16));
    Catalog shortAux={};
    assert(shortAux.read(b,175) && shortAux.corrupt && shortAux.resources[0].vcd==Unknown);
    tb710fu_rpmh_catalog(b,40); assert(catalogState==0);
    tb710fu_rpmh_catalog(b,sizeof(b));
    assert(catalogState==2 && catalog.count==1 && catalog.resources[0].vcd==3);
    assert(!tb710fu_rpmh_boot(out));
    assert(out.out.find("s0=0:0:0:MC0:50000:60004001")!=std::string::npos);
    assert(out.out.find("s1=0:1:1:MC0:50000:60004002")!=std::string::npos);
}
static void entries() {
    sysctl_req out={};
    assert(!tb710fu_rpmh_extra(out) && !tb710fu_rpmh_db(out));
    assert(tb710fu_rpmh_trace(out)==0);
    out.newptr=&out; assert(tb710fu_rpmh_votes(out)==EPERM); out.newptr=nullptr;
    failAlloc=true; assert(tb710fu_rpmh_boot(out)==ENOMEM); failAlloc=false;
    {
        Access held;
        tb710fu_rpmh_prepare(1);
        assert(tb710fu_rpmh_trace(out)==EBUSY);
    }
    assert(missed==1 && !book.seq);
    const uint32_t addr=0x50000, high=0x60000004, low=0x40000000, usb=0x60000001;
    auto record=[&](unsigned source, uint32_t val, unsigned receipt) {
        const unsigned id=tb710fu_rpmh_begin(source,&addr,&val,1);
        assert(id); tb710fu_rpmh_end(id,receipt);
    };
    record(TbRpmhCpu,high,TbRpmhIrqIdle);
    record(TbRpmhUsb,usb,TbRpmhDelay);
    record(TbRpmhPark,low,TbRpmhIrqIdle);
    tb710fu_rpmh_prepare(12);
    struct Vote {uint32_t addr,sleepVal,wakeVal;} v[]={{addr,low,high}};
    tb710fu_rpmh_armed(12,v,&high,1,1);
    record(TbRpmhResume,high,TbRpmhTimeout);
    tb710fu_rpmh_complete(12,0,4);
    record(TbRpmhResume,high,TbRpmhIrqIdle);
    assert(book.rows==4 && book.live[3].suspect==1 && book.post[3].receipt==TbRpmhTimeout);
    assert(book.preRows==3 && book.postRows==4);
    assert(!tb710fu_rpmh_trace(out));
    auto has=[&](const char *s){assert(out.out.find(s)!=std::string::npos);};
    has("seq=12 "); has("armed=1 complete=1 veto=0 undo=4"); has("shared_mask=1");
    has("normal_delta=1 weak_mask=1");
    has("p0=MC0:50000:3:4000:8:40000000:60000004:active");
    assert(!tb710fu_rpmh_votes(out));
    has("usb:MC0:50000:0:1:0:0:2/60000001/delay");
    has("restore:MC0:50000:0:2:1:4:-:4/60000004/timeout:5/60000004/irq_idle");
    const auto old=tb710fu_rpmh_begin(TbRpmhHandoff,&addr,&low,1);
    record(TbRpmhHandoff,high,TbRpmhIrqBit);
    tb710fu_rpmh_end(old,TbRpmhTimeout);
    assert(book.overlap==1 && book.orphan==1 && book.live[4].value==high);
    for (unsigned i=0; i<80; ++i){
        unsigned a=i*4+0x40000;
        unsigned ticket=tb710fu_rpmh_begin(TbRpmhWcn,&a,&high,1);
        tb710fu_rpmh_end(ticket,TbRpmhDelay);
    }
    assert(book.rows==MaxRows && book.overflow && !tb710fu_rpmh_votes(out));
    auto writer=[&](){
        for (unsigned n=0;n<10000;++n) {
            auto id=tb710fu_rpmh_begin(TbRpmhUsb,&addr,&usb,1);
            tb710fu_rpmh_end(id,TbRpmhDelay);
        }
    };
    std::thread task(writer);
    for (int i=0; i<100;++i) {
        const int rc=tb710fu_rpmh_votes(out);
        assert(rc==0 || rc==EBUSY);
    }
    task.join(); assert(!busy);
}
int main(){groups();bootAndDatabase();entries();}
"""


class RpmhLedger(unittest.TestCase):
    def test_ledger(self):
        xnu = (PKG/"Tb710fuRpmhXnu.cpp").read_text()
        xnu = xnu[xnu.index("// Separate one-shot buffers."):]
        with tempfile.TemporaryDirectory() as name:
            src = Path(name)/"test.cpp"
            exe = Path(name)/"test"
            src.write_text(PRELUDE+xnu+CASES)
            flags = ["-O2","-Wall","-Wextra","-Werror","-pthread"]
            if os.getenv("LPM_SANITIZE"):
                flags += ["-fsanitize=address,undefined","-fno-sanitize-recover=all","-no-pie"]
            obj = Path(name)/"rpmh.o"
            subprocess.run([*shlex.split(os.getenv("CC", "cc")), "-std=c11", *flags,
                            "-c", str(PKG/"Tb710fuA750/QcomRpmh.c"), "-o", str(obj)], check=True)
            subprocess.run([*shlex.split(os.getenv("CXX", "c++")), "-std=c++17", *flags,
                            "-I", str(PKG), str(src), str(obj), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=15)


if __name__ == "__main__":
    unittest.main()
