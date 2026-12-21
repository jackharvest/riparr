"""
Everything that differs between the appliance and a development Mac.

The rest of the codebase talks to this module and never shells out directly, so the
whole app runs on a laptop with realistic fake data and runs unchanged on the Pi.
`IS_APPLIANCE` is the only switch.
"""
import datetime
import glob
import hashlib
import json
import os
import platform as _p
import re
import shutil
import socket
import subprocess
import threading
import time

from . import container as CT, drives as DRV, optical as OPT

def _is_appliance():
    """Are we running on the box, or on a development machine?

    This used to require the string "Raspberry Pi" in the device-tree model, which was
    wrong the moment the hardware turned out to be an Orange Pi Zero 2W (Allwinner
    H618). The failure was silent and nasty: the service would have come up in MOCK
    mode on real hardware and served fabricated discs and fake Wi-Fi to a UI that
    looked entirely correct.

    A device-tree model node is the actual thing being tested for -- every ARM SBC has
    one and no ordinary desktop or VM does. RIPARR_APPLIANCE overrides either way.
    """
    env = os.environ.get("RIPARR_APPLIANCE")
    if env is not None:
        return env not in ("", "0", "no", "false")
    return (_p.system() == "Linux"
            and os.path.exists("/proc/device-tree/model")
            and bool(open("/proc/device-tree/model", errors="ignore").read().strip("\x00").strip()))


IS_APPLIANCE = _is_appliance()
MOCK = not IS_APPLIANCE

# Real hardware, but somebody else's: docker/Dockerfile sets this. The host keeps the
# power button, the network and the updates, so those are refused here in words that say
# where they went, and a mapped folder can be the library (container.py).
IS_CONTAINER = IS_APPLIANCE and os.environ.get("RIPARR_CONTAINER") == "1"


def hostname():
    return socket.gethostname().split(".")[0]


# ─────────────────────────────── system ───────────────────────────────

def board_temp():
    """The hottest thermal zone, in degrees C, or None if the board reports none.

    The hottest rather than zone 0: what matters for keeping a box alive is the worst
    part of it, and on the Orange Pi every zone reads within a degree anyway.
    """
    if MOCK:
        v = os.environ.get("RIPARR_MOCK_TEMP")
        return float(v) if v else None
    if IS_CONTAINER:
        return None             # the host's own chips, which are the host's to cool
    best = None
    for z in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        raw = _read(z).strip()
        if raw.lstrip("-").isdigit():
            c = int(raw) / 1000.0
            best = c if best is None or c > best else best
    return best


def thermal_status():
    """What riparr-thermal (packaging/thermal.sh) is doing right now, or {}."""
    try:
        with open("/run/riparr-thermal.json") as f:
            out = json.load(f)
        return out if time.time() - (out.get("at") or 0) < 60 else {}
    except (OSError, ValueError):
        return {}


def system_status():
    if MOCK:
        return {
            "model": "OrangePi Zero2W (simulated)",
            "os": "Armbian 25.x (Debian trixie), minimal",
            "kernel": "6.12.0-current-sunxi64",
            "uptime_seconds": 48213,
            "memory_total_mb": 2048,
            "memory_used_mb": 214,
            "cpu_temp_c": 46.8,
            "throttled": False,
            "board": "orangepizero2w",
            "mock": True,
        }
    model = ("Docker container" if IS_CONTAINER else
             _read("/proc/device-tree/model").strip("\x00").strip())
    mem = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        mem[k] = int(v.strip().split()[0]) if v.strip().split() else 0
    total = mem.get("MemTotal", 0) // 1024
    avail = mem.get("MemAvailable", 0) // 1024
    # vcgencmd is Broadcom firmware; Allwinner boards expose the same things through
    # the kernel thermal zones instead. Try the generic path when vcgencmd is absent.
    temp = _run(["vcgencmd", "measure_temp"]) if shutil.which("vcgencmd") else None
    if not temp:
        raw = _read("/sys/class/thermal/thermal_zone0/temp").strip()
        temp = str(int(raw) / 1000.0) if raw.isdigit() else ""
    m = re.search(r"([\d.]+)", temp or "")
    thr = (_run(["vcgencmd", "get_throttled"]) or "") if shutil.which("vcgencmd") else ""
    return {
        "model": model,
        "os": _osname(),
        "kernel": _p.release(),
        "uptime_seconds": int(float(_read("/proc/uptime").split()[0] or 0)),
        "memory_total_mb": total,
        "memory_used_mb": total - avail,
        "cpu_temp_c": float(m.group(1)) if m and not IS_CONTAINER else None,
        "thermal": thermal_status(),
        # No vcgencmd means no throttle telemetry, which is not the same as throttled.
        "throttled": ("0x0" not in thr) if thr else False,
        # The board the Preparer prepared this card for, recorded in riparr.conf and
        # loaded into the service environment. `model` is what the hardware reports it
        # actually is; a mismatch between the two is a support signal worth seeing.
        "board": os.environ.get("RIPARR_BOARD") or None,
        "mock": False,
    }


def container_info():
    """What the page needs to know about running in a container, or None on the box."""
    if not IS_CONTAINER:
        return None
    return {"library": LIBRARY_MOUNT, "library_mapped": CT.mapped(LIBRARY_MOUNT, LIBRARY_MOUNT)}


def storage_status():
    """Staging capacity, expressed so the UI can talk in discs rather than gigabytes.

    Falls back to whatever filesystem holds the staging path when the dedicated staging
    partition (D4) does not exist. Stock Raspberry Pi OS resizes rootfs to fill the card,
    so on any image that is not yet a Riparr image there is no /srv/staging — and a
    statvfs on a missing path would otherwise 500 the entire status page.
    """
    if MOCK:
        total, free = 22.8 * 2**30, 16.1 * 2**30
        return {"total_bytes": int(total), "free_bytes": int(free),
                "used_bytes": int(total - free), "path": STAGING, "dedicated": True}

    path, dedicated = STAGING, True
    if not os.path.isdir(path):
        path, dedicated = "/", False
    try:
        st = os.statvfs(path)
    except OSError:
        return {"total_bytes": 0, "free_bytes": 0, "used_bytes": 0,
                "path": path, "dedicated": False, "error": "staging is not readable"}
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return {"total_bytes": int(total), "free_bytes": int(free),
            "used_bytes": int(total - free), "path": path, "dedicated": dedicated}


STAGING = "/srv/staging" if IS_APPLIANCE else "/tmp/riparr-staging"


# ─────────────────────────────── optical ───────────────────────────────

# A drive's own capabilities never change while it is plugged in, and asking costs a
# SCSI command that spins an idle drive up. Asked once per device identity and kept.
_caps_cache = {}


def _capabilities(device, vendor, model):
    key = (device, vendor, model)
    if key not in _caps_cache:
        _caps_cache[key] = OPT.capabilities(device)
    return _caps_cache[key]


# Per-insertion cache of the things that cost a subprocess: media kind, volume label
# and size. Cleared the moment the tray reports empty, which is the only way a disc can
# be swapped. See the comment inside optical_drives().
_disc_cache = {}


def optical_drives():
    """Every optical drive, what it can read, and what is in it right now.

    `present`, `media` and `label` used to be hardcoded to False/None/None on real
    hardware -- nothing ever filled them in, and the mock branch was the only place a
    disc was ever reported as loaded. Everything that starts a rip keys off `present`,
    so on the appliance there was no way to start one: the watcher never fired, Auto
    Rip was inert, and the "Rip this disc" button never rendered. `optical.py` is what
    makes these fields answer from the hardware.

    Kept cheap on purpose. The disc watcher calls this every three seconds forever, so
    what happens per call is one ioctl the kernel answers from state it already has,
    plus -- only when a disc is actually loaded -- the media and label lookups. The
    drive's own capability list is cached, and MakeMKV is not consulted at all; that is
    `libredrive_status()`, which is far too expensive to sit in a poll loop.
    """
    if MOCK:
        return _mock_drives()
    out = []
    for dev in sorted(_glob("/dev/sr*")):
        name = os.path.basename(dev)
        # The names are in sysfs; reading them saves showing a nameless drive.
        vendor = _read("/sys/block/%s/device/vendor" % name).strip()
        model = _read("/sys/block/%s/device/model" % name).strip()

        caps = _capabilities(dev, vendor, model)
        present, tray = OPT.tray_status(dev)
        uhd, known = DRV.expectation(vendor, model, can_read_bluray=caps.get("bluray"))

        d = {"device": dev, "vendor": vendor, "model": model,
             "present": present, "tray": tray,
             "media": None, "label": None, "size_bytes": 0,
             "reads_dvd": bool(caps.get("dvd")), "reads_bluray": bool(caps.get("bluray")),
             "uhd": uhd, "known_as": known["name"] if known else None,
             "form": known["form"] if known else None}

        if present:
            # Read the disc's identity once per insertion, not once per call. The
            # label lookup shells out to `blkid`, which opens the drive -- and this
            # function is called by the 3s disc watcher AND by every /api/status, which
            # the browser polls once a second while a rip runs. That had `blkid`
            # reopening the drive underneath MakeMKV continuously: makemkvcon spent
            # two minutes spinning on futexes having read 6 MB, and it looked like
            # "reading the disc is slow". A closed tray cannot change discs, so the
            # answer cannot go stale; `present` going False is the invalidation.
            cached = _disc_cache.get(dev)
            if cached is None:
                cached = _identify_disc(dev)
                _disc_cache[dev] = cached
            d.update(cached)
        else:
            _disc_cache.pop(dev, None)
        out.append(d)
    return out


def _identify_disc(dev):
    """What is in the tray, read once per insertion.

    A CD gets its table of contents read too, because "music CD or data CD" is a
    different pipeline and the TOC answers it in milliseconds. A music CD has no
    filesystem, so the label lookup is skipped for one: blkid and the ISO 9660 read
    would each ask the drive for data sectors that are not there, and some drives spend
    seconds retrying every such read.

    A drive that reports no current profile still gets asked for a TOC. A disc with
    audio tracks in its TOC is a CD whatever the profile said.
    """
    profile, _ = OPT.get_configuration(dev)
    kind = OPT.profile_kind(profile) if profile else None
    out = {"media": OPT.PROFILES.get(profile) if profile else None, "media_kind": kind,
           "size_bytes": OPT.disc_size_bytes(dev), "cd_kind": None, "cd_tracks": 0}
    if kind in ("cd", None):
        toc = OPT.read_toc(dev)
        if toc and toc.get("tracks"):
            lay = OPT.toc_layout(toc)
            if kind == "cd" or lay["audio"]:
                out["media_kind"] = "cd"
                out["media"] = out["media"] or "CD-ROM"
                out["cd_kind"] = OPT.cd_kind(toc)
                out["cd_tracks"] = len(lay["audio"])
    out["label"] = (None if out["cd_kind"] == "audio"
                    else OPT.volume_label(dev) or None)
    return out


# The mock drive and the mock disc are separate knobs because the interesting cases
# are the mismatches -- a UHD disc in a Blu-ray drive is the whole reason `drives.py`
# exists, and it has to be reachable without owning either.
#
#   RIPARR_MOCK_DRIVE = uhd | bluray | dvd | none
#   RIPARR_MOCK_DISC  = uhd | bluray | dvd | none
_MOCK_DRIVES = {
    "uhd": {"vendor": "HL-DT-ST", "model": "BD-RE BU40N",
            "reads_dvd": True, "reads_bluray": True},
    "bluray": {"vendor": "Pioneer", "model": "BDR-XD08U",
               "reads_dvd": True, "reads_bluray": True},
    "dvd": {"vendor": "HL-DT-ST", "model": "DVDRAM GP65NB60",
            "reads_dvd": True, "reads_bluray": False},
}

_MOCK_DISCS = {
    "uhd": {"media": "BD-ROM", "media_kind": "bluray", "label": "DUNE_UHD",
            "size_bytes": 62 * 2 ** 30},
    "bluray": {"media": "BD-ROM", "media_kind": "bluray", "label": "THE_MATRIX",
               "size_bytes": 24 * 2 ** 30},
    "dvd": {"media": "DVD-ROM", "media_kind": "dvd", "label": "THE_MATRIX",
            "size_bytes": 7 * 2 ** 30},
    # A music CD: no label, about 700 MB. Which CD it is comes from RIPARR_MOCK_CD
    # (audio | enhanced | unknown | data) -- see music.py.
    "cd": {"media": "CD-ROM", "media_kind": "cd", "label": None,
           "size_bytes": 700 * 2 ** 20},
}


def _mock_drives():
    which = os.environ.get("RIPARR_MOCK_DRIVE", "bluray")
    if which == "none":
        return []
    spec = _MOCK_DRIVES.get(which, _MOCK_DRIVES["bluray"])
    caps = {"dvd": spec["reads_dvd"], "bluray": spec["reads_bluray"]}
    uhd, known = DRV.expectation(spec["vendor"], spec["model"],
                                 can_read_bluray=caps["bluray"])
    d = {"device": "/dev/sr0", "vendor": spec["vendor"], "model": spec["model"],
         "present": False, "tray": "empty",
         "media": None, "media_kind": None, "label": None, "size_bytes": 0,
         "reads_dvd": caps["dvd"], "reads_bluray": caps["bluray"],
         "uhd": uhd, "known_as": known["name"] if known else None,
         "form": known["form"] if known else None}

    disc = os.environ.get("RIPARR_MOCK_DISC", "bluray")
    if disc != "none" and disc in _MOCK_DISCS:
        # A drive that cannot read the medium still reports the tray as loaded -- that
        # is what the hardware does, and pretending otherwise would hide the exact
        # mismatch this knob exists to exercise.
        d.update(_MOCK_DISCS[disc], present=True, tray="loaded")
        # The volume label is what the identify stage reasons from -- a film name, or a
        # season and disc number on a box set. Overridable so that behaviour can be
        # exercised off-hardware without a drawer of real discs.
        label = os.environ.get("RIPARR_MOCK_LABEL")
        if label:
            d["label"] = label
        if disc == "cd":
            from . import music as MU            # music imports platform
            toc = MU.read_toc(d["device"])
            d["cd_kind"] = OPT.cd_kind(toc) if toc else None
            d["cd_tracks"] = len(toc["audio"]) if toc else 0
            if d["cd_kind"] == "audio":
                d["label"] = None
            elif d["cd_kind"] == "data" and not label:
                d["label"] = "MP3_MIX"
    return [d]


# ─────────────────────── UHD: the question only MakeMKV can answer ───────────────────────

# Probing costs a makemkvcon run, so the answer is kept for the life of the process
# per drive identity. A drive does not gain LibreDrive support while plugged in, and
# the one thing that would change the answer -- installing MakeMKV -- restarts nothing
# but is caught by the `installed` guard below returning `None` until it is there.
_libredrive_cache = {}
# key -> Event, set when that key's probe finishes. Without this, every poll that
# arrives during the ~2 minutes a probe takes starts its own `makemkvcon`: the cache is
# only written *after* the run, so it cannot suppress a stampede. Nine of them piled up
# on the first real drive we ever attached.
_libredrive_inflight = {}
_libredrive_lock = threading.Lock()


def libredrive_status(drive, block=False):
    """Whether MakeMKV can get underneath this drive's firmware -- the UHD question.

    `drives.py` explains why nothing else can answer it: there is no MMC profile for
    UHD, so neither the drive nor the disc will say. MakeMKV's LibreDrive is the only
    route to a UHD disc on this hardware, and MakeMKV is the only thing that knows
    whether it has one.

    Returns "enabled", "possible", "no", or None for "not asked / cannot tell".

    Costs a ~2 minute `makemkvcon` run against a real drive, so by default it is started
    in the background and this returns None until the answer is cached. `block=True` is
    for the rip path, where the refusal actually has to be correct and waiting is fine.
    **Never block a polled endpoint on this** -- `/api/status` did, and the dashboard
    polls it, so signing in hung on the first drive we ever attached.
    """
    if MOCK:
        return {"uhd": "enabled", "bluray": "no", "dvd": None}.get(
            os.environ.get("RIPARR_MOCK_DRIVE", "bluray"))
    if not drive or not drive.get("reads_bluray"):
        return None                      # a DVD drive has no UHD question to ask
    if not makemkv_status().get("installed"):
        return None

    key = (drive.get("vendor"), drive.get("model"))
    if key in _libredrive_cache:
        return _libredrive_cache[key]

    with _libredrive_lock:
        ev = _libredrive_inflight.get(key)
        first = ev is None
        if first:
            ev = _libredrive_inflight[key] = threading.Event()

    if first:
        if block:
            _libredrive_probe(key, drive, ev)
            return _libredrive_cache.get(key)
        threading.Thread(target=_libredrive_probe, args=(key, drive, ev),
                         daemon=True).start()
    elif block:
        ev.wait(timeout=150)

    # None already means "not asked / cannot tell" to every caller, so a probe still
    # running is reported the same way and the answer appears on a later poll.
    return _libredrive_cache.get(key)


def _libredrive_probe(key, drive, ev):
    """Ask MakeMKV, once per drive model, off the request path."""
    try:
        binary = shutil.which("makemkvcon") or "/usr/local/bin/makemkvcon"
        m = re.search(r"sr(\d+)$", drive.get("device") or "")
        out = _run([binary, "-r", "--cache=1", "info",
                    "disc:%s" % (m.group(1) if m else "0")], timeout=120) or ""
        _libredrive_cache[key] = DRV.parse_libredrive(out)
    except Exception:
        # A probe that blew up must not be retried on every poll for ever, but it also
        # must not poison the answer permanently -- leave the cache empty and let the
        # next caller start a fresh one.
        pass
    finally:
        ev.set()
        with _libredrive_lock:
            _libredrive_inflight.pop(key, None)


def _usb_devices():
    """Everything on the USB bus that is not a root hub.

    Read from sysfs rather than by shelling out to lsusb, which is a separate package
    and not installed by default.
    """
    devs = []
    for path in _glob("/sys/bus/usb/devices/*"):
        base = os.path.basename(path)
        if ":" in base or base.startswith("usb"):
            continue                      # interfaces and root hubs
        vid = _read(os.path.join(path, "idVendor")).strip()
        pid = _read(os.path.join(path, "idProduct")).strip()
        if not vid:
            continue
        name = " ".join(x for x in (
            _read(os.path.join(path, "manufacturer")).strip(),
            _read(os.path.join(path, "product")).strip()) if x)
        devs.append({"id": "%s:%s" % (vid, pid), "name": name or "unnamed device"})
    return devs


def usb_host_ports():
    """What the USB controllers on this board are actually configured to do.

    A controller with dr_mode=peripheral is a USB *device*: it never enumerates
    anything plugged into it, supplies no VBUS, and -- the part that costs people a
    day -- logs absolutely nothing when you plug something in. No error, no
    over-current, silence. Reading it here is what turns "no drive detected" from a
    dead end into an instruction.
    """
    host, peripheral = [], []
    for node in sorted(_glob("/proc/device-tree/soc/usb@*")):
        mode = _read(os.path.join(node, "dr_mode")).replace("\0", "").strip()
        status = _read(os.path.join(node, "status")).replace("\0", "").strip()
        if status and status != "okay":
            continue
        name = os.path.basename(node)
        (peripheral if mode == "peripheral" else host).append(name)
    return {"host": host, "peripheral": peripheral,
            "overlay_applied": "usb-otg-host" in _read_boot_env().get("user_overlays", "")}


def _read_boot_env():
    """armbianEnv.txt as a dict, or empty when this is not an Armbian board."""
    d = boot_dir()
    env = {}
    if not d:
        return env
    for line in _read(os.path.join(d, "armbianEnv.txt")).splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    return env


def optical_diagnosis():
    """Why there is no drive — not merely that there isn't one.

    "No optical drive detected" is true and unhelpful: it cannot distinguish a drive
    that is unplugged from a drive plugged into a port that physically cannot host it.
    On this board that distinction is the whole answer, because one of the two USB-C
    sockets is wired dr_mode=peripheral and will never enumerate anything.

    `fixable` says the box can do something about it itself, and the interface offers a
    button rather than a paragraph.
    """
    drives = optical_drives()
    ports = usb_host_ports()
    if IS_CONTAINER:
        summary, hint = CT.drive_problem() or (None, None)
        return {"drives": drives, "usb": [], "hint": hint, "summary": summary,
                "ports": ports, "fixable": None}
    if drives:
        return {"drives": drives, "usb": [], "hint": None, "ports": ports,
                "fixable": None}

    usb = _usb_devices()
    fixable = None
    if usb:
        hint = ("Something is attached to USB, but nothing is presenting itself as an "
                "optical drive: %s. That is nearly always power: a USB drive or adapter "
                "can wake up far enough to announce itself and no further. Put a powered "
                "USB hub between the board and the drive, or use the drive's own power "
                "supply or second USB plug if it has one."
                % ", ".join("%s (%s)" % (d["name"], d["id"]) for d in usb))
    else:
        hint = ("Nothing at all is attached to the USB bus — not the drive, not "
                "anything else. The drive having power and a working tray does not mean "
                "the data connection is up: a USB-to-SATA adapter announces itself even "
                "with no drive attached, so silence here is about the cable or the "
                "socket, never about the drive.")
        if ports["peripheral"] and not ports["overlay_applied"]:
            # The single most likely cause on this board, and the one with a real fix.
            hint += (
                " **Most likely: the data cable is in the wrong USB-C socket.** This "
                "board has two that look identical, and only one of them can host a "
                "device — the other is wired as a USB peripheral and stays silent no "
                "matter what you plug in. There are only two, so swap them: put power "
                "where the data cable is and the data cable where power was. Riparr can "
                "also reconfigure the second socket so that either one works.")
            fixable = "usb-host"
        elif ports["peripheral"]:
            hint += (
                " The second USB-C socket has already been reconfigured to host, so "
                "either socket should work. That points at the cable or the adapter: a "
                "charge-only USB-C cable carries no data and looks exactly like a dead "
                "drive, and a USB-C-to-USB-C cable can read as a device — a USB-A "
                "adapter in the middle is what makes that work.")
        else:
            hint += (
                " Check the cable first: a charge-only USB-C cable carries no data and "
                "looks exactly like a dead drive.")
    return {"drives": drives, "usb": usb, "hint": hint, "ports": ports,
            "fixable": fixable}


# Restart and shut down go through the same request-file bridge the MakeMKV install
# uses: this process is unprivileged with NoNewPrivileges=yes and cannot call
# systemctl, but it can create a file that a root path unit is watching. The action is
# decided by which file is created, so there is nothing here the root side has to trust.
# ─────────────────────────────── the clock ───────────────────────────────

# The Preparer writes riparr.conf to whichever of these exists; the same directory is
# where a person with the card in a laptop can leave a file for the box to find.
BOOT_DIRS = ("/boot/firmware", "/boot")

# Nothing this box does can legitimately believe it is earlier than the day the code
# was written. An unsynchronised Pi comes up in 1970, or at whatever the last written
# timestamp on the filesystem was.
CLOCK_FLOOR = 1755000000        # 2025-08-12


def boot_dir():
    if IS_CONTAINER:
        # No card to put a file on. The mapped settings folder is the same proof: only
        # somebody with the computer itself can leave a file there.
        return os.path.dirname(os.environ.get("RIPARR_DB", "/config/riparr.db"))
    for d in BOOT_DIRS:
        if os.path.isdir(d):
            return d
    return None


def clock_status():
    """Whether the time can be trusted, on a board with no RTC.

    This matters more here than it looks. The MakeMKV key expiry is "N days left"
    computed against now; the scheduler's due-ness is computed from a stored `last_end`
    (D19); every "3 days ago" in the interface is a subtraction. A box that thinks it
    is 1970 reports all of them confidently and all of them wrong -- and D4 says
    losing power is the expected operating condition, not an edge case.
    """
    now = int(time.time())
    if MOCK:
        return {"now": now, "synced": True, "plausible": True, "source": "simulated"}

    synced = None
    if os.path.exists("/run/systemd/timesync/synchronized"):
        synced = True
    else:
        out = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]) or ""
        if out.strip():
            synced = out.strip().lower() in ("yes", "true", "1")
    plausible = now >= CLOCK_FLOOR
    return {"now": now, "synced": synced, "plausible": plausible,
            "source": "ntp" if synced else "unknown"}


def trust_dates():
    """Whether anything derived from the clock is worth showing."""
    c = clock_status()
    return bool(c["plausible"] and c["synced"] is not False)


POWER_ACTIONS = {"reboot", "poweroff"}
POWER_REQUEST = "/run/riparr/%s.request"


def power_available():
    return all(os.path.exists("/etc/systemd/system/riparr-%s.path" % a)
               for a in POWER_ACTIONS) and os.access("/run/riparr", os.W_OK)


def power_action(action):
    """Ask the system to restart or shut down. Returns (ok, message)."""
    if action not in POWER_ACTIONS:
        return False, "Unknown action."
    if MOCK:
        return True, "%s (simulated)" % action
    if IS_CONTAINER:
        return False, CT.POWER
    if not power_available():
        return False, ("This copy of Riparr was installed before restart and shutdown "
                       "existed. Re-run sudo bash /opt/riparr/tools/install.sh to add "
                       "them.")
    try:
        with open(POWER_REQUEST % action, "w") as f:
            f.write("%d\n" % int(time.time()))
    except OSError as e:
        return False, "Could not ask the system to %s: %s" % (action, e)
    return True, ("Restarting" if action == "reboot" else "Shutting down")


RESTART_REQUEST = "/run/riparr/restart.request"
RESTART_UNIT = "/etc/systemd/system/riparr-restart.path"


def restart_available():
    return os.path.exists(RESTART_UNIT) and os.access(RUN_DIR, os.W_OK)


def request_service_restart():
    """Ask the root side to restart riparr.service. True if the request was placed.

    This process cannot restart itself. It runs as an unprivileged account with
    NoNewPrivileges=yes, so both `systemctl restart` and `systemd-run` answer "Access
    denied" -- verified on the reference box, not assumed. The updater used to try
    those two and treat the second as success because it backgrounded the command,
    which makes the shell exit 0 no matter what happens next. Every in-place update
    therefore reported "Riparr is restarting" and restarted nothing.
    """
    if MOCK:
        return True
    if not restart_available():
        return False
    try:
        with open(RESTART_REQUEST, "w") as f:
            f.write("%d\n" % int(time.time()))
        return True
    except OSError:
        return False


USBHOST_REQUEST = "/run/riparr/usbhost.request"


def usb_host_available():
    return (os.path.exists("/etc/systemd/system/riparr-usbhost.path")
            and os.access("/run/riparr", os.W_OK))


def usb_host_fix():
    """Ask the root side to make both USB-C sockets host a drive. (ok, message).

    Same one-way door as `power_action`: this process cannot edit the boot
    configuration, but it can create one file that a root path unit is watching.
    """
    if MOCK:
        return True, "Reconfiguring both USB-C sockets (simulated)"
    if IS_CONTAINER:
        return False, CT.USB
    if not usb_host_available():
        return False, ("This copy of Riparr was installed before the USB-C fix existed. "
                       "Re-run sudo bash /opt/riparr/tools/install.sh to add it.")
    if not usb_host_ports()["peripheral"]:
        return False, "Both sockets can already host a drive — nothing to change."
    try:
        with open(USBHOST_REQUEST, "w") as f:
            f.write("%d\n" % int(time.time()))
    except OSError as e:
        return False, "Could not ask the system to change the socket: %s" % e
    return True, "Reconfiguring the second USB-C socket, then restarting"


# ─────────────────────── the library, mounted ───────────────────────
#
# The SD card is the slowest thing in the pipeline on this class of board. Measured on
# the reference box, 600 MB each way:
#
#     write to the card         9.4 MB/s
#     write through the mount  18.0 MB/s
#     read back through it     17.8 MB/s
#
# So pointing MakeMKV at the share directly is not a workaround for a small card --
# it is roughly twice as fast, and it retires the card as a size limit, which is the
# only thing that stopped a 22 GiB Blu-ray fitting on a 32 GB card. It also stops
# writing tens of gigabytes per disc through flash that has a finite number of them.
#
# The mount itself is made by `tools/mount-library.sh`, run by systemd as root before
# the service starts. Nothing here mounts anything: this process is unprivileged and
# should stay that way.

LIBRARY_MOUNT = os.environ.get("RIPARR_LIBRARY_MOUNT", "/srv/library")


def local_share(share):
    """Is this share a folder mapped into the container, rather than one on a NAS?"""
    return bool(IS_CONTAINER and share and share.get("host") == CT.LOCAL_HOST)


def library_mount(share=None):
    """The local path a given share is mounted at.

    The default share keeps `/srv/library`, unchanged, because that path is baked into
    an installed unit file and into every box already running. A second share -- films
    on the NAS, box sets on the spare drive -- gets `/srv/library-<id>` beside it.
    """
    if IS_CONTAINER and share and not local_share(share):
        # Never the mapped folder, default share or not: a rip meant for a NAS must not
        # end up on the computer because something happens to be mounted there.
        return "/srv/library-%d" % int(share["id"])
    if not share or share.get("is_default") or local_share(share):
        return LIBRARY_MOUNT
    return "%s-%d" % (LIBRARY_MOUNT, int(share["id"]))


def library_mounted(share=None):
    """Is this share mounted and writable by this process right now?

    Checked rather than assumed on every job, because a NAS that went away leaves a
    mount point that still exists and a directory that is no longer the share. Writing
    a 22 GiB rip into what turns out to be the root filesystem is how an appliance
    fills its own card and dies, so this asks the kernel, not the path.
    """
    mount = library_mount(share)
    if MOCK:
        return os.path.isdir(mount) and os.access(mount, os.W_OK)
    if local_share(share):
        return CT.ready(mount, CT.folder(mount, share))[0]
    try:
        if not os.path.ismount(mount):
            return False
    except OSError:
        return False
    return os.access(mount, os.W_OK)


# What tools/mount-library.sh last said about each share, written by root after every
# mount attempt: id, ok, epoch, SMB version, address, error. Next to the database
# because that is where the script finds the database.
MOUNT_STATUS = os.path.join(
    os.path.dirname(os.environ.get("RIPARR_DB", "/var/lib/riparr/riparr.db")),
    "mount-status.tsv")


def mount_status():
    """{share_id: {ok, at, smb, addr, error}} from the last mount attempt, or {}.

    {} on a box whose mount script predates the file, which reads as "no reason known"
    -- the honest answer there, and the same thing the page said before this existed.
    """
    out = {}
    try:
        with open(MOUNT_STATUS, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        parts = (line.split("\t") + [""] * 6)[:6]
        try:
            sid = int(parts[0])
        except ValueError:
            continue
        out[sid] = {"ok": parts[1] == "1",
                    "at": int(parts[2]) if parts[2].isdigit() else None,
                    "smb": parts[3] or None, "addr": parts[4] or None,
                    "error": parts[5] or None}
    return out


# mount.cifs speaks in errno numbers. These are the ones a home network produces, said
# the way somebody standing next to their NAS can act on. Order matters: the first match
# wins, and "Host is down" from the kernel usually means "no dialect in common", not a
# machine that is off -- the LinkStation case.
_MOUNT_REASONS = (
    (("could not find",),
     "Riparr could not find that machine by name. Try its IP address instead of its name."),
    (("error(13)", "Permission denied"),
     "The NAS turned down the username or password when Riparr tried to connect the share. "
     "Check the account can open this share, and re-enter the password if it changed."),
    (("error(2)", "No such file"),
     "The NAS says there is no share by that name. Check the first part of the path after "
     "the machine name — that part must be a share the NAS offers, not a folder inside one."),
    (("error(95)", "error(112)", "Dialect", "Operation not supported", "Host is down"),
     "The NAS answered, but it and Riparr could not agree on a version of Windows file "
     "sharing (SMB). If the NAS has an SMB setting, turn on SMB 2 or 3."),
    (("error(110)", "error(115)", "error(113)", "timed out", "No route"),
     "The NAS did not answer. It may be asleep, off, or on a different network."),
    (("error(111)", "Connection refused"),
     "The NAS refused the connection. Windows file sharing (SMB) may be turned off on it."),
)


def mount_reason(error):
    """A sentence for a mount.cifs error, or None when there is nothing to explain."""
    if not error:
        return None
    for needles, sentence in _MOUNT_REASONS:
        if any(n in error for n in needles):
            return sentence
    return "The share would not connect: " + error.strip()


def library_status(share=None):
    """What the interface needs to say about direct-to-library writing."""
    if IS_CONTAINER and share is None:
        from . import db        # there is no one mount that stands for the default share
        share = db.default_share()
    mount = library_mount(share)
    mounted = library_mounted(share)
    free = None
    if mounted:
        try:
            st = os.statvfs(mount)
            free = st.f_bavail * st.f_frsize
        except OSError:
            free = None
    out = {"mount": mount, "mounted": mounted, "free_bytes": free}
    if IS_CONTAINER and share and not mounted:
        out["reason"] = (CT.ready(mount, CT.folder(mount, share))[1] if local_share(share)
                         else CT.SMB)
        return out
    last = mount_status().get(int(share["id"])) if share and share.get("id") else None
    if last:
        out["smb"] = last["smb"]
        out["checked_at"] = last["at"]
        if not mounted:
            out["error"] = last["error"]
            out["reason"] = mount_reason(last["error"])
    return out


# ─────────────────────── how fast is this card, really? ───────────────────────
#
# SD cards lie on the packaging and vary by an order of magnitude, and the difference
# decides how Riparr should work: on the reference board the card manages 9.4 MB/s
# while the network manages 18, so staging a rip on the card makes it *slower*. That is
# not a thing to assume in either direction -- somebody with a good A2 card and a
# flaky 2.4 GHz link is in the opposite situation. So measure it, once, and let the
# measurement pick the default.

SPEED_SAMPLE = 64 * 1024 * 1024          # big enough to outrun the write cache


def card_speed(sample=SPEED_SAMPLE):
    """Write then read a scratch file on the staging partition. MB/s, or None.

    `conv=fsync` in spirit: the file is flushed and fsync'd before the clock stops,
    because a card that accepts 64 MB into RAM instantly and then spends ten seconds
    writing it is exactly the card this is trying to catch.
    """
    if MOCK:
        return {"write_mbs": 9.4, "read_mbs": 11.0, "sample_bytes": sample,
                "measured_at": int(time.time()), "note": "simulated"}
    path = os.path.join(STAGING, ".riparr-speedtest")
    chunk = b"\0" * (1024 * 1024)
    try:
        os.makedirs(STAGING, exist_ok=True)
        started = time.time()
        with open(path, "wb") as f:
            for _ in range(sample // len(chunk)):
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        write_s = time.time() - started

        # Drop what we can of the cache, so the read measures the card and not RAM.
        try:
            fd = os.open(path, os.O_RDONLY)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            os.close(fd)
        except (OSError, AttributeError):
            pass

        started = time.time()
        with open(path, "rb") as f:
            while f.read(len(chunk)):
                pass
        read_s = time.time() - started
    except OSError as e:
        return {"write_mbs": None, "read_mbs": None, "error": str(e)}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    mb = sample / 1e6
    return {"write_mbs": round(mb / write_s, 1) if write_s > 0 else None,
            "read_mbs": round(mb / read_s, 1) if read_s > 0 else None,
            "sample_bytes": sample, "measured_at": int(time.time())}


# ─────────────────── saying something with the drive itself ───────────────────
#
# The box has no status light of its own, so without a browser it says nothing at
# all. The optical drive has a light on the front of it and it is always there, so it
# is worth using.
#
# **There is no way to address that light.** MMC -- the command set every optical drive
# speaks -- has no LED control command, and the vendor-specific ones that exist are
# per-manufacturer guesses that do not belong anywhere near a stranger's hardware.
#
# What the light actually does is report *media access*. So Riparr does not switch it
# on; it gives the drive something to do, in a rhythm. Reads are issued with O_DIRECT
# so the page cache cannot answer them -- a cached read lights nothing -- and from a
# fresh offset each time so the head has to move. The result is a real blink pattern
# out of nothing but ordinary reads, on any drive, with no vendor knowledge at all.

# A DVD sector is 2048 bytes, so every offset and length here is a multiple of it;
# O_DIRECT on a block device rejects anything else.
_SECTOR = 2048
# One SCSI command's worth. The kernel split a 256 KB read into three, and a drive that
# cannot read a disc spends about nine seconds failing each one.
_FLASH_CHUNK = 64 * 1024
_FLASH_SLOW = 3.0                  # seconds; a read this late means the drive is struggling

# (on_seconds, off_seconds) per blink, then the gap before the group repeats. Three
# short flashes is deliberately unlike the steady flicker of a rip in progress.
DUPLICATE_PATTERN = {"blinks": 3, "on": 0.22, "off": 0.22, "gap": 0.55, "groups": 3}


def drive_flash(device="/dev/sr0", blinks=3, on=0.22, off=0.22, gap=0.55, groups=3,
                stopped=lambda: False):
    """Blink the drive's own activity light by reading the disc in a rhythm.

    Returns {"ok", "message", "sectors"} -- `sectors` is how far the block layer says
    the drive actually read, which is the only evidence available that anything
    happened. Nobody here can see the light. "struggled" is set when it gave up because
    a read failed or took too long: each of those can hold the drive for half a minute,
    and nine blinks of them held a disc for over four. `stopped` is asked between reads.

    Never raises. A drive that is busy, empty, or refuses O_DIRECT simply reports that
    it could not blink; this is a courtesy signal and nothing depends on it.
    """
    if MOCK:
        return {"ok": True, "message": "Drive light flashed (simulated)", "sectors": 0}

    before = _sr_sectors_read(device)
    fd = None
    buf = None
    try:
        import mmap
        # mmap gives page-aligned memory, which satisfies O_DIRECT's alignment rule
        # without hand-rolling an aligned allocator.
        buf = mmap.mmap(-1, _FLASH_CHUNK)
        flags = os.O_RDONLY | getattr(os, "O_DIRECT", 0)
        try:
            fd = os.open(device, flags)
        except OSError:
            # Some filesystems and some drives refuse O_DIRECT outright. Without it the
            # cache may answer and the light will not move, so say so rather than
            # pretending the signal was sent.
            if not getattr(os, "O_DIRECT", 0):
                return {"ok": False, "sectors": 0,
                        "message": "This system has no O_DIRECT, so reads would come "
                                   "from cache and the light would not move."}
            fd = os.open(device, os.O_RDONLY)

        offset = 0
        # Stay inside the first 512 MB. Every real disc has data there, and seeking past
        # the end of a short disc only earns I/O errors.
        limit = 512 * 1024 * 1024
        for _ in range(max(1, groups)):
            for _ in range(max(1, blinks)):
                # Hold the drive busy for the whole "on" period. One read is over in
                # milliseconds; a light that flickers for 4 ms is a light nobody sees.
                until = time.monotonic() + on
                while time.monotonic() < until:
                    if stopped():
                        return {"ok": False, "sectors": 0,
                                "message": "Stopped flashing the drive light."}
                    t0 = time.monotonic()
                    try:
                        got = os.preadv(fd, [buf], offset)
                    except OSError as e:
                        took = time.monotonic() - t0
                        if offset and took < _FLASH_SLOW and limit != offset:
                            # The end of a short disc, or a scrambled DVD sector, both
                            # refused at once. Go round again below it.
                            limit, offset = offset, 0
                            break
                        return _flash_gave_up(device, before, "failed (%s)" % e, took)
                    took = time.monotonic() - t0
                    # The first read may be waiting for a disc that had stopped spinning.
                    if took > (_FLASH_SLOW if offset else 4 * _FLASH_SLOW):
                        return _flash_gave_up(device, before, "was slow", took)
                    offset += _FLASH_CHUNK
                    if not got or offset >= limit:
                        offset = 0
                time.sleep(off)
            time.sleep(gap)
    except Exception as e:
        return {"ok": False, "message": "Could not flash the drive light: %s" % e,
                "sectors": max(0, _sr_sectors_read(device) - before)}
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if buf is not None:
            try:
                buf.close()
            except Exception:
                pass

    read = max(0, _sr_sectors_read(device) - before)
    # Zero sectors means the reads never reached the device -- cache, or a drive that
    # ignored them -- so the light did not move and saying "sent" would be a lie.
    return {"ok": read > 0,
            "sectors": read,
            "message": ("Flashed the drive light (%d sectors read)." % read) if read
                       else "The reads never reached the drive, so the light did not move."}


def _flash_gave_up(device, before, what, took):
    return {"ok": False, "struggled": True,
            "sectors": max(0, _sr_sectors_read(device) - before),
            "message": "Stopped flashing the drive light: a read %s after %.1f s."
                       % (what, took)}


def _sr_sectors_read(device="/dev/sr0"):
    """Sectors the block layer has read from this drive, or 0 if it cannot say.

    Field 3 of /sys/block/<dev>/stat. This is the proof that a `drive_flash` did
    something: MakeMKV's own reads go through /dev/sg0 and never appear here, so any
    movement in this counter is ours.
    """
    name = os.path.basename(device or "")
    try:
        with open("/sys/block/%s/stat" % name) as f:
            return int(f.read().split()[2])
    except (OSError, IndexError, ValueError):
        return 0


def close_tray(device="/dev/sr0", wait=25):
    """Pull the tray in and wait for the drive to work out what is on it.

    The counterpart to `eject`, and the reason Re-rip can be a single click: the disc
    is sitting on an open tray at exactly the moment somebody decides they meant it.
    `wait=0` closes the tray and says nothing about what is in it -- which is what
    `tray_gesture` wants, since it is only moving the tray to be looked at.
    Returns (ok, message).
    """
    if MOCK:
        return True, "Tray closed (simulated)"
    try:
        p = subprocess.run(["eject", "-t", device], capture_output=True, text=True)
    except OSError as e:
        return False, "Riparr could not close the tray (%s)." % e
    if p.returncode != 0:
        return False, ((p.stderr or p.stdout).strip()
                       or "The drive would not pull the tray in.")
    if not wait:
        return True, "Tray closed."
    # Closing returns long before the disc is readable -- a DVD takes 15-25 s to spin
    # up and report its table of contents, and asking too early gets "no medium".
    #
    # "Present" alone is not enough to stop waiting. The drive can report a disc a
    # moment before it can describe one, and `optical_drives()` caches a disc's
    # identity for as long as it stays loaded -- so a read taken one second too early
    # would latch a nameless, zero-byte disc until the next eject, and the rip that
    # followed would be called "Unknown disc". Wait for an identity, and throw away
    # any half-answer taken on the way there.
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(2)
        d = next((x for x in optical_drives() if x.get("present")), None)
        if not d:
            continue
        if d.get("size_bytes") or d.get("label"):
            return True, "Tray closed."
        _disc_cache.pop(d["device"], None)
    return False, ("The tray closed but the drive could not read a disc in it. "
                   "Put the disc in and try again.")


def tray_gesture(device="/dev/sr0", cycles=2, move=None):
    """Say something by opening and closing the tray -- the loudest thing this box owns.

    Unmissable across a room, and it is machinery, so it is deliberately restrained:
    a couple of cycles, not a drum solo. The tray is left **open** at the end, because
    whatever the box was trying to say, the user's disc is theirs to take back.

    `move` makes each movement, and returns None once the gesture has been called off.
    """
    if MOCK:
        return {"ok": True, "message": "Tray gesture (simulated)"}
    move = move or (lambda fn, *a, **k: fn(*a, **k))
    ok = True
    for i in range(max(1, cycles)):
        r = move(eject, device)
        if r is None:
            return {"ok": False, "message": "Stopped moving the tray."}
        ok = ok and r.get("ok")
        time.sleep(1.2)
        if i < cycles - 1:
            done = move(close_tray, device, wait=0)
            if done is None:
                return {"ok": False, "message": "Stopped moving the tray."}
            ok = ok and done[0]
            time.sleep(1.2)
    return {"ok": ok, "message": "Opened the tray %d times." % max(1, cycles)}


def duplicate_signal(device="/dev/sr0", mode="flash", stopped=lambda: False, move=None):
    """Tell somebody with no screen that this disc is already in their library.

    Ordering matters: the light can only be blinked while the disc is still in the
    drive, so that happens first and the eject follows. Returns a message describing
    what was actually done, which is not always what was asked -- a flash that never
    reached the drive falls back to the tray rather than silently doing nothing. One
    that gave up on a struggling drive does not: opening and closing the tray would have
    it read that disc again, and the eject to come is signal enough.
    """
    if mode == "off":
        return {"ok": True, "message": "No physical signal (turned off)."}
    out = []
    flashed = False
    if mode in ("flash", "both"):
        r = drive_flash(device, stopped=stopped, **DUPLICATE_PATTERN)
        flashed = r.get("ok")
        out.append(r.get("message"))
        if r.get("struggled") or stopped():
            return {"ok": False, "message": " ".join(x for x in out if x)}
    if mode == "tray" or mode == "both" or (mode == "flash" and not flashed):
        if mode == "flash":
            out.append("Falling back to the tray.")
        out.append(tray_gesture(device, move=move).get("message"))
    return {"ok": True, "message": " ".join(x for x in out if x)}


def eject(device="/dev/sr0"):
    """Give the user their disc back. There is no physical button on the enclosure."""
    if MOCK:
        return {"ok": True, "message": "Tray ejected (simulated)"}
    try:
        p = subprocess.run(["eject", device], capture_output=True, text=True)
    except OSError as e:
        # Giving the disc back is a courtesy; it is never the point of the job. This
        # used to raise straight through the failure handler that called it, so a box
        # without /usr/bin/eject reported "No such file or directory: 'eject'" as the
        # reason a rip failed -- masking the real error entirely and costing a session.
        return {"ok": False, "message": "Riparr could not open the tray (%s)." % e}
    return {"ok": p.returncode == 0,
            "message": (p.stderr or p.stdout).strip() or "Tray ejected"}


def tray_open(device="/dev/sr0"):
    """True only when the drive says its tray is open. Unsure counts as closed."""
    return not MOCK and OPT.tray_status(device)[1] == "open"


def tray_button(device="/dev/sr0"):
    """What the Eject button does: open the tray, or pull it back in if it is open.

    The box has no button of its own, so the page is the only way to move the tray --
    and it could only ever open it. Somebody across the house who wanted a disc read
    again had to walk over and push the tray in by hand. One button, both directions,
    decided here from the drive rather than from whatever the page last rendered.

    Only an answer of "open" closes. A drive that cannot say where its tray is gets
    the eject it always got, which is the direction that hands a disc back.

    The close does not wait for the disc to be read: the disc watcher picks it up
    exactly as it does a tray pushed in by hand.
    """
    if tray_open(device):
        ok, message = close_tray(device, wait=0)
        return {"ok": ok, "action": "close",
                "message": "Tray closed. Give the drive a moment to read the disc."
                           if ok else message}
    return dict(eject(device), action="eject")


# ─────────────────────────────── wi-fi ───────────────────────────────

def _wifi_iface():
    for path in _glob("/sys/class/net/*/wireless"):
        return path.split("/")[4]
    return None


def _dbm_to_quality(dbm):
    """dBm to a 0-100 bar, the way most wireless UIs do it.

    -50 and better is full, -100 is nothing, linear between. This is a presentation
    number and a lossy one, which is exactly why the dBm is reported alongside it
    rather than instead of it.
    """
    if dbm is None:
        return None
    return max(0, min(100, int(round(2 * (dbm + 100)))))


def wifi_status():
    """What the box is actually associated with.

    This used to ask `nmcli`, which does not exist here: the image runs
    systemd-networkd with wpa_supplicant and ships no NetworkManager at all. Every
    lookup therefore returned nothing, and the interface reported a perfectly healthy
    5 GHz link as "not connected" with no SSID. `iw` is present, and says more than
    nmcli would have — the real signal in dBm, the frequency, and the negotiated rate.
    """
    if MOCK:
        return {"connected": True, "ssid": "HomeNetwork", "signal": 78,
                "signal_dbm": -52, "band": "2.4", "freq_mhz": 2437,
                "bitrate_mbps": 72.2, "ip": "192.168.1.84",
                "iface": "wlan0", "mode": "client"}
    if IS_CONTAINER:
        # The host's connection, whatever sort it is. If this page can be read, it works.
        return {"connected": True, "ssid": None, "signal": None, "signal_dbm": None,
                "band": None, "freq_mhz": None, "bitrate_mbps": None,
                "ip": _ip(), "iface": None, "mode": "container"}

    iface = _wifi_iface() or "wlan0"
    base = {"connected": False, "ssid": None, "signal": None, "signal_dbm": None,
            "band": None, "freq_mhz": None, "bitrate_mbps": None,
            "ip": _ip(), "iface": iface, "mode": "client"}

    out = _run(["iw", "dev", iface, "link"], timeout=5) or ""
    if "Connected to" not in out:
        return base

    def grab(pattern, cast=str):
        m = re.search(pattern, out)
        if not m:
            return None
        try:
            return cast(m.group(1))
        except (TypeError, ValueError):
            return None

    dbm = grab(r"signal:\s*(-?\d+)\s*dBm", int)
    freq = grab(r"freq:\s*(\d+)", int)
    base.update({
        "connected": True,
        "ssid": grab(r"SSID:\s*(.+)", lambda v: v.strip()),
        "signal_dbm": dbm,
        "signal": _dbm_to_quality(dbm),
        "freq_mhz": freq,
        # The band is worth surfacing: 5 GHz is several times the throughput the
        # design was originally sized against, and it is the single number that most
        # changes how long a rip takes to land on the share.
        "band": None if not freq else ("6" if freq >= 5925 else
                                       "5" if freq >= 4900 else "2.4"),
        "bitrate_mbps": grab(r"tx bitrate:\s*([\d.]+)", float),
    })
    return base


def _band_of(freq):
    """The band a frequency belongs to, or None. Matches wifi_status()'s derivation."""
    if not freq:
        return None
    return "6" if freq >= 5925 else "5" if freq >= 4900 else "2.4"


def wifi_scan():
    """Every network the radio can see, whatever band it is on.

    This used to shell out to `nmcli`, which is not installed: the image runs
    systemd-networkd with wpa_supplicant and ships no NetworkManager at all. So the
    real path silently returned an empty list on every board Riparr has ever run on,
    and only the mock ever produced a network. `wifi_status` had already been moved off
    nmcli for exactly this reason; scanning and joining were left behind.

    `wpa_cli` is the right tool for this stack, and it does not need root: the control
    socket is `GROUP=netdev` (see the Preparer's wpa_conf), so the service account
    being in `netdev` is the whole permission story.

    No band filtering. It used to drop 5 GHz on the belief the board was a Pi Zero 2 W,
    whose radio is 2.4-only -- but the reference board is dual-band and others go to
    Wi-Fi 6, so the filter hid networks the hardware can actually join. The radio is
    its own filter: a 2.4-only board never returns a 5 GHz result.
    """
    if MOCK:
        return [
            {"ssid": "HomeNetwork", "signal": 82, "secure": True, "band": "2.4"},
            {"ssid": "HomeNetwork 5G", "signal": 74, "secure": True, "band": "5"},
            {"ssid": "Masons", "signal": 54, "secure": True, "band": "2.4"},
            {"ssid": "ROG 2G", "signal": 38, "secure": True, "band": "2.4"},
            {"ssid": "xr500", "signal": 21, "secure": True, "band": "5"},
        ]
    iface = _wifi_iface() or "wlan0"
    # Ask for a fresh sweep, then read the table. `scan` returns before the sweep is
    # done -- it is a request, not a result -- so the results read below may be from
    # the previous one. That is the correct trade: a stale list now beats a blank page
    # for four seconds, and the caller can scan again.
    _run(["wpa_cli", "-i", iface, "scan"], timeout=5)
    time.sleep(2.5)
    out = _run(["wpa_cli", "-i", iface, "scan_results"], timeout=8) or ""
    nets = {}
    for line in out.splitlines():
        f = line.split("\t")
        # bssid / frequency / signal level / flags / ssid -- and a header line, and
        # `Selected interface` chatter, neither of which has five fields.
        if len(f) < 5 or f[0] == "bssid":
            continue
        ssid = f[4].strip()
        if not ssid:
            continue                       # a hidden network has nothing to show
        try:
            freq, dbm = int(f[1]), int(f[2])
        except ValueError:
            continue
        sig = _dbm_to_quality(dbm) or 0
        flags = f[3]
        if ssid not in nets or sig > nets[ssid]["signal"]:
            nets[ssid] = {"ssid": ssid, "signal": sig, "signal_dbm": dbm,
                          "secure": ("WPA" in flags or "WEP" in flags),
                          "band": _band_of(freq)}
    return sorted(nets.values(), key=lambda n: -n["signal"])


# ─────────────────────── more than one network ───────────────────────
#
# The box is meant to be carried. Taking it to a friend's house to show it off means
# their SSID and password have to be in it *before* it gets there -- there is no
# screen, no keyboard, and no way to type a password into a box that cannot reach the
# network the browser is on. So Riparr keeps an ordered list of networks rather than
# one, exactly as a phone does, and wpa_supplicant picks whichever it can see.
#
# The passphrase is never stored or written as a passphrase. It is turned into the
# 256-bit PSK on the way in (PBKDF2-HMAC-SHA1, 4096 iterations, the SSID as salt --
# IEEE 802.11i Annex H.4), which is what wpa_supplicant wants anyway and means a
# stolen card yields a key for one network rather than a password somebody reuses.

def wifi_psk(ssid, passphrase):
    """The 64-hex PSK for this SSID and passphrase, or "" for an open network."""
    if not passphrase:
        return ""
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode("utf-8"),
                               ssid.encode("utf-8"), 4096, 32).hex()


RUN_DIR = "/run/riparr"
WIFI_REQUEST = "/run/riparr/wifi.request"
WIFI_STATE = "/run/riparr/wifi.state"
WIFI_UNIT = "/etc/systemd/system/riparr-wifi.path"


# ── what should be installed outside /opt/riparr, and whether it is ──
#
# Riparr is two halves. The half in /opt/riparr the service can replace itself; the half
# in /etc/systemd/system and /usr/local/lib/riparr it cannot, because it runs as an
# unprivileged account with NoNewPrivileges=yes and every root door executes a fixed
# script from a directory it cannot write. That is deliberate -- the alternative is a
# web service that can run anything as root.
#
# The consequence is that the two halves can drift, and until 0.3.3 nothing noticed:
# riparr-library.service was never installed by anything, so no box mounted its share at
# boot, and the interface reported a perfectly good share as permanently lost. Something
# has to be able to say "this box is missing a part", or the next one is found the same
# way -- by a user, weeks later, from the symptom.
#
# (unit-or-script name, where it belongs, what it does, is it required)
SYSTEM_COMPONENTS = [
    ("riparr.service",          "unit",   "Runs Riparr itself",                 True),
    ("riparr-library.service",  "unit",   "Mounts your library share at boot",  True),
    ("riparr-restart.path",     "unit",   "Restarting Riparr after an update",  True),
    ("riparr-restart.service",  "unit",   "Restarting Riparr after an update",  True),
    ("riparr-remount.path",     "unit",   "The Reconnect button",               True),
    ("riparr-remount.service",  "unit",   "The Reconnect button",               True),
    ("riparr-provision.path",   "unit",   "Applies system changes after an update", True),
    ("riparr-provision.service","unit",   "Applies system changes after an update", True),
    ("riparr-netwatch.service", "unit",   "Recovers Wi-Fi that dies silently",  True),
    ("riparr-wifi.path",        "unit",   "Changing Wi-Fi networks",            True),
    ("riparr-wifi.service",     "unit",   "Changing Wi-Fi networks",            True),
    ("riparr-makemkv.path",     "unit",   "Installing MakeMKV",                 True),
    ("riparr-makemkv.service",  "unit",   "Installing MakeMKV",                 True),
    ("riparr-dvdtools.path",    "unit",   "Installing the DVD backup tools",    True),
    ("riparr-dvdtools.service", "unit",   "Installing the DVD backup tools",    True),
    ("riparr-cdtools.path",     "unit",   "Installing the music CD tools",      True),
    ("riparr-cdtools.service",  "unit",   "Installing the music CD tools",      True),
    ("riparr-reboot.path",      "unit",   "Restart from the web page",          True),
    ("riparr-reboot.service",   "unit",   "Restart from the web page",          True),
    ("riparr-poweroff.path",    "unit",   "Shut down from the web page",        True),
    ("riparr-poweroff.service", "unit",   "Shut down from the web page",        True),
    ("riparr-usbhost.path",     "unit",   "The USB-C socket fix",               True),
    ("riparr-usbhost.service",  "unit",   "The USB-C socket fix",               True),
    ("wifi-apply.sh",           "script", "Changing Wi-Fi networks",            True),
    ("usbhost-fix.sh",          "script", "The USB-C socket fix",               True),
    ("makemkv-run.sh",          "script", "Installing MakeMKV",                 True),
    ("makemkv-install.sh",      "script", "Installing MakeMKV",                 True),
    ("makemkv-manifest.json",   "script", "Which MakeMKV to install, and its checksums", True),
    ("dvdtools-install.sh",     "script", "Installing the DVD backup tools",    True),
    ("cdtools-install.sh",      "script", "Installing the music CD tools",      True),
    ("netwatch.sh",             "script", "Recovers Wi-Fi that dies silently",  True),
    ("netwatch-settings.py",    "script", "Your Wi-Fi recovery settings",       True),
    ("mount-library.sh",        "script", "Mounts your library share",          True),
    ("apply-system.sh",         "script", "Installs the parts on this list",    True),
]

UNIT_DIR = "/etc/systemd/system"
HELPER_DIR = "/usr/local/lib/riparr"
PKG_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), "packaging")
TOOLS_DIR = os.path.join(os.path.dirname(PKG_DIR), "tools")


def _packaged(name):
    """Where the shipped copy of a component lives inside /opt/riparr."""
    for d in (PKG_DIR, TOOLS_DIR):
        c = os.path.join(d, name)
        if os.path.exists(c):
            return c
    return None


def _same(a, b):
    try:
        with open(a, "rb") as f1, open(b, "rb") as f2:
            return hashlib.sha256(f1.read()).digest() == \
                   hashlib.sha256(f2.read()).digest()
    except OSError:
        return False


def system_components():
    """What is installed outside /opt/riparr, and whether it matches what shipped.

    Three states, and the middle one is the interesting one:

      ok      installed and identical to the copy in this release
      stale   installed, but an older version than the one now in /opt/riparr --
              which is what an update that could not apply its system half leaves
      missing not installed at all

    `stale` matters because it is invisible from every other angle. The box reports the
    new version, the files are on disk, and the running units are last release's.
    """
    if MOCK:
        return {"components": [], "ok": True, "missing": 0, "stale": 0,
                "repairable": False, "mock": True}
    if IS_CONTAINER:
        # Both halves come in one image, so they cannot drift apart.
        return {"components": [], "ok": True, "missing": 0, "stale": 0,
                "repairable": False, "container": True}
    out, missing, stale = [], 0, 0
    for name, kind, why, required in SYSTEM_COMPONENTS:
        target = os.path.join(UNIT_DIR if kind == "unit" else HELPER_DIR, name)
        shipped = _packaged(name)
        if not os.path.exists(target):
            state = "missing"
            missing += 1
        elif shipped and not _same(target, shipped):
            state = "stale"
            stale += 1
        else:
            state = "ok"
        out.append({"name": name, "kind": kind, "why": why, "state": state,
                    "path": target, "required": required})
    return {"components": out, "ok": not (missing or stale),
            "missing": missing, "stale": stale,
            "repairable": provision_bridge_available()}


REMOUNT_REQUEST = "/run/riparr/remount.request"
REMOUNT_UNIT = "/etc/systemd/system/riparr-remount.path"


def remount_bridge_available():
    """Can this process ask the root side to remount the library shares?

    Same one-way door as the rest. Mounting needs privileges this service does not have
    and must never be given, so the whole interface is one empty file.
    """
    return os.path.exists(REMOUNT_UNIT) and os.path.isdir(RUN_DIR) and os.access(
        RUN_DIR, os.W_OK)


def request_remount():
    """Ask the root side to remount. True if the request was placed.

    Exists because there was no way back. A share that dropped -- a NAS asleep, a
    reboot, a cable -- left a configured share that read as permanently lost, and the
    only route the interface offered was deleting it and adding it again, retyping the
    credentials to fix something that was never wrong with them. The mount script is
    idempotent and never fails, so asking again is always safe.
    """
    if not remount_bridge_available():
        return False
    try:
        with open(REMOUNT_REQUEST, "w"):
            pass
        return True
    except OSError:
        return False


PROVISION_REQUEST = "/run/riparr/provision.request"
PROVISION_UNIT = "/etc/systemd/system/riparr-provision.path"


def provision_bridge_available():
    """Can this process ask the root side to install the units it just downloaded?

    The in-app updater replaces /opt/riparr and restarts the service, but it runs as
    the riparr account and cannot write /etc/systemd/system -- so for a long time a
    release that added a systemd unit shipped the file and installed nothing on every
    box that updated from the web page, while a freshly written card got it. The unit
    sat in packaging/ looking installed.

    Same one-way door as the rest: one empty file, nothing in it to parse. The request
    means "install what is in /opt/riparr/packaging now", and that arrived through a
    checksum-verified release archive.
    """
    return os.path.exists(PROVISION_UNIT) and os.path.isdir(RUN_DIR) and os.access(
        RUN_DIR, os.W_OK)


def request_provision():
    """Ask the root side to apply system changes. True if the request was placed.

    False means this box predates the door -- the units cannot be installed from here
    and somebody has to re-run the installer once. The caller says so rather than
    reporting a clean update that silently left half of itself on disk.
    """
    if not provision_bridge_available():
        return False
    try:
        with open(PROVISION_REQUEST, "w"):
            pass
        return True
    except OSError:
        return False


def wifi_bridge_available():
    """Can this process ask the root side to rewrite wpa_supplicant's config?

    Same one-way door as MakeMKV, restart and shut down: the service creates one file
    in its own runtime directory and a path unit turns that into a root oneshot whose
    command line is fixed in the unit. Nothing in the file is parsed, so there is
    nothing in it to trust -- the root side reads the network list from the database,
    which only this service can write, and only behind authentication.
    """
    return os.path.exists(WIFI_UNIT) and os.path.isdir(RUN_DIR) and os.access(
        RUN_DIR, os.W_OK)


# Off the appliance there is no wpa_supplicant to reload, so the mock walks the same
# states the root script publishes -- including seeding the list from the "current"
# connection, which is what the import step does on real hardware. The plumbing below
# it (the path unit, the script, the merge) is real and is NOT exercised here; it is
# unvalidated until it runs on a board.
_MOCK_WIFI = {"state": None}


def wifi_apply():
    """Ask for the saved list to be written out and wpa_supplicant reloaded."""
    if MOCK:
        from . import db
        nets = db.get("wifi_networks") or []
        if not nets:
            nets = [{"ssid": wifi_status()["ssid"], "psk": "0" * 64, "open": False,
                     "added_at": int(time.time())}]
            db.set("wifi_networks", nets)
        _MOCK_WIFI["state"] = {"phase": "done", "at": int(time.time()), "detail": "",
                               "message": "Connected to %s" % nets[0]["ssid"]}
        return {"ok": True, "message": "Applied (simulated)"}
    if IS_CONTAINER:
        return {"ok": False, "error": CT.WIFI}
    if not wifi_bridge_available():
        return {"ok": False,
                "error": "This copy of Riparr was installed before it could change "
                         "Wi-Fi from the web interface. Re-run the installer:\n\n"
                         "    sudo bash /opt/riparr/tools/install.sh"}
    try:
        with open(WIFI_REQUEST, "w") as f:
            f.write("%d\n" % int(time.time()))
    except OSError as e:
        return {"ok": False, "error": "Could not ask the system to apply it: %s" % e}
    return {"ok": True, "message": "Applying"}


WIFI_MERGED = "/run/riparr/wifi.merged.json"


def wifi_adopt():
    """Take up any network the root side found in the live config and we did not know.

    The card is written with one network already on it. Nothing in the database knows
    about that network, so the first time somebody saved a second one the config would
    have been rewritten with only the second in it -- and the box would come home,
    see nothing it recognised, and have no screen with which to say so.

    So the apply script merges, and publishes what it merged. This picks that up, which
    is what makes the network the Preparer wrote appear in the list like any other:
    orderable, removable, and visibly there.

    Returns True when the stored list changed.
    """
    from . import db
    if MOCK:
        return False
    try:
        with open(WIFI_MERGED) as f:
            merged = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(merged, list):
        return False
    have = db.get("wifi_networks") or []
    known = {n.get("ssid") for n in have if isinstance(n, dict)}
    added = [{"ssid": n["ssid"], "psk": n.get("psk") or "",
              "open": not n.get("psk"), "added_at": int(time.time())}
             for n in merged
             if isinstance(n, dict) and n.get("ssid") and n["ssid"] not in known]
    if not added:
        return False
    db.set("wifi_networks", list(have) + added)
    return True


def wifi_apply_state():
    """What the root side said about the last apply, or None if it has not run."""
    if MOCK:
        return _MOCK_WIFI["state"]
    try:
        with open(WIFI_STATE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) else None


def wifi_connect(ssid, password):
    """Kept for the one-network case: save it at the top, then apply.

    The old implementation called `nmcli dev wifi connect`, which on this image is a
    command that does not exist -- so it reported failure with an empty message and
    nothing changed. Joining is now the same operation as saving, because on a headless
    box those really are the same thing: the list is what survives a reboot, and a
    connection that does not is a connection that strands the box.
    """
    if IS_CONTAINER:
        return {"ok": False, "message": CT.WIFI}
    from . import db
    nets = [n for n in (db.get("wifi_networks") or []) if n.get("ssid") != ssid]
    nets.insert(0, {"ssid": ssid, "psk": wifi_psk(ssid, password),
                    "open": not password, "added_at": int(time.time())})
    db.set("wifi_networks", nets)
    r = wifi_apply()
    if not r.get("ok"):
        return {"ok": False, "message": r.get("error", "Could not apply the change.")}
    return {"ok": True, "message": "Saved. The box is joining %s." % ssid}


# ─────────────────────────────── makemkv ───────────────────────────────

def makemkv_status():
    """The one setting that needs periodic attention, so it is reported first-class."""
    if MOCK:
        # RIPARR_MOCK_MAKEMKV lets the first-run and expiry paths be exercised off-Pi:
        #   missing  — not installed, so the licence + install flow shows
        #   expiring — installed, key nearly dead, so the warning paths show
        #   old      — installed, but older than the pinned version, so upgrade shows
        mode = os.environ.get("RIPARR_MOCK_MAKEMKV", "ready")
        if mode == "missing":
            return {"installed": False, "version": None, "eula_accepted": False,
                    "key_type": None, "key_expires": None, "days_left": None}
        if mode == "old":
            return {"installed": True, "version": "1.18.4", "eula_accepted": True,
                    "key_type": "beta", "key_expires": "2026-10-31", "days_left": 30,
                    "key_stale": False}
        if mode == "expiring":
            return {"installed": True, "version": "2.0.0", "eula_accepted": True,
                    "key_type": "beta", "key_expires": "2026-08-23", "days_left": 4}
        return {"installed": True, "version": "2.0.0", "eula_accepted": True,
                "key_type": "beta", "key_expires": "2026-10-14", "days_left": 56}
    binary = shutil.which("makemkvcon") or "/usr/local/bin/makemkvcon"
    installed = os.path.exists(binary)
    ver = _makemkv_version(binary) if installed else None
    out = {"installed": installed, "version": ver,
           "eula_accepted": _makemkv_eula_accepted()}
    out.update(_key_state())
    return out


def _key_state():
    """Key type and days remaining, off the database rather than off the network.

    This runs on every status poll, so it makes no request and reads no file that might
    block. `makemkv._record_expiry` puts the date here whenever a source was reached;
    until one has been, the honest answer is None and the interface says "unknown"
    rather than inventing a countdown.

    These three fields were hardcoded to None on real hardware while the only values that
    were ever not-None came from the MOCK branch above -- which meant every expiry
    warning, the key_expiring notification and the "N days left" pill were unreachable
    code on the machines they were written for.
    """
    from . import db
    key = (db.get("makemkv_key") or "").strip()
    if not key:
        return {"key_type": None, "key_expires": None, "days_left": None,
                "key_stale": False}
    if not key.startswith("T-"):
        # Purchased keys do not expire, so there is nothing to count down.
        return {"key_type": "purchased", "key_expires": None, "days_left": None,
                "key_stale": False}

    stale = bool(db.get("makemkv_key_stale"))
    iso = (db.get("makemkv_key_expires") or "").strip()
    days = None
    if iso:
        try:
            y, m, d = (int(x) for x in iso.split("-"))
            days = (datetime.date(y, m, d) - datetime.date.today()).days
        except (ValueError, TypeError):
            iso = ""
    return {"key_type": "beta", "key_expires": iso or None, "days_left": days,
            "key_stale": stale}


_version_cache = {}


VERSION_FILE = "/usr/local/lib/riparr/makemkv.version"
EULA_FILE = "/usr/local/lib/riparr/makemkv.eula"


def _makemkv_eula_accepted():
    """Whether the installed MakeMKV was installed under an accepted licence.

    This used to look for ~/.MakeMKV/eula_accepted, which MakeMKV never creates — the
    bin package's Makefile gate is a differently named file inside the build directory,
    and it is gone once the build is. So this was always False, and the interface went
    on asking for consent that had already been given and recorded.

    Our installer cannot run without --accept-eula, so it writes EULA_FILE at the point
    the user's consent was acted on. The legacy path is still honoured for a MakeMKV
    that arrived some other way.
    """
    return (os.path.exists(EULA_FILE)
            or os.path.exists(os.path.expanduser("~/.MakeMKV/eula_accepted")))


def _makemkv_version(binary):
    """The version, without running makemkvcon at all.

    There is no cheap way to ask the binary. It has no --version and no --help — both
    print usage and exit non-zero. `-r info disc:99` does print the banner, but it
    enumerates every optical device first and blocks for 20+ seconds doing it, which is
    impossible for an endpoint the status page polls and would collide with a rip. The
    version strings inside the executable belong to bundled libraries, not to MakeMKV.

    So the installer records it at install time, when it is already known from the
    tarball name. A MakeMKV installed some other way has no such file; report the
    version as unknown rather than paying 20 seconds to find out.
    """
    try:
        key = (binary, os.path.getmtime(binary))
    except OSError:
        return None
    if key in _version_cache:
        return _version_cache[key]
    ver = None
    try:
        with open(VERSION_FILE) as f:
            m = re.match(r"\s*v?([\d.]+)", f.read())
            ver = m.group(1) if m else None
    except OSError:
        pass
    _version_cache.clear()
    _version_cache[key] = ver
    return ver


# ─────────────────────────────── helpers ───────────────────────────────

def _read(path):
    try:
        return open(path, errors="ignore").read()
    except OSError:
        return ""


def _run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout).stdout
    except Exception:
        return None


def _glob(pat):
    import glob
    return glob.glob(pat)


def _osname():
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip('"')
    return "Linux"


def _ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None
