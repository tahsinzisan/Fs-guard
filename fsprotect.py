import os, sys, time, signal, fcntl

FIFREEZE = 0xC0045878
FITHAW   = 0xC0045879

g_frozen_fd  = -1
g_is_frozen  = False

def signal_handler(sig, frame):
    global g_frozen_fd, g_is_frozen
    if g_is_frozen and g_frozen_fd >= 0:
        print(f"\n[SIGNAL] Caught signal {sig} — emergency FITHAW...")
        try:
            fcntl.ioctl(g_frozen_fd, FITHAW, 0)
            print("[SIGNAL] Filesystem thawed. Safe to exit.")
        except OSError as e:
            print(f"[SIGNAL] FITHAW FAILED: {e}")
        finally:
            os.close(g_frozen_fd)
            g_frozen_fd = -1
            g_is_frozen = False
    sys.exit(128 + sig)

for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, signal_handler)

def read_sectors_written(device: str) -> int:
    with open("/proc/diskstats") as f:
        for line in f:
            fields = line.split()
            if fields[2] == device:
                return int(fields[9])
    raise RuntimeError(f"Device {device!r} not found in /proc/diskstats")

def freeze(mount_point: str) -> int:
    global g_frozen_fd, g_is_frozen
    fd = os.open(mount_point, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.ioctl(fd, FIFREEZE, 0)
    g_frozen_fd = fd
    g_is_frozen = True
    return fd

def thaw(fd: int):
    global g_frozen_fd, g_is_frozen
    fcntl.ioctl(fd, FITHAW, 0)
    g_is_frozen = False
    g_frozen_fd = -1
    os.close(fd)

def monitor(device: str, mount_point: str, threshold: int, cooldown: int = 10):
    if os.geteuid() != 0:
        sys.exit("ERROR Must run as root")

    print(f"Monitoring /dev/{device}  threshold={threshold} sectors/s")
    prev      = read_sectors_written(device)
    last_freeze = 0

    while True:
        time.sleep(1)
        curr  = read_sectors_written(device)
        delta = curr - prev
        prev  = curr

        filled = min(int(delta * 40 / threshold), 40)
        bar    = ("!" if delta >= threshold else "=") * filled
        print(f"\r  {delta:6d} sectors/s  [{bar:<40}]", end="", flush=True)

        now = time.time()
        if delta >= threshold and (now - last_freeze) >= cooldown:
            print(f"\n[SPIKE] {delta} sectors/s — freezing...")

            t0 = time.perf_counter()
            fd = freeze(mount_point)
            freeze_ms = (time.perf_counter() - t0) * 1000
            print(f"FROZEN filesystem paused in {freeze_ms:.2f} ms")

            try:
                time.sleep(0.002)
            finally:
                thaw(fd)
                last_freeze = now
                print(" writes resumed\n")

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("device",       help="e.g. sda1")
    p.add_argument("mount_point",  help="e.g. /mnt/data")
    p.add_argument("threshold",    type=int, help="sectors/s to trigger freeze")
    p.add_argument("--cooldown",   type=int, default=10,
                   help="min seconds between freezes (default 10)")
    a = p.parse_args()
    monitor(a.device, a.mount_point, a.threshold, a.cooldown)