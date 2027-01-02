# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the real PL390 LPM owner. Only the logged source edges are hardware.
The OOB, GMU, USB, Wi-Fi and slumber callbacks below are host simulations.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import unittest

HERE = Path(__file__).resolve().parent
BASE = runpy.run_path(str(HERE / 'test_tb710fu_pl389_transaction.py'))
PM = BASE['PM']

# Ordered input from a single PL389 boot. Keep a digest for optional live
# comparisons without committing the original device snapshots.
DATA = {
    "default": {
        "sha256": "f246b806fecbda4007c7f10fa7818a2342746c97c7e3c7b36c9b59161bd02018",
        "ticks": [14751811018,14952037681,14953946757,14954031199,15919963034,966028170,348497,348507,348557,965871166],
        "edges": ["empty,1,0,0,0,0","ok,1,1,37b54b03d,3b4e6b67b,3992063e","active,1,89,37a4c0d7c,37a4636d3,9f30e19","active,1,19c,3b3c2d0d3,3b3bcb01e,3c911262"],
    },
    "a1": {
        "sha256": "441bb370623a7e6d4e3822f0e4853dc16a3a919c94d7c52cfb869b07f799db04",
        "ticks": [18145893487,18375445392,18376860233,18376946025,19299130390,922282033,348673,348685,348733,922110017],
        "edges": ["ok,1,1,37b54b03d,3b4e6b67b,3992063e","ok,1,2,4475a7520,47e50bd61,70884e7f","active,1,209,446783667,44672b744,4a40461c","active,1,279,47e192e19,47e12ce19,7f48cafb"],
    },
    "c": {
        "sha256": "44345e6c53a6636120f0dbc5d105ee60d92d8f58099e2c934f817059ee1ecd8d",
        "ticks": [21540931438,21769952965,21771485699,21771570473,22697499876,926026041,348850,348862,348910,925869656],
        "edges": ["ok,1,2,4475a7520,47e50bd61,70884e7f","ok,1,3,511b014ca,548dfbb22,a7b7f4d7","active,1,296,50cd988f6,50cd3a642,8818293c","active,1,2f3,54838e05e,54832bbc9,c12fa195"],
    },
    "b1": {
        "sha256": "f3e2b5e1740d30448640d1238895d121eb4fb0a1c882844b6b71b6cf932a0216",
        "ticks": [25248098036,25479849097,25481026532,25481111171,26403065218,922050557,349043,349055,349103,921894890],
        "edges": ["ok,1,3,511b014ca,548dfbb22,a7b7f4d7","ok,1,4,5eecb2b0d,625be2af7,deaaf4c1","active,1,329,5edca7835,5edc4fcb0,cdedbb06","active,1,37d,6233b2cfc,623350ae3,1014f8985"],
    },
    "combo": {
        "sha256": "c4020bc47089bc75036a9e6af38b7dbe260154b2941c3de01419af77f74dd8f8",
        "ticks": [28587064371,28817451559,28818879596,28818976190,29743833863,924966120,349217,349229,349277,924797539],
        "edges": ["ok,1,4,5eecb2b0d,625be2af7,deaaf4c1","ok,1,5,6b5bef538,6ecde3f9b,115ca3f24","active,1,3ca,6b5bc30ce,6b5b69251,11071e333","active,1,41e,6eae33431,6eadd0fe3,143891a7a"],
    },
}


class Pm390(unittest.TestCase):
    def test_status_capacity(self):
        pkg = HERE.parent / 'package'
        def budget(name, anchor, limit):
            text = (pkg / name).read_text().rsplit(anchor, 1)[1]
            formats = re.match(r'\s*((?:"[^"]*"\s*)+),', text)
            self.assertIsNotNone(formats)
            fmt = ''.join(re.findall(r'"([^"]*)"', formats[1]))
            worst = fmt.replace('%llu','18446744073709551615').replace('%d','-2147483648')
            worst = worst.replace('%u','4294967295').replace('%08x','ffffffff')
            self.assertNotIn('%',worst)
            self.assertLess(len(worst),limit)
            return fmt
        wire = budget('Tb710fuA750/SlumberApi.inc','const int len=snprintf(dst,n,',2048)
        for key in ('gx_cfg','sptprac','rpmh_st','rscc_st0','tcm_ret_after','smmu_restored','fence_ok','faults'):
            self.assertEqual(wire.count(' '+key+'='),1)
        budget('Tb710fuA750/Tb710fuA750Driver.cpp','const int n = snprintf(out, cap,',1024)

    def test_snapshots(self):
        root = os.environ.get('PL390_CAPTURE_ROOT')
        if not root:
            self.assertEqual(len(DATA), 5)
            for v in DATA.values():
                self.assertEqual(v['ticks'][8] - v['ticks'][6], 60)
                self.assertGreater(v['ticks'][5], v['ticks'][9])
            return
        for tag, v in DATA.items():
            p = Path(root) / 'PL389-补测A1与B1联合-20270102' / tag / 'after.json'
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), v['sha256'])
            raw = json.loads(p.read_bytes())['data']['item']['raw']
            fields = PM['rpmh'].fields
            journal = fields(raw, 'lpm_journal')
            stats = fields(raw, 'sleep_stats_raw')
            self.assertEqual([int(journal[k]) for k in PM['TIMES']], v['ticks'])
            self.assertEqual([stats[k] for k in PM['EDGES']], v['edges'])
            self.assertEqual(journal['epoch'], '7809999321249251891')
            self.assertEqual(journal['rsc_restored'], '15')

    def test_transaction(self):
        model = PM['model']
        old = model.__globals__['SAMPLES']
        try:
            model.__globals__['SAMPLES'] = {k: (v['ticks'], v['edges']) for k, v in DATA.items()}
            pre, source = model()
        finally:
            model.__globals__['SAMPLES'] = old
        pre += 'static bool failedRevote;\n'
        source = source.split("static void checkRest()")[0] + BASE['CASE'].split('uint64_t shift;')[0]
        out = PM['FIX']['m']['Lpm']('test_lpm').run_mock(pre, source + CASE)
        self.assertIn("PL390 PM verified", out)


CASE = r"""
unsigned awakeProof, posted, preparedSeq, preparedMode, wakes, begins, readyChecks;
unsigned syntheticLength;
bool failedDown, failedUp, wrongAck, poisoned, unproven, rejected;
extern "C" {
int tb710fu_a750_slumber_poisoned(){return poisoned;}
int tb710fu_a750_slumber_test(unsigned mode) {
    assert(gPhase==LpmEditing && !gTicket && !gBClaim && mode<=4);
    if(posted && mode) return 0;
    posted=mode;
    return 1;
}
int tb710fu_a750_slumber_status(char *dst,unsigned n) {
    assert(n==2048);
    if(syntheticLength){
        memset(dst,'x',n);
        return syntheticLength;
    }
    return snprintf(dst,n,"pending=%u source=host",posted);
}
int tb710fu_a750_slumber_qualified(unsigned mode) {
    assert(gPhase!=LpmMasked && mode && mode<=2);
    return !posted && awakeProof==7;
}
int tb710fu_a750_slumber_prepare(unsigned s,unsigned mode) {
    assert(gPhase==LpmEditing && !preparedSeq && gCycle.seq==s);
    assert(!aHeld && !sealed && !gGpuMode && !gTicket && !gExperiment && awakeProof==7);
    if(rejected) return -1;
    ++begins;
    preparedSeq=s;preparedMode=mode;
    return !failedDown;
}
int tb710fu_a750_slumber_ready(unsigned s,unsigned mode) {
    assert(gPhase==LpmEditing || gPhase==LpmMasked);
    ++readyChecks;
    return s==preparedSeq && mode==preparedMode && !wrongAck && !failedDown;
}
int tb710fu_a750_slumber_restored(unsigned s,unsigned mode) {
    assert(gPhase==LpmEditing && s==preparedSeq && mode==preparedMode);
    preparedSeq=preparedMode=0;
    ++wakes;
    return failedUp ? 0 : unproven ? 2 : 1;
}
}
static int trialGpu(int mode){return control(mode,gpuModeSysctl);}
static int pulse(int op){return control(op,slumberTestSysctl);}
static int current(){
    sysctl_req q{};
    assert(!gpuModeSysctl(nullptr,nullptr,0,&q));
    return readValue;
}
static void checkPulse(){
    assert(!current() && pulse(-1)==EINVAL && pulse(5)==EINVAL);
    sysctl_req q{};
    assert(!pulse(1) && pulse(1)==EBUSY);
    assert(!slumberTestSysctl(nullptr,nullptr,0,&q) && readValue==0);
    assert(!slumberStatusSysctl(nullptr,nullptr,0,&q) && strstr(q.text,"pending=1"));
    assert(!pulse(0) && !posted);
    syntheticLength=2047;
    assert(!slumberStatusSysctl(nullptr,nullptr,0,&q) && strlen(q.text)==2047);
    syntheticLength=2048;
    assert(slumberStatusSysctl(nullptr,nullptr,0,&q)==EOVERFLOW);
    syntheticLength=0;
    int value=0;
    sysctl_req bad{&value,4,{}};
    assert(slumberStatusSysctl(nullptr,nullptr,0,&bad)==EPERM);
    poisoned=true;
    assert(recoveryFaults()==8 && driverVeto(kDrivers)==LpmGpu && pulse(1)==EBUSY);
    assert(control(300060)==EBUSY);
    poisoned=false;
    assert(trialGpu(-1)==EINVAL && trialGpu(3)==EINVAL && trialGpu(1)==EBUSY);
    for(unsigned t=1;t<=3;++t){
        assert(!pulse(t) && posted==t);
        posted=0;
        assert(!control(300060) && pulse(1)==EBUSY && pulse(4)==EBUSY &&
               trialGpu(1)==EBUSY && trialGpu(2)==EBUSY);
        assert(!control(0));
        awakeProof|=1u<<(t-1);
    }
    assert(!pulse(4) && posted==4 && pulse(4)==EBUSY && trialGpu(4)==EINVAL);
    assert(!slumberTestSysctl(nullptr,nullptr,0,&q) && readValue==0);
    assert(!pulse(0) && !posted && awakeProof==7);
}
static uint64_t shift=20000000000ull;
constexpr unsigned combo=UsbC|WifiB;
static void book(unsigned parts,unsigned mode,unsigned grade,unsigned seconds=60){
    selectParts(parts,0,seconds);
    if(mode) assert(!trialGpu(mode) && current()==mode);
    if(grade==3){
        assert(set(3)==EPERM);
        assert(!set(gCycle.seq,1));
    }
    if(grade)assert(!set(grade));
}
static void run(unsigned index,unsigned parts=0,unsigned mode=0,unsigned grade=0,bool early=false,
                unsigned fail=0){
    const auto &t=captures[index];
    shift+=5000000000ull;
    const uint64_t move=shift-t.prep;
    loadEdge(t,0);
    ticks=shift-1000000;clockSec=t.rtc;detached=index!=0;
    unsigned oldSeal=sealCount, oldBegin=begins, oldWake=wakes, oldChecks=readyChecks;
    book(parts,mode,grade);
    if(early)wifi(parts);
    failedDown=fail==1;
    failedUp=fail==5;
    unproven=fail==7;
    rejected=fail==8;
    if(fail==6) awakeProof=1;
    ticks=shift;
    tb710fu_lpm_before_sleep();
    auto &c=gCycle;
    assert(!pending(nextNotice()) && !current() && c.gpuMode==mode);
    assert(!gExperiment && !gDevices && !gBClaim && !gConfirmedSeq && !gGpuMode);
    assert(pulse(1)==EBUSY && trialGpu(1)==EBUSY);
    if(fail==1 || fail==6 || fail==8) {
        assert(c.veto==LpmGpu && !c.depth && !c.armed && seconds==2);
        assert(begins==oldBegin+(fail==1));
        cancel();idle();
        assert(!preparedSeq && !c.undo && !gPoison);
        assert(wakes==oldWake+(fail==1));
        failedDown=false;awakeProof=7;
        return;
    }
    assert(!c.veto && c.depth==3 && c.armed && c.rtcStart==t.rtc);
    if(!early)wifi(parts);
    if(fail==2){
        cancel();idle();
        assert(c.veto==LpmCancelled && !c.undo && !gPoison && c.gpuRestored);
        assert(!preparedSeq && wakes==oldWake+1);
        return;
    }
    at(t.priority+move);
    PrepareNotice::observe(nullptr,nullptr,kIOMessageSystemWillSleep,nullptr,nullptr,0);
    at(t.masked+move);clockSec=t.now;
    tb710fu_lpm_enter_masked();
    assert(c.ok && c.maskedAt==t.masked+move && !c.veto);
    assert(c.gpuHeld==bool(parts&GpuA) && sealCount==oldSeal+unsigned(c.gpuHeld));
    assert(!mode || (c.gpuAttempt && !sealed && !c.gpuHeld && preparedMode==mode));
    unsigned count=grade==3?7u:3u+grade;
    assert(gLastVotesRc==int(count));
    for(unsigned j=0;j<count;++j){
        unsigned addr=kRscTcs+5*gRscLayout.tcs_stride+j*gRscLayout.cmd_stride+gRscLayout.cmd_data;
        assert(rsc[addr/4]==wakeWords[j]);
    }
    if(fail==3 || fail==4){
        wrongAck=fail==3; rails=fail!=4;
        assert(!tb710fu_lpm_entry_ok() && (wrongAck ? c.veto==LpmGpu : c.expError==GpuSeal));
        assert(!tb710fu_lpm_fallback() && !c.calls);
        wrongAck=false;rails=true;
    }else{
        assert(tb710fu_lpm_entry_ok());
        assert(!mode || readyChecks>oldChecks+1);
        at(t.invoke+move);tb710fu_lpm_boundary(1);
        at(t.returned+move);tb710fu_lpm_boundary(2);
        ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
        clockSec=t.goal;alarm[0x104/4]=2;reg[0x18]=2;
        assert(tb710fu_lpm_pmic_should_wake()==2);
    }
    loadEdge(t,1);at(c.begin+t.span);
    tb710fu_lpm_exit_masked();
    assert(!sealed && !gUfsState.parked && parks==exits && !gVotesActive && wakes==oldWake);
    tb710fu_lpm_devices_finish();
    assert(!mode || preparedSeq==c.seq);
    bComplete=1;
    tb710fu_lpm_after_wake();tb710fu_lpm_complete();
    assert(wakes==oldWake+!!mode && begins==oldBegin+!!mode);
    assert(!gFinishDevices && !aHeld && !cHeld && !mm && !preparedSeq);
    idle();
    if(fail==5){
        assert((c.undo&LpmGpuRestore) && !c.ok && (gPoison&LpmGpuRestore));
        assert(Journal::get(Journal::Stage)==Journal::RestoreFailed && control(300060)==EBUSY);
        return;
    }
    assert(!gPoison && !c.undo && c.gpuRestored==bool(mode));
    if(unproven) assert(!c.ok && c.veto==LpmGpu && proofs.lastSeq!=c.seq);
    if(!fail){
        assert(c.ok && c.end-c.begin==t.span && c.rscRestored==15 && !c.deviceError && !c.expError);
        assert(delta(0,t.span).valid && delta(0,t.span).ticks==t.apss);
        assert(!strcmp(subFailure(1,t.span),"active_boundary"));
        if(parts || mode) assert(proofs.lastSeq==c.seq && proofs.lastGpu==mode);
    }
    sysctl_req q{};
    assert(!partsStatus(nullptr,nullptr,0,&q));
    if(mode) assert(strstr(q.text,"gpu_attempt=1 gpu_restored=1"));
    else assert(!strstr(q.text,"gpu_"));
    reg[0x18]=0;alarm[0x104/4]=0;
}
int main(){
    init();hasDsp=true;
    stats[18]=0x64736f61;stats[26]=0x64737863;stats[34]=0x20726464;
    gDdrTable.clear();gDdrTable.add(0x50000,kVoteNone,wakeWords[0]);
    gDdrTable.add(0x50004,kVoteNone,wakeWords[1]);gDdrTable.add(0x50068,kVoteNone,wakeWords[2]);
    checkPulse();
    run(0);
    run(1,GpuA);
    run(2,UsbC);
    run(3,WifiB,0,0,true);
    run(4,combo|GpuA,0,3);
    assert(!begins && !wakes && proofs.singles==7 && history.passed==1);
    sysctl_req legacy{};
    assert(!partsStatus(nullptr,nullptr,0,&legacy));
    assert(!strcmp(legacy.text,"v=1 seq=5 c=1 b=1 a=1 grade=3 error=0 undo=0 done=7 singles=7 verified=5"));
    assert(!control(300060) && trialGpu(1)==0 && current()==1);
    assert(part(GpuA,1)==EBUSY && part(WifiB,2)==EBUSY && part(WifiB,3)==EBUSY);
    assert(!trialGpu(0) && !part(GpuA,1) && trialGpu(2)==EBUSY);
    assert(!control(0) && !current());
    assert(!control(300060) && !trialGpu(2) && !control(0) && !current());
    assert(!control(300060) && !trialGpu(2) && !gBClaim);
    tb710fu_lpm_complete(false); // old HasPoweredOn after key-worker wake
    assert(current()==2 && gTicket==300060 && !begins);
    tb710fu_lpm_complete(true);
    assert(!gGpuMode && !gTicket && !current() && !begins); // cancel before WillSleep
    assert(!control(300060) && !trialGpu(2));ticks+=61*hz;
    assert(!current());tb710fu_lpm_before_sleep();
    assert(gCycle.veto==LpmExpired && !gCycle.gpuAttempt && seconds==2);
    cancel();idle();
    assert(!control(300030) && trialGpu(1)==EBUSY && !control(0));
    assert(!control(300060) && !part(WifiB,1) && !trialGpu(1));
    wifi(WifiB); assert(trialGpu(0)==EBUSY);
    tb710fu_lpm_complete(false);
    assert(gBClaim && current()==1 && gTicket==300060);
    tb710fu_lpm_complete(true);
    assert(!gBClaim && !current() && !gGpuMode && !gTicket);
    run(3,WifiB); // refresh the reviewed sequence after the expired trial
    run(4,combo,1,3,true);
    assert(!control(301800) && trialGpu(2)==EBUSY && !control(0));
    book(combo,1,3,1800);assert(!control(0));
    run(4,combo,2,3);
    assert(!control(301800) && trialGpu(1)==EBUSY && !control(0));
    book(combo,2,3,1800);assert(!control(0));
    assert(history.passed==1 && proofs.singles==7);
    for(unsigned grade:{1u,2u,3u})run(4,combo,1,grade,true);
    run(4,combo,2,3,false,4);
    for(unsigned fail:{0u,1u,2u,3u,6u,7u,8u})run(4,0,2,0,false,fail);
    run(4,0,1,0,false,5);
    puts("PL390 PM verified");
}
"""

if __name__ == '__main__':
    unittest.main()
