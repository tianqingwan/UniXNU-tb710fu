#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the generated TB710FU wait and reset path on a memory-only board."""
import argparse
import hashlib
from pathlib import Path
import re
import runpy
import sys
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def fragment(source, name, next_name):
    start = source.index(name)
    return source[start:source.index(next_name, start)]


def host_asm(match):
    asm = match.group()
    if "icc_hppir1_el1" in asm:
        return "hppir = pendingId;"
    if "icc_igrpen1_el1" in asm:
        return "group1 = value;"
    if "wfi" in asm:
        return "modelWfi();"
    if "isb" in asm or "dsb sy" in asm or "daifset" in asm:
        return "(void)0;"
    raise ValueError(asm)


def model(armcpu):
    header = armcpu.with_name("ArmCpuSleep.h")
    if hashlib.sha256(armcpu.read_bytes()).hexdigest() != "8c8948b6ad0ba0281495d9217538e5893ac4a17aa52910a133b9b964127f2fec":
        raise ValueError("unexpected ArmCpu.cpp")
    if hashlib.sha256(header.read_bytes()).hexdigest() != "dc56ff252cd5b62395ec78416ac8841faa935e397e491499013a0e6660b4a0a5":
        raise ValueError("unexpected ArmCpuSleep.h")
    overlay = runpy.run_path(str(ROOT / "scripts/build-tb710fu-armcpu.py"))
    patched = overlay["transform_armcpu"](armcpu.read_text())
    wait = fragment(patched, "static void sleepBootWait (void)\n{", "\nstatic void armcpuPlatformSleep (boolean_t bootCpu)\n{")
    wait = re.sub(r"__asm__ volatile ?\([^\n]*?\);", host_asm, wait)
    board = (ROOT / "tests/tb710fu_lpm_wait.inc").read_text()
    assert "__asm__" not in wait
    return board.replace("// @state@", fragment(patched, "static uint64_t gCounterHz = 0;", "// Opt-in PSCI CPU_SUSPEND idle")).replace(
        "// @spi@", fragment(patched, "static bool sleepIsWakeSource (", "// The virtual timer while asleep:")
        + fragment(patched, 'extern "C" uint32_t armcpu_gic_spi_status (', 'extern "C" int armcpu_sleep_psci_control (')).replace(
        "// @wait@", wait.replace("void ArmCpu::sleepDeepFinish (void)", "static void sleepDeepFinish (void)"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--armcpu", type=Path, required=True)
    parser.add_argument("--compiler", default="c++")
    parser.add_argument("--sanitize", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "wait.cpp"
        exe = Path(tmp) / "wait"
        source.write_text(model(args.armcpu))
        flags = ["-std=c++17", "-Wall", "-Wextra", "-Werror"]
        if args.sanitize:
            flags += ["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"]
            if sys.platform.startswith("linux"):
                flags += ["-no-pie"]
        else:
            flags += ["-O2"]
        subprocess.run([args.compiler, *flags, "-I", str(args.armcpu.parent), "-I", str(ROOT / "package"),
                        str(source), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == "__main__":
    main()
