# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL389 production PM owner, PL388-MM final RTC/SMEM & DRV2 inputs.
USB, Wi-Fi and OOB callbacks here model ordering and failure, not hardware.
"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import unittest

HERE = Path(__file__).resolve().parent
PM = runpy.run_path(str(HERE / "test_tb710fu_pl388_realpm.py"))
VOTES = runpy.run_path(str(HERE / "test_tb710fu_pl388_realvotes.py"))
DATA = json.loads((HERE / "tb710fu_pl389_edges.json").read_text())
CAP = os.environ.get("PL389_CAPTURE_ROOT")


class Transaction(unittest.TestCase):
    def test_timeline(self):
        model = PM["model"]
        old = model.__globals__["SAMPLES"]
        try:
            model.__globals__["SAMPLES"] = {name: (r["ticks"], r["edges"]) for name, r in DATA.items()}
            pre, source = model()
        finally:
            model.__globals__["SAMPLES"] = old
        source = source.split("static void checkRest()")[0]
        source = PM["replace_once"](source, "if(!gpu)return 0;", "if(!gpu || failedRevote)return 0;")
        pre += "static bool failedRevote;\n"
        pre += "constexpr bool unplugged[]={" + ",".join(
            str(int("ext=0->" in row["drain"] and "session=0->0" in row["drain"] and
                    "park=1" in row["drain"] and "batt_ok=1->" in row["drain"])) for row in DATA.values()) + "};"
        actual = VOTES["LPM"]["Lpm"]("test_lpm").run_mock(pre, source + CASE)
        self.assertIn("combined=7", actual)

    @unittest.skipUnless(CAP, "pass PL389_CAPTURE_ROOT for the original four rounds")
    def test_live_ledger_and_timing(self):
        pre, src = VOTES["harness"]()
        # PL388 final includes a fourth round and a real seq=3 ACTIVE sample.
        src = src.replace('if(seq==3 && !grade) continue;', '').replace(
            'seq==3?"model":"sampled"', '"sampled"')
        rpmh = VOTES["rpmh"]
        rd = VOTES["readback"]
        for i, (name, r) in enumerate(DATA.items(), 1):
            file = Path(CAP) / "PL388-收口实测-20270102" / name / "after.json"
            self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(), r["sha256"])
            row = json.loads(file.read_text())["data"]["item"]["raw"]
            self.assertEqual(row["sleep_drain"], r["drain"])
            j = rpmh.fields(row, "lpm_journal")
            s = rpmh.fields(row, "sleep_stats_raw")
            self.assertEqual([int(j[k]) for k in PM["TIMES"]], r["ticks"])
            self.assertEqual([s[k] for k in PM["EDGES"]], r["edges"])
            base, extra, db, _ = rpmh.decode(row, i)
            observed = rd.hardware(j, rd.registers(row), base)
            self.assertEqual(observed["active_enable"], [0]*3)
            self.assertEqual(observed["status"], "readback_verified")
            src += "\n".join(VOTES["setup"](i, base, extra, db, rpmh.fields(row,"gpu_sleep_status"),
                                           observed,base["plan"][:3]))+"\n"
        result = VOTES["LPM"]["Lpm"]("test_lpm").run_mock(pre, src+"}\n")
        self.assertEqual(result.count("grades=1/2/3 ACTIVE=sampled"),4)


CASE = r"""
unsigned cHeld=0,aHeld=0,bSeq=0,bLevel=0,bComplete=0;
unsigned cParks=0,aMaps=0,restoreC=0,restoreA=0,inject=0;
int restartState=1;
extern "C" {
int tb710fu_cdc_phy_park(uint32_t s){
    assert(!cHeld && detached && gPhase==LpmEditing);++cParks;
    if(inject==1)return 0;
    cHeld=s;return 1;
}
int tb710fu_cdc_phy_ready(uint32_t s){assert(gPhase==LpmMasked);return cHeld==s && inject!=2;}
int tb710fu_cdc_phy_restarted(uint32_t s){return s==gCycle.seq && !cHeld ? restartState : 0;}
int tb710fu_cdc_phy_restore(uint32_t s){
    assert(s==cHeld && gPhase==LpmEditing && !aHeld);cHeld=0;++restoreC;return inject==8?-1:1;
}
int tb710fu_a750_oob_prepare(unsigned s){
    assert(!aHeld && gPhase==LpmEditing);++aMaps;
    if(inject==3)return 0;
    aHeld=s;return 1;
}
int tb710fu_a750_oob_ready(unsigned s){return failedRevote ? -1 : int(sealed && aHeld==s && inject!=4);}
int tb710fu_a750_oob_finish(unsigned s){
    assert(s==aHeld && !sealed && gPhase==LpmEditing);aHeld=0;++restoreA;return 1;
}
int tb710fu_wifi_b_ready(unsigned s,unsigned b){
    assert(gPhase==LpmMasked);return b==bLevel && s==bSeq && inject!=5;
}
int tb710fu_wifi_b_result(unsigned s,unsigned b){return b==bLevel && s==bSeq && bComplete;}
}
int part(unsigned f,int x){
    sysctl_req req{&x,4,{}};
    return deviceSysctl(nullptr,nullptr,f,&req);
}
int getPart(unsigned f){
    sysctl_req req{};assert(!deviceSysctl(nullptr,nullptr,f,&req));return readValue;
}
void selectParts(unsigned code,unsigned level,unsigned seconds=60){
    assert(!control(300000+seconds));
    if(code&UsbC)assert(!part(UsbC,1));
    if(code&GpuA)assert(!part(GpuA,1));
    if(wifiLevel(code))assert(!part(WifiB,wifiLevel(code)));
    assert(getPart(UsbC)==(code&1) && getPart(GpuA)==((code>>1)&1) && getPart(WifiB)==wifiLevel(code));
    if(level==3){
        assert(set(3)==EPERM);
        assert(set(gCycle.seq+1,1)==EINVAL);
        assert(!set(gCycle.seq,1));
    }
    if(level)assert(!set(level));
}
void wifi(unsigned parts){
    unsigned seq;
    const unsigned b=tb710fu_lpm_b_request(&seq);
    assert(wifiLevel(parts)==b);
    if(b){bLevel=b;bSeq=seq;bComplete=0;} else assert(!seq);
}
void cancel(){
    tb710fu_lpm_devices_finish();tb710fu_lpm_complete(true);
    assert(!cHeld&&!aHeld&&!sealed&&!mm&&!gTicket&&!gDevices&&!gBClaim&&!gFinishDevices);
}
uint64_t shift;
void sleepRound(unsigned i,unsigned code,unsigned grade=0,bool early=false,unsigned fault=0,bool delayed=false){
    const auto &t=captures[i];
    shift+=5000000000ull;
    const uint64_t move=shift-t.prep;
    detached=unplugged[i];
    loadEdge(t,0);
    ticks=shift-1000000;
    selectParts(code,grade);
    inject=fault;clockSec=t.rtc;
    unsigned prev=sealCount;
    if(early)wifi(code);
    ticks=shift;
    tb710fu_lpm_before_sleep();
    auto &c=gCycle;
    assert(c.devices==code && !gDevices&&!gExperiment&&!gTicket&&!gBClaim);
    if(fault==1 || fault==3 || (!detached && (code&UsbC))){
        assert(c.veto && c.deviceError && !c.depth && !c.armed);cancel();inject=0;return;
    }
    assert(!c.veto && c.depth==3 && c.armed && c.rtcStart==t.rtc);
    if(!early)wifi(code);
    assert(!getPart(UsbC)&&!getPart(GpuA)&&!getPart(WifiB));
    clockSec=t.now;
    at(t.priority+move);
    PrepareNotice::observe(nullptr,nullptr,kIOMessageSystemWillSleep,nullptr,nullptr,0);
    at(t.masked+move);
    tb710fu_lpm_enter_masked();
    assert(c.maskedAt==t.masked+move && Journal::get(Journal::PriorityAt)==t.priority+move);
    if(fault==6)detached=false;
    if(fault==7)++bSeq;
    if(fault>=2 && fault<=7){
        assert(!tb710fu_lpm_entry_ok() && c.veto && !c.calls);
        assert(!tb710fu_lpm_fallback());
    }else{
        assert(tb710fu_lpm_entry_ok() && c.gpuHeld==bool(code&GpuA || grade==3));
        assert(sealCount==prev+unsigned(c.gpuHeld));
        unsigned count=grade==3?7u:3u+grade;
        assert(gLastVotesRc==int(count));
        for(unsigned j=0;j<count;++j){
            unsigned addr=kRscTcs+5*gRscLayout.tcs_stride+j*gRscLayout.cmd_stride+gRscLayout.cmd_data;
            assert(rsc[addr/4]==wakeWords[j]);
        }
        at(t.invoke+move);tb710fu_lpm_boundary(1);
        at(t.returned+move);tb710fu_lpm_boundary(2);
        ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
        clockSec=t.goal;alarm[0x104/4]=2;reg[0x18]=2;
        assert(tb710fu_lpm_pmic_should_wake()==2);
    }
    loadEdge(t,1);at(c.begin+t.span);
    tb710fu_lpm_exit_masked();
    assert(!sealed && !gUfsState.parked && parks==exits && !gVotesActive);
    tb710fu_lpm_devices_finish();tb710fu_lpm_devices_finish();
    bComplete=!delayed;
    tb710fu_lpm_after_wake();tb710fu_lpm_complete();
    assert(!gFinishDevices && !aHeld && !cHeld && !mm);
    if(fault==8){assert(gPoison && (c.undo&LpmUsbRestore));return;}
    idle();assert(!gPoison && !c.undo);
    if(!fault){
        assert(c.ok && c.end-c.begin==t.span && c.rscRestored==15 && !c.deviceError && !c.expError);
        assert(c.dispatch==t.invoke+move && c.inlineAt==t.returned+move);
        assert(delta(0,t.span).valid && delta(0,t.span).ticks==t.apss);
        assert(!strcmp(subFailure(1,t.span),"active_boundary"));
        if(code && !delayed)assert(proofs.lastSeq==c.seq);
    }
    if(delayed){assert(proofs.pendingSeq==c.seq);bComplete=1;}
    sysctl_req report{};assert(!partsStatus(nullptr,nullptr,0,&report));
    assert(strstr(report.text,"v=1 seq="));
    reg[0x18]=0;alarm[0x104/4]=0;inject=0;
}
int main(){
    init();hasDsp=true;shift=20000000000ull;
    stats[18]=0x64736f61;stats[26]=0x64737863;stats[34]=0x20726464;
    gDdrTable.clear();gDdrTable.add(0x50000,kVoteNone,wakeWords[0]);
    gDdrTable.add(0x50004,kVoteNone,wakeWords[1]);gDdrTable.add(0x50068,kVoteNone,wakeWords[2]);
    assert(part(UsbC,1)==EBUSY && part(WifiB,4)==EINVAL && part(GpuA,-1)==EINVAL);
    assert(!control(300060) && part(GpuA,1)==EBUSY && !control(0));
    sleepRound(0,0);
    assert(!cParks && !aMaps && !sealCount && !proofs.singles);
    assert(!control(300060) && part(WifiB,2)==EBUSY && !control(0));
    failedRevote=true;
    Cycle lost{};lost.devices=GpuA;lost.oobBound=true;lost.seq=1;
    gPhase=LpmMasked;gUfsState.parked=true;
    assert(!sealDevice(lost) && lost.undo==LpmGpuRestore && lost.deviceError==OobSeal);
    gUfsState.parked=false;gPhase=LpmIdle;failedRevote=false;
    selectParts(UsbC,0);assert(part(GpuA,1)==EBUSY && !control(0));
    assert(!getPart(UsbC));sleepRound(0,UsbC);
    sleepRound(1,UsbC,0,false,1);
    sleepRound(1,UsbC);
    restartState=0;assert(control(300060)==EBUSY);restartState=1;
    sleepRound(1,WifiB,0,true,0,true);
    // PL390 isolates B2/B3 even after a successful D3hot receipt.
    assert(!control(300060) && part(WifiB,2)==EBUSY && part(WifiB,3)==EBUSY && !control(0));
    sleepRound(2,WifiB,0,false);
    sleepRound(3,WifiB,0,true);
    sleepRound(3,GpuA);
    assert(proofs.singles==7 && history.passed==1);
    constexpr unsigned all=UsbC|GpuA|WifiB;
    sleepRound(3,all,3,true);
    assert(proofs.lastGrade==3 && history.passed==1);
    // Same combination can be timed for 30 minutes after explicit reconfirmation.
    selectParts(all,3,1800);assert(!control(0));
    Cycle baseline=gCycle;
    ++baseline.seq;baseline.seconds=1800;baseline.requested=301800;
    baseline.devices=baseline.experiment=0;baseline.applied=false;baseline.end=baseline.begin+1788*hz;
    assert(checkRestart());gCycle=baseline;recordExperiment(gCycle);
    assert(proofs.baselineAfter==baseline.seq);
    selectParts(all,3,1800);assert(!control(0));
    for(unsigned k=1;k<=3;++k)sleepRound(k,all,k,k!=2);
    sleepRound(3,all,3,false,2);
    assert(!control(300060) && !part(GpuA,1) && set(gCycle.seq,1)==EINVAL && !control(0));
    for(unsigned err:{3u,4u,5u,6u,7u})sleepRound(2,all,0,true,err);
    selectParts(all,0);wifi(all);assert(control(0)==EBUSY);tb710fu_lpm_complete(true);
    assert(!gBClaim&&!gDevices&&!pending(nextNotice()));
    selectParts(all,0);clockSec=10;tb710fu_lpm_before_sleep();assert(aHeld&&cHeld);cancel();
    assert(restoreC && restoreA);
    selectParts(all,0);wifi(all);ticks+=61*hz;
    assert(!pending(nextNotice()));tb710fu_lpm_before_sleep();assert(gCycle.veto==LpmExpired);cancel();
    selectParts(all,0);ticks+=61*hz;assert(!getPart(UsbC));wifi(0);tb710fu_lpm_before_sleep();
    assert(gCycle.veto==LpmExpired && !aHeld && !cHeld);cancel();
    sleepRound(3,all,0,true,8);
    assert(control(300060)==EBUSY);
    gPoison=0;gRestartSeq=gCycle.seq;restartState=-1;
    assert(control(300060)==EBUSY && (gPoison&LpmUsbRestore) && !proofs.singles);
    printf("combined=%u\n",all);
}
"""

if __name__=="__main__":
    unittest.main()
