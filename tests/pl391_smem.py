#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the actual CDSP lookup and C parser against private/global SMEM pairs."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ADSP = Path(__file__).resolve().parents[1] / 'package/Tb710fuAdsp'
HARNESS = r"""
#include "QcomSmem.h"
#include <cassert>
#include <cstring>
uint32_t mem[0x4000/4];
QcomSmem gSmem{reinterpret_cast<uint8_t *>(mem),sizeof(mem)};
struct {bool va;} gSmemW{true};
@PEEK@
enum Row {Absent, Missing, Good, BadPartition, BadCanary, Short, Misaligned, BadPadding, End};
void make(unsigned index, int row) {
    if(row==Absent) return;
    const unsigned p=0x1000*(index+1), e=0x3020+48*index;
    const uint32_t hosts=index ? 0xfffefffeu : 5u<<16;
    auto put=[](unsigned at,uint32_t val){qcom_smem_write32(&gSmem,at,val);};
    put(e,p); put(e+4,0x1000); put(e+12,hosts); put(e+16,64);
    put(p,row==BadPartition ? 0 : 0x54525024); put(p+4,hosts); put(p+8,0x1000);
    put(p+12,32); put(p+16,0x1000);
    if(row==Missing) return;
    put(p+12,80+(row==Misaligned));
    put(p+32,(607u<<16)|(row==BadCanary ? 0 : 0xa5a5u)); put(p+36,32);
    put(p+40,row==BadPadding ? 33u : row==Short ? 1u : row==Misaligned ? 1u<<16 : 0u);
    put(p+48,index+1);
}
void setup(int local,int global) {
    memset(mem,0,sizeof(mem));
    mem[0x3000/4]=0x434f5424; mem[0x3004/4]=1; mem[0x3008/4]=2;
    make(0,local); make(1,global);
}
int main(){
    for(int l=Absent;l<End;++l) for(int g=Absent;g<End;++g) {
        setup(l,g);
        uint32_t out[8]={99};
        const int chosen=l<=Missing ? g : l;
        const int expected=chosen<=Missing ? -3 : chosen==Good ? 8 : -22;
        assert(tb710fu_adsp_smem_peek(5,607,out,8)==expected);
        assert(out[0]==(expected==8 ? (l==Good ? 1u : 2u) : 99u));
    }
    uint32_t out[8]={};
    setup(Absent,Absent);
    assert(tb710fu_adsp_smem_peek(19,607,out,8)==-2);
    setup(BadPartition,Good);
    assert(tb710fu_adsp_smem_peek(5,606,out,8)==-3);
    setup(Absent,BadCanary);
    assert(tb710fu_adsp_smem_peek(19,607,out,8)==-3);
    setup(Good,Good);
    mem[0x3000/4]=0;
    assert(tb710fu_adsp_smem_peek(5,607,out,8)==-22);
    assert(tb710fu_adsp_smem_peek(2,606,out,8)==-2);
}
"""


class Smem(unittest.TestCase):
    def test_private_and_global(self):
        driver = (ADSP / 'Tb710fuAdsp.cpp').read_text()
        peek = driver[driver.index('extern "C" int tb710fu_adsp_smem_peek('):].split('\n}', 1)[0] + '\n}'
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / 'smem'
            flags = ['-Wall', '-Wextra', '-Werror', '-O1', '-fsanitize=address,undefined',
                     '-fno-sanitize-recover=all']
            obj = Path(td) / 'parser.o'
            subprocess.run(['cc', '-std=c11', *flags, '-c', str(ADSP / 'QcomSmem.c'),
                            '-o', str(obj)], check=True, timeout=20)
            subprocess.run(['c++', '-std=c++17', *flags, '-no-pie', '-I', str(ADSP), str(obj),
                            '-x', 'c++', '-', '-o', str(exe)], input=HARNESS.replace('@PEEK@', peek),
                           text=True, check=True, timeout=20)
            subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == '__main__':
    unittest.main()
