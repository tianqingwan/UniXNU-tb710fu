#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host replay of five PL390 Cold snapshots. No hardware access.

The captured DB omitted SH1/SN0/QUP1. Reject that case, then explore
equivalence classes of all three VCDs, never infer them from BCM addresses.
PL391_CAPTURE_ROOT optionally verifies every source hash and frozen input.
"""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tb710fu_pl387_rpmh as rpmh

CAPTURES = (
    ("default", 9691, 0, "98d8dda95050f6da27d71303ec62512dc35f34dc04b495f6783ad9dacad79337"),
    ("a3", 11543, 9692, "8edd246043a18c4bedae4254f4801f8e731cc4a2fbe0b9a4b9117f9efd59ba0a"),
    ("c", 13452, 11544, "46c573132b0572da4883d6e5bcd061a118d29ef8e6c96d150976e1e08cbf4540"),
    ("b1", 14852, 13453, "77992187e09aebe7be7fcd28870c77521c26db2768fe7750ab09a6ac5931a6c2"),
    ("combo", 16315, 14853, "ccfe2a5223e9f9220b2d1d5aaf49b9491c9c7586c0045395e2007743ef3dc1a4"),
)
# CMD-DB target index, address, unit, width, VCD. ARC has no VCD.
DB = ((2, 0x30000, 0, 0, 256), (3, 0x30010, 0, 0, 256), (4, 0x300d0, 0, 0, 256),
      (5, 0x300a0, 0, 0, 256), (7, 0x50000, 4700000, 16, 0), (8, 0x50004, 4800000, 64, 1),
      (9, 0x50068, 1, 0, 12), (10, 0x50030, 140000, 4, 5), (11, 0x50018, 530000, 16, 3),
      (12, 0x50028, 2350000, 64, 4), (13, 0x5002c, 2350000, 64, 4))
BOOT = ((1, 0x50008, 0x20000001), (5, 0x50018, 0x20004001), (6, 0x50010, 0x60004001),
        (9, 0x50030, 0x60000001), (12, 0x50040, 0x20004001))
DDR = ((0x50004, 0x627109c4), (0x50000, 0x627e49f9), (0x50068, 0x60000000))
SOURCES = dict(cpu="Cpu", park="Park", restore="Resume", camera="Camera", iris="Iris",
               usb="Usb", gpu="Gpu")
RECEIPTS = dict(irq_idle="IrqIdle", irq_idle_cmd="IrqIdleCmd", irq_cmd="IrqCmd", delay="Delay")


def cells(park, prior):
    yield from (
        ("usb", 0x300d0, 13, 3, "delay"),
        ("usb", 0x50030, 14, 0x60000001, "delay"),
        ("usb", 0x50018, 15, 0x60710528, "delay"),
        ("usb", 0x50068, 16, 0x60000001, "delay"),
        ("usb", 0x50000, 17, 0x600cc253, "delay"),
        ("gpu", 0x30000, 27, 7, "irq_cmd"),
        ("gpu", 0x30010, 27, 7, "irq_cmd"),
        ("camera", 0x300a0, 28, 5, "irq_idle"),
        ("camera", 0x30010, 28, 5, "irq_idle"),
        ("camera", 0x5002c, 28, 0x60080020, "irq_idle"),
        ("camera", 0x50028, 29, 0x60080020, "irq_idle"),
        ("iris", 0x300a0, 102, 5, "irq_idle_cmd"),
        ("iris", 0x5002c, 102, 0x60000001, "irq_idle_cmd"),
    )
    for a, w in DDR:
        yield "cpu", a, park-1, w, "irq_idle"
        yield "park", a, park, 0x40000000, "irq_idle"
        if prior:
            yield "restore", a, prior, w, "irq_idle"


def verify(folder):
    for seq, (name, park, prior, digest) in enumerate(CAPTURES, 1):
        data = (folder/name/"after.json").read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        raw = json.loads(data)["data"]["item"]["raw"]
        main, extra, db, _ = rpmh.decode(raw, seq)
        assert main["pre"] == park and main["boot"]["drv"] == 0x30200
        for k, addr, unit, width, vcd in DB:
            t = db["targets"][rpmh.WATCH[k]]
            assert (addr, unit, width, vcd) == (t["address"], t["unit"], t["width"],
                                               256 if t["vcd"] is None else t["vcd"])
        for index, addr, word in BOOT:
            b = main["boot"]["slots"][index]
            assert (b["set"], b["slot"], b["addr"], b["word"], b["enabled"]) == (0, index, addr, word, False)
        observed = set()
        for row in (*main["rows"].values(), *extra["rows"].values()):
            p = row["pre"]
            if p and row["addr"] in {d[1] for d in DB+BOOT}:
                assert not row["suspect"] and row.get("pre_checked", p) == p
                observed.add((row["source"], row["addr"], p["ticket"], p["word"], p["receipt"]))
        assert observed == set(cells(park, prior))
    print("PL390 Cold 5/5 SHA256 + frozen vote inputs match")


def replay_wire(folder):
    """Overlay simulated 391 WAKE receipts on PL390 combo. Do not alter the archive."""
    import tb710fu_pl386_rpmh as readback
    legacy = rpmh.legacy

    def wire(fields):
        return " ".join(f"{k}={v}" for k, v in fields.items())

    def rejected(fn):
        try:
            fn()
        except legacy.Unpaired:
            return
        raise AssertionError("corrupt evidence accepted")

    a, b = [json.loads((folder/"combo"/(part+".json")).read_bytes())["data"]["item"]["raw"]
            for part in ("before", "after")]
    for raw in (a, b):
        raw["rpmh_db"] = raw["rpmh_db"].replace("targets=16", "targets=19") + (
            " d16=SH1:ok:50008:1:0:1:1:1 d17=SN0:ok:50010:1:16:3:1:1 d18=QUP1:ok:50040:1:16:6:1:1")
    db = rpmh.directory(rpmh.fields(b, "rpmh_db"))["targets"]
    for grade in (6, 4, 5):
        order = [("xo.lvl", 3), ("mx.lvl", 7), ("cx.lvl", 7)]
        if grade != 6:
            order.append(("mxc.lvl", 5))
        order += [("MC0", 0x627e49f9), ("SH0", 0x227109c4 if grade == 5 else 0x627109c4)]
        if grade == 5:
            order += [("SH1", 0x60000001), ("SN0", 0x20004001), ("SN2", 0x60710528)]
        order += [("MM0", 0x20080020), ("MM1", 0x60000001)]
        if grade == 5:
            order += [("CN0", 0x60000001), ("QUP1", 0x60004001)]
        order.append(("ACV", 0x60000000))
        n = len(order)
        mask = (1 << n)-1
        cycle = rpmh.fields(b, "lpm_cycle")
        cycle.update(votes=n, exp=grade)
        b["lpm_cycle"] = wire(cycle)
        diag = rpmh.fields(b, "lpm_journal")
        diag.update(rsc_en0=mask, rsc_en2=mask, rsc_wait2=mask)
        b["lpm_journal"] = wire(diag)
        t = rpmh.fields(b, "rpmh_trace")
        t.update(n=str(n), template=str(n))
        for i, (name, w) in enumerate(order):
            r = db[name]
            vcd = r["vcd"] if r["vcd"] is not None else 256
            t[f"p{i}"] = (f'{name}:{r["address"]:x}:{vcd}:{r["unit"]}:{r["width"]}:'
                          f'{w & legacy.COMMIT:x}:{w:x}:template')
        plan = legacy.parse_plan(t)
        for k, v in legacy.recompute(plan, legacy.parse_votes(rpmh.fields(b, "rpmh_votes"))).items():
            t[k] = format(v, "x") if k in legacy.MASKS else str(v)
        b["rpmh_trace"] = wire(t)
        h = dict(v=1, seq=5, grade=grade, mask=mask, checks=1, returns=1, repairs=0, stalled=0,
                 issued=mask, completed=mask,
                 baseline=0, fresh=mask, repair=0, restored=1, rc=0, cleanup=0,
                 preflight=127 if grade == 5 else 0, sends=2 if grade == 5 else 0)
        b["lpm_wake_status"] = wire(h)
        newer = legacy.endpoint(b, 5)
        d = legacy.describe(legacy.endpoint(a, 4), newer, 1)
        assert not d["issues"], d["issues"]
        hw = readback.hardware(diag, readback.registers(b), newer)
        assert hw["status"] == "readback_verified"
        assert rpmh.compare(a, b, 5)["wake_proof"]["path"] == "automatic"
        b["lpm_wake_status"] = wire(dict(h, returns=0))
        rejected(lambda: rpmh.compare(a, b, 5))
        b["lpm_wake_status"] = wire(dict(h, baseline=1))
        rejected(lambda: rpmh.compare(a, b, 5))
        b["lpm_wake_status"] = wire(dict(h, baseline=mask, fresh=0, restored=2, repair=mask,
                                         repairs=1, sends=h["sends"]+2))
        assert rpmh.compare(a, b, 5)["wake_proof"]["path"] == "active_repair"
        b["lpm_wake_status"] = b["lpm_wake_status"].replace(f"repair={mask}", "repair=3")
        rejected(lambda: rpmh.compare(a, b, 5))
        b["lpm_wake_status"] = wire(h)
        bad = b.copy()
        bad["rpmh_trace"] = b["rpmh_trace"].replace(":20080020:template", ":60080020:template")
        rejected(lambda: rpmh.compare(a, bad, 5))
        bad["rpmh_trace"] = b["rpmh_trace"].replace(":60000001:template", ":60000002:template")
        rejected(lambda: rpmh.compare(a, bad, 5))
        if grade == 5:
            b["lpm_wake_status"] = wire(dict(h, preflight=0))
            rejected(lambda: rpmh.compare(a, b, 5))
    print("PL391 wire 6/4/5: grouped plan, WAKE, ACTIVE repair, stale/partial/conflict rejection passed")


def source():
    yield PRE
    for k, a, unit, width, vcd in DB:
        yield f"resource({k},{a},{unit},{width},{vcd});"
    for index, addr, word in BOOT:
        yield f"boot.slots[boot.count++]={{0,{index},0,{addr},{word}}};"
    for seq, (_, park, prior, _) in enumerate(CAPTURES, 1):
        yield f"start({seq},{park});"
        for src, addr, ticket, word, receipt in cells(park, prior):
            yield f"row(TbRpmh{SOURCES[src]},{addr},{ticket},{word},TbRpmh{RECEIPTS[receipt]});"
        yield "run();"
    yield "failures(); }"


PRE = r"""
#include <cassert>
#include <cstdio>
#include <initializer_list>
#include "Tb710fuRpmhExperiment.h"
using namespace TbExp;
static Catalog db;
static First boot;
static Ledger mainBook,ext;
static unsigned seq;
static Votes v;
struct Table {
    struct Word { uint32_t addr,sleepVal,wakeVal; };
    Word v[16]; unsigned count; bool invalid;
    void clear() { count=0; invalid=false; }
    int add(uint32_t a,uint32_t s,uint32_t w) {
        assert(count<16);
        for(unsigned j=0;j<count;++j) assert(v[j].addr!=a);
        v[count]={a,s,w};
        return int(count++);
    }
};
static Table base,plan,confirm;
void resource(unsigned k,unsigned a,unsigned unit,unsigned width,unsigned vcd) {
    db.target[k]={1,k+1,1,Unique};
    db.resources[k]={a,unit,uint16_t(width),uint16_t(vcd),{}};
}
void start(unsigned id,unsigned serial) {
    db.target[16]={};db.target[17]={};db.target[18]={};
    mainBook={};ext={};seq=id;
    mainBook.serial=ext.serial=serial;
}
void row(unsigned src,unsigned a,unsigned ticket,unsigned w,unsigned receipt) {
    auto &book=src>=TbRpmhGpu?ext:mainBook;
    auto &r=book.live[book.rows++];
    r={src,a,ticket,w,receipt,1,0,0,0,0};
    if(receipt!=TbRpmhDelay){ r.checkedTicket=ticket;r.checkedValue=w; }
}
bool resolve(unsigned tag) {
    return snapshot(db,mainBook,ext,seq,tag,v,&boot) && extend(plan,base,tag,v);
}
void check(const Table &t,unsigned rails,bool arcsFirst=false){
    // Independent VCD tail, WAKE and released-demand validation.
    bool seen[255]={};
    const unsigned bcmEnd = arcsFirst ? t.count : t.count - rails;
    const unsigned bcmStart = arcsFirst ? rails : 0u;
    for(unsigned i=0;i<t.count;++i) {
        auto &p=t.v[i];assert(p.addr!=0x30080);
        if(arcsFirst ? i<rails : i>=bcmEnd){assert(!isBcm(p.addr)&&!p.sleepVal&&p.wakeVal);continue;}
        auto r=db.find(p.addr);assert(r&&r->vcd<255&&isBcm(p.addr));
        if(i>bcmStart)assert(db.find(t.v[i-1].addr)->vcd<=r->vcd);
        const bool tail=i+1==bcmEnd||db.find(t.v[i+1].addr)->vcd!=r->vcd;
        assert(!seen[r->vcd]);
        seen[r->vcd]=tail;
        assert(p.sleepVal==(tail?Commit:0));
        assert((p.wakeVal&Commit)==p.sleepVal && (p.wakeVal&Valid));
        if(p.addr==Mm && i+1<bcmEnd && db.find(t.v[i+1].addr)->vcd==r->vcd) assert(t.v[i+1].addr==Mm1);
    }
}
void fill(unsigned a,unsigned b,unsigned c) {
    resource(16,Bus[5],1,0,a); resource(17,Bus[6],1,16,b); resource(18,Bus[9],1,16,c);
}
void run(){
    mainBook.prepare(seq);ext.prepare(seq);
    assert(resolve(3)&&plan.count==7);
    for(unsigned i=0;i<3;++i) assert(plan.v[i].wakeVal==base.v[i].wakeVal);
    assert(plan.v[3].addr==Xo&&plan.v[4].addr==Mm&&plan.v[4].wakeVal==0x60080020);
    assert(resolve(6)&&plan.count==8&&!v.mxc);check(plan,3);
    assert(resolve(4)&&plan.count==9&&v.mxc==5);check(plan,4);
    assert(!resolve(5));  // 16 original CMD-DB targets cannot prove the three new BCMs.
    unsigned permutations=0;
    unsigned options[]={0,1,2,3,4,5,6,12,254};  // every old group plus 3 distinct new ones
    for(auto a:options)for(auto b:options)for(auto c:options){
        fill(a,b,c);
        assert(resolve(5)&&plan.count==14&&confirmPlan(confirm,5,v)&&confirm.count==7);
        check(plan,4,false);check(confirm,2,true);
        assert(confirm.v[0].addr==Xo&&confirm.v[1].addr==Mx);
        uint32_t want[]={0x627e49f9,0x627109c4,0x60000000,0x60080020,0x60000001,
                         0x20000001,0x60004001,0x60710528,0x60000001,0x20004001};
        for(unsigned i=0;i<BusCount;++i){
            bool found=false,preflight=false;
            for(unsigned j=0;j<plan.count;++j)if(plan.v[j].addr==Bus[i]){
                assert(samePayload(Bus[i],plan.v[j].wakeVal,want[i]));found=true;
            }
            for(unsigned j=0;j<confirm.count;++j)if(confirm.v[j].addr==Bus[i]){
                assert(samePayload(Bus[i],confirm.v[j].wakeVal,want[i]));preflight=true;
            }
            assert(found&&preflight==(i>=5));
        }
        mainBook.planCount=plan.count;
        for(unsigned i=0;i<plan.count;++i){
            auto &p=plan.v[i];mainBook.plan[i]={p.addr,p.sleepVal,p.wakeVal};
        }
        Check receipt{};receipt.inspect(mainBook,&db);
        assert(!receipt.unknown&&!receipt.split&&!receipt.noncontiguous&&!receipt.commitSleep&&
               !receipt.commitWake&&!receipt.tooBig&&receipt.packedSets==1);
        ++permutations;
    }
    assert(permutations==729);
    printf("seq=%u old=7 preview=8 full=9 pinned=14 confirmed=7 synthetic_vcd_layouts=%u\n",seq,permutations);
}
void failures(){
    assert(!confirmPlan(confirm,4,v));
    fill(1,3,6);
    assert(resolve(5));
    auto denied=[](auto &field,auto bad){
        auto saved=field;field=bad;assert(!resolve(5));field=saved;assert(resolve(5));
    };
    denied(boot.drv,0u);denied(boot.unstable,1u);denied(boot.writesBefore,1u);
    denied(boot.writesAfter,1u);denied(boot.bad,1u);denied(boot.status[0],~0u);
    denied(boot.slots[0].value,0x40000000u);
    boot.slots[boot.count]=boot.slots[0];denied(boot.count,boot.count+1);
    denied(db.resources[16].vcd,255u);denied(db.resources[13].vcd,3u);
    denied(db.target[17].state,Alias);denied(db.target[18].hits,2u);
    denied(mainBook.live[2].ticket,mainBook.serial+1);
    denied(mainBook.live[1].suspect,1u);denied(mainBook.live[2].value,0x20004001u);
    denied(ext.live[ext.rows-1].checkedTicket,0u);denied(ext.live[ext.rows-2].value,3u);
    denied(mainBook.pre[mainBook.rows-2].value,0x60000000u);
    denied(mainBook.overlap,1u);denied(ext.preSerial,1u);
    auto pair=[](Ledger &l,unsigned source,unsigned addr,unsigned val) {
        for(unsigned i=0;i<l.rows;++i)if(l.live[i].addr==addr&&l.live[i].source==source) {
            auto saved=l.live[i];
            auto &r=l.live[i];
            r.value=r.checkedValue=val;l.pre[i]=r;
            assert(!resolve(5));l.pre[i]=r=saved;assert(resolve(5));return;
        }
        assert(false);
    };
    pair(ext,TbRpmhIris,Mxc,4);pair(mainBook,TbRpmhPark,Bus[0],0x60000001);
    pair(mainBook,TbRpmhUsb,Bus[7],0xf0000000);pair(ext,TbRpmhIris,Mm1,Commit);
    row(TbRpmhWcn,Bus[5],23,0x60000001,TbRpmhIrqIdle);
    assert(!resolve(5));mainBook.pre[mainBook.preRows++]=mainBook.live[mainBook.rows-1];
    assert(!resolve(5));assert(resolve(4));assert(resolve(3));
    assert(!resolve(7));
    puts("VCD, aggregation, provenance and conflicts passed");
}
int main(){
    db.count=142;db.corrupt=db.wrongType=16;
    boot.drv=0x30200;boot.source=TbRpmhUsb;boot.status[0]=1;
    base.add(Bus[0],Commit,0x63fd4ff5);base.add(Bus[1],Commit,0x63e80fa0);
    base.add(Bus[2],Commit,Commit);
"""


def main():
    folder = os.getenv("PL391_CAPTURE_ROOT")
    if folder:
        verify(Path(folder))
        replay_wire(Path(folder))
    with tempfile.TemporaryDirectory() as td:
        path = Path(td)/"votes.cpp"
        path.write_text("\n".join(source()), encoding="utf8")
        exe = path.with_suffix("")
        subprocess.run([os.getenv("CXX", "c++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                        *shlex.split(os.getenv("CXXFLAGS", "")), "-I", str(ROOT/"package"),
                        str(path), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=30)


if __name__ == "__main__":
    main()
