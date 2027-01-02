#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise PL391's actual dispatch guards, separating mailbox and direct Busy."""
import ast
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GPU = ROOT / 'package/Tb710fuA750'
BUILDER = ROOT / 'scripts/build-tb710fu-a750.py'


def view(out):
    spec = importlib.util.spec_from_file_location('builder', BUILDER)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    main = next(n for n in ast.parse(BUILDER.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='main')
    start,end = [i for i,n in enumerate(main.body) if isinstance(n,ast.Assign)
                 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in ('publish_replacements','gen_publish')]
    supplied = os.environ.get('TB710FU_ADRENO740')
    adreno = Path(supplied) if supplied else out
    if not supplied:
        (adreno/'NativeAdrenoPublish.cpp').write_text(
            '        g.fence_call=g.wake_lock?thread_call_allocate(fenceCall,nullptr):nullptr;\n'
            'static void waitRetireIdleLocked()\n'
            '    if(method==NativeAdrenoMethodSetMetadata && input && input_size==sizeof(NativeAdrenoAbiMetadata)) {\n'
            '        if(is_submit || method==NativeAdrenoMethodWaitFence)\n            publishSharedStatus();\n'
            '            IOLockLock(g.lock);\n            AGXDeviceUserClient *owner=gMailboxOwner;\n'
            '            if(!status)memcpy(const_cast<uint32_t *>(gMailboxWords)+0x200,output,out_size);')
    ctx = dict(make_compile_view=builder.make_compile_view,adreno=adreno,out=out)
    exec(compile(ast.Module(body=main.body[start:end+1],type_ignores=[]),str(BUILDER),'exec'),ctx)
    return ctx['gen_publish'].read_text()


PROGRAM = r"""
#include <cassert>
#include <cstring>
#include "SlumberControl.h"
#include "SlumberDispatch.h"
#include "SlumberGate.h"
static uint64_t ticks=0;
uint64_t slGateTicks(){return ++ticks;}
static uint64_t gSlTicket=0,gGpuGate=0,kSlToken=1ull<<62,gGpuSleepEpoch=5,gGpuSleepAck=6;
static SlGate::Recorder gSlGate{};
enum {NativeAdrenoMethodSubmit=1,NativeAdrenoMethodSubmitManifest=2,NativeAdrenoMethodSubmitManifestFlex=3,kIOReturnBusy=50};
struct Client { bool kernel_; char name_[22]; };
bool isRenderServer(const char *name,size_t n){return !strncmp(name,"WindowServer",n);}
@API@
@METHODS@
int direct(Client *connection,unsigned method) {
@DIRECT@
    return 0;
}
int mailbox(unsigned method){
    int status=0;
@MAILBOX@
    return status;
}
int main(){
    using namespace SlControl;
    Client ws{false,"WindowServer"}, offscreen{false,"other"}, kernel{true,"WindowServer"};
    assert(!tb710fu_a750_slumber_busy());
    for (State s:{Pending,Running,Parked,Waking}) {
        gSlTicket=pack(21,2,s);
        assert(tb710fu_a750_slumber_busy());
    }
    gSlTicket=0;gGpuGate=kSlToken;
    assert(tb710fu_a750_slumber_busy());
    gGpuGate=0;
    assert(!direct(&ws,2)&&!mailbox(1));
    gSlTicket=pack(21,2,Running);
    tb710fu_a750_dispatch_accepted();
    gSlGate.begin();
    assert(SlDispatch::close(false));tb710fu_a750_dispatch_closed();
    assert(direct(&offscreen,1)==kIOReturnBusy);
    assert(direct(&ws,0)==kIOReturnBusy);
    assert(mailbox(2)==kIOReturnBusy);
    assert(direct(&kernel,2)==kIOReturnBusy);
    assert(direct(&ws,3)==kIOReturnBusy);
    SlDispatch::open();
    auto d=gSlGate.finish(slGateTicks());
    assert(d.accepted==1&&d.close==2&&d.first==3&&d.wsFirst==4&&d.open==8);
    assert(d.count==5&&d.ws==3&&d.mailbox==1&&d.wsSubmit==2&&d.attempts==1&&!d.lost);
    assert(!direct(&ws,3));
    ++gGpuSleepEpoch;
    gSlGate.begin();tb710fu_a750_dispatch_closed();
    assert(gSlGate.reserve());tb710fu_a750_dispatch_busy(true,true,true);gSlGate.drop();
    auto next=gSlGate.finish(0);
    assert(!next.accepted&&!next.ws&&!next.wsFirst&&next.lost==1&&!next.open);
}
"""


class GateBusy(unittest.TestCase):
    def test_actual_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            stage=Path(temp)
            code=view(stage)
            api=(GPU/'SlumberApi.inc').read_text()
            def part(s,start,stop):
                p=s.index(start)
                return s[p:s.index(stop,p)]
            head = r"""
#include <cstdint>
#include <initializer_list>
uint64_t mach_absolute_time(){return 0;}
void absolutetime_to_nanoseconds(uint64_t,uint64_t *n){*n=0;}
void IOSleep(unsigned){}
"""
            body=PROGRAM.replace('@API@',part(api,'extern "C" int tb710fu_a750_slumber_busy','extern "C" int tb710fu_a750_slumber_poisoned'))
            body=body.replace('@METHODS@',part(code,'static inline bool tbIsSubmit','extern "C" int tb710fu_a750_publish_try_lock'))
            body=body.replace('@DIRECT@',part(code,'\n    SlDispatch::Guard dispatch;','    if(method==NativeAdrenoMethodSetMetadata'))
            body=body.replace('@MAILBOX@',part(code,'\n            SlDispatch::Guard dispatch;','            else {'))
            self.assertIn('if (!testing) tb710fu_a750_dispatch_closed();',code)
            self.assertIn('if(is_submit && !status) tb710fu_a750_dispatch_accepted();',code)
            exe=stage/'dispatch'
            subprocess.run(['c++','-std=c++17','-Wall','-Werror','-Wextra','-O1','-I',str(GPU),
                            '-fsanitize=address,undefined','-fno-sanitize-recover=all','-no-pie','-x','c++','-','-o',str(exe)],
                           input=head+body,text=True,timeout=35,check=True)
            subprocess.run([str(exe)],check=True,timeout=10)


if __name__=='__main__':
    unittest.main()
