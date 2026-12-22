"""Riparr in a container: a mapped folder as the library, and what the host does instead.

The box Riparr was built for owns its hardware. A container does not: the host has the
power button, the network and the updates, and the library is normally a folder mapped
in rather than a share to mount. `platform.IS_CONTAINER` says which of the two this is;
nothing in here decides that, and nothing in here runs on the box.

Imports nothing from the package, because platform.py imports it.
"""
import glob
import os
import shutil
import threading
import time

# How a mapped folder is stored: an ordinary row in `shares`, with this as the host and
# "library/sub/folder" as the path. Everything that asks "which share does this kind of
# disc go to" keeps working without knowing there are two sorts.
LOCAL_HOST = "local"
SHARE = "library"

UPDATE = "Update the container image instead."
POWER = ("Riparr is running in a container. Restart or stop the container from Docker "
         "instead.")
WIFI = "Riparr is running in a container, so the network belongs to the computer it runs on."
USB = "Riparr is running in a container, so there are no USB sockets here to change."
SMB = ("Riparr doesn't mount network shares when it runs in a container. Rips are made "
       "in the staging folder and copied to the share when they finish.")


# ─────────────────────── the mapped folder ───────────────────────

def folder(root, share):
    """The folder a local share row means, given where the library is mapped."""
    sub = (share.get("path") or "").strip("/").partition("/")[2]
    return os.path.join(root, sub) if sub else root


def split(parts):
    """What was typed, as (share, folder) the way the shares table stores it."""
    if parts and parts[0] == SHARE:
        parts = parts[1:]
    return SHARE, "/".join(parts)


def mapped(root, path):
    """Is `path` on something mapped in from outside?

    A folder nobody mapped still exists inside the container and takes writes happily,
    and everything written there is gone at the next update. So `path` or something
    above it, no higher than the library root, has to be a mount.
    """
    root, path = os.path.normpath(root), os.path.normpath(path)
    listed = _mount_points()
    while path == root or path.startswith(root + "/"):
        if os.path.ismount(path) or path in listed:
            return True
        if path == root:
            break
        path = os.path.dirname(path)
    return False


def _mount_points():
    """What the kernel lists. ismount() compares filesystems, and a folder bound from the
    one the container itself is on looks to it like any other folder."""
    try:
        with open("/proc/self/mountinfo") as f:
            return {line.split()[4].replace("\\040", " ") for line in f}
    except (OSError, IndexError):
        return set()


def ready(root, path):
    """(ok, why not) for writing a rip into `path` right now."""
    if not mapped(root, path):
        return False, ("Nothing is mapped to %s. Add a folder from the computer at %s "
                       "in the container's settings, then start it again." % (path, root))
    p = path
    while not os.path.isdir(p) and p != root:
        p = os.path.dirname(p)
    if not os.access(p, os.W_OK | os.X_OK):
        return False, _denied(p)
    return True, ""


def _denied(path):
    who = "Riparr runs as user %d, group %d" % (os.geteuid(), os.getegid())
    try:
        st = os.stat(path)
        owner = " %s belongs to user %d, group %d." % (path, st.st_uid, st.st_gid)
    except OSError:
        owner = ""
    return ("%s, which isn't allowed to write to %s.%s Set PUID and PGID to an account "
            "that is." % (who, path, owner))


def test_write(root, share, path):
    """shares.test_write for a mapped folder: write, read back, delete."""
    target = os.path.join(root, path) if path else root
    ok, why = ready(root, target)
    if not ok:
        return {"ok": False, "stage": "write", "error": why}
    token = "riparr-write-test-%d" % int(time.time())
    probe = os.path.join(target, token + ".txt")
    try:
        os.makedirs(target, exist_ok=True)
        with open(probe, "w") as f:
            f.write(token)
        with open(probe) as f:
            back = f.read()
        os.unlink(probe)
    except PermissionError:
        return {"ok": False, "stage": "write", "error": _denied(target)}
    except OSError as e:
        return {"ok": False, "stage": "write",
                "error": "Couldn't write to %s: %s" % (target, e.strerror or e)}
    if back != token:
        return {"ok": False, "stage": "verify",
                "error": "The file read back different from what was written."}
    return {"ok": True, "wrote": token, "verified": True, "share": share, "path": path,
            "target": target}


class FolderTransport:
    """shares.Transport for a mapped folder: the same calls, on local files.

    Used when a rip was staged first, and by verification and the never-overwrite rule
    either way.
    """

    def __init__(self, root, share):
        self.top = root
        self.host, self.share = share["host"], SHARE
        self.root = folder(root, share)

    def _path(self, name):
        return os.path.join(self.root, (name or "").strip("/"))

    def reachable(self):
        return ready(self.top, self.root)[0]

    def mkdirs(self, relative_dir):
        os.makedirs(self._path(relative_dir), exist_ok=True)
        return True

    def size(self, name):
        try:
            return os.path.getsize(self._path(name))
        except OSError:
            return None

    def tree_sizes(self, name):
        base, out = self._path(name), {}
        for d, _dirs, files in os.walk(base):
            for f in files:
                p = os.path.join(d, f)
                try:
                    out[os.path.relpath(p, base)] = os.path.getsize(p)
                except OSError:
                    continue
        return out

    def put(self, local_path, name, progress=None, cancel=None, poll=4.0):
        """Copy a file in under a hidden name and rename it when it is whole, so a media
        server watching the folder never indexes half a film."""
        dest = self._path(name)
        ok, why = ready(self.top, os.path.dirname(dest))
        if not ok:
            return {"ok": False, "error": why}
        part = os.path.join(os.path.dirname(dest), ".%s.riparr-part" % os.path.basename(dest))
        total, sent, told = os.path.getsize(local_path), 0, time.time()
        cancel = cancel or threading.Event()
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(local_path, "rb") as src, open(part, "wb") as out:
                while True:
                    if cancel.is_set():
                        return {"ok": False, "error": "Cancelled"}
                    chunk = src.read(4 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    sent += len(chunk)
                    if progress and time.time() - told >= poll:
                        told = time.time()
                        progress(sent, total)
            os.replace(part, dest)
        except PermissionError:
            return {"ok": False, "error": _denied(os.path.dirname(dest))}
        except OSError as e:
            return {"ok": False, "error": "%s: %s" % (dest, e.strerror or e)}
        finally:
            try:
                os.unlink(part)
            except OSError:
                pass
        if progress:
            progress(total, total)
        return {"ok": True, "bytes": total, "target": self.describe(name)}

    def fetch(self, name, local_path):
        try:
            shutil.copyfile(self._path(name), local_path)
        except OSError as e:
            return {"ok": False, "error": e.strerror or str(e)}
        return {"ok": True}

    def delete(self, name):
        try:
            os.unlink(self._path(name))
        except OSError:
            pass
        return True

    def describe(self, name):
        return self._path(name)

    def inside(self, name):
        return os.path.relpath(self._path(name), self.top)


# ─────────────────────── the drive ───────────────────────

def _host_drives(sys_block="/sys/block"):
    """[(sr, sg)] for every optical drive the computer has, mapped in or not.

    /sys is the host's, so the container can see which devices it was not given -- and
    name them, instead of asking somebody to go and look.
    """
    out = []
    for d in sorted(glob.glob(os.path.join(sys_block, "sr*"))):
        sg = sorted(os.path.basename(p)
                    for p in glob.glob(os.path.join(d, "device", "scsi_generic", "sg*")))
        out.append((os.path.basename(d), sg[0] if sg else None))
    return out


def drive_problem(sys_block="/sys/block", dev="/dev"):
    """Why a drive will not work from in here, as (summary, hint), or None."""
    pairs = _host_drives(sys_block)
    if not pairs:
        return ("this computer has no optical drive",
                "This computer doesn't have an optical drive that Linux can see. Check "
                "the drive's cable and power. If it was plugged in after the container "
                "started, add its two devices to the container and start it again.")
    # MakeMKV only reads through the sg node, so a drive passed as sr alone shows up,
    # opens its tray, and never rips anything. One complete pair is enough: a computer
    # may well have a second drive it is keeping to itself.
    problems = []
    for sr, sg in pairs:
        nodes = [os.path.join(dev, n) for n in (sr, sg) if n]
        missing = [n for n in nodes if not os.path.exists(n)]
        locked = [n for n in nodes
                  if n not in missing and not os.access(n, os.R_OK | os.W_OK)]
        if missing:
            problems.append((len(missing) == len(nodes), "%s isn't passed to the container"
                             % " and ".join(missing),
                             "This computer has a drive at %s. Riparr needs %s, so add %s to "
                             "the container's devices and start it again."
                             % (nodes[0], "both of its devices" if len(nodes) > 1 else "it",
                                " and ".join(missing))))
        elif locked:
            problems.append((False, "Riparr isn't allowed to open %s" % " and ".join(locked),
                             "The container was given %s, but only root may open it. On the "
                             "computer itself, give the device's group read and write "
                             "access, then start the container again."
                             % " and ".join(locked)))
        else:
            return None
    # The drive that was half passed is the one somebody meant to use.
    return min(problems)[1:]
