#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run the production capture and both sysctls in the LPM host fixture."""
import unittest
import test_tb710fu_lpm377 as host

BODY = r"""
using TbSleep::StatsRaw::DdrTable;
using TbSleep::StatsRaw::Edge;
using TbSleep::StatsRaw::change;
using TbSleep::Rpmh::Hz;
static void checkDdr() {
    uint32_t a[256]={};
    auto *b=a+0xb8/4;
    DdrTable d{};
    unsigned reads=0;
    auto read=[&](unsigned off) {
        ++reads;
        assert(off>=0xb8 && off<0x200 && !(off%4));
        return a[off/4];
    };
    auto fails=[&](const char *s) {
        d.read(1,true,read);
        assert(d.error && !strcmp(d.error,s));
    };
    d.read(1,false,read);
    assert(!reads && !strcmp(d.error,"map_failed"));
    fails("magic");
    assert(reads==1);
    b[0]=DdrTable::Magic;
    fails("size"); b[1]=21; fails("size");
    assert(reads==5);
    auto stable=[&](char first,char second){
        d.read(1,true,read);
        assert(!d.error && d.kind(0)==first && d.kind(1)==second);
    };
    b[1]=2;b[2]=0xd0;b[6]=0x0100;stable('L','U');
    b[6]=0x00300121;stable('L','U');
    b[6]=0xd0;stable('D','D');
    b[2]=0x12340101;b[6]=0x56780101;stable('D','D');
    b[2]=0x100d0;stable('U','F');
    b[2]=0xd0;b[3]=UINT32_MAX;stable('S','F');
    b[3]=3;b[4]=90;
    for (auto bad : {0xb8u,0xbcu,0xc4u,0xdcu}) {
        unsigned count=0;
        d.read(1,true,[&](unsigned off) { return read(off)+(off==bad && ++count==2); });
        assert(d.error && !strcmp(d.error,"unstable"));
    }
    d.read(1,true,read);assert(!d.error);
    DdrTable t=d;
    t.at=2;
    auto tmp=t.rows[0];t.rows[0]=t.rows[1];t.rows[1]=tmp;
    assert(!strcmp(d.compare(t),"flat"));
    t.rows[1].count++;
    assert(!strcmp(d.compare(t),"lpm"));
    t.rows[0].ticks++;
    assert(!strcmp(d.compare(t),"both"));
    t.rows[1].count--;
    assert(!strcmp(d.compare(t),"freq"));
    t.rows[1].ticks--;
    assert(!strcmp(d.compare(t),"regressed"));
    t.rows[1].name=0x11;
    assert(!strcmp(d.compare(t),"layout"));

    // A stable 19-row image with unknown vendor extensions, quarantined
    // sentinel values and duplicate plan IDs. No guesses about their names.
    b[1]=19;
    for (unsigned i=0;i<19;++i) {
        b[2+4*i]=((400+i)<<16)|0x100|i;
        b[3+4*i]=10+i;b[4+4*i]=900;b[5+4*i]=0;
    }
    b[2]=0xd0;b[6]=0x12340004;b[10]=0xd1;b[14]=0x99990104;
    b[23]=UINT32_MAX;b[28]=b[29]=UINT32_MAX;
    d.read(1,true,read);
    assert(!d.error && d.usable()==13 && d.kind(0)=='L' && d.kind(1)=='U');
    assert(d.kind(2)=='U' && d.kind(3)=='D' && d.kind(4)=='D');
    assert(d.kind(5)=='S' && d.kind(6)=='S' && d.frequency(18) && !d.frequency(19));
    t=d;t.at=2;t.rows[1].ticks++;
    assert(!strcmp(d.compare(t),"partial_flat"));
    t.rows[18].ticks++;
    assert(!strcmp(d.compare(t),"partial_freq"));
    t.rows[0].count++;
    assert(!strcmp(d.compare(t),"partial_both"));
    t.rows[18].ticks--;
    assert(!strcmp(d.compare(t),"partial_lpm"));
    t.rows[18].ticks--;
    assert(!strcmp(d.compare(t),"regressed"));
    t=d;t.at=2;t.count=20;t.rows[19]={0x10200001,2,3};
    tmp=t.rows[0];t.rows[0]=t.rows[19];t.rows[19]=tmp;
    assert(!strcmp(d.compare(t),"partial_flat"));
    d.at=3;assert(!strcmp(t.compare(d),"partial_flat"));
    d.count=21;assert(!d.frequency(0) && !strcmp(t.compare(d),"invalid"));
    d.count=1;d.rows[0].name=0x33;assert(!strcmp(t.compare(d),"invalid"));

    b[1]=20;
    for (unsigned i=0;i<20;++i) {
        b[2+4*i]=0xffff0100u+i;
        b[3+4*i]=b[4+4*i]=b[5+4*i]=0xfffffffeu;
    }
    d.read(1,true,read);assert(!d.error);
    char buf[2560];
    TbSleep::StatsRaw::Text out{buf,sizeof(buf),175};
    d.at=UINT64_MAX;
    out.ddr('p',d);out.ddr('f',d);out.ddr('l',d);
    assert(out.used<sizeof(buf));
    d.rows[0].name=UINT32_MAX;
    out.used=175;
    out.ddr('p',d);out.ddr('f',d);out.ddr('l',d);
    assert(out.used<sizeof(buf) && strstr(buf+175," l_flags=SFFFFFFFFFFFFFFFFFFF"));
    TbSleep::StatsRaw::Text small{buf,10,0};small.ddr('p',d);
    assert(small.used==small.cap);
}

static void checkSlots() {
    uint32_t a[256]={};
    auto *w=a+18;
    w[0]=0x20726464;w[8]=0x44535843;w[16]=0x64736f61;
    Edge before{},after{};
    unsigned reads=0;
    auto load=[&](unsigned off){assert(off>=0x48 && off<0xa8);++reads;return a[off/4];};
    before.read(1,true,load);
    assert(reads==48 && before.raw.attempts==1 && before.raw.words[8]==0x44535843);
    after.read(2,true,load);
    assert(!strcmp(change(before,after,0,Hz),"zero"));
    w[9]=1;w[10]=1;w[12]=101;w[14]=100;
    after.read(3,true,load);
    assert(!strcmp(change(before,after,0,Hz),"growth"));
    Edge copy=after;copy.value.clock++;
    assert(!strcmp(change(after,copy,0,Hz),"flat"));
    w[0]=w[8];after.read(4,true,load);
    assert(!strcmp(change(before,after,0,Hz),"duplicate"));
    assert(!strcmp(change(before,after,1,Hz),"missing"));
    w[0]=0x00524444; w[12]=0;
    after.read(5,true,load);
    assert(!strcmp(change(before,after,0,Hz),"active_boundary"));
    w[12]=101;w[14]=1;
    after.read(6,true,load);
    assert(!strcmp(change(before,after,0,Hz),"interval"));
    unsigned n=0;
    after.read(7,true,[&](unsigned off) { return load(off)+(off==0x48 ? ++n:0); });
    assert(after.raw.attempts==3 && !strcmp(change(before,after,0,Hz),"unstable"));
    n=0;
    after.read(8,true,[&](unsigned off) { return load(off)+(off==0x48 && ++n==2); });
    assert(after.raw.attempts==2 && after.raw.words[0]==w[0]);
    after.read(9,false,load);
    assert(!strcmp(change(before,after,0,Hz),"map_failed"));
}

static void raw(int ddr,const char *part) {
    sysctl_req req{};
    assert(!rawStatsSysctl(nullptr,nullptr,ddr,&req));
    if(!strstr(req.text,part)) {fprintf(stderr,"missing %s: %s\n",part,req.text);abort();}
}
int main(){
    checkDdr();checkSlots();
    init();
    raw(0,"seq=0 ");raw(1,"p=none f=none l=none");
    assert(control(1,rawStatsSysctl)==EPERM);
    stats[18]=0x20524444;stats[26]=0x44535843;stats[34]=0x64736f61;
    auto *u=stats+0xb8/4;
    u[0]=DdrTable::Magic;u[1]=1;u[2]=0xd0;
    hasDsp=true;dsp[1]=1;dsp[2]=10;dsp[4]=9;
    assert(!control(300015));
    tb710fu_lpm_before_sleep();
    sysctl_req req{};
    assert(rawStatsSysctl(nullptr,nullptr,0,&req)==EBUSY);
    tb710fu_lpm_enter_masked();assert(tb710fu_lpm_entry_ok());
    assert(rawStatsSysctl(nullptr,nullptr,1,&req)==EBUSY);
    ticks+=15*Hz;
    ++smem[1];smem[2]=4;smem[4]=104;smem[6]+=100;
    ++armcpu_sleep_deep[1];++armcpu_sleep_deep[3];
    ++u[3];u[4]=500;
    finish();
    raw(0,"late=early pm=zero,zero,zero inner=zero,zero,zero delayed=none,none,none");
    raw(0,"e0=20524444,0,0,0,0 e1=44535843,0,0,0,0");
    raw(0,"adsp=active_boundary adsp0=active,0,1,a,9,0");
    raw(0,"apss=ok ");raw(1,"synced=0 pm=lpm delayed=none");
    ticks+=Hz;
    stats[27]=1;stats[28]=1;stats[30]=101;stats[32]=100;
    raw(0,"late=ok pm=zero,zero,zero inner=zero,zero,zero delayed=growth,zero,zero");
    raw(0,"l1=44535843,1,1,65,64");
    raw(1,"delayed=flat");
    raw(1,"l_rows=d0,1,1f4");
    journalCheck("cxsd_valid=1 cxsd_count=0 cxsd_ticks=0");
    assert(!ddrStatsSysctl(nullptr,nullptr,0,&req) && !strcmp(req.text,"empty"));
    u[1]=2; u[6]=(1234u<<16)|0x102; u[7]=9; u[8]=19200;
    assert(!ddrStatsSysctl(nullptr,nullptr,0,&req) && !strcmp(req.text,"1234MHz:9(1ms) "));
    u[1]=3;u[10]=0xdead0212;u[11]=45;u[12]=0x11223344;
    assert(!ddrStatsSysctl(nullptr,nullptr,0,&req) && !strcmp(req.text,"1234MHz:9(1ms) "));
    raw(1,",partial,a1157a75,3 l_rows=d0,1,1f4/4d20102,9,4b00/dead0212,2d,11223344 l_flags=LFU");
    u[10]=0xabcd0102;
    assert(!ddrStatsSysctl(nullptr,nullptr,0,&req) && !strcmp(req.text,"empty"));
    raw(1," l_flags=LDD");
    u[0]=0;
    stats[0x100/4]=0x12340100;
    assert(!ddrStatsSysctl(nullptr,nullptr,0,&req) && !strcmp(req.text,"empty"));
    tb710fu_lpm_before_sleep();tb710fu_lpm_complete();
    raw(0,"stage=7 ");raw(0,"e=none r=none f=none l=none");
    raw(1,",magic,0,0 f=none l=none");
    raw(0,"adsp0=none");
    auto &a=gCycle.first[1], &b=gCycle.last[1];
    a={10,20,10,1,2,true,nullptr};b={30,40,20,2,2,true,nullptr};
    assert(!subFailure(1,100) && delta(1,100).valid);
    assert(!strcmp(subFailure(1,1),"out_of_range"));
    b.type++;assert(!strcmp(subFailure(1,100),"type"));b.type--;
    b.ticks=1;assert(!strcmp(subFailure(1,100),"regressed"));
    b.ticks=11;assert(!strcmp(subFailure(1,100),"interval"));
    b.count=1;assert(!strcmp(subFailure(1,100),"stale"));
    b.valid=false;assert(!strcmp(subFailure(1,100),"read"));
    return 0;
}
"""


class StatsTest(unittest.TestCase):
    def test_capture(self):
        fixture = host.Lpm()
        driver = host.DRIVER.split("int main(){", 1)[0] + BODY
        fixture.run_mock("#include <initializer_list>\n" + host.PRELUDE, driver)


if __name__ == "__main__":
    unittest.main()
