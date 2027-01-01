"""Exercise the same read-only session getter used by the keyboard UI."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "package/Tb710fuInput"
SRC = (INPUT / "Tb710fuInputProbe.cpp").read_text()


class PogoSession(unittest.TestCase):
    def test_link(self):
        start = SRC.index('extern "C" int tb710fu_pogo_connected_get(void)')
        body = SRC[start:SRC.index("\n}", start) + 2]
        cpp = """
        #include <cassert>
        int gStop, enabled, plugged;
        unsigned gPogoRecheck, gPogoUplinkSeen;
        int tb710fu_pogo_get() {return enabled;}
        int tb710fu_pogo_attached_get() {return plugged;}
        """ + body + """
        int main() {
            for (plugged=-1; plugged<=1; ++plugged) {
                for (int state=0;state<16;++state) {
                    gStop=state&1;
                    enabled=!!(state&2);
                    gPogoRecheck=!!(state&4);
                    gPogoUplinkSeen=!!(state&8);
                    int expected=plugged<0?-1:(plugged==1 && state==10 ? 1 : 0);
                    assert(tb710fu_pogo_connected_get()==expected);
                }
            }
        }
        """
        with tempfile.TemporaryDirectory() as d:
            binary = Path(d) / "pogo"
            subprocess.run(["c++","-std=c++17","-Wall","-Werror","-x","c++","-","-o",str(binary)],
                           input=cpp,text=True,check=True)
            subprocess.run([binary],check=True)

    def test_publication(self):
        sync = SRC.index("evt == TB710FU_POGO_EVT_SYNC_UPLINK")
        self.assertLess(sync, SRC.index("__atomic_store_n(&gPogoUplinkSeen, 1u"))
        self.assertIn("__atomic_store_n(&gPogoUplinkSeen, 0u", SRC.split("auto resetSession =")[1].split("};")[0])
        flags = (INPUT / "Tb710fuBacklightControl.c").read_text().split(
            "SYSCTL_PROC(_kern, OID_AUTO, tb710fu_pogo_connected,")[1].split("NULL,")[0]
        self.assertIn("CTLFLAG_RD",flags)
        self.assertNotIn("CTLFLAG_RW",flags)


if __name__ == "__main__":
    unittest.main()
