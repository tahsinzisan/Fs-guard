#!/usr/bin/env python3
"""
LVM Atomic Snapshotter — Pure Python
Same logic as the C version:
  monitor /proc/diskstats → FIFREEZE → lvcreate → FITHAW
"""
import os, sys, time, signal, subprocess, struct, fcntl
from datetime import datetime

# ioctl numbers for FIFREEZE / FITHAW
# From linux/fs.h: _IOWR('X', 119, int) and _IOWR('X', 120, int)
FIFREEZE = 0xC0045878   # may vary by arch; check with: grep FIFREEZE /usr/include/linux/fs.h
FITHAW   = 0xC0045879

# ── Global state for signal-safe thaw ──────────────────────────────────────
g_frozen_fd: int = -1
g_is_frozen: bool = False

def signal_handler(sig, frame):
    global g_frozen_fd, g_is_frozen
    if g_is_frozen and g_frozen_fd >= 0:
        print(f"\nsignal Caught {sig} — emergency FITHAW...")
        try:
            fcntl.ioctl(g_frozen_fd, FITHAW, 0)
            print("signal Filesystem thawed. Safe to exit.")
        except OSError as e:
            print(f"signal fithaw failed: {e}  — system may be unstable!")
        finally:
            os.close(g_frozen_fd)
            g_frozen_fd = -1
            g_is_frozen = False
    sys.exit(128 + sig)

for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, signal_handler)

# ── /proc/diskstats ─────────────────────────────────────────────────────────
def read_sectors_written(device: str) -> int:
    with open("/proc/diskstats") as f:
        for line in f:
            fields = line.split()
            if fields[2] == device:
                return int(fields[9])   # field 10 (0-indexed: 9)
    raise RuntimeError(f"Device {device!r} not found in /proc/diskstats")

# ── Freeze / thaw ───────────────────────────────────────────────────────────
def freeze(mount_point: str) -> int:
    global g_frozen_fd, g_is_frozen
    fd = os.open(mount_point, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.ioctl(fd, FIFREEZE, 0)          # kernel call — blocks all new writes
    g_frozen_fd = fd
    g_is_frozen = True
    return fd

def thaw(fd: int):
    global g_frozen_fd, g_is_frozen
    fcntl.ioctl(fd, FITHAW, 0)
    g_is_frozen = False
    g_frozen_fd = -1
    os.close(fd)

# ── LVM snapshot ────────────────────────────────────────────────────────────
def lvm_snapshot(vg: str, lv: str, snap_size: str) -> str:
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"snap_{lv}_{ts}"
    cmd  = ["lvcreate", f"-L{snap_size}", "--snapshot",
            "--name", name, f"/dev/{vg}/{lv}"]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return name

# ── Main loop ───────────────────────────────────────────────────────────────
def monitor(device, mount_point, vg, lv,
            threshold=50_000, snap_size="1G",
            cooldown=30, max_snaps=0):

    if os.geteuid() != 0:
        sys.exit("[ERROR] Must run as root (FIFREEZE needs CAP_SYS_ADMIN)")

    print(f"Monitoring /dev/{device}  threshold={threshold} sectors/s")
    prev       = read_sectors_written(device)
    snap_count = 0
    last_snap  = 0

    while True:
        time.sleep(1)
        curr  = read_sectors_written(device)
        delta = curr - prev
        prev  = curr

        bar = ("!" if delta >= threshold else "=") * min(int(delta * 40 / threshold), 40)
        print(f"\r  {delta:6d} sectors/s  [{bar:<40}]  snaps={snap_count}", end="", flush=True)

        now = time.time()
        if delta >= threshold and (now - last_snap) >= cooldown:
            if max_snaps and snap_count >= max_snaps:
                continue

            print(f"\n[SPIKE] {delta} sectors/s — snapshotting...")

            t0 = time.perf_counter()
            fd = freeze(mount_point)
            print(f"[FREEZE] done in {(time.perf_counter()-t0)*1000:.2f} ms")

            try:
                name = lvm_snapshot(vg, lv, snap_size)
                snap_count += 1
                last_snap  = now
                print(f"[SNAP #{snap_count}] {name}")
            except subprocess.CalledProcessError as e:
                print(f"[ERROR] lvcreate failed: {e.stderr}")
            finally:
                thaw(fd)   # always runs, even if lvcreate failed
                print("[THAW] filesystem released\n")

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("device")       # e.g. sda1
    p.add_argument("mount_point")  # e.g. /mnt/data
    p.add_argument("vg")           # e.g. vg0
    p.add_argument("lv")           # e.g. lv_data
    p.add_argument("threshold", type=int)
    p.add_argument("--size",     default="1G")
    p.add_argument("--cooldown", type=int, default=30)
    p.add_argument("--max",      type=int, default=0)
    a = p.parse_args()
    monitor(a.device, a.mount_point, a.vg, a.lv,
            a.threshold, a.size, a.cooldown, a.max)
