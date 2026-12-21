#!/usr/bin/env python3
"""A refused duplicate answers at once, and signals and ejects behind the answer.

The blink works by reading the disc, and it used to happen inside POST /api/rip. A drive
that took nine seconds to fail each read held that request for over four minutes. What
is checked here, with simulated drives:

  * the refusal comes back while a read is still stuck, and says the same thing
  * a failed or slow read ends the blinking, and the disc is still given back
  * one signal per drive, however often somebody asks
  * a rip that starts meanwhile keeps its disc: no eject afterwards
  * a disc that was swapped by hand is not ejected for the one before it
  * the disc watcher does not take the tray gesture for a new disc

Run: python3 server/duplicate-signal.test.py
"""
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

_tmp = tempfile.mkdtemp(prefix="riparr-dup-test-")
os.environ["RIPARR_DB"] = os.path.join(_tmp, "test.db")
os.environ["RIPARR_APPLIANCE"] = "0"
os.environ["RIPARR_MOCK_FAST"] = "1"
os.environ["RIPARR_MOCK_LABEL"] = "HOWARD_THE_DUCK"

from riparr import db, notify, platform as P, rip  # noqa: E402

db.init()
failures = []


def check(name, got, want):
    if got == want:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s: got %r, wanted %r" % (name, got, want))
        failures.append(name)


def until(fn, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.01)
    return False


real_flash, real_gesture = P.drive_flash, P.tray_gesture
moves, sent = [], []
tray = {"tray": "loaded", "present": True}


def eject(device="/dev/sr0"):
    moves.append("eject")
    return {"ok": True, "message": "Tray ejected"}


def close(device="/dev/sr0", wait=25):
    moves.append("close")
    return True, "Tray closed."


P.eject, P.close_tray = eject, close
notify.send = lambda event, **k: sent.append(event)
mock_drives = P.optical_drives
P.optical_drives = lambda: [dict(d, **tray) for d in mock_drives()]

db.set("on_unknown_disc", "ask")
disc = P.optical_drives()[0]
db.record_disc("fp-howard", title="Howard the Duck", label=disc["label"],
               size_bytes=disc["size_bytes"], ripped_at=int(time.time()))
MSG = "You've already ripped Howard the Duck."


def reset(**now):
    until(lambda: not rip.signalling())
    del moves[:], sent[:]
    tray.clear()
    tray.update({"tray": "loaded", "present": True}, **now)


print("the answer does not wait for the drive")
stuck = threading.Event()
P.drive_flash = lambda *a, **k: stuck.wait(20) and {
    "ok": False, "struggled": True, "message": "a read failed"}
t0 = time.time()
got = rip.enqueue(manual=True)
check("the refusal", got, (None, MSG))
check("came back at once", time.time() - t0 < 2, True)
check("the page has it", (rip.pending_duplicate() or {}).get("title"), "Howard the Duck")
check("nothing ejected yet", moves, [])
check("the drive is known to be busy with it", rip.signalling("/dev/sr0"), True)
check("asked again: the same answer", rip.enqueue(manual=True), (None, MSG))
check("one notification", sent, ["duplicate"])
check("one signal", sum(t.name == "riparr-signal" for t in threading.enumerate()), 1)
check("no job was made", db.list_jobs(), [])
stuck.set()
check("then the disc is given back", until(lambda: moves == ["eject"]), True)
reset()
check("once, and with no tray gesture", moves, [])

print("a rip that starts meanwhile keeps its disc")
stuck.clear()
rip.enqueue(manual=True)
check("refused, and signalling", rip.signalling(), True)
rip.arm_force("fp-howard")
job, why = rip.enqueue(manual=True)
check("Re-rip is queued during the signal", bool(job), True)
check("the signal is over", rip.signalling(), False)
stuck.set()
until(lambda: not any(t.name == "riparr-signal" for t in threading.enumerate()))
check("and its disc was not ejected", moves, [])
db.update_job(job, state="cancelled")

print("a disc swapped by hand is left alone")
for name, now, want in (
        ("the tray is already open", {"tray": "open", "present": False}, []),
        ("another disc is in", {"label": "DUNE", "size_bytes": 5}, []),
        ("the drive has no idea", {"tray": "unknown", "present": False}, ["eject"]),
        ("the same disc, its label unreadable now", {"label": None}, ["eject"])):
    reset()
    stuck.clear()
    rip.enqueue(manual=True)
    tray.update(now)
    stuck.set()
    until(lambda: not rip.signalling())
    check(name, moves, want)

print("the tray gesture")
reset()
P.MOCK = False
real_sleep, P.time.sleep = time.sleep, lambda s: real_sleep(min(s, 0.05))
try:
    P.drive_flash = lambda *a, **k: {"ok": False, "message": "never reached the drive"}
    rip._signal_and_eject(disc, "flash")
    until(lambda: not rip.signalling())
    check("a flash that never reached the drive falls back to it",
          moves, ["eject", "close", "eject", "eject"])
    reset()
    sig = rip._Signal()
    r = P.tray_gesture(move=lambda fn, *a, **k: (
        sig.move(fn, *a, **k), sig.off.set())[0])
    check("called off, it stops where it is", moves, ["eject"])
    check("with the tray known to be out", sig.out, True)

    print("the blink itself")
    P.drive_flash = real_flash
    dev = os.path.join(_tmp, "disc")
    with open(dev, "wb") as f:
        f.write(b"\0" * 4 * P._FLASH_CHUNK)
    fast = dict(on=0.02, off=0, gap=0, blinks=3, groups=3)
    reads = []

    real_mono = time.monotonic
    late = [0.0]
    real_preadv = getattr(os, "preadv", None)

    def flash(fail=lambda offset: False, wait=0, **k):
        late[0] = 0.0
        del reads[:]

        def preadv(fd, bufs, offset):
            reads.append(offset)
            real_sleep(0.001)
            late[0] += wait
            if fail(offset):
                raise OSError(5, "Input/output error")
            return P._FLASH_CHUNK
        os.preadv, P.time.monotonic = preadv, lambda: real_mono() + late[0]
        try:
            return P.drive_flash(dev, **dict(fast, **k))
        finally:
            P.time.monotonic = real_mono
            if real_preadv:
                os.preadv = real_preadv
            else:
                del os.preadv

    r = flash(fail=lambda o: True, wait=9)
    check("a failed first read is the last", (len(reads), r.get("struggled")), (1, True))
    r = flash(wait=4)
    check("so is the first slow one after a spin-up", (reads, r.get("struggled")),
          ([0, P._FLASH_CHUNK], True))
    r = flash(fail=lambda o: o >= 3 * P._FLASH_CHUNK)
    check("the end of a short disc is not a failure",
          (r.get("struggled"), max(reads), reads.count(3 * P._FLASH_CHUNK)),
          (None, 3 * P._FLASH_CHUNK, 1))
    calls = []
    r = flash(stopped=lambda: calls.append(1) or len(calls) > 3)
    check("called off, it stops reading", len(reads), 3)
finally:
    P.MOCK = True
    P.time.sleep = real_sleep

print("the disc watcher")
P.drive_flash = lambda *a, **k: {"ok": True, "message": "flashed"}
reset()
hold = threading.Event()
P.duplicate_signal = lambda *a, **k: hold.wait(20) and {"ok": True, "message": ""}
rip._signal_and_eject(disc, "tray")
asked = []
rip.enqueue, real_enqueue = lambda *a, **k: asked.append(1) or (None, "x"), rip.enqueue
db.set("auto_rip", True)
rip._autorip_ready = lambda *a: True
rip._stop.wait, real_wait = lambda s: real_sleep(0.01), rip._stop.wait
threading.Thread(target=rip._watch_discs, daemon=True).start()
real_sleep(0.3)
check("does not queue the disc being signalled about", asked, [])
hold.set()
check("and looks again afterwards", until(lambda: asked), True)

print()
if failures:
    print("FAILED: %s" % ", ".join(failures))
    sys.exit(1)
print("All duplicate-signal checks passed.", flush=True)
os._exit(0)                          # the watcher thread is still looping
