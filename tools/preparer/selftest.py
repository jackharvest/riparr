#!/usr/bin/env python3
"""Checks for the parts of the card write that do not need the card.

Run it anywhere: `python3 selftest.py`.

The Preparer writes SD cards on three operating systems and can only be run on one of
them at a time, so the pieces most likely to corrupt a card silently -- sector
arithmetic, device-name matching, partition classification -- are written as functions
that take data and return data, and are checked here against tables. That convention
already existed for the Wi-Fi and disk parsers; this extends it across the write.

**What this does not do is prove a card boots.** It cannot, on any platform. It is the
floor, not the ceiling: it catches the arithmetic, and hardware catches the rest.
"""
import io
import subprocess
import sys

import hostos
from hostos import linux, windows

FAILED = []


def check(name, got, want):
    if got != want:
        FAILED.append("%s\n     got  %r\n     want %r" % (name, got, want))


def group(title):
    print("\n%s" % title)


# ───────────────────────────── Device identifiers ─────────────────────────────
# The last thing standing between a typo and somebody's root disk, so both halves
# matter: what it accepts, and what it refuses.

def test_device_ids():
    group("device identifiers")
    from hostos import darwin
    table = [
        (darwin, "disk4", True), (darwin, "disk11", True),
        (darwin, "disk4s1", False), (darwin, "rdisk4", False),
        (darwin, "/dev/disk4", False), (darwin, "", False), (darwin, "sdb", False),

        (linux, "sdb", True), (linux, "mmcblk0", True), (linux, "nvme0n1", True),
        (linux, "sdb1", False), (linux, "mmcblk0p1", False), (linux, "/dev/sdb", False),
        (linux, "sd", False), (linux, "", False), (linux, "disk4", False),

        (windows, r"\\.\PHYSICALDRIVE2", True), (windows, r"\\.\physicaldrive2", True),
        (windows, r"\\.\PHYSICALDRIVE", False), (windows, "C:", False),
        (windows, r"\\.\PHYSICALDRIVE2 ", False), (windows, "", False),
    ]
    for mod, dev, want in table:
        check("%s.valid_device_id(%r)" % (mod.NAME, dev), mod.valid_device_id(dev), want)
    print("  %d identifiers" % len(table))


# ───────────────────────────── Which Mac disks are cards ─────────────────────────────
# A built-in SD slot is "Internal" to macOS, and so is the disk the Mac runs from. This
# is the one list where mistaking the second for the first ends somebody's computer.

def test_mac_disks():
    group("Mac disks")
    import plistlib
    import types
    import core
    from hostos import darwin

    def disk(name, bus, internal, removable, size=32_000_000_000, **more):
        return dict({"MediaName": name, "BusProtocol": bus, "Internal": internal,
                     "RemovableMedia": removable, "Ejectable": removable,
                     "TotalSize": size, "VirtualOrPhysical": "Physical"}, **more)

    APFS = {"FilesystemType": "apfs", "ParentWholeDisk": "disk3",
            "APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]}
    SSD = disk("APPLE SSD", "Apple Fabric", True, False, 1_000_000_000_000)
    SLOT = disk("Built In SDXC Reader", "Secure Digital", True, True)
    USB = disk("Card Reader", "USB", False, True)

    def offered(root, internal, external):
        infos = dict(internal, **external)

        def run(cmd, **kw):
            out = b""
            if cmd[:3] == ["diskutil", "list", "-plist"]:
                found = {"internal": internal, "external": external}[cmd[3]]
                out = plistlib.dumps({"AllDisksAndPartitions": [
                    {"DeviceIdentifier": i} for i in found]})
            elif cmd[:3] == ["diskutil", "info", "-plist"]:
                got = root if cmd[3] == "/" else infos.get(cmd[3])
                out = plistlib.dumps(got) if got is not None else b""
            return types.SimpleNamespace(stdout=out, stderr=b"", returncode=0)

        real, had = darwin.subprocess, core.hostos
        darwin.subprocess = types.SimpleNamespace(run=run)
        core.hostos = darwin
        try:
            return [(d["id"], d["kind"]) for d in core.list_disks()]
        finally:
            darwin.subprocess, core.hostos = real, had

    table = [
        ("a card in the built-in slot", APFS, {"disk0": SSD, "disk6": SLOT}, {},
         [("disk6", "sd")]),
        ("a built-in slot and a USB reader", APFS, {"disk0": SSD, "disk6": SLOT},
         {"disk7": USB}, [("disk6", "sd"), ("disk7", "reader")]),
        ("no card anywhere", APFS, {"disk0": SSD}, {}, []),
        ("an SSD that claims to be removable", APFS,
         {"disk0": dict(SSD, RemovableMedia=True, Ejectable=True)}, {}, []),
        ("a second internal SSD that does", APFS,
         {"disk0": SSD, "disk1": dict(SSD, RemovableMedia=True, Ejectable=True)}, {}, []),
        ("a fixed disk on the SD bus", APFS,
         {"disk0": SSD, "disk6": dict(SLOT, RemovableMedia="Fixed")}, {}, []),
        ("a Mac running from its SD slot", dict(APFS, APFSPhysicalStores=[
            {"APFSPhysicalStore": "disk6s2"}]), {"disk0": SSD, "disk6": SLOT}, {}, []),
        ("a Mac running from a USB card", dict(APFS, APFSPhysicalStores=[
            {"APFSPhysicalStore": "disk7s2"}]), {"disk0": SSD}, {"disk7": USB}, []),
        ("/ on HFS+", {"FilesystemType": "hfs", "ParentWholeDisk": "disk0"},
         {"disk0": SSD, "disk6": SLOT}, {}, [("disk6", "sd")]),
        # Nothing internal is offered unless the startup disk is known for certain.
        ("no answer about /", None, {"disk0": SSD, "disk6": SLOT}, {"disk7": USB},
         [("disk7", "reader")]),
        ("APFS with no physical store named", dict(APFS, APFSPhysicalStores=[]),
         {"disk0": SSD, "disk6": SLOT}, {}, []),
        ("a store under a name nobody knows", dict(APFS, APFSPhysicalStores=[
            {"APFSPhysicalStore": "disk0s2"}, {"APFSPhysicalStore": "?"}]),
         {"disk0": SSD, "disk6": SLOT}, {}, []),
    ]
    for name, root, internal, external, want in table:
        check("mac: " + name, offered(root, internal, external), want)

    had = darwin._boot_disks
    darwin._boot_disks = lambda: {"disk0", "disk3"}
    try:
        check("mac: the writer refuses the startup disk", darwin.unmount_disk("disk0")[0],
              False)
    finally:
        darwin._boot_disks = had
    print("  %d arrangements" % len(table))


# ───────────────────────────── Partition naming ─────────────────────────────
# sdb1 but mmcblk0p1: a name already ending in a digit takes a `p`. Getting this wrong
# on a card in a native reader -- the exact hardware this tool is for -- provisions a
# device that is not there.

def test_partition_names():
    group("partition names")
    table = [("sdb", "/dev/sdb1"), ("sdc", "/dev/sdc1"),
             ("mmcblk0", "/dev/mmcblk0p1"), ("nvme0n1", "/dev/nvme0n1p1")]
    for dev, want in table:
        check("linux.partition_devices(%r)" % dev,
              linux.partition_devices(dev, 1), [want])
    from hostos import darwin
    check("darwin.partition_devices('disk4')", darwin.partition_devices("disk4", 1),
          ["/dev/rdisk4s1", "/dev/disk4s1"])
    check("windows.partition_devices", windows.partition_devices(r"\\.\PHYSICALDRIVE2", 1),
          [])
    print("  %d layouts" % (len(table) + 2))


# ───────────────────────────── Which mounts are ours ─────────────────────────────
# /dev/sdb owns /dev/sdb1. It does not own /dev/sdbb1, and unmounting that would mean
# yanking a second card out from under whatever is using it.

def test_mount_matching():
    group("mount matching")
    text = (
        "sysfs /sys sysfs rw 0 0\n"
        "/dev/sda2 / ext4 rw 0 0\n"
        "/dev/sdb1 /media/jack/boot vfat rw 0 0\n"
        "/dev/sdb2 /media/jack/boot/nested ext4 rw 0 0\n"
        "/dev/sdbb1 /media/jack/OTHER-CARD vfat rw 0 0\n"
        "/dev/mmcblk0p1 /media/jack/card vfat rw 0 0\n"
        "/dev/sdb10 /media/jack/with\\040space vfat rw 0 0\n"
    )
    # Nested mounts first, so a child is released before its parent.
    check("sdb", linux.parse_mounts(text, "sdb"),
          ["/media/jack/boot/nested", "/media/jack/with space", "/media/jack/boot"])
    check("sdbb (not sdb's)", linux.parse_mounts(text, "sdbb"),
          ["/media/jack/OTHER-CARD"])
    check("mmcblk0", linux.parse_mounts(text, "mmcblk0"), ["/media/jack/card"])
    check("sda", linux.parse_mounts(text, "sda"), ["/"])
    check("sdz (nothing)", linux.parse_mounts(text, "sdz"), [])
    print("  5 cases, including the /dev/sdbb1 trap and an escaped space")


# ───────────────────────────── The Windows command line ─────────────────────────────

def test_cmdline():
    group("windows command line")
    cases = [
        [r"C:\Program Files\Riparr\writer.py"],
        ["C:\\dir\\"],
        ["--dev", r"\\.\PHYSICALDRIVE2"],
        ["a b", 'c"d', "e\\\\f"],
        ["--sha256", ""],
    ]
    for c in cases:
        check("cmdline(%r)" % c, windows.cmdline(c), subprocess.list2cmdline(c))
    print("  %d command lines, against subprocess.list2cmdline" % len(cases))


# ───────────────────────────── Sector arithmetic ─────────────────────────────
# The Windows sink is the only one of the three that does its own block handling, and it
# is the one that cannot be tried out here. Every byte handed to it must reach the card
# in order, and the tail must be padded up to a whole sector -- a short final write is
# rejected outright on an unbuffered handle, which would fail the write at 99%.

def test_sink_blocking():
    group("windows sector arithmetic")

    class Fake(windows._WinSink):
        def __init__(self):
            self.buf = bytearray()
            self.first = b""
            self.err = ""
            self.handle = self        # _seek and _read below find the card through it
            self.scratch = None
            self.out = bytearray(windows.SECTOR)
            self.pos = windows.SECTOR
            self.wrote = []

        def _emit(self, data):
            assert len(data) % windows.SECTOR == 0, "unaligned write of %d" % len(data)
            self.wrote.append(self.pos)
            self.out[self.pos:self.pos + len(data)] = data
            self.pos += len(data)

        def _teardown(self):
            pass

    # close() also flushes the handle and asks Windows to re-read the partition table.
    # Neither exists here, so kernel32 is stubbed for the duration -- the point of this
    # test is the arithmetic, and stubbing is what lets it run at all off-platform.
    class FakeK32:
        def FlushFileBuffers(self, handle):
            return 1

    def seek(card, offset):
        card.pos = offset

    def read(card, scratch, count):
        data = bytes(card.out[card.pos:card.pos + count])
        card.pos += len(data)
        return data

    class NoBuffer:
        def __init__(self, size):
            pass

        def free(self):
            pass

    names = ("_k32", "_ioctl", "_seek", "_read", "_Aligned")
    real = [getattr(windows, n) for n in names]
    for n, fake in zip(names, (FakeK32, lambda *a, **k: b"", seek, read, NoBuffer)):
        setattr(windows, n, fake)
    try:
        _run_sink_cases(Fake)
        _run_held_cases(Fake)
    finally:
        for n, fn in zip(names, real):
            setattr(windows, n, fn)
    print("  6 chunk patterns, each byte-compared end to end")


def _run_sink_cases(Fake):
    for label, chunks in [
        ("4 MiB chunks, exact", [b"A" * (4 << 20)] * 3),
        ("ragged chunks", [b"B" * 100003] * 40),
        ("one short write", [b"C" * 17]),
        ("nothing at all", []),
        ("exactly one sector", [b"D" * windows.SECTOR]),
        ("a sector minus one", [b"E" * (windows.SECTOR - 1)]),
    ]:
        s = Fake()
        for c in chunks:
            s.write(c)
        rc, err = s.close()
        source = b"".join(chunks)
        pad = (-len(source)) % windows.SECTOR
        check("%s: rc" % label, (rc, err), (0, ""))
        check("%s: bytes reach the card in order" % label,
              bytes(s.out), (source + b"\x00" * pad) or bytes(windows.SECTOR))
        check("%s: the partition table goes on last" % label,
              s.wrote[-1:], [0] if source else [])


def _run_held_cases(Fake):
    """The read-back that happens before Windows can see a partition (#38)."""
    source = bytes(range(256)) * 40000 + b"tail"

    def written():
        s = Fake()
        for i in range(0, len(source), 100003):
            s.write(source[i:i + 100003])
        return s

    s = written()
    f = s.open_reader()
    got = b""
    while len(got) < len(source):
        got += f.read(min(70001, len(source) - len(got)))
    f.close()
    check("read back while held", got == source, True)
    check("no partition table until it is closed", any(s.out[:windows.SECTOR]), False)
    check("closed after reading back", s.close(), (0, ""))
    check("and then the card is whole", bytes(s.out[:len(source)]) == source, True)

    s = written()
    s.open_reader()
    s.out[5 << 20] ^= 1
    check("a flipped bit is seen", s.open_reader().read(len(source)) == source, False)
    check("abandoned", s.abandon(), (0, ""))
    check("an abandoned card has no partition table", any(s.out[:windows.SECTOR]), False)

    s = written()
    keep = s._emit
    s._emit = lambda data: keep(data if s.pos else bytes(len(data)))
    check("a partition table that did not stick is an error", s.close()[0], 1)


# ───────────────────────────── Image classification ─────────────────────────────
# Which provisioning route a written card takes. Reading this wrong means a card that
# boots and does nothing -- which is how the first night of this project was lost.

def test_partition_layout():
    group("image classification")
    import writer

    def mbr(types):
        b = bytearray(512)
        for i, t in enumerate(types):
            b[0x1BE + 16 * i + 4] = t
        b[510:512] = b"\x55\xaa"
        return bytes(b)

    table = [
        ("Raspberry Pi (FAT32 LBA + Linux)", [0x0c, 0x83], ("fat-boot", 1)),
        ("Raspberry Pi (FAT32 CHS)", [0x0b, 0x83], ("fat-boot", 1)),
        ("Armbian / Allwinner (one ext4)", [0x83], ("single-ext4", 1)),
        ("ext4 plus a second partition", [0x83, 0x83], ("unknown", None)),
        ("an empty table", [], ("unknown", None)),
    ]
    real = hostos.open_reader
    try:
        for label, types, want in table:
            data = mbr(types)
            hostos.open_reader = lambda dev, _d=data: io.BytesIO(_d)
            writer.hostos.open_reader = hostos.open_reader
            check(label, writer._partition_layout("disk9"), want)
        # A device that will not open at all must classify as unknown, not crash.
        def boom(dev):
            raise OSError(5, "Input/output error")
        hostos.open_reader = boom
        writer.hostos.open_reader = boom
        check("an unreadable card", writer._partition_layout("disk9"), ("unknown", None))
    finally:
        hostos.open_reader = real
        writer.hostos.open_reader = real
    print("  %d layouts" % (len(table) + 1))


# ───────────────────────────── The platform contract ─────────────────────────────
# hostos/__init__.py promises that adding a platform means adding one module. This is
# what makes that promise checkable rather than aspirational.

CONTRACT = [
    "CAN_WRITE", "PROVISION_IN_IMAGE", "valid_device_id", "block_device", "raw_device", "partition_devices",
    "unmount_disk", "probe_writable", "open_sink", "open_reader", "flush",
    "rescan_partitions", "mount_boot", "eject", "explain_write_error", "elevate",
    "list_block_devices", "scan_wifi", "saved_network_password",
    "open_url", "reveal", "keep_awake_command", "NAME",
]


def test_contract():
    group("platform contract")
    import importlib
    for name in ("darwin", "linux", "windows", "unsupported"):
        mod = importlib.import_module("hostos." + name)
        missing = [f for f in CONTRACT if not hasattr(mod, f)]
        check("hostos.%s implements the contract" % name, missing, [])
    print("  %d names across 4 backends" % len(CONTRACT))


# ───────────────────────────── Raspberry Pi first boot ─────────────────────────────
# Trixie dropped custom.toml for cloud-init, and a card whose seed files are wrong boots
# to a stock image with nothing saying why. What can be checked without a Pi is that the
# Preparer's own settings come out the other end intact -- the awkward SSID, the hash,
# the key going to root -- and that writing a card twice does not stack cmdline tokens.
# The files were also validated against the image's own cloud-init 25.2 schema when this
# was written (see rpi_cloudinit.py); that needs cloud-init itself, so it is not here.

def test_cloud_init():
    group("raspberry pi first boot (cloud-init)")
    import os
    import tempfile
    import core
    import rpi_cloudinit as CI
    import writer
    ssid = 'Mike\'s "Wi-Fi" \\ caf\u00e9'
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample riparr-preparer"
    toml = core.build_toml({
        "hostname": "riparr", "user": "riparr", "pw_hash": "$6$salt$Zx/y.hash",
        "ssid": ssid, "secure": True, "wifi_pw": "hunter22hunter", "hidden": True,
        "country": "gb", "timezone": "America/Chicago", "keymap": "us",
        "authorized_key": key})
    c = CI.parse_custom_toml(toml)
    check("the SSID survives custom.toml", c["ssid"], ssid)
    check("the hash survives", c["pw_hash"], "$6$salt$Zx/y.hash")
    check("the PSK is the derived key, not the passphrase", len(c["psk"]), 64)
    check("the country is upper-cased", c["country"], "GB")
    check("the key is read", c["authorized_keys"], [key])

    seed = CI.build(toml, now_ms=7)
    ud, nc = seed["user-data"], seed["network-config"]
    check("user-data is a cloud-config", ud.splitlines()[0], "#cloud-config")
    check("root gets the key without a refusal", "disable_root: false" in ud, True)
    check("sshd is started", "[ systemctl, enable, --now, ssh ]" in ud, True)
    check("the SSID is YAML-escaped", '"Mike\'s \\"Wi-Fi\\" \\\\ caf\u00e9":' in nc, True)
    check("hidden is carried", "hidden: true" in nc, True)
    check("instance id", seed["meta-data"], "instance-id: riparr-7\n")

    open_net = CI.build(core.build_toml({
        "hostname": "r", "user": "r", "pw_hash": "x", "ssid": "Cafe", "secure": False,
        "country": "US", "authorized_key": key}))["network-config"]
    check("an open network says so", "key-management: none" in open_net, True)

    base = "console=tty1 root=PARTUUID=4d8fd085-02 rootwait resize\n"
    once = CI.patch_cmdline(base, "riparr-1", "GB")
    twice = CI.patch_cmdline(once, "riparr-2", "US")
    check("cmdline keeps what was there", once.split()[:4], base.split())
    check("writing twice leaves one of each", twice,
          "console=tty1 root=PARTUUID=4d8fd085-02 rootwait resize "
          "cfg80211.ieee80211_regdom=US ds=nocloud;i=riparr-2\n")

    d = tempfile.mkdtemp()
    with open(os.path.join(d, "cmdline.txt"), "w") as f:
        f.write(base)
    check("the writer reports every file read back", writer._write_cloud_init(d, toml), None)
    check("and all four are on the card",
          sorted(n for n in os.listdir(d)),
          ["cmdline.txt", "meta-data", "network-config", "user-data"])
    print("  settings round-trip, open and hidden networks, idempotent cmdline")


def test_boards():
    group("board registry")
    import boards
    ids = [b["id"] for b in boards.BOARDS]
    check("ids are unique", len(ids), len(set(ids)))
    check("the default is the tested board", boards.get(boards.default_id())["tier"],
          "verified")
    pis = [b for b in boards.BOARDS if b["os"] == "raspios"]
    check("every Pi uses the one Raspberry Pi OS image",
          {boards.image_source(b["id"])["url"] for b in pis}, {boards.RASPIOS_URL})
    for b in boards.BOARDS:
        check("%s has bands it can name" % b["id"],
              set(b.get("bands", ["2.4", "5"])) <= {"2.4", "5", "6"}, True)
    check("the 2.4 GHz-only boards say so",
          sorted(b["id"] for b in boards.BOARDS if b.get("bands") == ["2.4"]),
          ["raspberrypi3b", "raspberrypizero2w"])
    # Two entries, one board, two images: each has to find its own in the same folder.
    import os
    import shutil
    import tempfile
    import core
    old = boards.get("orangepizero2w-2025")["image"]
    check("the pinned image has a checksum", len(old["sha256"]), 64)
    check("and is downloaded over https by its own name",
          (old["url"].startswith("https://"), old["url"].endswith("/" + old["name"])),
          (True, True))
    top = tempfile.mkdtemp(prefix="riparr-images-")
    try:
        new = "Armbian_community_26.11.0_Orangepizero2w_trixie_current_minimal.img.xz"

        def found(b):
            return (core.image_for_board(top, b) or {}).get("name")
        open(os.path.join(top, old["name"]), "w").close()
        check("the 2025 image is not the current one", found("orangepizero2w"), None)
        open(os.path.join(top, new), "w").close()
        check("each entry finds its own image",
              (found("orangepizero2w"), found("orangepizero2w-2025")), (new, old["name"]))
    finally:
        shutil.rmtree(top, ignore_errors=True)
    print("  %d boards, %d of them Raspberry Pi" % (len(ids), len(pis)))


def test_forget_host_keys():
    group("forgetting an old card's host key")
    import base64, hmac, os, shutil, tempfile
    import core
    d = tempfile.mkdtemp()
    try:
        f = os.path.join(d, "known_hosts")
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
        with open(f, "w") as fh:
            fh.write("riparr.local %s\nnas.local %s\n" % (key, key))
        check("the box's names", core.host_key_names(" Riparr "), ["riparr", "riparr.local"])
        check("the old card is forgotten",
              core.forget_host_keys(f, core.host_key_names("riparr")), 1)
        check("someone else's host is kept", "nas.local" in open(f).read(), True)
        check("forgetting twice is harmless",
              core.forget_host_keys(f, core.host_key_names("riparr")), 0)
        check("a missing file is harmless",
              core.forget_host_keys(os.path.join(d, "nope"), ["x"]), 0)

        # What `ssh-keygen -H` makes of riparr.local and of nas.local.
        def hashed(name):
            salt = bytes(range(20))
            return "|1|%s|%s" % tuple(base64.b64encode(x).decode() for x in (
                salt, hmac.new(salt, name.encode(), "sha1").digest()))
        keep = ["# riparr.local is the ripper\n", "\r\n",
                "@cert-authority riparr.local %s\n" % key,
                "nas.local,192.168.1.9 %s a comment\r\n" % key,
                "xriparr.local %s\n" % key, "[riparr.local]:2222 %s\n" % key,
                hashed("nas.local") + " %s\n" % key, "|1|not base64|x %s\n" % key,
                "caf\u00e9.local %s" % key]
        drop = ["RIPARR.local,192.168.1.7 %s\r\n" % key, hashed("riparr.local") + " %s\n" % key,
                "riparr %s\n" % key]
        mixed = "".join(k + (drop[i] if i < len(drop) else "") for i, k in enumerate(keep))
        with open(f, "wb") as fh:
            fh.write(mixed.encode())
        os.chmod(f, 0o644)
        check("host lists, hashes and CRLF",
              core.forget_host_keys(f, core.host_key_names("riparr")), 2)
        with open(f, "rb") as fh:
            check("every other line is untouched", fh.read(), "".join(keep).encode())
        with open(f + ".old", "rb") as fh:
            check("the old file is kept", fh.read(), mixed.encode())
        if os.name != "nt":
            check("and its mode", os.stat(f).st_mode & 0o777, 0o644)
        check("nothing else is left behind", sorted(os.listdir(d)),
              ["known_hosts", "known_hosts.old"])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_silent_box():
    """A box that accepts the connection and then says nothing. The deadline used to be
    looked at only when a line arrived, so setup waited for ever, and so did Cancel."""
    group("setup against a box that goes quiet")
    import os
    import shutil
    import sys
    import tempfile
    import threading
    import time
    import finish
    d = tempfile.mkdtemp(prefix="riparr-selftest-")
    limits = dict(finish.TIMEOUTS)
    try:
        # More than a pipe holds, so the copy blocks on a box that is not reading.
        with open(os.path.join(d, "big"), "wb") as f:
            f.write(bytes(4 << 20))

        class Quiet(finish.Finisher):
            def _ssh_base(self, target=None):
                return [sys.executable, "-c", "import time; time.sleep(60)"]

        def attempt(step, cancel=False):
            box = Quiet({"key": os.path.join(d, "key"), "repo": d})
            box.address = "192.0.2.1"
            if cancel:
                threading.Timer(0.5, box.cancel.set).start()
            t0 = time.time()
            try:
                step(box)
                said = "nothing"
            except finish.Cancelled:
                said = "cancelled"
            except finish.StepFailed as e:
                said = e.message
            return said, time.time() - t0 < 10

        def command(box):
            box._run_remote("true", "install", 60)

        late = ("This step took longer than expected.", True)
        check("cancel", attempt(command, cancel=True), ("cancelled", True))
        check("the time limit", attempt(lambda b: b._run_remote("true", "install", 1)), late)
        finish.TIMEOUTS.update(connect=1, copy=1)
        check("connecting", attempt(finish.Finisher.step_connect), late)
        check("copying", attempt(finish.Finisher.step_copy), late)
        check("copying, the Windows way", attempt(
            lambda b: b._copy_tree_windows(b._ssh_base())), late)
        finish.TIMEOUTS.update(copy=60)
        check("cancel while copying", attempt(finish.Finisher.step_copy, cancel=True),
              ("cancelled", True))
    finally:
        finish.TIMEOUTS.update(limits)
        shutil.rmtree(d, ignore_errors=True)


def test_update_survives_exit():
    """The app's scratch folder is deleted as the window closes. The Linux and Windows
    swappers kept the download and the script in it, so the update was deleted before it
    could install, with nothing said (#8)."""
    group("self-update outlives the app")
    import os
    import shutil
    import tarfile
    import tempfile
    import time
    top = tempfile.mkdtemp(prefix="riparr-selftest-")
    try:
        rundir = os.path.join(top, "run")
        os.mkdir(rundir)
        exe = os.path.join(top, "app.exe")
        open(exe, "w").close()
        dl = os.path.join(rundir, "new.exe")
        open(dl, "w").close()
        with open(dl, "w") as f:
            f.write("new")
        started, exits = [], []
        real, register = subprocess.Popen, windows.atexit.register
        subprocess.Popen = lambda argv, **k: started.append((argv, k["env"]))
        windows.atexit.register = exits.append
        try:
            ok, _ = windows.swap_and_relaunch(dl, exe, 1, rundir)
            check("windows: swap done", ok, True)
            check("windows: not started before this one is closing", started, [])
            exits[0]()
            exits[0]()
        finally:
            subprocess.Popen, windows.atexit.register = real, register
        check("windows: the new version is in place", open(exe).read(), "new")
        check("windows: started once", [a for a, _ in started], [[exe]])
        check("windows: started as a program of its own",
              started[0][1].get("PYINSTALLER_RESET_ENVIRONMENT"), "1")
        check("windows: nothing left in the scratch folder", os.listdir(rundir), [])
        check("windows: the old one is cleared next time",
              (os.path.exists(exe + ".old"), windows.update_target(exe),
               os.path.exists(exe + ".old")), (True, exe, False))
        ok, _ = windows.swap_and_relaunch(dl, exe, 1, rundir)
        check("windows: a missing download changes nothing",
              (ok, open(exe).read()), (False, "new"))

        if os.name == "nt":
            return
        # The real script, against a real archive, with the scratch folder deleted first.
        # The names are the shipped ones -- the space broke the relaunch -- in a folder
        # somebody has renamed.
        target = os.path.join(top, "my riparr")
        os.mkdir(target)
        src = os.path.join(top, "release")
        os.mkdir(src)
        marker = os.path.join(top, "started")
        with open(os.path.join(src, "Riparr Preparer"), "w") as f:
            f.write("#!/bin/sh\ntouch '%s'\n" % marker)
        os.chmod(os.path.join(src, "Riparr Preparer"), 0o755)
        archive = os.path.join(rundir, "riparr.tar.gz")
        with tarfile.open(archive, "w:gz") as t:
            t.add(src, arcname="Riparr Preparer")
        app = real(["sleep", "1"])
        ok, log = linux.swap_and_relaunch(archive, target, app.pid, rundir)
        shutil.rmtree(rundir)
        app.wait()
        for _ in range(100):
            if os.path.exists(marker):
                break
            time.sleep(0.1)
        check("linux: the new version was installed and started", os.path.exists(marker), True)
        check("linux: the swap kept a log", os.path.exists(log), True)
        shutil.rmtree(os.path.dirname(log), ignore_errors=True)
    finally:
        shutil.rmtree(top, ignore_errors=True)


def main():
    print("Riparr Preparer selftest — host is %s, card writing %s"
          % (hostos.NAME, "supported" if hostos.CAN_WRITE else "not supported"))
    for fn in (test_contract, test_device_ids, test_mac_disks,
               test_partition_names, test_mount_matching, test_cmdline, test_sink_blocking,
               test_partition_layout, test_cloud_init, test_boards,
               test_forget_host_keys, test_silent_box, test_update_survives_exit):
        fn()
    print()
    if FAILED:
        print("FAILED (%d):\n" % len(FAILED))
        for f in FAILED:
            print("  " + f)
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
