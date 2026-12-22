#!/usr/bin/env python3
"""Riparr in a container: what it refuses, and a mapped folder as the library.

Why each part is here:

  * the container is recognised by one thing, and the box and a laptop are not it
  * a folder nobody mapped takes writes happily and loses them at the next update, so
    it must never pass for a library
  * a network share must never resolve to the mapped folder, default share or not
  * a film goes through the whole pipeline into a mapped folder, both ways round
  * restart, shut down, Wi-Fi, the USB fix, updating and the system parts say who does
    that instead, and leave nothing half done
  * the drive's two device nodes are told apart, because a drive passed without its sg
    node opens its tray and never reads a disc

Run: python3 server/container.test.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

_tmp = os.path.realpath(tempfile.mkdtemp(prefix="riparr-container-test-"))
LIB = os.path.join(_tmp, "library")
os.makedirs(LIB)
os.environ["RIPARR_DB"] = os.path.join(_tmp, "config", "test.db")
os.makedirs(os.path.join(_tmp, "config"))
os.environ["RIPARR_APPLIANCE"] = "1"
os.environ["RIPARR_CONTAINER"] = "1"
os.environ["RIPARR_LIBRARY_MOUNT"] = LIB
os.environ["RIPARR_MOCK_CONTENT"] = "movie"
os.environ["RIPARR_MOCK_FAST"] = "1"
os.environ["RIPARR_MOCK_DISC"] = "dvd"

from fastapi import HTTPException  # noqa: E402

from riparr import (container as CT, db, main, makemkv as MK, platform as P, rip,  # noqa: E402
                    shares as SH, system as SY, updater)

failures = []


def check(name, got, want):
    if got == want:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s: got %r, wanted %r" % (name, got, want))
        failures.append(name)


def contains(name, haystack, needle):
    ok = needle in (haystack or "")
    print("  %s %s" % ("ok  " if ok else "FAIL", name))
    if not ok:
        print("       %r does not contain %r" % (haystack, needle))
        failures.append(name)


def refused(fn, *a):
    try:
        fn(*a)
    except HTTPException as e:
        return e.detail
    return None


# Mounts are the one thing a test cannot make, so which folders are mounts is a list.
mounts = set()
os.path.ismount = lambda p: os.path.normpath(p) in mounts

db.init()

print("Which one is this?")


def detected(**env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("RIPARR_")}
    e.update(env, RIPARR_DB=os.path.join(_tmp, "x.db"), PYTHONPATH=HERE)
    out = subprocess.run([sys.executable, "-c", "from riparr import platform as P; "
                          "print(P.IS_CONTAINER, P.MOCK, P.container_info() is None)"],
                         env=e, capture_output=True, text=True)
    return out.stdout.strip() or out.stderr


check("the image", detected(RIPARR_APPLIANCE="1", RIPARR_CONTAINER="1"), "True False False")
check("the box", detected(RIPARR_APPLIANCE="1"), "False False True")
check("a laptop", detected(RIPARR_APPLIANCE="0", RIPARR_CONTAINER="1"), "False True True")

print("A folder nobody mapped is not a library")
r = SH.test_write("local", "library", "")
check("refused", r["ok"], False)
contains("and says what to do", r["error"], "Nothing is mapped to")
check("nothing was written", os.listdir(LIB), [])

print("A mapped folder is")
mounts.add(LIB)
r = SH.test_write("local", "library", "Films/4K")
check("the write test passes", (r["ok"], r.get("share"), r.get("path")),
      (True, "library", "Films/4K"))
check("and cleans up", os.listdir(os.path.join(LIB, "Films/4K")), [])
for typed in (("library", "a/b"), ("/library/a/b", ""), ("a", "b"), ("library/a", "b"),
              ("", "a\\b")):
    r = SH.test_write("local", *typed)
    check("typed as %r" % (typed,), (r.get("share"), r.get("path")), ("library", "a/b"))
try:
    SH.test_write("local", "library", "../../etc")
    check("'..' is refused", False, True)
except SH.BadPath:
    check("'..' is refused", True, True)
if os.geteuid() != 0:
    os.makedirs(os.path.join(LIB, "locked"))
    os.chmod(os.path.join(LIB, "locked"), 0o555)
    r = SH.test_write("local", "library", "locked/in")
    contains("a folder this account can't write names PUID", r.get("error"), "Set PUID and PGID")
    os.chmod(os.path.join(LIB, "locked"), 0o755)
mounts.clear()
mounts.add(os.path.join(LIB, "tv"))
check("one folder inside mapped on its own", SH.test_write("local", "library", "tv/a")["ok"], True)
check("doesn't cover its neighbour", SH.test_write("local", "library", "films")["ok"], False)
mounts.clear()
mounts.add(LIB)

print("Shares and the folder stay apart")
main.shares_create(main.ShareCreate(host="local", share="library", path="rips"), user="t")
local = db.default_share()
check("stored as", (local["host"], local["path"]), ("local", "library/rips"))
nas = {"id": 7, "host": "tower", "path": "Media", "is_default": 1}
check("the folder is ready", P.library_status(local)["mounted"], True)
check("a default NAS share is never the folder", P.library_mount(nas) == LIB, False)
check("and is not called mounted", P.library_mounted(nas), False)
contains("it says how it is written to", P.library_status(nas)["reason"], "staging folder")
check("the NAS keeps its own transport", type(SH.Transport(nas)), SH.Transport)
check("paths read as paths", SH.describe("local", "library/rips"), os.path.join(LIB, "rips"))
check("and shares as shares", SH.describe("tower", "Media/x"), "//tower/Media/x")

print("What the computer does instead")
for name, got in (
        ("restart", refused(main.system_power, main.PowerAction(action="reboot"), "t")),
        ("shut down", refused(main.system_power, main.PowerAction(action="poweroff"), "t")),
        ("USB sockets", refused(main.system_usb_host, "t")),
        ("adding a network", refused(main.wifi_network_add,
                                     main.WifiConnect(ssid="x", password="longenough"), "t")),
        ("scanning", refused(main.wifi_scan, "t")),
        ("importing networks", refused(main.wifi_import, "t"))):
    contains(name, got, "running in a container")
check("no network was saved", db.get("wifi_networks") or [], [])
r = updater.install()
check("an update is refused", r["ok"], False)
contains("and says how", r["message"], CT.UPDATE)
check("no system parts to miss", main.system_components("t")["ok"], True)
check("Reconnect looks again", main.shares_remount("t")["ok"], True)
mounts.clear()
r = main.shares_remount("t")
check("and says what is wrong", (r["ok"], "Nothing is mapped" in r["message"]), (False, True))
check("a password reset file goes in the settings folder", P.boot_dir(),
      os.path.join(_tmp, "config"))
check("the computer's temperature doesn't pause a rip", P.board_temp(), None)
check("MakeMKV's installer is not judged by systemd", MK._root_installer_current(), True)

print("Health")
wifi = P.wifi_status()
clock = {"plausible": True, "synced": None, "now": 0}
rows = SY.health(clock, {"installed": True}, [{"device": "/dev/sr0"}], local, wifi,
                 {"dedicated": True}, "direct", optical={"summary": None})
check("only the missing folder is wrong", [r["level"] for r in rows], ["bad"])
contains("in words", rows[0]["message"] if rows else "", "Nothing is mapped")
mounts.add(LIB)
rows = SY.health(clock, {"installed": True}, [{"device": "/dev/sr0"}], local, wifi,
                 {"dedicated": True}, "direct", optical={"summary": "/dev/sg1 isn't passed"})
contains("a half passed drive is a fault", rows[0]["message"] if rows else "", "/dev/sg1")

print("The drive's two devices")
sysb, dev = os.path.join(_tmp, "block"), os.path.join(_tmp, "dev")
os.makedirs(dev)
os.makedirs(sysb)


def node(name):
    open(os.path.join(dev, name), "w").close()


contains("no drive", CT.drive_problem(sysb, dev)[0], "no optical drive")
os.makedirs(os.path.join(sysb, "sr0", "device", "scsi_generic", "sg3"))
s, hint = CT.drive_problem(sysb, dev)
contains("neither passed", s, "sr0 and %s/sg3 isn't passed" % dev)
node("sr0")
s, hint = CT.drive_problem(sysb, dev)
check("sg missing is named, and only it", ("sg3" in s, "sr0" in s), (True, False))
os.makedirs(os.path.join(sysb, "sr1", "device", "scsi_generic", "sg4"))
contains("the half passed one wins", CT.drive_problem(sysb, dev)[0], "sg3")
node("sg3")
check("one whole pair is enough", CT.drive_problem(sysb, dev), None)
if os.geteuid() != 0:
    os.chmod(os.path.join(dev, "sg3"), 0)
    contains("a locked one says so", CT.drive_problem(sysb, dev)[0], "isn't allowed to open")

# ── the pipeline ──
# The real one, with the mock drive: nothing about the folder is mocked.
P.MOCK = True
P.STAGING = rip.STAGING = os.path.join(_tmp, "staging")
os.makedirs(P.STAGING)
P._MOCK_DISCS["dvd"]["size_bytes"] = 64 * 2 ** 20
db.set("setup_complete", True)
db.set("on_unknown_disc", "label")


def film(label):
    os.environ["RIPARR_MOCK_LABEL"] = label
    job = db.get_job(db.create_job(state="queued", disc_label=label, kind="movie",
                                   fingerprint="fp-" + label))
    rip._run_job(job)
    j = db.get_job(job["id"])
    if j["state"] == "transferring":
        rip._send_one(j)
    return db.get_job(job["id"])


def files():
    out = []
    for d, _dirs, names in os.walk(LIB):
        out += [os.path.relpath(os.path.join(d, n), LIB) for n in names]
    return sorted(out)


for mode, verify, label in (("direct", "quick", "FIRST_FILM"), ("burst", "deep", "SECOND_FILM")):
    print("A film, %s" % mode)
    db.set("transfer_mode", mode)
    db.set("verify_mode", verify)
    before = files()
    j = film(label)
    new = [f for f in files() if f not in before]
    check("finished", (j["state"], j.get("error")), ("done", None))
    check("one file, in the library's Movies folder",
          (len(new), bool(new) and new[0].startswith("rips/Movies/")), (1, True))
    check("history shows where", j.get("dest_path"), os.path.join(LIB, new[0]) if new else "")
    check("checked", j.get("verified_mode"), verify)

print("A folder that goes away")
P.MOCK = False
t = SH.Transport(local)
check("the webhook can say where a rip went", (SH.describe(t.host, t.share), t.inside("a/b.mkv")),
      (LIB, t.describe("a/b.mkv")[len(LIB) + 1:]))
src = os.path.join(_tmp, "src.mkv")
with open(src, "wb") as f:
    f.write(b"x" * 1000)
mounts.clear()
check("is not reachable", t.reachable(), False)
before = files()
check("and is not written to", (t.put(src, "Movies/x.mkv")["ok"], files() == before), (False, True))
mounts.add(LIB)


class Stop:
    def is_set(self):
        return True


check("a cancelled copy leaves nothing", (t.put(src, "Movies/x.mkv", cancel=Stop())["ok"],
                                          files() == before), (False, True))

shutil.rmtree(_tmp, ignore_errors=True)
print()
if failures:
    print("%d failed: %s" % (len(failures), ", ".join(failures)))
    sys.exit(1)
print("All passed.")
