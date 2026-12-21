r"""Write a Raspberry Pi style card on Windows, onto a real disk -- issue #38.

Run by CI on the Windows runner, as administrator, on an attached VHD. A Raspberry Pi
image starts with a FAT partition, which Windows mounts as soon as it sees the partition
table. That happened during the write ("Access is denied") or between the write and the
read-back ("did not read back what was written"). An Orange Pi image is one ext4
partition, which Windows leaves alone, so test-write-disk.py cannot see either.

A second process stands in for the rest of a real computer. It makes Windows re-read the
disk every few milliseconds, as a card reader reporting a change or a program refreshing
its list of disks does, and it writes to every drive letter the moment it appears, as an
indexer or an antivirus does.

    python test-fat-card.py <disk-number> [times] [image.img.xz]
"""
import ctypes
import hashlib
import json
import lzma
import os
import random
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PREP = os.path.join(HERE, "..", "..", "tools", "preparer")
sys.path.insert(0, PREP)

MB = 1 << 20
FAT_START, FAT_SIZE, ROOT_SIZE = 8 * MB, 64 * MB, 48 * MB
CMDLINE = b"console=tty1 root=PARTUUID=00000000-02 rootfstype=ext4 rootwait\n"

TOML = """config_version = 1

[system]
hostname = "riparr"

[user]
name = "jack"
password = "$6$salt$hash"
password_encrypted = true

[ssh]
enabled = true
password_authentication = false
authorized_keys = [ "ssh-ed25519 AAAA test" ]

[wlan]
ssid = "Caf\u00e9 Net"
password = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
password_encrypted = true
hidden = false
country = "US"

[locale]
keymap = "us"
timezone = "Etc/UTC"
"""


def letters():
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return {chr(65 + i) for i in range(26) if mask >> i & 1}


def meddle(stop, dev, known):
    """Until `stop` exists, refresh `dev` and write to every letter not in `known`."""
    import hostos
    seen = {}
    while not os.path.exists(stop):
        hostos.rescan_partitions(dev)
        for letter in letters() - set(known):
            try:
                os.listdir(letter + ":\\")
                with open(letter + ":\\touched.txt", "a") as f:
                    f.write("x")
                seen[letter] = seen.get(letter, 0) + 1
            except OSError:
                pass
        time.sleep(0.01)
    print("    another program wrote to:", seen or "nothing", flush=True)


def fat32(size, start, files):
    """A freshly made FAT32 filesystem holding `files` in its root, as bytes."""
    total = size // 512
    fat_len = (total * 4 + 511) // 512
    data = 32 + 2 * fat_len
    boot = bytearray(512)
    boot[:11] = b"\xeb\x58\x90mkfs.fat"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, 512, 1, 32, 2, 0, 0, 0xF8, 0, 63, 255,
                     start // 512, total)
    struct.pack_into("<IHHIHH", boot, 36, fat_len, 0, 0, 2, 1, 6)
    boot[64], boot[66] = 0x80, 0x29
    boot[67:90] = b"\x01\x02\x03\x04bootfs     FAT32   "
    boot[510:] = b"\x55\xaa"
    fat, root, body, at = [0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF], b"", b"", 3
    for name, content in files:
        n = (len(content) + 511) // 512
        root += struct.pack("<11sB8xH4xHI", name, 0x20, at >> 16, at & 0xFFFF, len(content))
        fat += list(range(at + 1, at + n)) + [0x0FFFFFFF]
        body += content.ljust(n * 512, b"\0")
        at += n
    free = total - data - (at - 2)
    info = bytearray(512)
    struct.pack_into("<I", info, 0, 0x41615252)
    struct.pack_into("<III", info, 484, 0x61417272, free, at)
    info[510:] = b"\x55\xaa"
    out = bytearray(size)
    out[:1024] = boot + info
    out[6 * 512:8 * 512] = boot + info
    table = struct.pack("<%dI" % len(fat), *fat)
    for i in range(2):
        o = (32 + i * fat_len) * 512
        out[o:o + len(table)] = table
    out[data * 512:data * 512 + len(root)] = root
    out[(data + 1) * 512:(data + 1) * 512 + len(body)] = body
    return bytes(out)


def make_image(path):
    """The layout of a Raspberry Pi OS card, small: MBR, FAT32, a Linux partition."""
    rnd = random.Random(38)
    mbr = bytearray(512)
    for i, (kind, start, size) in enumerate((
            (0x0C, FAT_START, FAT_SIZE), (0x83, FAT_START + FAT_SIZE, ROOT_SIZE))):
        struct.pack_into("<B3sB3sII", mbr, 446 + 16 * i, 0, b"\xfe\xff\xff", kind,
                         b"\xfe\xff\xff", start // 512, size // 512)
    # The disk signature Raspberry Pi's PARTUUID is made of. Left at zero, Windows fills
    # one in as it mounts the card.
    mbr[440:444] = b"\x52\x49\x50\x52"
    mbr[510:] = b"\x55\xaa"
    boot = fat32(FAT_SIZE, FAT_START, [
        (b"CMDLINE TXT", CMDLINE), (b"KERNEL8 IMG", rnd.randbytes(12 * MB))])
    raw = bytes(mbr).ljust(FAT_START, b"\0") + boot + rnd.randbytes(ROOT_SIZE)
    with lzma.open(path, "wb", preset=0) as f:
        f.write(raw)


def outside_boot(f, total, start, end):
    """Hash everything except the boot partition, which is ours and Windows' to change."""
    h, done = hashlib.sha256(), 0
    while done < total:
        chunk = f.read(min(4 * MB, total - done))
        if not chunk:
            sys.exit("only %d of %d bytes could be read" % (done, total))
        a = min(max(start - done, 0), len(chunk))
        b = min(max(end - done, 0), len(chunk))
        h.update(chunk[:a] + chunk[b:])
        done += len(chunk)
    return h.hexdigest()


def main():
    import hostos
    number = int(sys.argv[1])
    times = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    dev = r"\\.\PHYSICALDRIVE%d" % number
    work = tempfile.mkdtemp(prefix="riparr fat ")
    progress, toml = os.path.join(work, "progress.json"), os.path.join(work, "custom.toml")
    with open(toml, "w", encoding="utf-8", newline="\n") as f:
        f.write(TOML)
    if len(sys.argv) > 3:
        image = sys.argv[3]
    else:
        image = os.path.join(work, "card.img.xz")
        make_image(image)

    with lzma.open(image, "rb") as f:
        entry = f.read(512)[446:462]
        total = f.seek(0, 2)
        start, size = (n * 512 for n in struct.unpack_from("<II", entry, 8))
        f.seek(0)
        expect = outside_boot(f, total, start, start + size)

    # Without the letters the VHD already holds: they are the card's, and fair game.
    known = letters() - {l[0] for l, _ in hostos._impl._volumes_on(number)}
    failed = 0
    for n in range(times):
        stop = os.path.join(work, "stop%d" % n)
        other = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--meddle",
                                    stop, dev, "".join(known)])
        try:
            rc = subprocess.run([sys.executable, os.path.join(PREP, "writer.py"),
                                 "--image", image, "--dev", dev, "--toml", toml,
                                 "--progress", progress, "--total", str(total),
                                 "--verify"]).returncode
        finally:
            open(stop, "w").close()
            other.wait()
        with open(progress, encoding="utf-8") as f:
            st = json.load(f)
        if rc or st.get("phase") != "done":
            print("FAILED %d/%d: %s\n%s" % (n + 1, times, st.get("message"),
                                            st.get("detail")), flush=True)
            failed += 1
            continue

        # Not the writer's word for it: the card itself, and the files on it.
        with hostos.open_reader(dev) as r:
            if outside_boot(r, total, start, start + size) != expect:
                sys.exit("the card does not hold the image")
        hostos.rescan_partitions(dev)
        boot, release, why = hostos.mount_boot(dev, 1)
        if not boot:
            sys.exit(why)
        text = {}
        for name in ("custom.toml", "user-data", "network-config", "meta-data",
                     "cmdline.txt"):
            with open(os.path.join(boot, name), encoding="utf-8") as f:
                text[name] = f.read()
        release()
        if text["custom.toml"] != TOML or "Caf\u00e9 Net" not in text["network-config"] \
                or "ds=nocloud" not in text["cmdline.txt"]:
            sys.exit("the settings are not on the card: %r" % text)
        print("ok  %d/%d wrote, checked and configured %s" % (n + 1, times, dev), flush=True)
    if failed:
        sys.exit("%d of %d writes failed" % (failed, times))


if __name__ == "__main__":
    if sys.argv[1] == "--meddle":
        meddle(*sys.argv[2:5])
    else:
        main()
