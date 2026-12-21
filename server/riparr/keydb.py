"""
A KEYDB.cfg of the user's own, put where MakeMKV looks for one.

MakeMKV fetches what it needs for a 4K disc by itself, and when that fails it falls back
to a KEYDB.cfg in its data folder. On a box with no screen that folder is somewhere
nobody can reach without SSH, so the page takes the file and puts it there.

**Riparr does not come with one, does not link to one and does not say where to get
one.** It is the user's file: checked for being what it claims to be, stored, and never
handed out again -- not by the API, not in the diagnostics, not in a config backup.
"""
import os
import re
import tempfile

from . import makemkv as MK

NAME = "KEYDB.cfg"
# The largest ones in circulation are well under this. It is here so that picking the
# wrong file cannot fill the card.
MAX_BYTES = 128 * 2 ** 20
ROOM_LEFT = 256 * 2 ** 20

# The two kinds of line that carry anything: a disc's entry, and a device/processing/host
# key. Everything else in the format is a comment or a blank line.
_DISC = re.compile(rb"^\s*(?:0x)?[0-9A-Fa-f]{40}\s*=")
_KEY = re.compile(rb"^\s*\|\s*(?:DK|PK|HC)\s*\|", re.I)


class Refused(ValueError):
    """The file is not one MakeMKV could use, in words for the page."""


def path():
    return os.path.join(MK.data_dir(), NAME)


def status():
    """What is there now. Never any of what is in it."""
    try:
        st = os.stat(path())
        with open(path(), "rb") as f:
            discs, keys, _ = _count(f)
    except OSError:
        return {"present": False, "max_bytes": MAX_BYTES}
    return {"present": True, "bytes": st.st_size, "at": int(st.st_mtime),
            "discs": discs, "keys": keys, "max_bytes": MAX_BYTES}


def _count(lines):
    discs = keys = other = 0
    for line in lines:
        if _DISC.match(line):
            discs += 1
        elif _KEY.match(line):
            keys += 1
        elif line.strip() and not line.lstrip().startswith((b";", b"#")):
            other += 1
    return discs, keys, other


async def store(chunks, length=None):
    """Take the upload as it arrives, check it, and put it in place. Returns status().

    Never held in memory: the board has 512 MB and the file can be a tenth of that. It
    is written beside its destination and renamed, so MakeMKV sees the old file or the
    new one, and a refused upload leaves the old one alone.
    """
    if length and length > MAX_BYTES:
        raise Refused(_too_big())
    d = os.path.dirname(path())
    os.makedirs(d, exist_ok=True)
    v = os.statvfs(d)
    room = v.f_bavail * v.f_frsize - ROOM_LEFT
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".keydb.")
    try:
        size = 0
        with os.fdopen(fd, "w+b") as f:
            async for chunk in chunks:
                size += len(chunk)
                if size > MAX_BYTES:
                    raise Refused(_too_big())
                if size > room:
                    raise Refused("There isn't enough room on the box for that file.")
                f.write(chunk)
            _check(f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path())
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return status()


def _too_big():
    return ("That file is over %d MB, which is far bigger than a KEYDB.cfg gets. Check "
            "it's the right one." % (MAX_BYTES // 2 ** 20))


def _check(f):
    f.seek(0)
    head = f.read(4096)
    if not head.strip():
        raise Refused("That file is empty.")
    if head[:2] == b"PK" or head[:2] == b"\x1f\x8b" or head[:6] == b"7z\xbc\xaf\x27\x1c":
        raise Refused("That's a compressed file. Unpack it first, and upload the "
                      "KEYDB.cfg that's inside.")
    if b"\0" in head:
        raise Refused("That isn't a text file, so it isn't a KEYDB.cfg.")
    f.seek(0)
    discs, keys, other = _count(f)
    # Comments in the wild are not always marked as such, so a few odd lines are fine and
    # a file that is mostly something else is not.
    if not discs + keys or other > discs + keys + 100:
        raise Refused("That doesn't look like a KEYDB.cfg: Riparr found no entries "
                      "MakeMKV could read in it.")


def remove():
    try:
        os.unlink(path())
        return True
    except FileNotFoundError:
        return False

