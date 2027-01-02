# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL388 local vote replay. No device IO.

The fixture preserves all five RPMh nodes, GPU receipt and relevant cycle /
journal fields from the three PL388-开盖四轮-20270102 after.json records.
Common tokens are stored once. PL388_CAPTURE_ROOT can point to that archive
to check them against the original captures. Only default and baseline
armed DDR, both with zero ACTIVE enables. "one" stopped at Cable, with no
ACTIVE observation. No experiment reached the TCS on hardware.

For the counterfactuals, hold the Prepare ledgers constant through entry.
Ticket positions prove this for the two DDR arms, not for "one". Recreate
the 16 exported CMD-DB records at synthetic indices, keeping the reported
bounds, aliases and counts. Do not extrapolate to other keys. Model an idle
ADSP, parked UFS, detached cable, reserved camera and completed CP work by
the seal (wake fences alone do not establish its timing). Disabled boot
payloads are stale examples only. All nonzero ACTIVE masks are injected.
"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tb710fu_pl386_rpmh as readback
import tb710fu_pl387_rpmh as rpmh

LPM = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_lpm377.py")))
GPU = runpy.run_path(str(Path(__file__).with_name("test_tb710fu_pl378_a750.py")))
FIX = json.loads(Path(__file__).with_name("tb710fu_pl388_realvotes.json").read_bytes())
HASHES = {
    "default": "416101440ef429a2bc2f714313236006b5b981c3f63a23ce89acfc33f11b5ef0",
    "baseline": "dfbcf6c402646bcdb3b1c213ff55ecd7f078c2beade2d3a99815a385c37fdfa1",
    "one": "a100a03d19a8e2faf1a65ad57f50440e659f054a04598b85d0dcb1b4a4639074",
}


def raw(name):
    return {k: " ".join([*FIX["common"].get(k, []), v]) for k, v in FIX[name].items()}


def words(*values):
    return "{" + ",".join(hex(v) + "u" for v in values) + "}"


def ledger_rows(label, rows):
    # Never replace a missing pre cell with a later point. Issued is an
    # endpoint counter, not consulted by snapshot. All suspect counts are 0.
    for r in rows.values():
        p = r["pre"]
        if not p:
            continue
        good = r.get("pre_checked") or {}
        cell = words(r["addr"], p["ticket"], p["word"])
        yield (f'append({label},"{r["source"]}","{p["receipt"]}",{cell},'
               f'{r["issued"]},{r["suspect"]},{r["last"]},'
               f'{good.get("ticket", 0)},{good.get("word", 0)}u);')


def setup(seq, base, extra, db, gpu, observed, prefix):
    # Only emit values validated by the shared wire decoders.
    st = db["stats"]
    yield "{"
    yield "catalog={};book={};extra={};"
    for attr, key in zip(("count", "corrupt", "wrongType", "alignment", "badAux", "overflow", "bounds"),
                         ("db", "corrupt", "type", "alignment", "aux", "db_overflow", "bounds")):
        yield f'catalog.{attr}={st[key]};'
    for i, (name, item) in enumerate(db["targets"].items()):
        state = {"ok": "Unique", "alias": "Alias"}[item["status"]]
        yield f'catalog.target[{i}]={{{item["hits"]},{i+1},{item["address_matches"]},{state}}};'
        vcd = item["vcd"] if item["vcd"] is not None else 256
        yield (f'catalog.resources[{i}]={{{item["candidate"]},{item["unit"]},'
               f'{item["width"]},{vcd},"{name}"}};')
    yield "catalogState=2;"
    yield from ledger_rows("book", base["rows"])
    yield from ledger_rows("extra", extra["rows"])
    yield f'book.serial=extra.serial={base["pre"]};'
    yield f'tb710fu_rpmh_prepare({seq});'
    yield "gDdrTable.clear();"
    for i, p in enumerate(prefix):
        yield f'assert(gDdrTable.add({p["addr"]},{p["sleep"]},{p["wake"]})=={i});'
    boot = base["boot"]
    yield f'gRscLayout=qcom_rsc_layout({boot["drv"]});'
    yield "memset(rsc,0,sizeof(rsc));"
    for i, t in enumerate(boot["controls"]):
        yield f'setControl({i},{t["enable"]},{t["wait"]},{t["status"]});'
    for s in boot["slots"]:
        yield f'setPayload({s["set"]},{s["slot"]},{s["addr"]},{s["word"]}u);'
    yield "reset();gGpuSealReleased=0;"
    yield f'gGpuSleepEpoch={int(gpu["epoch"])}*kSleepStep;gGpuSleepAck=gGpuSleepEpoch+kSleepReady;'
    proxy = words(*(int(gpu[k]) for k in "cx_addr mx_addr cx mx irq st0 st1 proxy".split()))
    yield f'gGpuProxy.store({proxy});'
    yield "TbGpu::Park park{};park.epoch=gGpuSleepEpoch;"
    keys = "reason tries from level bw vote rc reply hdr us".split()
    for key, attr in zip(keys, "reason attempts startLevel level bw voted status reply header elapsedUs".split()):
        yield f'park.{attr}={int(gpu[key])}u;'
    for key, attrs in (("fence", ("sub", "ret")), ("busy", ("busy0", "busy1"))):
        for attr, v in zip(attrs, gpu[key].split(",")):
            yield f'park.{attr}={int(v)}u;'
    for key, attr in (("pre", "before"), ("post", "after")):
        yield f'park.{attr}={words(*map(int, gpu[key].split(",")))};'
    _, sub, ret = map(int, gpu["wake_fence"].split(","))
    yield f'gGpuPark.store(park);gGpuJobs={int(gpu["late"])};sub={sub};ret={ret};'
    yield f'tb710fu_a750_sleep_bind({seq});'
    # A missing mask is never decoded as a measurement. For the rejected
    # request use the earlier unplugged DDR case as an explicit model.
    mask = words(*observed["active_enable"]) if observed else "hypothetical"
    yield f'replay({seq},{mask});'
    yield "}"


def harness():
    # Use the production ledger guard, prepare / capture and exp_votes. The
    # IOKit sysctls and unrelated driver thread are outside the replay.
    s = (ROOT / "package/Tb710fuRpmhXnu.cpp").read_text(encoding="utf8")
    runtime = s[s.index("namespace {", s.index("// Separate one-shot")):s.index("struct View {")]
    runtime += '\n}\n' + s[s.index('extern "C" void tb710fu_rpmh_first'):]
    io = LPM["DRIVER"].split("static void publishTestPair")[0]
    io = io[:io.index("int tb710fu_a750_sleep_prepared")] + io[io.index("int tb710fu_audio_sleep_ready"):]
    pre = LPM["PRELUDE"] + '\n#include "Tb710fuRpmhLedger.h"\n#include <array>\n'
    return pre + GPU["code"]().split("int main()")[0], io + runtime + CASE


CASE = r"""
extern "C" int tb710fu_lpm_unplugged() {return 1;}
extern "C" int tb710fu_lpm_mm_idle() {return gCycle.mmHeld;}

template<size_t N>
unsigned idOf(const char *const (&names)[N],const char *s) {
    for(unsigned i=0;i<N;++i) if(!strcmp(names[i],s)) return i;
    abort();
}
void append(Ledger &l,const char *src,const char *ack,std::array<unsigned,3> w,
            unsigned issued,unsigned suspect,unsigned bad,unsigned checked,unsigned good) {
    assert(l.rows<MaxRows && !suspect && !bad);
    l.live[l.rows++]={idOf(sources,src),w[0],w[1],w[2],idOf(receipts,ack),
                      issued,suspect,bad,checked,good};
}

unsigned slot(unsigned t,unsigned i=0) {
    return kRscTcs+gRscLayout.tcs_stride*t+gRscLayout.cmd_stride*i;
}
uint32_t &word(unsigned off) {return rsc[off/4];}
void setControl(unsigned t,unsigned mask,unsigned wait,unsigned status) {
    word(slot(t)+gRscLayout.cmd_enable)=mask;
    word(slot(t)+gRscLayout.wait_for_cmpl)=wait;
    word(slot(t)+gRscLayout.status)=status;
}
void setPayload(unsigned t,unsigned i,unsigned addr,unsigned v) {
    word(slot(t,i)+gRscLayout.cmd_msgid)=kMsgWrite;
    word(slot(t,i)+gRscLayout.cmd_addr)=addr;
    word(slot(t,i)+gRscLayout.cmd_data)=v;
}

using Masks=std::array<unsigned,3>;
Masks hypothetical;
void replay(unsigned seq,Masks active) {
    if(seq==2) hypothetical=active;
    const uint32_t stale=word(slot(0,8)+gRscLayout.cmd_data);
    assert(stale==0x62a7509fu && word(slot(0,8)+gRscLayout.cmd_addr)==TbExp::Mm);
    assert(book.preRows==(seq==1?48u:51u) && extra.preRows==31);
    assert(tb710fu_a750_sleep_prepared() && tb710fu_a750_sleep_ready());
    const auto &l=gRscLayout;
    auto prepare=[&](unsigned grade) {
        assert(!gGpuGate && !gPoison);
        gCycle={};
        auto &c=gCycle;
        c.seq=seq;c.depth=3;c.tier=1;c.ufs=2;c.experiment=grade;
        c.armed=true;c.ready=AdspRest;c.mmHeld=grade>=2;
        gUfsState.parked=true;gUfsParkRc=0;
        c.deadline=rscWriteNextWake(~0ULL);
        assert(c.deadline);
        book.armed=book.armedSerial=book.planCount=book.known=0;
        for(unsigned i=0;i<3;++i) word(slot(i)+l.cmd_enable)=active[i];
    };
    for(unsigned grade=0;grade<=3;++grade) {
        if(seq==3 && !grade) continue; // no measured plan or ACTIVE masks
        prepare(grade);
        auto &c=gCycle;
        if(grade) assert(freezeExperiment(c) && expCheck(c,true));
        unsigned n=grade==3?7:grade+3;
        // All boot payloads are disabled, including the stale MM0 value.
        assert(tcsSetsWrite()==int(n) && !rpmhVerifyArmed());
        assert(c.rscSnap && !c.rscSeen && !c.rscClear && c.rscPayload==3 && c.rscArmed==2);
        assert(c.applied==bool(grade) && c.gpuHeld==(grade==3) && !c.expError);
        assert(book.armed && book.armedSerial==book.preSerial && book.planCount==n && !book.known);
        const unsigned addr[]={0x50000,0x50004,0x50068,0x300d0,0x50028,0x30000,0x30010};
        const unsigned wake[]={0x63fd4ff5,0x63e80fa0,0x40000000,3,0x60080020,7,7};
        for(unsigned i=0;i<n;++i) {
            const auto &p=book.plan[i];
            assert(p.addr==addr[i] && p.wake==wake[i] && p.sleep==(i<3||i==4?kVoteNone:0));
        }
        for(unsigned i=0;i<3;++i) assert(c.rscActive[i]==active[i]);
        assert(c.rscEn[0]==(1u<<n)-1 && !c.rscEn[1] && c.rscEn[2]==c.rscEn[0] &&
               !c.rscEn[3] && !c.rscWait[0] && !c.rscWait[1] && c.rscWait[2]==c.rscEn[2] &&
               !c.rscWait[3]);
        // A lost wake write must be noticed before another attempt.
        word(slot(kWakeSet,n-1)+l.cmd_data)^=1;
        assert(rpmhVerifyArmed()==-19);
        assert(!unwindMasked() && c.rscRestored==15 && !c.expError && !gGpuGate);
    }

    // These are injected ACTIVE commands. Exercise the real slot parser,
    // COMMIT normalization, conflict check, rollback and submit release.
    auto inject=[&](unsigned grade,unsigned index,uint32_t addr,uint32_t value,bool match) {
        prepare(grade);
        assert(freezeExperiment(gCycle));
        setPayload(1,3,addr,value);
        word(slot(1)+l.cmd_enable)=1u<<3;
        const int rc=tcsSetsWrite();
        const auto &c=gCycle;
        assert(c.rscSnap && c.rscActive[1]==8 && (c.rscSeen|c.rscClear)==(1u<<index));
        if(match) {
            assert(rc>0 && !c.expError && c.applied && !rpmhVerifyArmed());
            assert(book.known==(1u<<index) && book.plan[index].wake==experimentTable.v[index].wakeVal);
        } else {
            assert(rc==-18 && c.expError==ActiveConflict && !c.applied && !c.tables && !book.armed);
            for(unsigned i=3;i<=6;++i) assert(!word(slot(i)+l.cmd_enable));
        }
        assert(!unwindMasked() && !gGpuGate);
        assert(word(slot(1)+l.cmd_enable)==8 && word(slot(1,3)+l.cmd_data)==value);
    };
    inject(1,3,TbExp::Xo,3,true);
    inject(1,3,TbExp::Xo,0,false);
    inject(2,4,TbExp::Mm,0x20080020u,true);
    inject(2,4,TbExp::Mm,stale,false);
    inject(2,4,TbExp::Mm,kVoteNone,false);
    inject(3,5,TbExp::Cx,7,true);
    inject(3,5,TbExp::Cx,6,false);
    inject(3,6,TbExp::Mx,5,false);

    // Contradictory ACTIVE writers fail the parser before the experiment's
    // own ActiveConflict check. A busy ACTIVE set is not a stable snapshot.
    prepare(3);
    assert(freezeExperiment(gCycle));
    setPayload(0,15,TbExp::Xo,3);
    setPayload(2,1,TbExp::Xo,0);
    word(slot(0)+l.cmd_enable)=1u<<15;
    word(slot(2)+l.cmd_enable)=2;
    assert(tcsSetsWrite()==-18 && !gCycle.rscSnap && !book.armed && !gCycle.tables);
    word(slot(2)+l.status)=0;
    assert(tcsSetsWrite()==-16 && !gCycle.rscSnap && !book.armed && !gCycle.tables);
    word(slot(2)+l.status)=1;
    assert(!unwindMasked() && !gGpuGate);

    prepare(3);
    auto denied=[&](unsigned &field,unsigned bad) {
        unsigned saved=field;
        field=bad;
        TbExp::Votes out{};
        assert(!tb710fu_rpmh_exp_votes(seq,3,&out));
        field=saved;
    };
    denied(missed,1);
    denied(catalog.target[4].state,Alias);
    denied(book.live[12].receipt,TbRpmhPending);
    denied(extra.live[6].checkedTicket,0);
    denied(extra.live[0].checkedValue,6);
    denied(extra.seq,seq+1);
    TbGpu::Proxy proxy{};
    assert(gGpuProxy.read(proxy));
    const unsigned status=proxy.st1;
    proxy.st1=0;gGpuProxy.store(proxy);
    assert(!freezeExperiment(gCycle) && gCycle.expError==GpuSeal && !gGpuGate);
    assert(!unwindMasked());
    prepare(3);
    proxy.st1=status;
    --proxy.mx;gGpuProxy.store(proxy);
    assert(!freezeExperiment(gCycle) && gCycle.expError==GpuSeal);
    assert(!unwindMasked() && !gGpuGate);
    ++proxy.mx;gGpuProxy.store(proxy);
    prepare(3);
    --ret;
    assert(!freezeExperiment(gCycle) && gCycle.expError==GpuSeal);
    ++ret;
    assert(!unwindMasked() && !gGpuGate);
    prepare(3);
    assert(freezeExperiment(gCycle));
    ++extra.live[6].ticket;
    assert(!expCheck(gCycle,true) && gCycle.expError==Provenance);
    assert(!unwindMasked() && !gGpuGate);
    printf("vote replay seq=%u grades=1/2/3 ACTIVE=%s\n",seq,seq==3?"model":"sampled");
}

int main() {
    init();
    hasDsp=true;dsp[1]=1;dsp[2]=11;dsp[4]=7;
"""


class RealVotes(unittest.TestCase):
    def test_receipts_and_active_readback(self):
        for seq, name in enumerate(HASHES, 1):
            row = raw(name)
            base, extra, db, _ = rpmh.decode(row, seq)
            j = rpmh.fields(row, "lpm_journal")
            hw = readback.hardware(j, readback.registers(row), base)
            self.assertEqual(int(j["seq"]), seq)
            self.assertFalse(any(any(loss) for loss in base["loss"].values()))
            self.assertEqual((len(base["rows"]), len(extra["rows"])), (51, 31))
            if seq == 3:
                self.assertEqual(hw["status"], "no_sleep_table")
                self.assertEqual((base["experiment"], base["exp_error"], base["at"]), (1, 2, 0))
                self.assertEqual((j["veto"], j["calls"], j["rsc_snap"]), ("19", "0", "0"))
            else:
                self.assertEqual((hw["status"], hw["active_enable"]), ("readback_verified", [0]*3))
                self.assertEqual(base["at"], base["pre"])
                self.assertEqual(len(base["plan"]), 3)
            g = rpmh.fields(row, "gpu_sleep_status")
            self.assertEqual((g["v"], int(g["seq"]), g["phase"], g["park"], g["restore"]),
                             ("2", seq, "3", "1", "1"))
            self.assertFalse(any(int(g[k]) for k in
                                 "timeout fatal faults reason seal sealed_fence sealed_jobs seal_fault".split()))
            self.assertEqual(int(g["late"]), (271, 331, 327)[seq-1])
            sub, ret = map(int, g["fence"].split(","))
            self.assertEqual(sub, ret)
            self.assertEqual(list(map(int, g["wake_fence"].split(","))),
                             [1, sub+int(g["late"]), ret+int(g["late"])])
            for rail in ("cx", "mx"):
                address = db["targets"][rail+".lvl"]["address"]
                self.assertEqual(address, int(g[rail+"_addr"]))
                request = extra["rows"]["gpu", address]
                self.assertEqual(request["pre"]["word"], int(g[rail]))
                self.assertEqual(request["pre_checked"], request["pre"])
            for rows in (base["rows"], extra["rows"]):
                for (_, addr), r in rows.items():
                    if addr in (0x300d0, 0x50028, 0x30000, 0x30010):
                        self.assertEqual(r["pre"], r["post"])
                        self.assertEqual(r["pre"], r["live"])

    def test_production_votes(self):
        pre, driver = harness()
        prefix = rpmh.decode(raw("baseline"), 2)[0]["plan"]
        for seq, name in enumerate(HASHES, 1):
            row = raw(name)
            base, extra, db, _ = rpmh.decode(row, seq)
            hw = readback.hardware(rpmh.fields(row, "lpm_journal"), readback.registers(row), base)
            observed = hw if hw["status"] == "readback_verified" else None
            driver += "\n".join(setup(seq, base, extra, db, rpmh.fields(row, "gpu_sleep_status"),
                                      observed, base["plan"] or prefix)) + "\n"
        result = LPM["Lpm"]("test_lpm").run_mock(pre, driver+"}\n")
        self.assertEqual(result.splitlines(), [
            f"vote replay seq={i} grades=1/2/3 ACTIVE={kind}"
            for i, kind in enumerate(("sampled", "sampled", "model"), 1)])

    def test_fixture(self):
        # Normal regression needs only the sanitized fixture. With the
        # original archive, also check all retained fields and pinned blobs.
        supplied = os.environ.get("PL388_CAPTURE_ROOT")
        dirname = "PL388-开盖四轮-20270102"
        folder = Path(supplied) if supplied else ROOT.parents[1] / dirname
        if (folder / dirname).is_dir():
            folder = folder / dirname
        for name, digest in HASHES.items():
            fixture = raw(name)
            if supplied or folder.is_dir():
                blob = (folder / name / "after.json").read_bytes()
                self.assertEqual(hashlib.sha256(blob).hexdigest(), digest)
                original = json.loads(blob)["data"]["item"]["raw"]
                for k in fixture:
                    saved, ref = rpmh.fields(fixture, k), rpmh.fields(original, k)
                    self.assertEqual(saved, {key: ref[key] for key in saved} if k.startswith("lpm_") else ref)
            for node, token in (("rpmh_votes", "13/3/delay"),
                                ("rpmh_extra", "29/60080020/irq_idle")):
                altered = fixture.copy()
                altered[node] = altered[node].replace(token, token.replace("/", "/1", 1), 1)
                with self.assertRaises(ValueError):
                    rpmh.decode(altered, int(rpmh.fields(fixture, "lpm_cycle")["seq"]))


if __name__ == "__main__":
    unittest.main()
