"""Exercise the real PL387 sysctls and both wire decoders without device access."""
import copy
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tb710fu_pl387_rpmh as audit
from test_tb710fu_pl381_rpmh import PKG, PRELUDE

MAIN = r"""
static void send(unsigned src, unsigned addr, unsigned value, unsigned proof) {
    const auto id=tb710fu_rpmh_begin(src,&addr,&value,1);
    assert(id);
    tb710fu_rpmh_end(id,proof);
}
static void snapshot(){
    sysctl_req out={};
    for (auto proc : {tb710fu_rpmh_trace,tb710fu_rpmh_votes,tb710fu_rpmh_boot,
                      tb710fu_rpmh_extra,tb710fu_rpmh_db}) {
        assert(!proc(out)); puts(out.out.c_str());
    }
}
int main(){
    uint8_t buf[1024]={};
    auto put=[&](unsigned off,unsigned val){memcpy(buf+off,&val,4);};
    auto row=[&](unsigned n, const char *key, unsigned addr) {
        const unsigned pos=144+n*24;
        memset(buf+pos,0,24);
        memcpy(buf+pos,key,strlen(key)); put(pos+16,addr);
        put(pos+20,8u | (n*8u<<16)); put(600+n*8u,4700000);
        put(604+n*8u,16u | (n<<16));
    };
    put(4,QCOM_CMD_DB_MAGIC);
    put(8,5); put(12,456|(3<<16));
    put(24,3|(3*24<<16)); put(28,2<<16);
    put(40,4|(5*24<<16)); put(44,2<<16);
    row(0,"MC4",0x50020); row(1,"SH5",0x50028); row(2,"MC0",0x50000);
    row(3,"cx.lvl",0x30000); row(4,"mx.lvl",0x30010);
    row(5,"ldob15",0x40a00); row(6,"alias",0x40a00);
    // The key can fill the whole eight-byte field. Byte 8 is priority.
    put(56,3|(7*24<<16)); put(60,1<<16);
    row(7,"mmcx.lvl",0x30080); put(144+7*24+8,0xabcd1234);
    Catalog exact={}; assert(exact.read(buf,sizeof(buf)));
    assert(exact.target[6].state==Unique && exact.target[6].hits==1);
    put(60,2<<16); row(8,"mmcx.lvl",0x30090);
    Catalog repeated={}; assert(repeated.read(buf,sizeof(buf)));
    assert(repeated.target[6].state==BadName && repeated.target[6].hits==2);
    put(60,1<<16); row(7,"mmcx.lvX",0x30080);
    Catalog other={}; assert(other.read(buf,sizeof(buf)));
    assert(other.target[6].state==Missing && !other.target[6].hits);
    row(7,"mmcx.lvl",0x30080); put(144+7*24+8,0xabcd1234);
    assert(!tb710fu_rpmh_fast_addr(0));
    auto bad=[&](unsigned off,unsigned val){
        uint32_t saved;memcpy(&saved,buf+off,4);
        put(off,val); Catalog sample={};assert(sample.read(buf,sizeof(buf)));
        assert(!sample.fast(0));
        put(off,saved);
    };
    bad(160,0x40000);bad(160,0x50001);bad(164,7);bad(164,0xffff0008u);
    bad(600,0);bad(604,0);bad(604,0xff0010);bad(184,0x50020);
    row(1,"MC4",0x50028); Catalog dup={};assert(dup.read(buf,sizeof(buf)) && !dup.fast(0));
    row(1,"SH5",0x50028);
    tb710fu_rpmh_catalog(buf,sizeof(buf));
    assert(tb710fu_rpmh_fast_addr(0)==0x50020 && tb710fu_rpmh_fast_addr(1)==0x50028);
    assert(!tb710fu_rpmh_fast_addr(2) && !catalog.find(0x40a00));
    uint32_t regs[16384]={};regs[0]=0x30200;
    tb710fu_rpmh_first(TbRpmhGpu,uintptr_t(regs));
    const uint32_t rails[]={0x30000,0x30010}, levels[]={7,7};
    const unsigned id=tb710fu_rpmh_begin(TbRpmhGpu,rails,levels,2);
    tb710fu_rpmh_end(id,TbRpmhIrqCmd);
    send(TbRpmhCpu,0x50000,0x60000001,TbRpmhIrqIdle);
    send(TbRpmhIrisBoot,0x30030,2,TbRpmhIrqIdleCmd);
    send(TbRpmhIris,0x30030,5,TbRpmhIrqIdleCmd);
    send(TbRpmhCamera,0x30010,4,TbRpmhIrqIdle);
    snapshot();
    send(TbRpmhPark,0x50000,0x40000000,TbRpmhIrqIdle);
    tb710fu_rpmh_prepare(1);
    TbRpmhPlan p={0x50000,0x40000000,0x63fd4ff5};
    tb710fu_rpmh_capture(1,&p,0,1);
    send(TbRpmhResume,0x50000,0x60000001,TbRpmhIrqIdle);
    tb710fu_rpmh_complete(1,0,0);
    send(TbRpmhCamera,0x30010,5,TbRpmhIrqIdle);
    snapshot();
    send(TbRpmhCamera,0x30010,6,TbRpmhTimeout);
    assert(extra.live[4].checkedValue==5 && extra.live[4].value==6 && extra.live[4].suspect==1);
    snapshot();
    assert(book.rows==3 && extra.rows==5);
    // Both ledgers must fit, including long values and all six frozen fields.
    for (unsigned i=0;i<MaxRows;++i) {
        if (book.rows<MaxRows) send(TbRpmhUsb,0x40500+4*i,1,TbRpmhDelay);
        if (extra.rows<MaxRows) send(TbRpmhCamera,0x40500+4*i,1,TbRpmhIrqIdle);
    }
    assert(book.rows==MaxRows && extra.rows==MaxRows && !extra.overflow && !book.overflow);
    for(auto &c:extra.live) c={TbRpmhIrisBoot,0x50000,~0u,~0u,TbRpmhIrqIdleCmd,~0u,~0u,~0u,
                              ~0u,~0u};
    tb710fu_rpmh_prepare(2); tb710fu_rpmh_complete(2,0,0);
    sysctl_req out={};
    assert(!tb710fu_rpmh_extra(out) && out.out.size()<16384 && out.out.find("v63=")!=std::string::npos);
    out.newptr=&out;
    assert(tb710fu_rpmh_db(out)==EPERM && tb710fu_rpmh_extra(out)==EPERM);
    send(TbRpmhCamera,0x40ff0,1,TbRpmhIrqIdle);
    assert(extra.overflow && !book.overflow);
}
"""


def build(code, flags=()):
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder)/"run.cpp"
        exe = Path(folder)/"run"
        obj = Path(folder)/"qcom.o"
        src.write_text(code)
        options = ["-O2", "-Wall", "-Wextra", "-Werror", "-pthread"]
        if os.getenv("LPM_SANITIZE"):
            options += ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie"]
        subprocess.run([*shlex.split(os.getenv("CC", "cc")), "-std=c11", *options, "-c",
                        str(PKG/"Tb710fuA750/QcomRpmh.c"), "-o", str(obj)], check=True)
        subprocess.run([*shlex.split(os.getenv("CXX", "c++")), "-std=c++17", *options, *flags,
                        "-I", str(PKG), str(src), str(obj), "-o", str(exe)], check=True)
        return subprocess.check_output([str(exe)], text=True, timeout=15).splitlines()


class Rpmh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prod = (PKG/"Tb710fuRpmhXnu.cpp").read_text().split("// Separate one-shot buffers.", 1)[1]
        lines = build(PRELUDE + "// Separate one-shot buffers." + prod + MAIN)
        keys = ("rpmh_trace", "rpmh_votes", "rpmh_boot", "rpmh_extra", "rpmh_db")
        cls.before, cls.after, cls.failed = [dict(zip(keys, lines[i:i+5]),
            lpm_journal="veto=0 undo=0") for i in (0, 5, 10)]

    def test_mixed(self):
        r = audit.compare(self.before, self.after, 1)
        self.assertEqual(r["status"], "observed")
        self.assertEqual(r["catalog"]["targets"]["MC4"]["address"], 0x50020)
        self.assertEqual(r["catalog"]["targets"]["ldob15"]["status"], "alias")
        self.assertIsNone(r["catalog"]["targets"]["ldob15"]["address"])
        self.assertEqual(r["records"][1]["sources_at_pre"], ["gpu", "camera"])
        self.assertTrue(r["records"][0]["historical_at_pre"])
        self.assertNotIn("camera", self.after["rpmh_votes"])
        self.assertIn("source=gpu", self.after["rpmh_boot"])
        self.assertIsNone(r["confirmed_blocker"])

    def test_full_width_name(self):
        db = audit.directory(audit.fields(self.before, "rpmh_db"))
        self.assertEqual(db["targets"]["mmcx.lvl"]["address"], 0x30080)

    def test_failure(self):
        r = audit.compare(self.before, self.failed, 1)
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(r["records"][-1]["live"]["receipt"], "timeout")
        self.assertEqual(r["records"][-1]["live_checked"]["word"], 5)
        self.assertEqual(r["records"][-1]["post"]["word"], 4)

    def test_guards(self):
        for key, old, new in (("extra", "seq=1", "seq=0"), ("extra", "dropped=0", "dropped=1"),
                              ("extra", "rows=5", "rows=4"), ("extra", "v1=", "v0="),
                              ("extra", "1/7/irq_cmd", "1/6/irq_cmd"),
                              ("extra", "1/7/irq_cmd", "1/7/irq_idle"),
                              ("extra", "1/7/irq_cmd", "9/7/irq_cmd"),
                              ("db", "MC4:ok:50020", "MC4:ok:50028"),
                              ("db", "SH5:ok", "MC4:ok"), ("db", "bounds=0", "bounds=1")):
            b = copy.deepcopy(self.after)
            k = "rpmh_" + key
            self.assertIn(old, b[k])
            b[k] = b[k].replace(old, new, 1)
            with self.subTest(old=old), self.assertRaises(ValueError):
                audit.compare(self.before, b, 1)

    def test_missing(self):
        self.assertEqual(audit.audit("/unrecorded/pl387")["status"], "incomplete")
        with patch.object(audit.evidence, "load", side_effect=ValueError("checksum")):
            self.assertEqual(audit.audit(".")["reason"], "checksum")


WRITERS = r"""
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cerrno>
#include <cstring>
#include "Tb710fuRpmhTrace.h"
#include "Tb710fuA750/QcomRpmh.h"
static constexpr unsigned kTcsOffset=0xd00,kRscTcs=kTcsOffset,kTcs=2,kOwnedTcs=2,
    kIrqBit=4,kRails=2,kCmdResponseComplete=0x10100,kActiveMode=1<<16,kRscBase=1;
static const auto layout0=qcom_rsc_layout(0x30200);
static const unsigned own0=kRscTcs+2*672;
static unsigned regs[16384],source,receipt,sent,mode,triggered;
static uintptr_t base=uintptr_t(regs);
void tb710fu_rpmh_first(unsigned, uintptr_t p) { assert(p==base); }
unsigned tb710fu_rpmh_begin(unsigned src,const uint32_t *a,const uint32_t *v,unsigned n) {
    assert(n>0 && n<=4 && *a && *v); source=src; return ++sent;
}
void tb710fu_rpmh_end(unsigned id,unsigned proof) {assert(id==sent); receipt=proof;}
using IOLock=int;
IOLock *tb710fu_rpmh_tcs2_lock(){static IOLock lock;return &lock;}
void IOLockLock(IOLock*){}
void IOLockUnlock(IOLock*){}
void IODelay(int){}
uint32_t tb710fu_rpmh_irq_update(uintptr_t,unsigned,unsigned){return 0;}
uint32_t read(uintptr_t b,unsigned off){return regs[(b-base+off)/4];}
void write(uintptr_t b,unsigned off, uint32_t val){
    unsigned pos=b-base+off;
    regs[pos/4]=val;
    if(pos==own0+layout0.control && val&(1u<<24)){
        ++triggered;
        regs[(kRscTcs+layout0.irq_status)/4]=mode==1 ? 0 : mode==2 ? ~0u : 4;
        for(unsigned i=0;i<4;++i)
            regs[(own0+0x40+layout0.cmd_stride*i)/4]=mode==3 ? 0 : mode==4 ? ~0u : kCmdResponseComplete;
    }
}
struct Window { unsigned char *va; };
struct Device { Window rsc; bool voted; } gCam,v;
bool mapWindow(Window& w,unsigned,unsigned){w.va=(unsigned char*)regs;return true;}
uint32_t rd(const Window&,unsigned off){return read(base,off);}
void wr(const Window&,unsigned off,uint32_t val){write(base,off,val);}
void start(unsigned kind){
    memset(regs,0,sizeof(regs)); regs[0]=0x30200;regs[(own0+layout0.status)/4]=kind==5 ? 0:1;
    source=receipt=sent=triggered=0; mode=kind;
    v.rsc.va=(unsigned char*)regs;v.voted=false;
}
"""
WRITER_CASES = r"""
int main(){
    unsigned addrs[4]={0x30000,0x30010,0x30020,0x50000},values[4]={1,2,3,4};
    for(unsigned i=0;i<6;++i){
        start(i);
        int cb=issueVote(base,addrs,values);
        if (i==5) {assert(!sent && !triggered && cb==EBUSY);}
        else {
            assert(sent==1 && triggered==1 && source==TbRpmhIrisBoot);
            assert(receipt==(i==1 ? TbRpmhTimeout : i==2 || i==4 ? TbRpmhInvalidIrq :
                              i==3 ? TbRpmhCleanup : TbRpmhIrqIdleCmd));
        }
        start(i);
        bool active=testIris();
        if (i==5) assert(!sent && !triggered && !active);
        else {
            assert(sent==1 && triggered==1 && source==TbRpmhIris);
            assert(receipt==(i==1 ? TbRpmhTimeout : i==2 || i==4 ? TbRpmhInvalidIrq :
                              i==3 ? TbRpmhCleanup : TbRpmhIrqIdleCmd));
            // Observability must not change the existing return decision.
            assert(active==(i!=1 && i!=3));
        }
        start(i);
        bool result=rpmhSend(4,addrs,values);
        if (i==5) assert(!sent && !triggered && !result);
        else {
            assert(sent==1 && triggered==1 && source==TbRpmhCamera && result==(i!=1));
            assert(receipt==(i==1 ? TbRpmhTimeout : i==2 ? TbRpmhInvalidIrq : TbRpmhIrqIdle));
        }
    }
}
"""


class Writers(unittest.TestCase):
    def test_actual_driver_requests(self):
        def between(path, start, end):
            text = (PKG/path).read_text()
            i = text.index(start)
            return text[i:text.index(end, i)]
        cam = between("Tb710fuCamera/Tb710fuCamera.cpp", "static bool rpmhSend(", "static bool loadCmdDb(")
        boot = between("Tb710fuIris/Tb710fuIrisPower.cpp", "int issueVote(", "struct IrisClockWindows")
        vid = between("Tb710fuIris/Tb710fuIrisVideo.cpp", "const auto layout = qcom_rsc_layout(rd(v.rsc, 0));",
                      "int powerOnController(")
        prologue = """bool testIris() {
            QcomRpmhResource rail[3]={};
            rail[0].address=0x30000;rail[1].address=0x30010;rail[2].address=0x50000;
            uint32_t values[3]={1,2,3};
        """
        build(WRITERS + cam + boot + prologue + vid + WRITER_CASES, ("-Wno-address",))


if __name__ == "__main__":
    unittest.main()
