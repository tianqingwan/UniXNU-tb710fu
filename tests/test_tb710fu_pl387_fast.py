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


if __name__ == "__main__":
    unittest.main()
