"""Exercise the real sleep handlers with the board GPR encoder and a faulting queue."""
from pathlib import Path
import os
import shlex
import subprocess
import tempfile
import unittest

AUDIO = Path(__file__).resolve().parents[1] / "package" / "Tb710fuAudio"


def extract(file, start, stop):
    text = (AUDIO / file).read_text(encoding="utf8")
    offset = text.index(start)
    return text[offset:text.index(stop, offset)]


class AudioSleep(unittest.TestCase):
    def test_queue_ownership(self):
        driver, service = "Tb710fuAudio.cpp", "Tb710fuAudioService.cpp"
        text = r"""
#include <cassert>
#include <cstdio>
#include "Tb710fuAudioEngine.h"
static bool held, ringHeld;
void tb710fu_graph_retire_reads(Tb710fuAudioGraph *) {}
int tb710fu_graph_period(const Tb710fuAudioGraph *, int, uint32_t *) {
    assert(false && "suspended PCM reached the period allocator");
    return -1;
}
static void IOLockLock(bool *p){ assert(!held && !ringHeld); *p=true; }
static void IOLockUnlock(bool *p){ assert(held && !ringHeld); *p=false; }
static void IOSimpleLockLock(bool *p){ assert(held && !ringHeld); *p=true; }
static void IOSimpleLockUnlock(bool *p){ assert(held && ringHeld); *p=false; }
static void IOSleep(unsigned ms){ assert(!ringHeld && ms<=60); }
static void tb710fu_audio_note(const char*) {}
struct Amp { unsigned present=1,pairs=1,pair_errors=0,muted=0,address=0,output_enabled=1; };
static int tb710fu_amp_mute(Amp *p,int value){p->muted=value;return 0;}
struct Timer { void cancelTimeout(){} };
static unsigned calls, refuse, stopCount, prepares, starts, releases, requests;
static int enqueue(bool, const void *data, uint32_t bytes) {
    assert(held && !ringHeld);
    if (++calls==refuse) return -1;
    Tb710fuGprPacket p{};
    assert(tb710fu_gpr_decode(static_cast<const uint8_t*>(data),bytes,&p)==Tb710fuGprOk);
    assert(p.token);
    switch(p.opcode) {
    case TB710FU_AR_OP_GRAPH_STOP: ++stopCount; break;
    case TB710FU_AR_OP_GRAPH_START: ++starts; break;
    case TB710FU_AR_OP_GRAPH_PREPARE: ++prepares; break;
    case TB710FU_AR_OP_PRM_REQUEST: ++requests; break;
    case TB710FU_AR_OP_PRM_RELEASE: ++releases; break;
    default: assert(false);
    }
    return 0;
}
static auto tb710fu_power_link_send=&enqueue;
constexpr unsigned kAmpCount=4, kMessage=TB710FU_GPR_MAX_PACKET;
struct Tb710fuAudioDevice {
    Tb710fuAudioGraph graph{};
    Tb710fuAudioSharedHeader header{}, *sharedHeader=&header;
    bool playbackMap=true;
    unsigned micHwOk=1, micHwInitDone=1;
    int startStop(uint32_t, uint32_t);
    int commitPlayback(uint32_t);
    Tb710fuGraphConfig graphConfig{};
    struct { unsigned rate=48000,speakerChannels=4,speakerBits=32,enableCapture=1,stage=4; } options;
    bool *stateLock=&held,*ringLock=&ringHeld, idleArmed=true, link=true;
    unsigned stage=4,streamMask=0,graphLinkEpoch=5,linkEpoch=5,linkUp=1;
    unsigned speakerClockToken=1,micClockSent=1,micClockReady=7,micClockTokens[3]={2,3,4};
    unsigned ampEnableAttempts=0, ampEnableAfterUs=0, muted=0;
    Amp amp[kAmpCount];
    struct { struct { unsigned address; } geni; } i2c;
    Timer timer,*tick=&timer;
    unsigned ticks=0;
    bool drain=false;
    void serviceRing(){assert(held); if(drain) graph.data_count=0;}
    void startActiveTick(){assert(held); ++ticks;}
    bool linkReady();
    int pushPacket(const uint8_t*,uint32_t);
    unsigned sleepSuspend();
    void sleepResume();
    void requestSpeakerClock();
    void requestMicClocks(uint32_t);
"""
        text += extract("Tb710fuAudioService.h", "    struct {\n        uint32_t needed,", "    bool ioAudioFamily")
        text += "};\n"
        text += extract(service, "int Tb710fuAudioDevice::startStop(", "    const uint32_t stagingOffset")
        text += "    assert(false); return -1; }\n"
        text += extract(driver, "void Tb710fuAudioDevice::requestSpeakerClock", "static void micDelayUs")
        text += extract(driver, "void Tb710fuAudioDevice::requestMicClocks", "void Tb710fuAudioDevice::initMicHardware")
        text += extract(driver, "bool Tb710fuAudioDevice::linkReady", "void Tb710fuAudioDevice::serviceRing")
        text += extract(driver, "namespace {\n// Bits 0..3", "// Both scheduling paths")
        text += extract(service, "static Tb710fuAudioDevice *gAudioDevice", "static void startStreamingAudio")
        text += r"""
static Tb710fuAudioDevice dev;
static void reset() {
    dev=Tb710fuAudioDevice{};
    dev.tick=&dev.timer;
    dev.sharedHeader=&dev.header;
    dev.graph.handle=7;
    dev.graph.step=Tb710fuGraphRunning;
    dev.graph.gpr.next_token=4;
    gAudioDevice=&dev;
    calls=refuse=stopCount=prepares=starts=releases=requests=0;
    gAudioGraphStarting=gAudioParked=0;
    assert(!held && !ringHeld && !tb710fu_audio_sleep_ready());
}
int main() {
    tb710fu_audio_sleep_suspend();
    assert(tb710fu_audio_sleep_ready());
    tb710fu_audio_sleep_resume();
    reset();
    dev.stage=dev.options.stage=2;
    dev.graph.step=0; dev.graph.handle=0; dev.link=false; dev.speakerClockToken=dev.micClockSent=0;
    tb710fu_audio_sleep_suspend();
    assert(tb710fu_audio_sleep_ready() && !calls);
    tb710fu_audio_sleep_resume();
    reset();
    gAudioGraphStarting=1;
    tb710fu_audio_sleep_suspend();
    assert(!tb710fu_audio_sleep_ready() && !calls);
    for (unsigned fail=0; fail<=8; ++fail) {
        reset();
        refuse=fail;
        dev.amp[1].muted=1;
        tb710fu_audio_sleep_suspend();
        assert(tb710fu_audio_sleep_ready()==!fail);
        assert(dev.graph.sleeping && (fail || (stopCount==4 && releases==4)));
        assert(calls==(fail?fail:8));
        assert(dev.startStop(3,1)!=0 && !dev.streamMask);
        assert(dev.commitPlayback(0)!=0 && !held);
        dev.streamMask=1;
        assert(!dev.startStop(1,0) && !dev.streamMask);
        tb710fu_audio_sleep_resume();
        assert(!tb710fu_audio_sleep_ready() && !dev.graph.sleeping && dev.ticks==1);
        assert(stopCount==prepares && prepares==starts && releases==requests);
        assert(!dev.amp[0].muted && dev.amp[1].muted && dev.speakerClockToken && dev.micClockSent);
        assert(dev.micClockTokens[0] && dev.micClockTokens[1] && dev.micClockTokens[2]);
        tb710fu_audio_sleep_resume();
        assert(dev.ticks==1);
    }
    reset();
    dev.options.enableCapture=0; dev.micClockSent=0; dev.speakerClockToken=0;
    tb710fu_audio_sleep_suspend();
    assert(tb710fu_audio_sleep_ready() && stopCount==2 && !releases);
    tb710fu_audio_sleep_resume();
    assert(starts==2 && !requests);
    reset();
    dev.graph.data_count=1;
    tb710fu_audio_sleep_suspend();
    assert(!tb710fu_audio_sleep_ready() && !calls && dev.graph.data_count);
    tb710fu_audio_sleep_resume();
    assert(dev.graph.data_count && !dev.graph.sleeping);
    reset();
    dev.drain=true; dev.graph.data_count=1;
    tb710fu_audio_sleep_suspend();
    assert(tb710fu_audio_sleep_ready());
    dev.linkUp=0;
    assert(!tb710fu_audio_sleep_ready());
    ++dev.linkEpoch; dev.linkUp=1;
    assert(!tb710fu_audio_sleep_ready());
    tb710fu_audio_sleep_resume();
    assert(tb710fu_audio_sleep_fault() && !starts && !requests);
    reset();
    dev.linkUp=0;
    tb710fu_audio_sleep_suspend();
    assert(!tb710fu_audio_sleep_ready() && !calls);
    reset();
    tb710fu_audio_sleep_suspend(); refuse=9;
    tb710fu_audio_sleep_resume();
    assert(tb710fu_audio_sleep_fault() && !starts && !dev.ticks);
    tb710fu_audio_sleep_suspend();
    assert(!tb710fu_audio_sleep_ready());
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cpp = work / "test.cpp"
            cpp.write_text(text, encoding="utf8")
            objs = []
            for stem in ("Tb710fuGpr", "Tb710fuAudioReach"):
                obj = work / (stem + ".o")
                subprocess.run([*shlex.split(os.getenv("CC", "cc")), "-std=c11", "-c",
                                str(AUDIO / (stem + ".c")), "-o", str(obj)], check=True)
                objs.append(str(obj))
            exe = work / "audio-park"
            subprocess.run([*shlex.split(os.getenv("CXX", "c++")),
                            *shlex.split(os.getenv("CXXFLAGS", "")), "-std=c++17",
                            "-I", str(AUDIO), "-UNDEBUG", str(cpp), *objs, "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == "__main__":
    unittest.main()
