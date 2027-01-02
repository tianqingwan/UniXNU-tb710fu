#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile the Iris PM owner and the board's existing dual-codec patch."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'package'
IRIS = PKG / 'Tb710fuIris'
MOCK = r"""
#include <cassert>
#include <cstdint>
#include <cstring>
struct Media { bool used; } gTable[2];
uint32_t gHead,gTail,deliveredTail;
@MEDIA@
unsigned startPhase=2,irisFrozen,irisEvidence;
int tb710fu_video_stats[24];
uint32_t tb710fu_video_smmu_fault;
enum {QcomIrisCoreInit=2};
struct Video {
    bool ready=true,voted=true;
    unsigned irqPending=0,recoveryAt=0,suspendAt=0;
    int lock=1;
    struct {unsigned usage=0,state=2,last_error=0;bool powered=false,suspended=true;void *sessions[8]={};}core;
    struct {bool configured=true,hardware_on=false,controller_on=false,hardware_off_done=true,controller_off_done=true;unsigned failed_step=0;}cc;
    struct {struct {uint64_t allocated=768*4096;}iova;}mmu;
    struct {uint64_t bytes=768*4096;}uc;
} v;
bool locked,masked;
unsigned polls,wakes,stopAt;
bool IOLockTryLock(int) {assert(!masked&&!locked);return locked=true;}
void IOLockLock(int) {assert(IOLockTryLock(1));}
void IOLockUnlock(int) {assert(locked&&!masked);locked=false;}
void IOLockWakeup(int,unsigned*,bool) {assert(locked&&!masked);++wakes;}
void IOSleep(unsigned n) {assert(!masked&&!locked&&n==1);if(++polls==stopAt) v.suspendAt=0;}
bool irisHeld() {return irisFrozen!=0;}
unsigned smemCalls;
int state=-3;
int peek(uint16_t host,uint16_t id,uint32_t *out,uint32_t n){
    assert(host==5&&id==607&&n==8); ++smemCalls;
    if(state<0)return state;
    if(!state)return 8;
    out[1]=1;out[2]=99;out[4]=state==1?98:101;
    if(state==3)out[7]=smemCalls;
    return 8;
}
auto tb710fu_adsp_smem_peek=peek;
enum : uint32_t { MmFree, MmCamera, MmSleep };
uint32_t gMmOwner;
bool gMmStopped=true;
struct { bool streamThreadExited=true,subsysMapped=true,clocksInit=true; int stopRc=0; } gCam;
@CAMERA@
auto tb710fu_lpm_mm_mxc_prepare=mxc_prepare;
#include "IrisSleep.inc"
void expectRefusal(unsigned reason){
    assert(!tb710fu_lpm_iris_hold(1));
    assert(tb710fu_lpm_iris_status() & reason);
    assert(!locked&&!irisHeld()&&!tb710fu_lpm_iris_idle());
}
int main(){
    using namespace IrisSleep;
    // PL390 Cold desktop.json. UC pages persist when all dynamic buffers are gone.
    tb710fu_video_stats[3]=tb710fu_video_stats[4]=37;
    gMmOwner=MmCamera;
    assert(!tb710fu_lpm_mm_hold());
    gMmOwner=MmFree;gCam.stopRc=1;
    assert(!tb710fu_lpm_mm_hold());gCam.stopRc=0;
    assert(tb710fu_lpm_mm_hold());
    assert(tb710fu_lpm_iris_hold(0)&&irisFrozen==Held&&gCam.clocksInit&&v.cc.configured);
    assert(!tb710fu_lpm_iris_hold(1)&&tb710fu_lpm_iris_idle()&&!smemCalls);
    tb710fu_lpm_iris_release();tb710fu_lpm_iris_release();
    assert(wakes==1&&!irisHeld());
    gTable[1].used=true;expectRefusal(IrisSleep::Media);gTable[1].used=false;
    ++gHead;expectRefusal(IrisSleep::Media);++gTail;expectRefusal(IrisSleep::Media);++deliveredTail;
    v.core.sessions[0]=&v;expectRefusal(Sessions);v.core.sessions[0]=nullptr;
    tb710fu_video_stats[17]=1;expectRefusal(Dma);tb710fu_video_stats[17]=0;
    v.mmu.iova.allocated+=4096;expectRefusal(Dma);v.mmu.iova.allocated-=4096;
    v.recoveryAt=7;expectRefusal(Pending);v.recoveryAt=0;
    v.core.usage=1;expectRefusal(Pending);v.core.usage=0;
    v.core.powered=true;expectRefusal(Core);v.core.powered=false;
    v.cc.controller_off_done=false;expectRefusal(Domain);v.cc.controller_off_done=true;
    v.cc.hardware_off_done=false;expectRefusal(Domain);v.cc.hardware_off_done=true;
    tb710fu_video_smmu_fault=1;expectRefusal(Fault);tb710fu_video_smmu_fault=0;
    ++tb710fu_video_stats[3];expectRefusal(Interrupt);++tb710fu_video_stats[4];
    v.irqPending=1;expectRefusal(Interrupt);v.irqPending=0;
    state=-22;expectRefusal(Cdsp);state=2;expectRefusal(Cdsp);state=3;expectRefusal(Cdsp);
    state=1;gCam.subsysMapped=false;expectRefusal(Camera);gCam.subsysMapped=true;
    stopAt=polls+3;v.suspendAt=1;
    assert(tb710fu_lpm_iris_hold(1)&&polls==stopAt&&!gCam.clocksInit&&!v.cc.configured);
    assert(irisFrozen==(Held|Mxc|CdspSleeping)&&!locked);
    masked=true;
    assert(tb710fu_lpm_iris_idle());
    state=-3;assert(!tb710fu_lpm_iris_idle()&&(tb710fu_lpm_iris_status()&Cdsp));
    masked=false;
    tb710fu_lpm_iris_release();
    assert(tb710fu_lpm_iris_hold(1)&&irisFrozen==(Held|Mxc|CdspUnreported));
    masked=true;
    assert(tb710fu_lpm_iris_idle());
    ++tb710fu_video_stats[3];assert(!tb710fu_lpm_iris_idle());
    masked=false;
    assert(irisHeld()); // no autonomous thaw on an incomplete WAKE
    tb710fu_lpm_iris_release();tb710fu_lpm_mm_release();
    assert(!irisHeld()&&gMmOwner==MmFree&&wakes==3);
}
"""


class Multimedia(unittest.TestCase):
    def test_reservation(self):
        with tempfile.TemporaryDirectory() as td:
            stage = Path(td) / 'patched'
            shutil.copytree(IRIS / 'qcom-iris', stage)
            for p in ['caihong-hfi-queues.patch','caihong-vpu33.patch']:
                subprocess.run(['patch','--batch','--quiet','--fuzz=0','-p1','-i',str(ROOT/'patches/iris33'/p)],
                               cwd=stage,check=True,timeout=15)
            source = (stage / 'kernel/IrisMedia.cpp').read_text()
            media = source[source.index('extern "C" bool tb710fu_iris_media_idle_locked'):source.index('int iris_media_open(')]
            entry = source[source.index('int iris_media_open('):source.index('int iris_media_close(')]
            self.assertLess(entry.index('IOLockLock(lock())'), entry.index('!QcomIrisDeviceReady()'))
            self.assertLess(entry.index('!QcomIrisDeviceReady()'), entry.index('m->used = true'))
            self.assertIn('m->encoder =', entry)
            cam = (PKG / 'Tb710fuCamera/Tb710fuCamera.cpp').read_text()
            cam = cam[cam.index('extern "C" void tb710fu_lpm_mm_release('):cam.index('extern "C" void tb710fu_camera_start(')]
            body = MOCK.replace('@MEDIA@',media).replace('@CAMERA@',cam.replace('tb710fu_lpm_mm_mxc_prepare','mxc_prepare'))
            exe = Path(td) / 'mm'
            subprocess.run(['c++','-std=c++17','-O1','-Wall','-Wextra','-Werror','-I',str(IRIS),
                            '-fsanitize=address,undefined','-fno-sanitize-recover=all','-no-pie',
                            '-x','c++','-','-o',str(exe)],input=body,text=True,check=True,timeout=30)
            subprocess.run([str(exe)],check=True,timeout=10)

    def test_off_receipts(self):
        driver = (IRIS / 'Tb710fuIrisVideo.cpp').read_text()
        self.assertEqual(driver.count('while (irisHeld()) IOLockSleep('), 2)
        subprocess.run(['cc','-std=c11','-Wall','-Wextra','-Werror','-fsyntax-only',str(IRIS/'PadIrisClock.c')],check=True)


if __name__ == '__main__':
    unittest.main()
