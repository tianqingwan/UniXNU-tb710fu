"""Exercise production PL385 notice waits and the read-only cold-boot snapshot."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT/'package/Tb710fuWifi/Tb710fuWifiDriver.cpp').read_text()
ACK = SOURCE[SOURCE.index('static bool wifiAckComplete('):SOURCE.index('static void wifiWorkerStandby(uint32_t);')]
PROBE = SOURCE[SOURCE.index('static int wifiBootLive('):SOURCE.index('} /* namespace */')]


class NoticeTests(unittest.TestCase):
    def exercise(self, code):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'h.cpp'
            path.write_text('#include <cstdint>\n#include <cassert>\n'+code)
            binary = Path(folder)/'run'
            subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-Wall', '-Wextra',
                            '-Werror', str(path), '-o', str(binary)], check=True)
            subprocess.run([str(binary)], timeout=8, check=True)

    def test_ack(self):
        self.exercise(r"""
enum { THREAD_UNINT, THREAD_WAITING, THREAD_AWAKENED, THREAD_CONTINUE_NULL, kMillisecondScale };
using event_t=void *;
uint32_t gSleepAck, gSleepGeneration = 5;
uint64_t now = 1;
unsigned blocks, waits, clears, scenario;
uint64_t pBootNs() { return now; }
int current_thread() { return 1; }
void clear_wait(int t,int why) {
  assert(t == 1 && why == THREAD_AWAKENED);
  ++clears;
}
int assert_wait_timeout(event_t p, int how, unsigned ms, int scale) {
  assert(p == &gSleepAck && how == THREAD_UNINT && scale == kMillisecondScale);
  assert(ms && ms <= 2000);
  ++waits;
  if (scenario == 1) gSleepAck = 5;
  if (scenario == 2) ++gSleepGeneration;
  if (scenario == 3) return THREAD_AWAKENED;
  if (scenario == 4) assert(ms == (waits == 1 ? 2000 : 500));
  return THREAD_WAITING;
}
void thread_block(int) {
  ++blocks;
  if (scenario == 4) now += 1500000000;
  if (scenario == 5) { if (blocks==2) gSleepAck=5; else gSleepAck=3; }
  if (scenario == 6) ++gSleepGeneration;
  if (scenario == 7) now = 0;
  if (scenario == 9) now+=2000000000ull;
}
"""+ACK+r"""
int main() {
  gSleepAck=5;
  assert(wifiWaitForAck(5) && !waits);
  for (scenario=1; scenario<=9; ++scenario) {
    blocks=waits=clears=gSleepAck=0;
    gSleepGeneration=5; now=1;
    bool ok=wifiWaitForAck(5);
    assert(ok==(scenario==1 || scenario==2 || scenario==5 || scenario==6));
    assert(clears==(scenario==1 || scenario==2));
    if (scenario<=3) assert(!blocks);
    if (scenario==4 || scenario==5) assert(blocks==2);
    if (scenario==6 || scenario==7 || scenario==9) assert(blocks==1);
    if (scenario==8) assert(blocks==64);
  }
  gSleepGeneration=UINT32_MAX; gSleepAck=UINT32_MAX;
  assert(wifiWaitForAck(UINT32_MAX));
}
""")

    def test_snapshot(self):
        self.exercise(r"""
uint32_t gSleepGeneration,gSleepOnline,gSleepArmed,gBootIssue,gBootDetail,gBootCheck;
int fatal,scenario,calls;
int tb710fu_wifi_sleep_fault() { return fatal; }
struct nw_wifi_pm { uint32_t issue,detail; };
int wifiDmaRetained(nw_wifi_pm *) { return 1; }
int nw_wifi_pm_suspend(nw_wifi_pm* pm, uint32_t req, int (*live)(uint32_t),
                       int (*retained)(nw_wifi_pm*), int preflight) {
  assert(!req && live(req) && !live(1) && retained(pm) && preflight==1);
  ++calls;
  if (scenario==1) { pm->issue=4;pm->detail=3;return -5; }
  if (scenario==2) ++gSleepGeneration;
  if (scenario==3) gSleepArmed=1;
  return 0;
}
"""+PROBE+r"""
int main() {
  wifiBootCheck();
  gSleepOnline=1; fatal=1;wifiBootCheck();
  fatal=0;gSleepArmed=1;wifiBootCheck();
  gSleepArmed=0;gSleepGeneration=2;wifiBootCheck();
  assert(!calls && !gBootCheck);
  for (scenario=0;scenario<4;++scenario) {
    gSleepGeneration=gSleepArmed=gBootCheck=gBootIssue=gBootDetail=0;
    wifiBootCheck();
    assert(gBootCheck==(scenario<2?unsigned(scenario+1):0));
    assert(gBootIssue==(scenario==1?4u:0u) && gBootDetail==(scenario==1?3u:0u));
  }
}
""")

    def test_signal_pairing(self):
        self.assertIn('if (!drill) {\n'
                      '        __atomic_store_n(&gSleepAck, request, __ATOMIC_RELEASE);\n'
                      '        thread_wakeup((event_t)&gSleepAck);', SOURCE)
        self.assertIn('if (wifiWaitForAck(request)) return kIOReturnSuccess;', SOURCE)
        self.assertIn('bootCheckPending = false;\n                wifiBootCheck();', SOURCE)
        self.assertEqual(SOURCE.count('wifiBootCheck();'), 1)
        self.assertNotIn('IOSleep(10)', SOURCE[SOURCE.index('IOReturn wifiSleepNotice('):
                                              SOURCE.index('static bool wifiRootRetained(')])


if __name__ == '__main__':
    unittest.main()
