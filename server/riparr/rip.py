"""
The rip engine: disc in the tray to verified file on the share.

One worker thread, one job at a time, because there is one drive. State lives in
SQLite and every transition is written before it is acted on, so pulling the cable
mid-rip -- the expected operating condition (D4) -- leaves a job that can be read on
the next boot and honestly resolved rather than a process that vanished.

## What is and is not implemented

**Implemented:** identification and fingerprinting, duplicate refusal, preflight and
mode selection (D10/D11), driving `makemkvcon` in robot mode with real progress,
whole-file transfer with progress, read-back verification (D6), the retain-until-
pressure purge policy, and resume-or-fail of an interrupted job on boot.

**Not implemented: D11's byte-level follow-copy.** The uploader does not chase the
file as MakeMKV writes it, because two things have to be true first and neither is
established yet:

  1. **R8** -- whether MakeMKV writes an MKV linearly or seeks back at the end to
     finalise headers and Cues. If it rewrites, follow-copy is dead by construction.
  2. A transport that can write at an offset. `smbclient` cannot append, and taking a
     dependency that can costs a native build on this hardware (see the note in
     `shares.py`).

Until then a rip is transferred when it is complete, which makes burst and stream
differ only in when the tray opens. Preflight therefore still *refuses* a disc that
does not fit, which is D10 as originally written -- the refusal D11 was meant to
retire. `Transport.supports_follow_copy` is the seam; when it goes True, only
`_plan_transfer` below needs to change.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time

from . import db, tv, notify, platform as P, shares as SH, system as SY
from . import backup as BK, music as MU, tracks as TR, wikidata as WD

log = SY.component("Rip")

# Where a rip lands before it goes anywhere. Same partition the capacity numbers in
# _capacity() are computed against, so "room for 2 DVDs" and "will this fit" agree.
STAGING = P.STAGING

# Below this much free space the box cannot rip anything safely, whatever the disc is.
WINDOW_BYTES = 4 * 2 ** 30

# Anything shorter than this is a menu, a logo sting or a copyright card.
DEFAULT_MIN_TITLE = 120

# A job's `output`: the film as one MKV, or the whole disc as its own folder. Chosen by
# the `rip_mode` setting when the job is identified, and recorded on the job because
# everything after that -- the transfer, the verification, a resume after a power cut,
# the purge -- has to know which shape it is holding without re-reading the settings,
# which may have changed since.
BACKUP = "backup"
MKV = "mkv"
# Not an output but a `rip_mode`: one of each, from one insert. See _chain_backup.
BOTH = "both"


def _already_have(known, want=None):
    """Whether a disc counts as already ripped *in the form being asked for now*.

    A disc ripped to an MKV last month is not a duplicate when it goes back in to be
    backed up -- that is the whole reason somebody would put it back in. The same disc
    backed up twice is. A music CD only ever makes one thing, so it passes `want`.
    """
    if not known or not known.get("ripped_at"):
        return False
    prior = db.get_job(known["job_id"]) if known.get("job_id") else None
    made = (prior or {}).get("output") or MKV
    if want is None:
        mode = (_settings() or {}).get("rip_mode")
        if mode == BOTH:
            # A film or season is done when it has both. Anything else (a data disc, a
            # disc of music) only ever makes one thing.
            have = _made(known.get("fingerprint")) | {made}
            return {MKV, BACKUP} <= have or not have & {MKV, BACKUP}
        want = BACKUP if mode == BACKUP else MKV
    return made == want


def _made(fingerprint):
    return set(db.outputs_done(fingerprint))

_wake = threading.Event()
_send_wake = threading.Event()
_stop = threading.Event()
_cancel = {}                    # job id -> threading.Event, for a cancel mid-flight
# Jobs the rip worker is running, which the sender must leave alone. In direct mode the
# worker files a film itself, and marks it "transferring" while it does -- the state the
# sender looks for. Found on a DVD ripped in direct mode: both threads filed the same film, the
# sender took the worker's own file for another disc's copy, warned "saved as ... - DVD"
# (it wasn't), failed, and the worker then marked the job done over the failure.
_worker_jobs = set()

# "The next time you see this disc, rip it anyway." Set by Re-rip, consumed by whichever
# path gets to the disc first.
#
# Without this there is a race with a real consequence. Re-rip closes the tray; the disc
# watcher notices a disc three seconds later and calls `enqueue()` with no force; the
# duplicate check refuses it and ejects -- so pressing Re-rip spat the disc back out.
# Arming by *fingerprint* rather than by a bare flag also means it cannot leak onto a
# different disc that happens to go in first.
_ARM_SECONDS = 300
_arm = {"fingerprint": None, "at": 0}
_arm_lock = threading.Lock()


def arm_force(fingerprint):
    """Authorise one re-rip of one disc, for the next few minutes."""
    with _arm_lock:
        _arm["fingerprint"] = fingerprint or ""
        _arm["at"] = time.time()


def _consume_arm(fingerprint):
    """True if this disc was the one somebody asked to re-rip. Single use."""
    with _arm_lock:
        if not _arm["at"] or time.time() - _arm["at"] > _ARM_SECONDS:
            return False
        want = _arm["fingerprint"]
        # "" means "whatever is in the tray" -- a job that died before it ever got a
        # fingerprint has no other way to say which disc it meant.
        if want and want != fingerprint:
            return False
        _arm["fingerprint"] = None
        _arm["at"] = 0
        return True


# ─────────────────────────────── the disc watcher ───────────────────────────────

def _disc_signature(drives):
    """What "a different disc is in the tray" means, cheaply.

    Polling rather than udev: udev would be a rules file, a privilege bridge and a
    dependency on the board's kernel, to learn something a 3-second poll of /dev/sr0
    answers just as well on a box doing nothing else.
    """
    d = next((x for x in drives if x.get("present")), None)
    if not d:
        return None
    return "%s|%s" % (d.get("device"), d.get("label") or "?")


def _watch_discs():
    seen = None
    while not _stop.wait(3):
        try:
            if signalling():
                # The tray may be opening and closing to say "you have this one", and
                # that is not somebody putting a disc in.
                continue
            drives = P.optical_drives()
            # Auto Rip's own state is part of what "changed" means. Otherwise the
            # obvious sequence -- put the disc in, notice nothing happens, go and turn
            # Auto Rip on -- does nothing, because the disc has not changed since the
            # switch flipped. Somebody doing exactly the right thing would be met with
            # silence and no way to tell which of the two steps had failed.
            sig = (_disc_signature(drives), bool(db.get("auto_rip")))
            if sig == seen:
                continue
            seen = sig
            if sig[0] is None:
                continue
            if not sig[1]:
                log.info("Disc inserted (%s), but Auto Rip is off.", sig[0])
                continue
            st = _autorip_ready(drives)
            if not st:
                continue
            job_id, why = enqueue()
            if job_id:
                log.info("Auto Rip queued job %d for %s", job_id, sig[0])
            else:
                log.info("Auto Rip did not queue this disc: %s", why)
        except Exception as e:
            log.error("Disc watch failed: %s", e)


def _autorip_ready(drives=None):
    """Auto Rip's own gate, without importing main (which imports this module).

    MakeMKV is a prerequisite for films and television only. A music CD is read by
    cd-paranoia, so a box whose MakeMKV is missing or mid-install can still rip one --
    and holding a CD back because of a tool that will never touch it would be the
    appliance refusing work for a reason that does not apply.
    """
    drives = P.optical_drives() if drives is None else drives
    if not drives:
        return False
    d = next((x for x in drives if x.get("present")), None)
    if not (d and d.get("media_kind") == "cd"):
        if not P.makemkv_status().get("installed"):
            return False
        from . import makemkv as MK
        if MK.installing():
            return False
    if not db.default_share():
        return False
    return True


# ─────────────────────────────── queueing ───────────────────────────────

def enqueue(force=False, expect=None, manual=False):
    """Queue the disc currently in the tray. Returns (job_id, reason_if_not).

    `force` is the "Re-rip" path: it skips the duplicate check, which is the only
    thing standing between a user and forty minutes they have already spent. `expect`
    is a fingerprint the caller believes is in the tray -- Re-rip supplies it so that
    asking to re-rip one film cannot start a rip of whatever disc actually went in.
    """
    drives = P.optical_drives()
    d = next((x for x in drives if x.get("present")), None)
    if not d:
        return None, "There's no disc in the tray."

    # The *drive*, not "anything in flight". A previous rip that is still uploading
    # from the card has already given the disc back, and holding the tray shut for it
    # would waste the very minutes early eject exists to reclaim.
    if db.drive_busy():
        return None, "Riparr is already working on a disc."
    # A CD is a different pipeline from here on, and nothing below this line applies to
    # it: it has no MakeMKV scan, no title structure and usually no volume label.
    if disc_family(d) == "cd":
        return _enqueue_cd(d, force=force, expect=expect, manual=manual)
    from . import makemkv as MK
    if MK.installing():
        return None, ("MakeMKV is being installed. The disc can go in again once "
                      "that has finished.")

    # Before anything expensive: can this drive read this disc at all? Refused here
    # rather than three minutes later inside MakeMKV, and the disc comes back out --
    # a job that exists only to fail is a worse answer than never taking the disc.
    #
    # LibreDrive is asked only for a 4K disc. It costs a `makemkvcon` run, it is
    # irrelevant to DVD and to 1080p Blu-ray, and paying for it on every disc would
    # put a minute of dead time in front of the common case to serve the rare one.
    # block=True: the refusal below has to be right, and a UHD disc is worth the wait.
    libredrive = P.libredrive_status(d, block=True) if disc_family(d) == "uhd" else None
    refusal = unreadable_reason(d, libredrive)
    if refusal:
        log.info("Refused a disc this drive cannot read: %s", refusal)
        notify.send("failed", title=d.get("label") or "A disc", body=refusal)
        P.eject()
        return None, refusal

    label = d.get("label") or ""

    # Before anything else, including creating a row: is this simply a disc we already
    # have? The label and the size are both in hand within about fifteen seconds of the
    # tray closing, and together they identify a disc well enough to say so
    # (db.disc_by_label_size). The fingerprint below is the real identity and costs
    # three to nine minutes of spinning the drive -- a long time to make somebody wait
    # to be told a thing they already knew.
    #
    # No job row on this path. A refused duplicate is not an attempt at anything, and
    # History is a list of attempts: leaving a cancelled row behind every time a disc
    # went in and came out would inflate "try 4 of 7" with tries that never happened.
    #
    # Only ever a shortcut *out*. A disc not recognised here still gets the full scan,
    # so nothing is ripped on the strength of a label.
    if not force:
        quick = db.disc_by_label_size(label, d.get("size_bytes"))
        if quick and not _already_have(quick):
            quick = None
        if quick:
            # Consuming the arm must *grant* the force, not merely skip the refusal.
            # Skipping alone would fall through to the scan below, where the arm is
            # already spent and the post-scan check would refuse the very re-rip
            # somebody just asked for.
            if _consume_arm(quick.get("fingerprint")):
                force = True
            else:
                return None, _refuse_duplicate(quick, d, label)

    if not hold_disc(d["device"]):
        return None, "There's no disc in the tray."

    # The row exists *before* the slow part, not after. `fingerprint()` reads the disc
    # structure through makemkvcon, which is minutes on a real drive -- and while it
    # ran there was no job, so the queue had nothing to draw and sat on "Rip this disc"
    # for the whole identification. The click looked like it had done nothing, which is
    # the one impression an appliance cannot afford. `identifying` is a state the
    # interface already renders ("Reading the disc"), so this costs no new UI.
    job_id = db.create_job(
        title=None, disc_label=label, kind="movie", fingerprint="",
        manual=1 if manual else 0,
        state="identifying", phase=_reading_phase(disc_family(d)),
        mode=None, bytes_total=int(d.get("size_bytes") or 0))

    # The identify stage opens *here*, not in `_identify`. The scan is minutes long and
    # it happens inside enqueue -- the worker's later call is a cache hit -- so timing
    # it from the worker would record the slowest stage of the whole rip as zero
    # seconds, and the one stage that most needs a "usually about nine minutes" would
    # be the one stage that never got one.
    db.stage_enter(job_id, "identify")

    def _abandon(reason):
        """Take the row back down when the disc turns out not to be rippable."""
        db.stage_end(job_id)
        db.update_job(job_id, state="cancelled", phase=None,
                      finished_at=int(time.time()), error=reason)

    # The scan that costs the minutes happens here, inside enqueue -- the worker's later
    # call is a cache hit. Reporting from the worker therefore reported nothing, and the
    # first ten minutes of every rip stayed at "no idea". The row already exists by this
    # point, so it can carry the number.
    def scan_progress(frac, msg=None):
        fields = {}
        if frac is not None:
            fields["stage_pct"] = round(frac, 4)
        if msg:
            fields["phase"] = msg
        if fields:
            db.update_job(job_id, **fields)

    fp = fingerprint(d, on_progress=scan_progress)
    db.update_job(job_id, fingerprint=fp)

    if expect and fp != expect:
        msg = "The disc in the tray isn't the one you asked to re-rip."
        _abandon(msg)
        return None, msg

    # Whoever got here first -- this call, or the disc watcher three seconds ahead of
    # it -- the arm makes exactly one enqueue of this disc a forced one.
    if not force:
        force = _consume_arm(fp)

    if not force:
        known = db.get_disc(fp)
        if _already_have(known):
            return None, _refuse_duplicate(known, d, label, _abandon)
        # Exclude the row just created, which now carries this same fingerprint.
        existing = db.job_for_fingerprint(fp, states=db.ACTIVE_STATES)
        if existing and existing["id"] != job_id:
            _abandon("Already queued as job %d." % existing["id"])
            return existing["id"], None

    # Close identify before the job goes into the queue. A job that waits behind
    # another disc can sit at "queued" for half an hour, and leaving the stage open
    # across that would record the wait as scan time and poison the median with it.
    # `_identify` reopens it for its own pass, which is a cache hit and costs seconds;
    # the two runs sum to the truth.
    db.stage_end(job_id)
    fields = {}
    if not force and _settings().get("rip_mode") == BOTH:
        have = _made(fp)
        if MKV in have and BACKUP not in have:
            # The MKV is in the library already, so only the backup is missing.
            mkv = db.job_for_fingerprint(fp, states=["done"])
            fields = {"output": BACKUP, "beside": (mkv or {}).get("id"),
                      "title": _disc_title(mkv) if mkv else None, "confirmed": 1}
    db.update_job(job_id, state="queued", phase="Waiting to start", **fields)
    _wake.set()
    return job_id, None


def _disc_title(job):
    """What to call the whole disc a finished job came from."""
    title = job.get("title") or job.get("disc_label") or "Unknown"
    if (job.get("kind") or "movie") == "tv":
        plan = db.episode_plan(job)
        bits = [plan.get("series") or title]
        if job.get("season") is not None:
            bits.append("Season %d" % int(job["season"]))
        if plan.get("disc"):
            bits.append("Disc %d" % int(plan["disc"]))
        elif job.get("disc_label"):
            bits.append("(%s)" % pretty_label(job["disc_label"]))
        return " ".join(bits)
    return "%s (%s)" % (title, job["year"]) if job.get("year") else title


def _chain_backup(job, s):
    """Queue the whole-disc backup that goes with an MKV, while the disc is still in.

    A second job rather than a second half of this one, so each keeps its own progress,
    its own verification and its own retry: a backup that fails costs the backup, and
    the film is already in the library. It reads the disc a second time. Making the MKV
    out of the backup instead would read the disc once, but on this hardware the backup
    is on the NAS by then, and reading it back while writing the MKV over the same Wi-Fi
    is slower than the drive.
    """
    if (s.get("rip_mode") != BOTH or (job.get("output") or MKV) != MKV
            or (job.get("kind") or "movie") not in ("movie", "tv")):
        return False
    fp = job.get("fingerprint") or ""
    family = job.get("disc_family")
    have = _made(fp)
    if BACKUP in have and MKV not in have:
        return False                 # the backup was made before; this was the missing half
    d = next((x for x in P.optical_drives() if x.get("present")), None)
    ok, why = BK.can_backup(family) if d else (False, "the disc was taken out")
    if not ok:
        row = db.get_job(job["id"]) or {}
        db.update_job(job["id"], warning=" ".join(x for x in (
            row.get("warning"), "The whole disc wasn't backed up as well, because %s. Put "
            "it back in and Riparr makes just the backup." % why) if x))
        log.warning("Job %d: no backup beside it: %s", job["id"], why)
        return False
    row = db.get_job(job["id"]) or job
    bid = db.create_job(
        title=_disc_title(row), disc_label=row.get("disc_label"), kind="movie",
        fingerprint=fp, state="queued", phase="Waiting to start", output=BACKUP,
        beside=job["id"], disc_family=family, confirmed=1,
        manual=row.get("manual") or 0, disc_bytes=row.get("disc_bytes") or 0,
        bytes_total=row.get("disc_bytes") or 0)
    log.info("Job %d: keeping the disc in for its backup, job %d.", job["id"], bid)
    _wake.set()
    return True


def _give_back(job, s):
    """The disc has been read: eject it, unless its backup comes next. True if it stays."""
    if job.get("_ejected"):
        return False
    if _chain_backup(job, s):
        return True
    P.eject()
    return False


# ─────────────────────────── "you already have this" ───────────────────────────
#
# A refused duplicate is the one outcome with nothing to show for it: no job, no file,
# no row in the queue. The disc goes in, something happens for ten seconds, the disc
# comes out. Without a record of it the interface has no way to explain what it just
# did, so the refusal is written down and the page picks it up on its next poll.
#
# Kept in settings rather than a table -- it is one small fact at a time, and the
# alternative is a table with one row in it.

DUPLICATE_FRESH = 600           # after ten minutes it is history, not news


def note_duplicate(fingerprint, title, label, ripped_at):
    db.set("last_duplicate", {
        "fingerprint": fingerprint, "title": title, "label": label,
        "ripped_at": ripped_at, "at": int(time.time()),
    })


def pending_duplicate():
    """The unacknowledged duplicate refusal, if there is a recent one.

    Recency matters: this is a nudge towards a page, and being marched to the Discs
    page by something that happened on Tuesday is not a nudge, it is a haunting.
    """
    got = db.get("last_duplicate")
    if not isinstance(got, dict) or got.get("seen"):
        return None
    if time.time() - (got.get("at") or 0) > DUPLICATE_FRESH:
        return None
    return got


def ack_duplicate():
    """The interface has shown it. Do not show it again."""
    got = db.get("last_duplicate")
    if isinstance(got, dict):
        got["seen"] = True
        db.set("last_duplicate", got)


def _refuse_duplicate(known, drive, label, abandon=None):
    """Give the disc back, and say so in every way the box can. Returns the message.

    One function for both the fast path and the post-scan one, because the two must be
    indistinguishable from outside: the same record, the same notification, the same
    light, the same words. `abandon` is only supplied by the slow path, which has a job
    row to take back down; the fast path never created one.
    """
    title = known.get("title") or pretty_label(label) or label
    when = time.strftime("%d %b %Y", time.localtime(known["ripped_at"]))
    log.info("Refused a duplicate: %s", title)
    # Learn the size while the disc is here. A disc recorded before `size_bytes`
    # existed can only be recognised the slow way -- so the slow way, having spent the
    # three minutes, writes down what it now knows and the next insertion is instant.
    if not known.get("size_bytes") and drive.get("size_bytes") and known.get("fingerprint"):
        db.record_disc(known["fingerprint"], size_bytes=int(drive["size_bytes"]))
    # Written down *before* the physical signal, because the signal takes about ten
    # seconds and the browser should already be on its way to the Discs page, pointing
    # at this film, by the time the tray opens.
    note_duplicate(known.get("fingerprint") or "", title, label, known.get("ripped_at"))
    msg = "You've already ripped %s." % title
    if abandon:
        abandon(msg)
    if signalling(drive.get("device")):
        return msg                   # asked twice; the disc is already on its way out
    notify.send("duplicate", title=title,
                body="Already ripped on %s. Ejected without re-reading it." % when)
    # Say it with the drive too, for whoever is not looking at a browser. The light is
    # blinked *before* the eject, because it works by reading the disc and there is
    # nothing to read once the tray is open.
    mode = _settings().get("duplicate_signal", "flash")
    # The light is flashed by reading data sectors, and a music CD has none: every read
    # is an I/O error the drive may spend seconds retrying, nine times over, before the
    # tray opens. The tray movement still works, and the eject below is a signal too.
    if drive.get("media_kind") == "cd" and drive.get("cd_kind") not in (None, "data"):
        mode = {"flash": "off", "both": "tray"}.get(mode, mode)
    _signal_and_eject(drive, mode)
    return msg


# ─────────────────────────── signalling, off to one side ───────────────────────────
#
# The blink and the eject used to happen inside the request that asked for the rip. A
# drive that fails reads slowly turned that into a page that said nothing for over four
# minutes, and a read stuck in the kernel cannot be interrupted from out here. So each
# drive gets one thread for it, the answer goes out first, and a rip that starts in the
# meantime calls the signal off.

class _Signal:
    def __init__(self):
        self.lock = threading.Lock()     # held while the tray is moving
        self.off = threading.Event()
        self.out = False                 # the tray is open, with the disc on it

    def move(self, fn, *a, **k):
        """Move the tray, unless the signal has been called off. None if it has."""
        with self.lock:
            if self.off.is_set():
                return None
            self.out = fn is P.eject
            return fn(*a, **k)


_signals = {}                        # device -> _Signal
_signals_lock = threading.Lock()


def signalling(device=None):
    """Whether this drive (or any) is busy saying "you already have this one"."""
    with _signals_lock:
        return device in _signals if device else bool(_signals)


def _signal_and_eject(drive, mode):
    device = drive.get("device") or "/dev/sr0"
    with _signals_lock:
        if device in _signals:
            return
        sig = _signals[device] = _Signal()

    def run():
        t0 = time.monotonic()
        try:
            r = P.duplicate_signal(device, mode=mode, stopped=sig.off.is_set,
                                   move=sig.move)
            log.info("Duplicate signal: %s", r.get("message"))
            if _swapped(drive, sig):
                log.info("Not ejecting %s: that disc has already been taken out.", device)
                return
            r = sig.move(P.eject, device)
            if r is None:
                log.info("Not ejecting %s: a rip of the disc has started.", device)
                return
            log.info("Ejected the duplicate from %s after %.0f s: %s", device,
                     time.monotonic() - t0, r.get("message"))
        except Exception as e:
            log.error("Signalling a duplicate on %s failed: %s", device, e)
        finally:
            with _signals_lock:
                if _signals.get(device) is sig:
                    del _signals[device]

    threading.Thread(target=run, name="riparr-signal", daemon=True).start()


def _swapped(drive, sig):
    """Whether the refused disc has gone from the drive by itself.

    A signal can outlast somebody's patience: they press the drive's own button and put
    the next disc in, and that one must not be ejected for its predecessor. Only a clear
    answer counts. A drive that says nothing useful gets the eject, which is the
    direction that hands a disc back.
    """
    for _ in range(20):
        now = next((x for x in P.optical_drives()
                    if x.get("device") == drive.get("device")), None) or {}
        if now.get("tray") != "busy" or sig.off.wait(1):
            break
    if now.get("tray") == "open":
        return True
    return bool(now.get("present")) and any(
        now.get(k) and drive.get(k) and now[k] != drive[k] for k in ("label", "size_bytes"))


def hold_disc(device="/dev/sr0"):
    """Call off a signal so a rip can have the disc. False if the tray is already out.

    Taking the lock waits for a tray that is moving, and afterwards none will. A read
    that is stuck in the kernel is left behind to finish by itself.
    """
    with _signals_lock:
        sig = _signals.pop(device, None)
    if not sig:
        return True
    with sig.lock:
        sig.off.set()
        return not sig.out


def cancel(job_id):
    job = db.get_job(job_id)
    if not job:
        return False, "No such job."
    if job["state"] in db.FINAL_STATES:
        return False, "That job has already finished."
    ev = _cancel.get(job_id)
    if ev:
        ev.set()
    db.update_job(job_id, state="cancelled", phase=None,
                  finished_at=int(time.time()), error="Cancelled")
    _cleanup_staging(job)
    return True, "Cancelled."


def answer(job_id, title_index=None, name=None, skip=False, season=None,
           first_episode=None, series_id=None, include=None, episode_titles=None,
           order=None, extras=None, as_film=False, specials=None):
    """Resolve a `needs_input` job -- the other half of `on_unknown_disc: ask`.

    The answer is written to the disc record as well as the job, because the whole
    point of the fingerprint cache is that a disc is corrected at most once, ever (R5).

    A season disc answers with more than a title index, and every part of it is
    optional: the season, where the numbering starts, which series it is, which episodes
    to keep, and -- when somebody has watched the first thirty seconds of each and knows
    better than the disc does -- the order itself. Whatever is supplied is applied to the
    stored plan and the rest is left as Riparr proposed it.
    """
    job = db.get_job(job_id)
    if not job or job["state"] != "needs_input":
        return False, "That job isn't waiting on an answer."
    if skip:
        db.update_job(job_id, state="cancelled", question=None,
                      finished_at=int(time.time()), error="Skipped")
        if job.get("local_path"):
            # Read already, and its disc long gone -- the tray may hold the next one.
            _cleanup_staging(job)
            return True, "Skipped. The episodes it read have been discarded."
        P.eject()
        return True, "Skipped, and the disc has been ejected."

    if as_film:
        return _answer_as_film(job, title_index, name)

    fields = {"state": "queued", "question": None, "phase": "Waiting to start",
              "confirmed": 1}
    if name:
        fields["title"] = name
    if title_index is not None:
        fields["chosen_title"] = int(title_index)

    plan = db.episode_plan(job)
    remember = {}
    if plan.get("episodes"):
        proposed = plan.get("series") or ""
        plan, message = _apply_season_answer(job, plan, season, first_episode,
                                             series_id, include, episode_titles, order,
                                             extras, specials)
        if message:
            return False, message
        # The page always sends the folder-name box. Edited, it is the folder; unedited
        # it is just the old proposal, which must not undo a series picked in the list.
        # It used to lose to the matched series every time, so a typed name was ignored.
        if name and name != proposed:
            plan["series"] = name
        fields["episode_plan"] = plan
        fields["season"] = plan.get("season")
        fields["series_id"] = plan.get("series_id")
        if plan.get("series"):
            fields["title"] = plan["series"]
        kept = [e for e in plan["episodes"] if e.get("include", True)]
        if not kept:
            return False, "Tick at least one episode, or skip the disc."
        remember = {"series_id": plan.get("series_id"), "season": plan.get("season"),
                    "series_name": plan.get("series"),
                    "first_episode": db.row_span(kept[0])[0]}
        if plan.get("hold") and job.get("local_path"):
            # Already read and ejected: this answer was only ever about the names. Off
            # to the sender, not back through the rip worker and the drive.
            if job.get("fingerprint"):
                db.record_disc(job["fingerprint"],
                               **{k: v for k, v in remember.items() if v is not None})
            # The columns too, not only the plan: the next disc's numbering and its show
            # are both read from these, and they still held what was proposed. The page
            # always sends the folder box, so `name` alone would put the old show back.
            db.update_job(job_id, title=plan.get("series") or name or job.get("title"),
                          series_id=plan.get("series_id"), season=plan.get("season"))
            _release_held(job_id, plan)
            return True, "Thanks — filing them in your library."

    db.update_job(job_id, **fields)
    if job.get("fingerprint"):
        remember.update({k: v for k, v in (("title", name),
                                           ("title_index", title_index))
                         if v is not None})
        if remember:
            db.record_disc(job["fingerprint"],
                           **{k: v for k, v in remember.items() if v is not None})
    _wake.set()
    return True, "Thanks — starting the rip."


def _apply_season_answer(job, plan, season, first_episode, series_id, include,
                         episode_titles, order, extras=None, specials=None):
    """Fold a human's corrections into a stored season plan. Returns (plan, error).

    Renumbering happens *after* reordering and after the inclusion list is applied, so
    the numbers always describe the episodes that are actually going to be written. An
    earlier version numbered first and filtered second, which meant unticking episode
    one left the rest as E02..E06 with nothing called E01 -- technically consistent, and
    not at all what somebody who unticked a duplicate meant.
    """
    rows = plan.get("episodes") or []
    by_index = {int(r["title_index"]): r for r in rows}

    # Extras to keep, as {title index: name}. Anything not named is left unticked.
    ripped = bool(job.get("local_path")) and bool(plan.get("hold"))
    if extras is not None:
        for x in plan.get("extras") or []:
            name = extras.get(str(x["title_index"]), extras.get(x["title_index"]))
            if ripped and x.get("state") != "ripped":
                name = None                 # the disc is gone; it can't be read now
            x["include"] = name is not None
            if name is not None and str(name).strip():
                x["name"] = str(name).strip()

    if order:
        try:
            wanted = [int(i) for i in order]
        except (TypeError, ValueError):
            return plan, "That episode order isn't a list of title numbers."
        if sorted(wanted) != sorted(by_index):
            return plan, ("That order doesn't list the same episodes the disc has, so "
                          "Riparr can't apply it.")
        rows = [by_index[i] for i in wanted]

    if include is not None:
        keep = {int(i) for i in include}
        for r in rows:
            r["include"] = int(r["title_index"]) in keep

    # Titles the user typed by hand. Tracked so the metadata refresh below does not
    # overwrite them: somebody who corrected an episode name meant it.
    typed = set()
    if episode_titles:
        for k, v in episode_titles.items():
            row = by_index.get(int(k))
            # The page sends every name on screen. Only one that differs from the plan's
            # is a correction; the rest are the old names, and renumbering replaces them.
            if row is not None and (v or "").strip() != (row.get("episode_title") or ""):
                row["episode_title"] = (v or "").strip()
                typed.add(int(k))

    # Set to a real season, a "bonus disc" was a misreading: its rows are episodes now.
    if season is not None and int(season) != 0:
        plan["bonus"] = False

    if series_id is not None and int(series_id) != (plan.get("series_id") or -1):
        # A different series means different episode names. Re-fetch rather than keeping
        # the old ones, which would be the previous show's titles on this show's files.
        chosen = next((c for c in plan.get("series_options") or []
                       if c["id"] == int(series_id)), None)
        plan["series_id"] = int(series_id)
        if chosen:
            plan["series"] = chosen.get("name") or plan.get("series")
            plan["series_year"] = chosen.get("year")
        # A name typed by hand stays: the page sends only the names somebody edited,
        # and it renames the rest from the new show's guide as soon as it is picked.
        if not plan.get("bonus"):
            for r in rows:
                if int(r["title_index"]) not in typed:
                    r["episode_title"] = ""

    if season is not None:
        plan["season"] = int(season)

    # Renumber from the start point (a disc position), over the episodes that survived,
    # preserving the two-number span of any double-length title -- and name them again
    # by the numbers just assigned. That is what makes "the disc doesn't start where
    # the guide does" a one-control fix: shift the start, and every episode picks up
    # the name that belongs to its new number.
    for r in rows:
        if not r.get("include", True):
            r["state"] = "skipped"
        elif r.get("state") not in ("ripped", "done"):
            r["state"] = "pending"
        elif r.get("state") == "ripped" and not (r.get("path")
                                                 and os.path.exists(r["path"])):
            r["state"] = "pending"
    plan["episodes"] = rows
    episode_list, numbering = (_guide(plan["series_id"], db.get("tmdb_api_key"))
                               if plan.get("series_id") and plan.get("season") is not None
                               else ([], ""))
    if specials:
        rows = _rows_to_specials(plan, rows, specials, episode_list, typed)
        plan["episodes"] = rows
    start = int(first_episode) if first_episode is not None else None
    if start is None:
        kept = [r for r in rows if r.get("include", True)]
        start = db.row_span(kept[0])[0] if kept else 1
    if numbering:
        plan["numbering"] = numbering
    plan["guide_names"] = tv.guide_names(episode_list, plan.get("season"))
    dvd_map = plan.get("dvd_map") or {}
    if series_id is not None or season is not None:
        # A different show or season is a different DVD order, or none.
        dvd = tv.dvd_order(plan["series_id"]) if episode_list else None
        dvd_map = tv.dvd_map_for(dvd, plan.get("season"))
    # Typed names stay; with no metadata at all, so do the ones already there.
    # A bonus disc's numbers aren't the guide's, so its names must not come from there.
    keep_names = typed if (episode_list or dvd_map) and not plan.get("bonus") else {
        int(r["title_index"]) for r in rows}
    used = tv.number_rows(rows, plan.get("season"), start, episode_list, dvd_map,
                          typed=keep_names, fit_runtimes=numbering == "tmdb")
    plan["dvd_map"] = {str(k): v for k, v in dvd_map.items()} if used else {}
    return plan, None


def _rows_to_specials(plan, rows, specials, episode_list, typed):
    """Move the episode rows somebody marked as specials ({title index: S00 number})
    out of the numbering and into the extras, as Season 00 episodes. Returns the rows
    that are still episodes.

    The case is a pilot or an unaired episode at the front of a season disc: counted as
    an episode, it pushes every number after it one along, and the next disc with them.
    Extras are what every piece of numbering already steps around, and an extra with a
    `special` is filed as that S00 episode, so that is where the row goes. A name typed
    on the row stays; otherwise the guide's name for that special, if it has one.
    """
    marked = {}
    for k, v in specials.items():
        try:
            if int(v) >= 1:
                marked[int(k)] = int(v)
        except (TypeError, ValueError):
            continue
    guide = {int(e["number"]): e for e in episode_list or []
             if e.get("season") == 0}
    keep = []
    for r in rows:
        ti = int(r["title_index"])
        if ti not in marked:
            keep.append(r)
            continue
        n = marked[ti]
        name = (r.get("episode_title") if ti in typed else "") \
            or (guide.get(n) or {}).get("name") or "Special %d" % n
        state = r.get("state") if r.get("state") in ("ripped", "done") else "pending"
        x = {"title_index": ti, "seconds": r.get("seconds"), "bytes": r.get("bytes") or 0,
             "extra": True, "include": True, "name": name, "state": state,
             "special": {"season": 0, "episode": n}}
        if r.get("path"):
            x["path"] = r["path"]
        plan["extras"] = [e for e in plan.get("extras") or []
                          if int(e["title_index"]) != ti] + [x]
    return keep


# ────────────────────────── what this drive can do with this disc ──────────────────────────

# A BD-ROM dual layer tops out at 50 GB. UHD Blu-ray uses 66 GB and 100 GB media, so
# anything above 50 GB is certainly UHD -- but the converse does not hold: 50 GB UHD
# discs exist and are indistinguishable by size. This constant therefore proves UHD
# and never disproves it, which is exactly how `disc_family()` uses it.
BD_DL_BYTES = 50 * 2 ** 30

# What to call each family when talking to a person. "BD-ROM" is what the drive says;
# it is not what is printed on the box the disc came in.
DISC_WORD = {"dvd": "DVD", "bluray": "Blu-ray", "uhd": "4K UHD disc", "cd": "CD"}


def disc_family(drive):
    """Riparr's three families -- "dvd", "bluray", "uhd" -- or None.

    Not the same question as the MMC profile, and the gap is the point: **there is no
    UHD profile**. A UHD disc reports BD-ROM exactly like a 1080p one (`optical.py`),
    so the only thing that separates them without decrypting anything is capacity, and
    capacity only separates them in one direction. A disc reported as "bluray" here may
    still be UHD; a disc reported as "uhd" certainly is.
    """
    kind = drive.get("media_kind")
    if kind == "bluray" and (drive.get("size_bytes") or 0) > BD_DL_BYTES:
        return "uhd"
    return kind


def unreadable_reason(drive, libredrive=None):
    """Why this drive cannot rip the disc that is in it, or None if it can try.

    Only certainties refuse. "This drive has no Blu-ray support and there is a Blu-ray
    in it" is a certainty, and so is MakeMKV itself reporting that LibreDrive is
    unavailable on a 4K disc -- that one is worth forty minutes, which is why it is
    asked for here despite costing a `makemkvcon` run.

    "This drive is not on Riparr's UHD list" is **not** a certainty. The list is finite
    and the world is not, so that case warns through `uhd_warning()` and lets MakeMKV
    have its say: being told no by software that was guessing is the one failure mode
    worse than a slow failure.

    Note that LibreDrive says nothing about 1080p Blu-ray, which is AACS 1.0 and needs
    none of this. Only the UHD branch may consult it.
    """
    family = disc_family(drive)
    if family == "dvd" and not drive.get("reads_dvd"):
        return "There's a DVD in the tray and this drive can't read DVDs."
    if family in ("bluray", "uhd") and not drive.get("reads_bluray"):
        return ("There's a %s in the tray and this drive only reads DVDs — "
                "ripping it needs a Blu-ray drive. See the drive list in the setup "
                "guide." % DISC_WORD[family])
    if family == "uhd" and drive.get("uhd") == "no":
        return ("This is a 4K UHD disc and this drive can't read UHD media. 4K needs "
                "one of a small number of specific drives — see the drive list "
                "in the setup guide.")
    if family == "uhd" and libredrive == "no":
        return ("This is a 4K UHD disc, and MakeMKV reports it can't get underneath "
                "this drive's firmware — which is the only way to read 4K on this "
                "hardware. The disc won't decode in this drive. See the drive list "
                "in the setup guide.")
    return None


def uhd_warning(drive, libredrive=None):
    """The honest hedge for a UHD disc in a drive nobody has confirmed, or None.

    Surfaced rather than acted on. Riparr starts the rip anyway: MakeMKV is the only
    thing that truly knows, and its answer arrives in about a minute.
    """
    if disc_family(drive) != "uhd":
        return None
    if libredrive == "enabled":
        return None
    if libredrive == "no":
        return ("MakeMKV reports it can't get underneath this drive's firmware, so a "
                "4K disc will almost certainly fail to decode. It's being tried "
                "anyway, because MakeMKV is the only thing that can say for certain.")
    if drive.get("uhd") in ("unknown", "firmware"):
        return ("This is a 4K UHD disc. 4K needs a drive on MakeMKV's LibreDrive "
                "list, often on particular firmware, and this one hasn't been "
                "confirmed. Riparr is trying it — if it fails to decode, "
                "that is why.")
    return None


# ─────────────────────────────── identification ───────────────────────────────

def fingerprint(drive, on_progress=None):
    """A stable identity for a disc, without reading the whole thing.

    The volume label alone is not enough: DVDs ship labels like `LOGICAL_VOLUME_ID`
    and several different discs in a box set frequently share one. Structure --
    how many titles and how long each runs -- separates them, and is cheap because
    MakeMKV has to read the disc header anyway.
    """
    parts = [drive.get("label") or "", drive.get("media") or ""]
    titled = False
    try:
        for t in read_titles(drive.get("device"), drive, on_progress=on_progress):
            parts.append("%d:%d" % (t["index"], t["seconds"]))
            titled = True
    except Exception:
        pass
    if not titled:
        # A data disc has no titles, so label and media were all there was -- and every
        # game disc labelled CDROM was then the same disc, refused as a duplicate of the
        # first. Its size separates them. Only here, so no film's identity changes.
        parts.append("bytes:%d" % int(drive.get("size_bytes") or 0))
    import hashlib
    return hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()


TINFO = re.compile(r'^TINFO:(\d+),(\d+),\d+,"(.*)"\s*$')
# SINFO <title>,<stream>,1,6202: that stream is audio. Counted so two playlists of the
# same footage can be told apart: a commentary copy carries one track, the episode four.
SINFO_AUDIO = re.compile(r'^SINFO:(\d+),\d+,1,6202,')
_DURATION = re.compile(r"^(?:(\d+):)?(\d+):(\d+)$")


def _seconds(text):
    m = _DURATION.match((text or "").strip())
    if not m:
        return 0
    h, mm, ss = m.group(1) or 0, m.group(2), m.group(3)
    return int(h) * 3600 + int(mm) * 60 + int(ss)


# One disc gets read once. `fingerprint()` needs the title structure to tell two discs
# with the same label apart, and the worker needs it again a moment later to choose
# what to rip -- and each read is a ~2.5 minute `makemkvcon` run on a real drive, so
# doing it twice put five minutes of silence in front of every rip. Keyed on the same
# cheap signature the disc watcher uses, so swapping discs invalidates it.
_titles_cache = {"key": None, "titles": None, "at": 0.0}
TITLES_TTL = 1800
# Ceiling for one `makemkvcon info` scan. See the note at the subprocess call.
TITLES_TIMEOUT = 1800


def _titles_key(disc):
    if not disc:
        return None
    return "%s|%s|%s" % (disc.get("device"), disc.get("label") or "?",
                         disc.get("size_bytes") or 0)


def _mock_titles():
    """The disc the mock drive is pretending to hold.

    `RIPARR_MOCK_CONTENT=tv` swaps the film for a television season disc, because every
    interesting thing about TV support is a property of the *title list* and none of it
    can be exercised off-hardware otherwise. The fixture is deliberately nasty rather
    than tidy -- it carries the four things that break naive episode detection, all of
    which are documented on the MakeMKV forums and all of which are on real discs:

    * a **play-all** title as long as the whole disc, which longest-wins picks every
      time and which must not be ripped as an episode;
    * **duplicate playlists**, one per episode -- the disc authors ship an episode both
      with and without its "next time on" trailer, so six episodes appear as twelve;
    * **.mpls source files that do not sort with the title index** (title 3 is 00800,
      title 1 is 00803), which is exactly why title order cannot be trusted; and
    * a **short special** that is not an episode and must not be numbered as one.

    The segment maps are consistent with the play-all, so `tv.py` has a correct answer
    to find. `RIPARR_MOCK_CONTENT=tv-noplayall` removes the play-all to exercise the
    .mpls fallback, and `tv-blob` is the single-giant-title disc we can only warn about.
    """
    disc = (os.environ.get("RIPARR_MOCK_CONTENT") or "movie").strip().lower()
    gb = float(os.environ.get("RIPARR_MOCK_DISC_GB", "7.8"))

    if disc == "data":
        return []                   # a game disc or a disc of files: nothing to play

    if disc.startswith("tv"):
        if disc == "tv-blob":
            # Every episode welded into one title. Nothing on this box can split it, so
            # the only honest behaviour is to say so. 24 chapters, 6 episodes.
            return [_mt(0, 15120, 21.0, source="00001.mpls", segments="1", chapters=24),
                    _mt(1, 96, 0.2, source="00100.mpls", segments="40", chapters=1)]

        # Six episodes, ~42 minutes, in broadcast order 1..6. The .mpls numbers are in
        # episode order; the title indexes deliberately are not.
        eps = [(3, "00800.mpls", "1", 2540), (1, "00801.mpls", "2", 2551),
               (5, "00802.mpls", "3", 2534), (0, "00803.mpls", "4", 2549),
               (4, "00804.mpls", "5", 2528), (2, "00805.mpls", "6", 2545)]
        out = [_mt(i, secs, 3.9, source=src, segments=seg, chapters=6)
               for i, src, seg, secs in eps]
        # The same six episodes again, without the trailer segment: a few seconds
        # shorter, same segment, and a higher .mpls block. This is the duplicate set.
        out += [_mt(10 + n, secs - 22, 3.8, source="009%02d.mpls" % n,
                    segments=seg, chapters=5)
                for n, (i, src, seg, secs) in enumerate(eps)]
        # A featurette. Long enough to clear the floor, far too short to be an episode.
        out.append(_mt(20, 612, 0.6, source="00950.mpls", segments="40", chapters=1))
        if disc != "tv-noplayall":
            # Play-all: the six episodes end to end, and the segment map that says so.
            out.append(_mt(21, sum(e[3] for e in eps), 23.4, source="00700.mpls",
                           segments="1,2,3,4,5,6", chapters=36))
        return sorted(out, key=lambda t: t["index"])

    # A DVD-sized main title by default, because the mock card reports ~16 GiB free
    # and the happy path has to be reachable. RIPARR_MOCK_DISC_GB=28 turns this
    # into a Blu-ray and exercises the preflight refusal instead.
    return [
        _mt(0, 7860, gb, name="The Matrix", source="00001.mpls", segments="1",
            chapters=32),
        _mt(1, 132, 0.39, name="Trailer", source="00002.mpls", segments="20"),
        _mt(2, 61, 0.09, name="Menu loop", source="00003.mpls", segments="21"),
    ]


FILM_EXTRAS_MAX = 25


def film_extras(titles, main, min_seconds=120):
    """The titles on a film disc worth ripping as its extras, longest first.

    Everything that is not the film, minus everything that is the film again. That
    second half is the hard part, and it is where discs fight back: copy-protected
    releases carry dozens of decoy playlists the length of the film, and every disc
    has the film's own segments re-cut as alternate versions, a play-all of the
    featurettes, or the same featurette under two playlists. So a title is dropped if
    it runs half the film's length or more (another cut, or a decoy), if it shares a
    segment with the film, or if it holds two or more of the other candidates (a
    play-all of them); what survives is de-duplicated the way episodes are. Capped,
    because a disc that still offers fifty of them after all that is lying.
    """
    if not main:
        return []
    film = set(tv.parse_segments(main.get("segments")))
    floor = max(int(min_seconds or 0), 120)
    pool = []
    for t in titles:
        if t["index"] == main["index"] or t.get("seconds", 0) < floor:
            continue
        if t["seconds"] >= 0.5 * (main.get("seconds") or 0):
            continue
        if film and set(tv.parse_segments(t.get("segments"))) & film:
            continue
        pool.append(t)
    pool = [t for t in pool if len(tv._held(t, pool)) < 2]
    keep = sorted(tv._dedup(pool), key=lambda t: -t["seconds"])[:FILM_EXTRAS_MAX]
    return [{"index": t["index"], "seconds": t["seconds"], "bytes": t.get("bytes") or 0,
             "name": t.get("name") or "Extra %d" % n}
            for n, t in enumerate(sorted(keep, key=lambda t: t["index"]), 1)]


def _mt(index, seconds, gb, name="", source="", segments="", chapters=1):
    """One mock title, in the shape `read_titles` returns."""
    return {"index": index, "seconds": int(seconds), "bytes": int(gb * 2 ** 30),
            "name": name, "file": "title_t%02d.mkv" % index, "source": source,
            "segments": segments, "chapters": chapters}


def read_titles(device, disc=None, on_progress=None):
    """Every title on the disc, with its runtime and size.

    Codes are MakeMKV's own AP_ItemAttributeId: 2 name, 8 chapter count, 9 duration,
    10 size as text, 11 size in bytes, 16 the source file, 26 the segment map, 27 the
    output filename. Reading them by number is unpleasant and is what the tool gives;
    the alternative is parsing its human output, which is localised.

    16 and 26 exist for television. A season disc carries six playlists of the same
    length and nothing in the runtime tells you which is episode one -- but the disc
    knows, in two places. `source` is the .mpls filename (00800.mpls, 00801.mpls...),
    which sorts into episode order on almost every Blu-ray, and `segments` is the list
    of stream segments a title is built from. A "play all" title's segment map is the
    ordered list of its episodes, which is the one authoritative answer on the disc.
    See `tv.py`, which does the reasoning; this only has to carry the numbers out.
    """
    # Cleared first, so no early return below leaves the last disc's messages to be
    # read as this one's -- an old "key expired" would refuse a perfectly good scan.
    _last_scan["messages"] = []
    if P.MOCK:
        return _mock_titles()
    key = _titles_key(disc)
    if key and _titles_cache["key"] == key and _titles_cache["titles"] \
            and time.time() - _titles_cache["at"] < TITLES_TTL:
        return _titles_cache["titles"]

    binary = shutil.which("makemkvcon") or "/usr/local/bin/makemkvcon"
    if not os.path.exists(binary):
        return []
    # 300s was killing real discs mid-scan. An encrypted retail DVD makes MakeMKV do
    # the decryption work in software, and on four A53 cores that is CPU-bound for
    # minutes -- measured on the reference board with nothing else touching the drive:
    # over two minutes of user CPU and still adding titles. The scan is interruptible
    # from the interface, so a generous ceiling costs nothing and a tight one cost
    # every rip attempted on this box.
    # Streamed rather than captured whole, so the scan can say how far along it is.
    # makemkvcon emits PRGV throughout `info`; it was being thrown away, which is why
    # reading an encrypted disc looked like nine minutes of nothing happening.
    proc = subprocess.Popen(
        [binary, "-r", "--cache=1", "--minlength=%d" % scan_minlength(), "info",
         _disc_arg(device)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    out_lines = []
    found = [0]
    deadline = time.time() + TITLES_TIMEOUT
    try:
        for raw in proc.stdout:
            out_lines.append(raw)
            if time.time() > deadline:
                proc.kill()
                raise subprocess.TimeoutExpired(binary, TITLES_TIMEOUT)
            if on_progress:
                # `makemkvcon info` emits no PRGV at all -- a full scan of a real disc
                # is 172 MSG lines and 16 DRV lines and nothing else, so there is no
                # percentage to be had here however much one is wanted. What it does do
                # is announce each title as it finds it (MSG 3028), and a rising count
                # is honest evidence of motion where a fabricated percentage would not
                # be. The scan is CPU-bound for minutes; this is what keeps it company.
                mm = MSG.match(raw.strip())
                if mm and mm.group(1) == "3028":
                    found[0] += 1
                    # "titles" is DVD jargon and reads as "films" to everyone else --
                    # a disc reporting "17 titles found" sounds like it is about to rip
                    # seventeen movies. It is menus, trailers, idents and chapter stubs;
                    # exactly one of them, the longest, becomes the film.
                    on_progress(None, "Reading the disc \u2014 %d track%s catalogued"
                                % (found[0], "" if found[0] == 1 else "s"))
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        proc.wait()

    out = parse_info("".join(out_lines))
    if key and out:
        _titles_cache.update(key=key, titles=out, at=time.time())
    _last_scan["messages"] = [] if out else scan_messages("".join(out_lines))
    if not out and _last_scan["messages"]:
        # The empty answer is about to be read as "this is not a video disc". Keep what
        # MakeMKV actually said, so a refusal can be told apart from a disc of files --
        # and so the log has it, which it never used to.
        log.warning("MakeMKV found no titles on %s. It said: %s", device,
                    " | ".join(_last_scan["messages"][-8:]))
    return out


_last_scan = {"messages": []}


def scan_messages(text):
    """MakeMKV's own MSG lines from a scan, as "code: text"."""
    out = []
    for line in (text or "").splitlines():
        m = MSG.match(line.strip())
        if m:
            out.append("%s: %s" % (m.group(1), m.group(2)))
    return out


# MakeMKV refusing to work at all looks, from `info`, exactly like a disc with no
# titles: no TINFO lines, exit code and all. Read as a data disc, an encrypted DVD is
# then copied sector by sector, the encrypted half reads as errors, and what lands in
# the library is a 7 GB ISO that is mostly zeros. 5021 is "this version is too old /
# enter a registration key", which is what an expired beta key produces; the text
# match catches the wording of the others without depending on their numbers.
_REFUSAL_CODES = {"5021", "5095"}
_REFUSAL_TEXT = re.compile(r"too old|key (?:has )?expired|evaluation period (?:has )?"
                           r"expired|enter a registration key|key (?:is )?(?:not valid|"
                           r"invalid)", re.I)


def scan_refusal(messages=None):
    """The message in which MakeMKV refused to read, or None."""
    for m in (_last_scan["messages"] if messages is None else messages):
        code, _, text = m.partition(": ")
        if code in _REFUSAL_CODES or _REFUSAL_TEXT.search(text):
            return text or m
    return None


VIDEO_FOLDERS = {"VIDEO_TS": "DVD", "BDMV": "Blu-ray", "HVDVD_TS": "HD DVD"}


def video_folders(device):
    """The video folders at the root of the disc's file system, e.g. ["VIDEO_TS"].

    Read with bsdtar straight off the block device, as music.data_audio_files does --
    no mount, no root. The file system on a retail DVD is not encrypted, only the video
    in it, so this answers even when MakeMKV cannot.
    """
    binary = shutil.which("bsdtar")
    if not binary or P.MOCK:
        return []
    try:
        p = subprocess.run([binary, "-tf", device or "/dev/sr0"], capture_output=True,
                           text=True, timeout=120, errors="replace")
    except Exception:
        return []
    return no_titles_folders(p.stdout)


def no_titles_folders(listing):
    """The video folders in a disc listing that have something in them.

    An empty VIDEO_TS is not a video disc: some burning software puts one on every
    data DVD it writes, and that disc must still be saved as an image.
    """
    tops = set()
    for line in (listing or "").splitlines():
        parts = [p for p in line.strip().lstrip("./").split("/") if p]
        if len(parts) >= 2:
            tops.add(parts[0].upper())
    return sorted(f for f in VIDEO_FOLDERS if f in tops)


def guard_no_titles(device):
    """Before an empty scan becomes a data disc: stop if it is really a video disc.

    Raises RipFailed when MakeMKV refused to read, or when the disc has a VIDEO_TS or
    BDMV folder that MakeMKV could not read titles from. Returns quietly otherwise.
    """
    refusal = scan_refusal()
    if refusal:
        renewed = _try_key_renewal()
        raise RipFailed(
            "MakeMKV wouldn't read this disc (it said: “%s”). That usually "
            "means its key has run out. %s" % (refusal.rstrip("."), renewed))
    found = video_folders(device)
    if found:
        what = VIDEO_FOLDERS[found[0]]
        raise RipFailed(
            "This is a %s, but MakeMKV couldn't read any titles on it, so Riparr "
            "stopped instead of saving it as a disc image. Check System → MakeMKV, "
            "clean the disc and put it back in." % what)


def _try_key_renewal():
    """Ask for the current beta key, which renews it when it can. Says what happened."""
    before = (db.get("makemkv_key_renewal") or {}).get("at")
    try:
        from . import makemkv as MK
        MK.beta_key(force=True)
    except Exception as e:
        log.info("Key lookup after a refused scan failed: %s", e)
    after = (db.get("makemkv_key_renewal") or {}).get("at")
    if after and after != before:
        return "Riparr has just renewed the free beta key: put the disc back in."
    return ("Check System → MakeMKV for the key, then put the disc back in.")


def parse_info(text):
    """`makemkvcon -r info` output into Riparr's title list.

    Its own function so a real disc's scan, saved as a fixture, goes through exactly the
    code the box runs -- see server/fixtures/discs and tv-realdisc.test.py.
    """
    titles = {}
    disc_name = ""
    for line in (text or "").splitlines():
        c = CINFO_NAME.match(line)
        if c:
            disc_name = c.group(1)
            continue
        a = SINFO_AUDIO.match(line)
        if a:
            t = titles.get(int(a.group(1)))
            if t is not None:
                t["audio"] = t.get("audio", 0) + 1
            continue
        m = TINFO.match(line)
        if not m:
            continue
        idx, code, value = int(m.group(1)), int(m.group(2)), m.group(3)
        t = titles.setdefault(idx, {"index": idx, "seconds": 0, "bytes": 0,
                                    "name": "", "file": "", "source": "",
                                    "segments": "", "chapters": 0, "audio": 0})
        if code == 9:
            t["seconds"] = _seconds(value)
        elif code == 11:
            t["bytes"] = int(value or 0)
        elif code == 2:
            t["name"] = value
        elif code == 27:
            t["file"] = value
        elif code == 16:
            t["source"] = value
        elif code == 26:
            t["segments"] = value
        elif code == 8:
            t["chapters"] = int(value or 0)
    # The disc's own name, carried on every title so it survives the scan cache and
    # the job's stored title list without a column of its own.
    found = TR.parse(text)
    for t in titles.values():
        t["disc_name"] = disc_name
        t["tracks"] = found.get(t["index"]) or {}
    return [titles[k] for k in sorted(titles)]


# CINFO 2: what the disc calls itself -- "Avatar: The Last Airbender Book One: Water
# Disc 1" where the volume label says "Avatar_Book_1_Disc_1". Far better evidence for a
# show's name than a 32-character label, and Riparr never read it.
CINFO_NAME = re.compile(r'^CINFO:2,\d+,"(.*)"\s*$')


def _disc_arg(device):
    """MakeMKV addresses drives by its own index, not by /dev path."""
    if not device:
        return "disc:0"
    m = re.search(r"sr(\d+)$", device)
    return "disc:%s" % (m.group(1) if m else "0")


_JUNK_LABEL = re.compile(r"^(?:logical_volume_id|dvd_video|bluray|untitled|unknown)$", re.I)


def pretty_label(label):
    """Turn a volume label into something a person would accept as a film title.

    Deliberately conservative. A label is evidence, not an answer, and a wrong name
    quietly pollutes a library -- which R5 says is worse than no name at all.
    """
    s = (label or "").strip()
    if not s or _JUNK_LABEL.match(s):
        return ""
    s = s.replace("_", " ").replace(".", " ")
    s = re.sub(r"\s*\b(disc|disk)\s*\d+\b", "", s, flags=re.I)
    s = re.sub(r"\b(bd|dvd|uhd|4k|1080p|2160p|remux|ntsc|pal)\b", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -")
    if not s:
        return ""
    return s.title() if s.isupper() or s.islower() else s


def _film_name(disc_name, label):
    """The best name the disc itself gives for a film: MakeMKV's disc name, else the label.

    A Blu-ray's volume label is often a short code ("EXFLM_NA") while its disc name
    (CINFO 2, from the disc's own metadata) is the full title. The disc name is used
    only when it says something the label doesn't: an empty, generic or same-as-label
    disc name falls back to the label, tidied as before.
    """
    def key(x):
        return re.sub(r"[\W_]+", "", x or "").lower()
    name = pretty_label(disc_name)
    if name and key(disc_name) != key(label):
        return name
    return pretty_label(label)


# Two titles this close in runtime are the same film, not two different ones. Six
# seconds is deliberately tight: a 3D disc's two cuts are frame-identical, and decoy
# playlists on an obfuscated disc sit minutes apart, not seconds.
SAME_FILM_SECONDS = 6


def choose_title(titles, min_seconds, mode="main", prefer_3d=False):
    """Which title is the film.

    Longest-wins, with a floor. This is knowingly the naive answer: major-studio discs
    ship ~100 near-identical decoy playlists specifically to defeat it (R5). The
    defence is not a cleverer heuristic here, it is that the choice is remembered per
    fingerprint, so a disc that picks wrong is corrected once and never again.

    The one tiebreak: **among titles of the same runtime, the smaller file wins.** A
    3D Blu-ray carries the 2D and 3D cuts of one film at the same length, and the 3D
    (MVC) one is roughly twice the size -- so longest-wins alone picks 3D, every time,
    on every 3D disc. Most players will not use that stream and nobody asked for twice
    the bytes. `prefer_3d` flips the tiebreak for somebody who did.

    Size is the discriminator rather than anything MakeMKV reports, because what it
    reports about 3D is a stream attribute we do not read and this is one number we
    already have (read_titles collects code 11 for every title).
    """
    usable = [t for t in titles if t["seconds"] >= min_seconds]
    if not usable:
        usable = list(titles)
    if not usable:
        return None
    tied = _same_length(usable)
    # The tiebreak fires *only* on a 2D/3D-sized gap. An obfuscated disc's decoys are
    # also within seconds of each other, but they are within a rounding error of each
    # other's size -- and picking the smallest of those means picking a decoy, which
    # is a worse answer than the longest-wins it replaced. Measured the hard way: the
    # first version of this quietly changed the pick on every obfuscated disc.
    if _splits_on_size(tied):
        # Split the tie into the two cuts and keep the wanted one, rather than simply
        # taking the smallest -- a disc can carry two 2D playlists of nearly the same
        # size, and "smallest" would pick between them on a rounding error. Inside the
        # group the ordinary rule applies again.
        small = min(t.get("bytes") or 0 for t in tied)
        want_big = prefer_3d
        group = [t for t in tied
                 if ((t.get("bytes") or 0) >= small * _3D_SIZE_RATIO) == want_big]
        # `_splits_on_size` guarantees both groups are populated, so this cannot empty
        # the list today. Guarded anyway: the cost is one comparison and the failure it
        # prevents is a ValueError out of min() in the middle of a rip.
        if group:
            tied = group
    # Longest wins, lowest index breaks a draw so the same disc picks the same title on
    # every scan. Unchanged from before the tiebreak existed.
    return min(tied, key=lambda t: (-t["seconds"], t["index"]))


def _identify_question(ask_name, titles, min_seconds):
    """The sentence at the top of the prompt. Say which thing is actually unclear.

    "This disc has several titles of almost the same length" was the only wording
    there was, and it went out over a 3D Blu-ray -- where the near-identical lengths
    are not a studio hiding anything, they are the 2D and 3D cuts of one film. Being
    told the wrong reason is worse than being told nothing, because it sends somebody
    looking for a problem that is not there.
    """
    if ask_name:
        return "Riparr couldn't work out what this disc is."
    if _looks_like_3d(titles, min_seconds):
        return ("This disc carries two versions of the same film at the same length, "
                "one about twice the size — usually the 2D and the 3D cut. The "
                "smaller one is the 2D version.")
    return ("This disc has several titles of almost the same length, which usually "
            "means the studio is hiding the real one. Pick the film.")


# A 3D cut is roughly twice the size of the 2D one at identical runtime. Well clear of
# the few percent that separates two encodes of the same thing, and well under 2x so a
# disc that is merely generous still counts.
_3D_SIZE_RATIO = 1.5


def _same_length(titles):
    """The titles that are the same film: as long as the longest, within a few seconds."""
    longest = max(t["seconds"] for t in titles)
    return [t for t in titles if longest - t["seconds"] <= SAME_FILM_SECONDS]


def _splits_on_size(tied):
    """Same runtime, one title far bigger than another. That shape is a 2D/3D pair.

    Inferred from what MakeMKV reports about size, **not** confirmed against a 3D disc
    in a drive. It decides a tiebreak and the wording of a question, and the choice it
    makes is remembered per fingerprint -- so being wrong costs one correction.
    """
    sizes = [t.get("bytes") or 0 for t in tied]
    if len(sizes) < 2 or not min(sizes):
        return False
    return max(sizes) / min(sizes) >= _3D_SIZE_RATIO


def _looks_like_3d(titles, min_seconds):
    """`_splits_on_size`, asked of the long titles only. Used to word the prompt."""
    usable = [t for t in titles if t["seconds"] >= max(min_seconds, 1800)]
    if len(usable) < 2:
        return False
    return _splits_on_size(_same_length(usable))


def looks_obfuscated(titles, min_seconds):
    """Several long titles within a couple of minutes of each other.

    That is the signature of playlist obfuscation, and it is worth telling the user
    about even though we still have to guess: it converts "why is my film 4 minutes
    of a menu" into "Riparr said this disc was ambiguous and let me pick".
    """
    long_ones = sorted((t["seconds"] for t in titles if t["seconds"] >= max(min_seconds, 1800)),
                       reverse=True)
    if len(long_ones) < 3:
        return False
    return (long_ones[0] - long_ones[2]) < 120


# ─────────────────────────────── the pipeline ───────────────────────────────

def _settings():
    s = db.all_settings()
    s["min_title_seconds"] = int(s.get("min_title_seconds") or DEFAULT_MIN_TITLE)
    return s


def _staging_free():
    st = P.storage_status()
    return int(st.get("free_bytes") or 0)


def purge_staging(need_bytes=0, keep_newest=0):
    """Reclaim space by deleting staged copies that are safely in the library (D6).

    D6 keeps a verified rip on the card so a downstream problem is a re-copy rather
    than a re-rip, and says "not now" is the only correct time to delete something that
    took forty minutes to make. The unsaid half is *when* now arrives: it arrives when
    the next disc will not fit, and until this existed it never arrived at all --
    `rip.py`'s own docstring has claimed a "retain-until-pressure purge policy" since
    the beginning and there was no such code. Staging filled up and stayed full, and a
    Blu-ray was refused for space next to 14 GB of films already on the NAS.

    Oldest first, and **only** copies whose remote counterpart is confirmed to exist at
    the same size, right now, over the network. A local file is not redundant because a
    database column says the upload finished; it is redundant when the other copy is
    actually there. Anything that cannot be confirmed is kept -- the cost of keeping it
    is disk, and the cost of the other mistake is somebody's forty minutes.

    Returns (freed_bytes, [descriptions]).
    """
    # One transport per destination share, opened once and reused. A job is only
    # purged if *its own* destination confirms the copy, so a sleeping TV share cannot
    # cause a film to be deleted off the card on the strength of the film share saying
    # yes.
    transports = {}
    for kind in db.KINDS:
        share, _ = db.destination(kind)
        if not share or share["id"] in transports:
            continue
        try:
            t = SH.Transport(share)
            if not t.reachable():
                log.info("Not purging anything bound for %s: it is not answering, so "
                         "nothing there can be confirmed as safely stored.",
                         share["host"])
                continue
            transports[share["id"]] = t
        except Exception as e:
            log.warning("Not purging anything bound for %s: %s", share["host"], e)
    if not transports:
        return 0, []

    # Oldest first: the least recently finished rip is the one least likely to be
    # wanted back. `keep_newest` protects the last few regardless.
    done = [j for j in db.list_jobs(states=["done"], limit=100)
            if j.get("local_path") and os.path.exists(j["local_path"])]
    done.sort(key=lambda j: j.get("finished_at") or 0)
    if keep_newest:
        done = done[:-keep_newest] or []

    freed, notes = 0, []
    for job in done:
        if need_bytes and freed >= need_bytes:
            break
        local = job["local_path"]
        # In direct mode the "local" copy *is* the library copy -- there is no second
        # one to reclaim, and a size comparison would be the file against itself. There
        # is nothing here to free and everything to lose.
        if local.startswith(P.LIBRARY_MOUNT):
            continue
        share, _ = db.destination(job.get("kind") or "movie")
        transport = transports.get(share["id"]) if share else None
        if not transport:
            continue                       # its destination could not be confirmed
        name = _remote_name(job)
        if job.get("output") in (MU.MUSIC, MU.FILES):
            try:
                size = BK.tree_size(local)
                ok = bool(name) and _check_music(transport, name, local,
                                                 db.album_plan(job).get("sent"),
                                                 "quick").get("ok")
            except Exception:
                continue
            remote = size if ok else None
        elif job.get("output") == BACKUP:
            # A folder is redundant only when every file in it is on the share at the
            # same size -- the same test `_verify_backup` passed, asked again now.
            try:
                size = BK.tree_size(local)
                ok = bool(name) and SH.verify_remote_tree(transport, name, local,
                                                          mode="quick").get("ok")
            except Exception:
                continue
            remote = size if ok else None
        else:
            try:
                size = os.path.getsize(local)
                remote = transport.size(name) if name else None
            except OSError:
                continue
        if remote != size:
            log.info("Keeping job %d on the card: the library copy is %s, not %d bytes.",
                     job["id"], remote, size)
            continue
        _cleanup_staging(job)
        db.update_job(job["id"], local_path=None)
        freed += size
        notes.append("%s (%d MiB)" % (job.get("title") or job["id"], size // 2 ** 20))
        log.info("Purged the staged copy of %s; it is on the share at %s.",
                 job.get("title") or job["id"], name)
    return freed, notes


def _plan_transfer(needed_bytes, kind="movie"):
    """Mode selection (D11), honest about what this build can actually do.

    With follow-copy unavailable the whole title has to fit in staging, so this is
    D10's original refuse-before-starting check rather than D11's mode switch. The
    branch that is missing is the interesting one: when `supports_follow_copy` is
    True, "does not fit" stops being a refusal and becomes `stream`.

    Refusing is the last resort, not the first. Before saying no, take back the space
    that is only being held as a convenience -- see `purge_staging`.
    """
    # Direct mode writes to the share, so the card's size stops being the question.
    # This is the branch D10's refusal was always waiting for -- not D11's follow-copy,
    # but the simpler answer that the destination is already a filesystem we can write
    # to, and on this hardware it is twice as fast as the card as well.
    if use_direct(kind=kind):
        free = 0
        try:
            share, _ = db.destination(kind)
            free = P.library_status(share).get("free_bytes") or 0
        except Exception:
            pass
        if needed_bytes and free and free < needed_bytes:
            return None, ("This disc needs about %d GB and your library has %d GB "
                          "free." % (needed_bytes // 2 ** 30, free // 2 ** 30))
        return "direct", None

    free = _staging_free()
    short = (needed_bytes + WINDOW_BYTES - free) if needed_bytes else (WINDOW_BYTES - free)
    if short > 0:
        freed, notes = purge_staging(need_bytes=short)
        if freed:
            log.info("Freed %d MiB from staging to make room: %s",
                     freed // 2 ** 20, ", ".join(notes))
            free = _staging_free()
    if free < WINDOW_BYTES:
        return None, ("There's not enough room on the card to rip anything safely. "
                      "Free some space, then try again.")
    if needed_bytes and free < needed_bytes + WINDOW_BYTES:
        if SH.Transport.supports_follow_copy:
            return "stream", None
        # Two different problems reach this line, and only one of them is about the
        # card. Rips normally go straight to the library, where a disc this size is a
        # non-question -- so if we are counting card space at all, either the user
        # chose to stage or the share is away. Telling somebody to buy a bigger card
        # when their NAS is simply asleep sends them to the wrong shop.
        short = "This disc needs about %d GB and there's %d GB free on the card." % (
            needed_bytes // 2 ** 30, free // 2 ** 30)
        if (_settings() or {}).get("transfer_mode") == "direct":
            return None, (short + " Rips normally go straight to your library, which "
                          "has no such limit — reconnect the share and this disc will "
                          "fit.")
        return None, (short + " Let the queue drain, switch rips to go straight to "
                      "your library, or use a larger card.")
    return "burst", None


def use_direct(s=None, kind="movie"):
    """Should this rip be written straight to the library instead of to the card?

    Three things have to be true: the user asked for it, the share this *kind* of disc
    goes to is mounted, and it is writable *now*. The third is checked per job rather
    than trusted, because a NAS that went away leaves the mount point behind as an
    ordinary directory -- and writing 22 GiB into what is really the root filesystem is
    how the appliance fills its own card and dies.

    Per kind, because films and television can be on different machines. One of them
    being unreachable is not a reason to stage the other on the card.
    """
    s = s or _settings()
    if s.get("transfer_mode") != "direct":
        return False
    share, _ = db.destination(kind)
    return P.library_mounted(share)


def _library_root(kind="movie"):
    """Where finished files of this kind live, as a local path through the mount.

    The share row's `path` is "SHARE/subdir"; the mount is the share, so everything
    after the first segment is a directory inside it.
    """
    share, _ = db.destination(kind)
    share = share or {}
    sub = (share.get("path") or "").strip("/").partition("/")[2]
    root = P.library_mount(share)
    return os.path.join(root, sub) if sub else root


def _job_dir(job_id, direct=False, kind="movie"):
    """Where MakeMKV writes. On the card normally; on the share in direct mode.

    In direct mode this is still a scratch directory rather than the film's final
    folder: MakeMKV names the file itself, and a half-written MKV must never appear in
    somebody's library where a media server will index it. The move into place happens
    at the end and is a rename within one filesystem, so it is instant.

    **Emptied first.** Only a rip that is starting calls this, and nothing a starting
    rip finds in its own directory belongs to it. Job numbers are not unique forever --
    restoring an older config backup reuses them -- and a finished rip's copy is kept
    on the card on purpose (D6), so `job-7` can already hold another disc's files. A
    music rip then filed the stale tracks beside its own (found on a real 22-track disc:
    23 files), and a film rip takes the first .mkv in the folder, which could have been
    the other film.
    """
    if direct:
        d = os.path.join(_library_root(kind), ".riparr-incoming", "job-%d" % job_id)
    else:
        d = os.path.join(STAGING, "job-%d" % job_id)
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    return d


def _cleanup_staging(job):
    """Remove a job's scratch directory, wherever it was.

    Both candidates are tried rather than deciding from settings: `transfer_mode` can
    change between a rip starting and this running, and the one thing that must not
    happen is leaving a half-written MKV inside somebody's library.
    """
    bases = [STAGING] + [os.path.join(_library_root(k), ".riparr-incoming")
                         for k in db.KINDS]
    for base in bases:
        d = os.path.join(base, "job-%d" % job["id"])
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)


# Characters SMB and NTFS refuse outright. A film called "Mission: Impossible" is not
# an edge case, and a rip that succeeds for forty minutes and then cannot be written
# because of a colon is the worst possible place to discover that.
_ILLEGAL = re.compile(r'[<>"|?*\x00-\x1f]')
_SEPARATORS = re.compile(r'[/\\:]')


def sanitise(name):
    # Separators become spaces rather than vanishing: "Face/Off" should read as
    # "Face Off", not "FaceOff". Everything else is simply dropped.
    s = _SEPARATORS.sub(" ", name or "")
    s = _ILLEGAL.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    # Windows also refuses a name ending in a dot or a space, silently, at the server.
    return s.rstrip(". ") or "Untitled"


# What a disc family is called in a filename. Plex and Jellyfin both read several
# files in one movie folder as versions of the same film, so this is how two copies of
# Arthur Christmas coexist instead of one deleting the other.
SOURCE_TAG = {"dvd": "DVD", "bluray": "Bluray", "uhd": "UHD"}


# {Season}, {Season:00}, {Episode:000} and so on. The padding is whatever run of
# zeroes the user wrote, so a template can ask for S1 or S01 or S001 and get it.
_PAD_TOKEN = re.compile(r"\{(Season|Episode)(?::(0+))?\}")


def _render_template(template, title, year=None, source=None, season=None,
                     episode=None, episode_last=None, episode_title=None):
    """Fill a Plex/Jellyfin-convention naming template.

    Unknown placeholders are left alone rather than blanked: a template with a typo
    should produce a visibly odd name, not a file called ` ().mkv`.

    **A two-episode file expands the episode token into a range.** With `episode_last`
    set, `E{Episode:00}` renders as `E01-E02` rather than `E01`, which is the form Plex
    and Jellyfin both read as one file holding two episodes. Doing it inside the token
    rather than adding a separate `{EpisodeRange}` one is what lets the shipped template
    -- and any template a user has already written -- handle a double-length premiere
    without being changed. The cost is that a template using `{Episode:00}` with no `E`
    in front of it produces `01-E02`, which is odd-looking but still unambiguous.
    """
    values = {"Title": sanitise(title), "Year": str(year) if year else "",
              "Source": SOURCE_TAG.get(source or "", ""),
              "EpisodeTitle": sanitise(episode_title) if episode_title else ""}

    def pad(m):
        token, zeroes = m.group(1), m.group(2) or ""
        width = len(zeroes) or 1
        value = season if token == "Season" else episode
        if value is None:
            return m.group(0)          # not ours to fill; leave it visible
        out = "%0*d" % (width, int(value))
        if token == "Episode" and episode_last and int(episode_last) > int(episode):
            out += "-E%0*d" % (width, int(episode_last))
        return out

    out = _PAD_TOKEN.sub(pad, template)
    for k, v in values.items():
        out = out.replace("{%s}" % k, v)
    out = re.sub(r"\s*\(\)\s*", " ", out)           # an absent year leaves empty parens
    out = re.sub(r"\s*\[\]\s*", " ", out)           # ...and an absent source, empty brackets
    out = re.sub(r"\s+-\s+(\.[A-Za-z0-9]+)$", r"\1", out)   # "Film - .mkv"
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+(\.[A-Za-z0-9]+)$", r"\1", out)  # ...and a space before the suffix
    segments = []
    for seg in out.split("/"):
        seg = seg.strip()
        if not seg:
            continue
        # Only the leaf keeps its extension; a trailing dot on a directory is invalid.
        segments.append(seg if seg is out.split("/")[-1].strip() else seg.rstrip(". "))
    return "/".join(segments)


# Only a *bracketed* year counts, and the last one wins.
#
# Both rules are the same lesson from "Blade Runner 2049 (2017)". Taking the first
# year-shaped token gives "Blade Runner (2017) (2049)"; accepting a bare trailing
# number turns a disc labelled BLADE_RUNNER_2049 into "Blade Runner (2049)" -- a
# confident, wrong answer. Volume labels are uppercase with underscores and never
# contain brackets, so in practice a label yields no year at all and the file is named
# "Blade Runner 2049.mkv", which Plex matches and which claims nothing untrue. A year
# only appears when a human typed one into the identify prompt. R5: get it right most
# of the time, make it easy to fix, and never assert what you do not know.
_YEAR_BRACKETED = re.compile(r"[\(\[](19\d{2}|20\d{2})[\)\]]")


def _split_year(name):
    name = (name or "").strip()
    m = None
    for m in _YEAR_BRACKETED.finditer(name):
        pass                                  # keep the last
    if m is None:
        return name, None
    cleaned = (name[:m.start()] + " " + name[m.end():])
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -")
    return cleaned, m.group(1)


# ── stage 1a: is this a season disc, and which title is which episode ──

def _guide(series_id, tmdb_key):
    """The episode list to number from, and which guide it came from: ([...], "tmdb" or
    "tvmaze"). TMDB when there is a key and it answers; "" when nothing answered."""
    listed = tv.tmdb_episodes(series_id, tmdb_key) if tmdb_key else []
    if listed:
        return listed, "tmdb"
    listed = tv.episodes(series_id)
    return listed, "tvmaze" if listed else ""


def _identify_season(job, s, d, titles, remembered):
    """Read the disc as a television season. Returns (handled, job_or_None).

    `handled` False means this is not a season disc and the film path should run. True
    with a job means go and rip it; True with None means the job is parked waiting for
    a human, which is the same contract `_identify` already has with its caller.
    """
    if not s.get("tv_detect", True):
        return False, None

    # A remembered or explicit single-title choice settles it. Somebody who answered
    # the identify prompt by pointing at one title has said this disc is one thing, and
    # re-deciding that on their behalf every time would make the correction worthless.
    if job.get("chosen_title") is not None or remembered.get("title_index") is not None:
        return False, None

    resumed = _resume_partial(job)
    if resumed:
        left = [r for r in season_rows(resumed) if r.get("state") == "pending"]
        log.info("Job %d: carrying on job %d -- %d left to read", job["id"],
                 resumed["resumed_from"], len(left))
        return True, _commit_season(job, s, d, titles, resumed)

    answered = db.episode_plan(job)
    if answered.get("episodes"):
        # The user has been asked and has answered. Their plan is the answer; none of it
        # is re-derived, because re-deriving it is how a correction gets quietly undone.
        return True, _commit_season(job, s, d, titles, answered)

    found = tv.analyse(titles, s["min_title_seconds"])
    if not found:
        handled = _identify_bonus_disc(job, s, d, titles, remembered)
        if handled is not None:
            return handled
        # Not a season -- but a disc holding one welded four-hour title is worth a word,
        # because the rip will succeed and produce something the user has to cut up.
        if tv.looks_like_blob(titles, s["min_title_seconds"]):
            db.update_job(job["id"], warning=(
                "This looks like a whole season welded into one title, which some "
                "box sets are authored as. Riparr will rip it as a single file — it "
                "has nothing that can split it into episodes."))
        return False, None

    label = d.get("label") or job.get("disc_label") or ""
    disc_name = next((t.get("disc_name") for t in titles if t.get("disc_name")), "")
    season, disc_no = tv.season_from_label(label)
    named_season, named_disc = tv.season_from_label(disc_name)
    season = season if season is not None else named_season
    disc_no = disc_no if disc_no is not None else named_disc
    # A remembered season is a correction only once the disc was filed with it. The rip
    # itself records the season it proposed, before anyone has answered, so a disc that
    # was misread and then skipped remembered the misreading: a season disc sent to the
    # Season 0 safety net once came back as Season 0 every time after, over a label that
    # said Season 3. An answer always ends in a filing, which is what sets `ripped_at`.
    if remembered.get("season") is not None and (
            season is None or remembered.get("ripped_at")):
        season = remembered["season"]

    # Another disc of this box set, already filed, has settled what this show is. The
    # guide promises "correct the first disc of a season and the rest follow", and the
    # memory above is per disc, so without this every disc of a set whose label TVmaze
    # can't read asked the same question again. Set by label, never over this disc's own
    # memory. A label's season still wins, so S2D1 carries the show and not the season.
    # Looked up even when this disc has a memory: a memory can be an answer to a job
    # that was then skipped, and a filed neighbour is better evidence of where it starts.
    neighbour = db.filed_set_disc(tv.set_key, tv.set_key(label) or tv.set_key(disc_name),
                                  job.get("fingerprint"))
    sibling = None
    if not remembered.get("series_id") and not remembered.get("series_name"):
        sibling = neighbour
    if sibling and season is None:
        season = sibling.get("season")

    # The disc's own name first, when it gives one: it is what the studio wrote, where
    # the label is what fitted in 32 characters.
    series_name = ((sibling or {}).get("title") or remembered.get("series_name")
                   or tv.series_name_from_label(disc_name)
                   or tv.series_name_from_label(label) or pretty_label(label) or "")

    series, episode_list, options, numbering = None, [], [], ""
    facts, switched, wd_named = None, None, None
    if s.get("tv_metadata", True) and series_name:
        options = tv.search_series(series_name)
        known_id = remembered.get("series_id") or (sibling or {}).get("series_id")
        if known_id:
            series = (next((c for c in options if c["id"] == known_id), None)
                      or {"id": known_id, "name": series_name})
            # A name typed over the match is the folder the earlier disc went in.
            if sibling:
                series = dict(series, name=series_name)
        elif options:
            # The second witness, asked about TVmaze's own candidates: one query, and
            # None (not {}) when Wikidata could not be reached.
            if not P.MOCK or os.environ.get("RIPARR_WIKIDATA"):
                wd_named = WD.search_series(series_name)
                facts = WD.series_facts([o["id"] for o in options[:6]])
            first = options[0]
            series = tv.pick_series(options, found.get("episode_seconds"), season, facts,
                                    wd_named)
            options = [series] + [o for o in options if o is not series]
            if series is not first:
                switched = first
        if series:
            episode_list, numbering = _guide(series["id"], s.get("tmdb_api_key"))

    # A series with exactly one season needs no label to tell us which season it is.
    # Cheap, correct, and it rescues every single-season box set whose disc is labelled
    # only with a disc number.
    if season is None and episode_list:
        seasons = {e["season"] for e in episode_list if not e["special"]}
        if len(seasons) == 1:
            season = seasons.pop()
    # A label's number that the guide has no season for isn't a season: box sets call
    # their discs "Volume 3" whatever they hold. Unknown, so the plan stops and asks,
    # rather than filing nameless episodes into a season that doesn't exist.
    not_a_season = None
    guide_seasons = {e["season"] for e in episode_list or [] if not e["special"]}
    if (season is not None and guide_seasons and season not in guide_seasons
            and remembered.get("season") is None):
        not_a_season, season = season, None

    remembered_first = remembered.get("first_episode")
    first = remembered_first
    continued = False
    guessed = False
    moved_from = None
    # How many numbers this disc uses, so a disc whose *successor* is already in
    # the library can count back from it. A double-length title uses two.
    count = sum(2 if t["index"] in (found.get("doubles") or []) else 1
                for t in found["episodes"])
    filed_first, sure = db.season_start(
        (series or {}).get("id"), season,
        series_name=(series or {}).get("name") or series_name,
        disc=disc_no, count=count)
    # "Continued" means a disc of this season is already in the library, which is
    # what settles the broadcast-order question below -- not merely that the start
    # is certain. Disc 1 is certain to start at E01 and is exactly the disc that
    # must still ask it.
    continued = bool(sure) and db.next_episode(
        (series or {}).get("id"), season,
        series_name=(series or {}).get("name") or series_name) is not None
    if remembered_first is None:
        first = filed_first
        guessed = first is not None and not sure
    elif continued and neighbour and filed_first is not None \
            and filed_first != remembered_first:
        # The memory is older than the library. Discs answered with guessed starts and
        # then skipped can remember E09 for disc 3 after disc 2 was filed as E04-E07.
        # The filed disc wins, and says so.
        moved_from, first = remembered_first, filed_first
    else:
        continued = continued and filed_first == remembered_first
    if first is None:
        first = 1
    # Whether anything about this season has been settled before. The first disc is the
    # one worth stopping on: a correction made there propagates to every disc after it.
    first_of_season = not continued and remembered.get("first_episode") is None

    # Whether this show was released on disc in another order than it aired. Asked
    # only of a show TVmaze knows, and only when names are going on the files; None
    # means the question could not be put, which leaves it open (see `unsettled`).
    dvd = tv.dvd_order(series["id"]) if series and episode_list else None
    plan = tv.build_plan(found, season=season, first_episode=first, series=series,
                         episode_list=episode_list, dvd_map=tv.dvd_map_for(dvd, season),
                         fit_runtimes=numbering == "tmdb")
    plan["numbering"] = numbering
    # With metadata off, or with no internet, there is no series record -- but there is
    # still a name, read off the volume label, and it is the one every downstream step
    # uses: the folder, the filename, and the key that lets the next disc of this season
    # continue the numbering. Leaving it empty here is what put a raw volume label in
    # the library and made every disc of a box set start again at episode one.
    plan["series"] = plan.get("series") or series_name
    # Recorded so the next disc of the set can number itself from its neighbours rather
    # than from "the highest so far" -- see db.season_start.
    plan["disc"] = disc_no
    plan["warnings"] = tv.plan_warnings(plan, found, episode_list or None)
    # A key means you asked for TMDB's numbers. TVmaze's may count this show differently,
    # so filing them unseen could put every file a number away from what it really is.
    tmdb_failed = numbering == "tvmaze" and bool(s.get("tmdb_api_key"))
    if tmdb_failed:
        plan["warnings"].insert(0, (
            "TMDB couldn't be asked about this show, so these numbers are TVmaze's, which "
            "may not match your media server. Check them before these are filed."))
    if not_a_season is not None:
        plan["warnings"].insert(0, (
            "The label says %d, but the episode guide has no season %d of this show (it "
            "lists %s), so the label's number is probably a volume, not a season. Pick "
            "the season, or type what each episode is." % (
                not_a_season, not_a_season,
                ", ".join(str(n) for n in sorted(guide_seasons)))))
    if guessed:
        plan["warnings"].insert(0, (
            "This is disc %d, and the disc before it hasn't been ripped yet, so Riparr "
            "can't know where its episodes start. E%02d is a guess from the other discs "
            "— check it, or rip the earlier disc first." % (disc_no, first)))
    named = any(e["episode_title"] for e in plan["episodes"])
    # The one thing reading the disc cannot settle: TVmaze and TVDB number episodes in
    # *aired* order, and a handful of shows were released on disc in production order
    # instead -- Firefly, where the disc opens with "Serenity" and every guide numbers
    # "The Train Job" as episode one. TVmaze's DVD-release list settles it when it can
    # be asked (`dvd` is a dict, empty or not); when it can't -- no internet, or a show
    # TVmaze doesn't know -- the question stays open, and is shown once, on the first
    # disc of the season, where fixing it is one control.
    unsettled = first_of_season and named and dvd is None
    if plan.get("dvd_map"):
        top = plan["episodes"][0]
        plan["warnings"].insert(0, (
            "This show was released on disc in a different order from how it aired, so "
            "the files are named from TVmaze's DVD order: the first episode on this disc "
            "is the one TV guides call %s%s." % (
                episode_label(top),
                " (“%s”)" % top["episode_title"] if top["episode_title"] else "")))
    if unsettled:
        plan["warnings"].insert(0, (
            "These names are in broadcast order. A few shows were released on disc in "
            "a different order \u2014 if the first episode here isn't what actually "
            "plays first, change \u201cfirst episode\u201d and the whole disc "
            "renumbers."))
    # Two witnesses. TVmaze named the episodes; Wikidata, asked independently, either
    # agrees, says nothing, or says the numbering is shifted -- which no amount of
    # reading the disc can catch, and which is held for a person like any other doubt.
    witness = {"source": "wikidata", "verdict": "unavailable", "show": "unavailable"}
    doubted = False
    if series and wd_named is not None:
        ids = {i for s in wd_named for i in s.get("tvmaze") or []}
        witness["show"] = ("agree" if series["id"] in ids else
                           "unknown" if not ids else "disputed")
        if witness["show"] == "disputed":
            doubted = True
            # The dispute is only useful if its other side can be picked. TVmaze's own
            # search can't always offer it: a short label can find another show entirely.
            for tid in sorted(ids - {o["id"] for o in options})[:5]:
                options.append(tv.show(tid) or {
                    "id": tid, "year": None, "network": "", "score": 0, "runtime": 0,
                    "name": next((w["label"] for w in wd_named
                                  if tid in (w.get("tvmaze") or [])), "TVmaze %d" % tid)})
            plan["warnings"].insert(0, (
                "TVmaze and Wikidata don't agree on which show this is: searching "
                "Wikidata for \u201c%s\u201d finds %s, not TVmaze's %s. Check the show "
                "before these are filed." % (
                    series_name, ", ".join(sorted({s["label"] for s in wd_named}))[:120],
                    series.get("name"))))
    if series and episode_list and facts is not None:
        f = facts.get(series["id"])
        if f:
            witness["qid"] = f["qid"]
            titles = WD.episode_titles(f["qid"], season)
            if titles is not None:
                check = tv.cross_check(plan["episodes"], episode_list, titles)
                witness.update(check)
                # Under TMDB numbering a shift is expected: guides split specials and
                # two-parters differently, and TMDB was chosen as the one that counts.
                if check["verdict"] == "shifted" and numbering != "tmdb":
                    doubted = True
                    plan["warnings"].insert(0, (
                        "TVmaze and Wikidata number this season differently -- Wikidata's "
                        "names sit %d episode%s %s -- usually a special counted as an "
                        "episode by one of them. Check the numbering before these are "
                        "filed." % (
                            abs(check["offset"]), "" if abs(check["offset"]) == 1 else "s",
                            "later" if check["offset"] > 0 else "earlier")))
        else:
            witness["verdict"] = "unknown"
        if switched is not None:
            plan["warnings"].insert(0, (
                "TVmaze's first match was %s%s, but the episode length%s point%s to %s%s."
                % (switched.get("name"), " (%s)" % switched["year"]
                   if switched.get("year") else "",
                   " and Wikidata's season count" if facts else "", "" if facts else "s",
                   series.get("name"), " (%s)" % series["year"]
                   if series.get("year") else "")))
    elif series and episode_list:
        witness["verdict"] = "unavailable"
        log.info("Job %d: Wikidata unreachable; naming from TVmaze alone.", job["id"])
    plan["witness"] = witness
    plan["series_options"] = options
    # You have already answered for this set, and the numbers follow on from a filed disc.
    # Nothing is left to ask -- unless this disc has its own doubt about what a title is.
    # A neighbour that had to be renumbered by hand says the set isn't in guide order,
    # so counting on from it is a guess: hold this disc too.
    carried = (bool(neighbour) and continued and not found.get("unsure_doubles")
               and not found.get("odd_in_play_all")
                   and not found.get("repeats")
               and not _renumbered_by_hand(neighbour))
    if moved_from is not None:
        plan["warnings"].insert(0, (
            "Riparr remembered E%02d as this disc's first episode, but %s is filed and "
            "ends right before E%02d, so the numbering carries on from there."
            % (moved_from, neighbour["disc_label"], first)))
    if carried:
        plan["warnings"].insert(0, (
            "Show and numbering carried on from %s, which you already filed. The order "
            "within this disc is still the disc's own, so check it if something looks off."
            % neighbour["disc_label"]))
    # Offered, unticked. Most people want the episodes and nothing else; the ones who
    # want the featurettes want them filed where Plex and Jellyfin will show them.
    plan["extras"] = [{"title_index": t["index"], "seconds": t["seconds"],
                       "bytes": t.get("bytes") or 0, "extra": True, "include": False,
                       "name": ("Season %d Extra %d" % (season, n) if season is not None
                                else "Extra %d" % n), "state": "pending"}
                      for n, t in enumerate(found["extras"], 1)]
    odd = set(found.get("odd_in_play_all") or [])
    specials = tv.specials_for(found, episode_list)
    for x in plan["extras"]:
        # Part of the play-all, so part of the season: ticked, so it isn't lost.
        if s.get("tv_extras") == "all" or x["title_index"] in odd:
            x["include"] = True
        sp = specials.get(x["title_index"])
        if sp:
            # Filed at the guide's special number, not in Featurettes. It stays an extra
            # row so that renumbering the season, and the next disc's carry-over, never
            # count it among the season's own episodes.
            x["special"] = {"season": 0, "episode": int(sp["number"])}
            x["name"] = sp.get("name") or x["name"]
    for row in plan["episodes"]:
        row["state"] = "pending"
        row["include"] = True

    # When to stop and show this. "unsure" -- the shipped answer -- asks only when the
    # order came from something weaker than the disc's own play-all segment map, which
    # is the line between a fact and a good guess.
    #
    # A missing season number overrides all of that and always asks, including under
    # "auto". It is not a preference being ignored: there is no answer to proceed with.
    # Ripping anyway would write `Season {Season:00}` into the library as a literal
    # folder name, and the setting says how much to trust Riparr's judgement, not
    # whether to accept an obviously broken one.
    #
    # "unsure" also stops on the *first* disc of a season, even when the order is read
    # straight off the disc. High confidence there means confidence in the *sequence*,
    # which is a different claim from confidence in the *numbering*: the sequence comes
    # from the disc and the numbers come from an episode guide, and on a show released
    # in production order those two are correct individually and wrong together. That
    # cannot be detected, only shown -- so it is shown once per season, on the disc
    # where one control fixes every disc after it. Which is what the guide has been
    # promising about season discs since before any of this was built.
    behaviour = s.get("on_season_disc", "unsure")
    choice = _kind_choice(job, s, "tv")
    if choice == "ignore":
        return True, _leave_alone(job, "tv")
    if choice == "show":
        behaviour = "ask"
    elif behaviour == "ask":
        # The old "always show me" now lives in auto_tv (db.init carries it across);
        # anything still saying it here means only "when unsure".
        behaviour = "unsure"
    # A guessed starting number always asks, like a missing season does: under "auto"
    # it would file a third of a season under the wrong numbers, with confidence.
    # TV on DVD is held for a person too, every disc. A DVD has no segment map, so the
    # order comes from weaker evidence, and no real DVD season has been through this
    # planner: the Blu-ray path needed a fix on nearly every real disc before it could
    # be trusted, and the DVD path has only met discs built from the same assumptions as
    # the code. Holding costs no drive time -- the disc is ripped and ejected first.
    on_dvd = disc_family(d) == "dvd"
    ask = (season is None
           or guessed
           or behaviour == "ask"
           or (behaviour == "unsure" and tmdb_failed)
           or (behaviour == "unsure" and not carried
               and (found["confidence"] != "high" or unsettled or doubted or on_dvd)))

    db.update_job(job["id"], kind="tv", titles=titles, episode_plan=plan,
                  season=season, series_id=(series or {}).get("id"),
                  title=(series or {}).get("name") or series_name or None,
                  disc_label=label or None, disc_family=disc_family(d),
                  disc_bytes=int(d.get("size_bytes") or 0),
                  bytes_total=sum(e["bytes"] for e in plan["episodes"]))

    # Only "always show me" stops before the rip. Every other question is about what the
    # files are *called*, and none of that needs the disc: it is read now, ejected, and
    # the naming waits for an answer -- or, for a disc that arrived before its
    # predecessor, for that disc (`_settle_held`). A box set fed in overnight, or over
    # a VPN from somebody else's sofa, must never sit behind a question.
    if ask and behaviour != "ask":
        n = len(plan["episodes"])
        plan["hold"] = {
            "reason": ("season" if season is None else "guessed" if guessed
                       else "numbering" if tmdb_failed
                       else "witness" if doubted else "dvd" if on_dvd else "order"),
            "question": (
                "Ripped and ejected, but nothing on the disc says which season this "
                "is. Set it and Riparr files the %d episode%s." % (n, "" if n == 1 else "s")
                if season is None else
                "Ripped and ejected. Riparr is waiting for disc %d to be ripped to know "
                "where these episodes start — or check the numbering and it files them "
                "now." % (disc_no - 1) if guessed else
                "Ripped and ejected. TMDB couldn't be reached for the numbering — check "
                "it and Riparr files them." if tmdb_failed else
                "Ripped and ejected. TVmaze and Wikidata disagree about this disc — "
                "check it and Riparr files it." if doubted else
                "Ripped and ejected. Seasons on DVD are always checked by a person: a "
                "DVD doesn't record its episode order the way a Blu-ray does. Check the "
                "order and Riparr files them." if on_dvd else
                "Ripped and ejected. Check the episode order and Riparr files them."),
        }
        db.update_job(job["id"], episode_plan=plan)
        log.info("Job %d: ripping first, naming later (%s)", job["id"],
                 plan["hold"]["reason"])
        return True, _commit_season(job, s, d, titles, plan)

    if ask:
        n = len(plan["episodes"])
        if season is None:
            question = ("This looks like a season disc — %d episode%s — but nothing "
                        "says which season. Set it and check the order."
                        % (n, "" if n == 1 else "s"))
        else:
            question = ("This looks like season %d, with %d episode%s. Check the order "
                        "before Riparr rips it." % (season, n, "" if n == 1 else "s"))
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you")
        log.info("Job %d needs a human: %s", job["id"], question)
        notify.send("needs_you", title=plan.get("series") or label or "A disc",
                    body=question)
        return True, None

    return True, _commit_season(job, s, d, titles, plan)


def _answer_as_film(job, title_index, name):
    """File a disc held as a season plan as a film instead: one title, by this name.

    Not ripped yet, the job goes back to the rip worker with that title chosen, which
    is what sends a disc down the film path. Ripped and held, the title's file is
    already on the card or in the share's incoming folder, so it goes to the sender as
    a film and the other titles are let go with the job folder.
    """
    plan = db.episode_plan(job)
    option = plan.get("film_option") or {}
    index = title_index if title_index is not None else option.get("title_index")
    if index is None:
        return False, "Pick the title that is the film."
    index = int(index)
    name = (name or "").strip() or option.get("name") or job.get("disc_label") or ""
    if not name:
        return False, "Give the film a name."
    title_name, year = _split_year(name)
    if job.get("fingerprint"):
        db.record_disc(job["fingerprint"], kind="movie", title=name, title_index=index)
    common = dict(kind="movie", title=title_name, year=year, chosen_title=index,
                  output=MKV, episode_plan=None, season=None, series_id=None,
                  question=None, confirmed=1, warning=None)
    if not (plan.get("hold") and job.get("local_path")):
        db.update_job(job["id"], state="queued", phase="Waiting to start", **common)
        _wake.set()
        return True, "Thanks — ripping it as a film."
    row = next((r for r in season_rows(plan) + (plan.get("extras") or [])
                if int(r.get("title_index", -1)) == index), None)
    path = (row or {}).get("path")
    if not path or not os.path.exists(path):
        return False, ("That title wasn't ripped, so it can't be filed now. Skip the "
                       "disc, press Forget on it, and put it back in.")
    db.update_job(job["id"], state="transferring", phase="Waiting to send to your library",
                  local_path=path, bytes_total=os.path.getsize(path), bytes_sent=0,
                  stage_pct=0, **common)
    log.info("Job %d: filed as a film by request, title %d", job["id"], index)
    _send_wake.set()
    return True, "Thanks — filing it as a film."


def _renumbered_by_hand(job_row):
    """Whether a filed season disc has an episode numbered off its disc position."""
    try:
        plan = json.loads(job_row.get("episode_plan") or "{}")
    except (TypeError, ValueError):
        return False
    if plan.get("dvd_map"):
        return False                      # a DVD order is the guide's, not a correction
    return any(r.get("include", True) and r.get("position") is not None
               and int(r.get("episode") or 0) != int(r["position"])
               for r in plan.get("episodes") or [])


def _film_option(rows, label):
    """What "file it as a film" would file: the longest title, under the label's name."""
    if not rows:
        return None
    longest = max(rows, key=lambda t: t["seconds"])
    return {"title_index": longest["index"],
            "name": pretty_label(label) or label or "Unknown"}


def _identify_bonus_disc(job, s, d, titles, remembered):
    """File a box set's bonus disc under its show as specials. None if it isn't one.

    Asked only of a disc `tv.analyse` turned down, and it needs a filed disc of the same
    set: without that, an uneven title list is just what a film with extras looks like.
    Always held for a person, because a disc with one episode on it can land here too.
    An answer already given for this disc stands, so a re-rip replaces its own files.
    """
    label = d.get("label") or job.get("disc_label") or ""
    disc_name = next((t.get("disc_name") for t in titles if t.get("disc_name")), "")
    sibling = db.filed_set_disc(tv.set_key, tv.set_key(label) or tv.set_key(disc_name),
                                job.get("fingerprint"))
    if not sibling:
        return None
    handled = _identify_finale_disc(job, s, d, titles, remembered, sibling, label,
                                    disc_name)
    if handled is not None:
        return handled
    found = tv.bonus_disc(titles, s["min_title_seconds"])
    # The safety net. A disc of a set already filed as TV, which nothing above could
    # read, used to take the film path: its longest title went to Movies and the rest
    # were dropped, unasked. A bonus disc and a finale disc both did. Now it is
    # held with every title, and the person picks episodes, specials or a film.
    unsure = not found
    if unsure:
        found = tv.bonus_disc(titles, s["min_title_seconds"], allow_long=True)
    if not found:
        return None
    choice = _kind_choice(job, s, "tv")
    if choice == "ignore":
        return True, _leave_alone(job, "tv")

    series_id = remembered.get("series_id") or sibling.get("series_id")
    series_name = remembered.get("series_name") or sibling["title"]
    target = remembered["season"] if remembered.get("season") is not None else 0
    try:
        filed = json.loads(sibling.get("episode_plan") or "{}") or {}
    except (TypeError, ValueError):
        filed = {}
    series = {"id": series_id, "name": series_name, "year": filed.get("series_year")}
    listed = (_guide(series_id, s.get("tmdb_api_key"))[0]
              if series_id and s.get("tv_metadata", True) else [])
    first = remembered.get("first_episode")
    if first is None:
        first = db.next_episode(series_id, target, series_name=series_name) or 1
        # A guide's numbered specials keep their numbers, or a media server would show
        # that special's name and artwork on this disc's featurette.
        if target == 0:
            first = max([first] + [e["number"] + 1 for e in listed if e["season"] == 0])

    season, disc_no = tv.season_from_label(label)
    if season is None and disc_no is None:
        season, disc_no = tv.season_from_label(disc_name)
    where = " ".join(p for p in (
        "S%d" % season if season is not None else "",
        "Disc %d" % disc_no if disc_no is not None else "") if p) or "Bonus"
    plan = tv.build_plan(found, season=target, first_episode=first, series=series,
                         episode_list=listed if target else None)
    plan.update(bonus=target == 0, disc=disc_no, numbering="", series_options=[series],
                witness={"source": "wikidata", "verdict": "unavailable",
                         "show": "unavailable"})
    for n, row in enumerate(plan["episodes"], 1):
        row.update(state="pending", include=True)
        if target == 0:
            row["episode_title"] = "%s Feature %02d" % (where, n)
    n = len(plan["episodes"])
    plan["film_option"] = _film_option(found["episodes"], label)
    plan["warnings"] = [
        "This disc isn't laid out like a season, and %s from the same set is already "
        "filed, so its %d title%s are treated as specials. If this is really an episode, "
        "change the season and first episode; if it's a film, file it as a film. Neither "
        "the order nor these names come from a guide, so rename anything you recognise."
        % (sibling["disc_label"], n, "" if n == 1 else "s")]
    if unsure:
        longest = max(found["episodes"], key=lambda t: t["seconds"])
        plan["warnings"].insert(0, (
            "Riparr couldn't tell what this disc is. Its longest title runs %d minutes, "
            "which could be a film or a long episode the guide doesn't match, so it "
            "hasn't been filed as anything yet." % round(longest["seconds"] / 60.0)))

    db.update_job(job["id"], kind="tv", titles=titles, episode_plan=plan, season=target,
                  series_id=series_id, title=series_name, disc_label=label or None,
                  disc_family=disc_family(d), disc_bytes=int(d.get("size_bytes") or 0),
                  bytes_total=sum(e["bytes"] for e in plan["episodes"]))
    if choice == "show":
        question = ("This looks like a bonus disc for %s, with %d title%s. Check it before "
                    "Riparr rips it." % (series_name, n, "" if n == 1 else "s"))
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you")
        notify.send("needs_you", title=series_name, body=question)
        return True, None
    plan["hold"] = {"reason": "unsure" if unsure else "bonus", "question": (
        "Ripped and ejected. Riparr couldn't tell whether this is episodes, specials or "
        "a film. Choose, and Riparr files it." if unsure else
        "Ripped and ejected. This looks like a bonus disc, so these are filed as the "
        "show's specials once you've checked them.")}
    db.update_job(job["id"], episode_plan=plan)
    log.info("Job %d: bonus disc of the %s set, %d titles", job["id"],
             sibling["disc_label"], n)
    return True, _commit_season(job, s, d, titles, plan)


def _identify_finale_disc(job, s, d, titles, remembered, sibling, label, disc_name):
    """File a season's last disc -- one long episode and its extras -- under its show.
    None if it isn't one.

    A series finale and fourteen featurettes on one disc: one episode is too few
    for `tv.analyse` and too long for `tv.bonus_disc`, so it went to Movies. It needs a
    filed disc of the same set and season, and the guide's next episode has to run as
    long as the long title. Held for a person, because this rests on a runtime match.
    """
    season, _disc_no = tv.season_from_label(label)
    if season is None:
        season, _disc_no = tv.season_from_label(disc_name)
    if season in (None, 0) or season != sibling.get("season"):
        return None
    series_id = remembered.get("series_id") or sibling.get("series_id")
    series_name = remembered.get("series_name") or sibling["title"]
    if not series_id or not s.get("tv_metadata", True):
        return None
    listed, numbering = _guide(series_id, s.get("tmdb_api_key"))
    first = (remembered.get("first_episode")
             if remembered.get("season") == season else None)
    if first is None:
        first = db.next_episode(series_id, season, series_name=series_name)
    found = tv.finale_disc(titles, listed, season, first, s["min_title_seconds"])
    if not found:
        return None
    choice = _kind_choice(job, s, "tv")
    if choice == "ignore":
        return True, _leave_alone(job, "tv")

    try:
        filed = json.loads(sibling.get("episode_plan") or "{}") or {}
    except (TypeError, ValueError):
        filed = {}
    series = {"id": series_id, "name": series_name, "year": filed.get("series_year")}
    plan = tv.build_plan(found, season=season, first_episode=first, series=series,
                         episode_list=listed, fit_runtimes=numbering == "tmdb")
    plan.update(disc=_disc_no, numbering=numbering, series_options=[series],
                witness={"source": "wikidata", "verdict": "unavailable",
                         "show": "unavailable"})
    for row in plan["episodes"]:
        row.update(state="pending", include=True)
    plan["extras"] = [{"title_index": t["index"], "seconds": t["seconds"],
                       "bytes": t.get("bytes") or 0, "extra": True,
                       "include": s.get("tv_extras") == "all",
                       "name": "Season %d Extra %d" % (season, n), "state": "pending"}
                      for n, t in enumerate(found["extras"], 1)]
    row = plan["episodes"][0]
    plan["film_option"] = _film_option(found["episodes"], label)
    plan["warnings"] = [
        "This disc has one long title and %d extra%s. %s ends right before E%02d, and "
        "the episode guide's E%02d runs about as long, so the long title is filed as "
        "that episode. The extras are offered unticked."
        % (len(plan["extras"]), "" if len(plan["extras"]) == 1 else "s",
           sibling["disc_label"], first, first)]

    db.update_job(job["id"], kind="tv", titles=titles, episode_plan=plan, season=season,
                  series_id=series_id, title=series_name, disc_label=label or None,
                  disc_family=disc_family(d), disc_bytes=int(d.get("size_bytes") or 0),
                  bytes_total=sum(e["bytes"] for e in plan["episodes"]))
    name = row.get("episode_title") or "episode %d" % first
    if choice == "show":
        question = ("This looks like the last disc of %s season %d: %s and %d extras. "
                    "Check it before Riparr rips it."
                    % (series_name, season, name, len(plan["extras"])))
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you")
        notify.send("needs_you", title=series_name, body=question)
        return True, None
    plan["hold"] = {"reason": "finale", "question": (
        "Ripped and ejected. This disc's one long title looks like %s, so it's filed as "
        "E%02d once you've checked it." % (name, first))}
    db.update_job(job["id"], episode_plan=plan)
    log.info("Job %d: last disc of the %s set, %s as E%02d", job["id"],
             sibling["disc_label"], name, first)
    return True, _commit_season(job, s, d, titles, plan)


def _commit_season(job, s, d, titles, plan):
    """Settle a season plan onto the job and hand it to the rip stage."""
    rows = season_rows(plan)
    if not rows:
        raise RipFailed("Nothing on this disc was ticked, so there is nothing to rip.")

    warning = uhd_warning(d, P.libredrive_status(d, block=True))
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
    db.stage_end(job["id"])
    db.update_job(job["id"], kind="tv", titles=titles, episode_plan=plan,
                  season=plan.get("season"), series_id=plan.get("series_id"),
                  title=plan.get("series") or job.get("title"),
                  warning=warning, disc_family=disc_family(d),
                  disc_bytes=int(d.get("size_bytes") or 0),
                  bytes_total=sum(e.get("bytes") or 0 for e in rows),
                  disc_label=d.get("label") or job.get("disc_label"))
    job = db.get_job(job["id"])
    job["_device"] = d.get("device")
    job["_plan"] = plan
    job["_year"] = plan.get("series_year")
    return job


# ── stage 1: work out what this disc is ──

def _reading_phase(family):
    """What to say while the disc is scanned, for the disc actually in the drive.

    This said "a few minutes on an encrypted DVD" for every disc, so a Blu-ray scan --
    66 seconds on the reference box -- announced itself as a DVD. The DVD figure is the
    slow one because CSS is cracked in software on four A53 cores; a Blu-ray's keys come
    from the key database and the scan is mostly reading playlists.
    """
    if family == "dvd":
        return "Reading the disc \u2014 a few minutes on an encrypted DVD"
    if family in ("bluray", "uhd"):
        return "Reading the disc \u2014 about a minute"
    return "Reading the disc"


# ── what Auto Rip does with each kind of disc ──

KIND_WORDS = {"movie": "films", "tv": "TV seasons", "music": "music CDs",
              "data": "data discs"}


def _kind_choice(job, s, kind):
    """"rip", "show" or "ignore" for this kind of disc -- the per-kind Auto Rip row.

    "Leave it alone" is a statement about what Auto Rip should pick up. Somebody who
    pressed Rip has asked for this disc in particular, so for them it is "rip"; and a
    question already answered is not asked again.
    """
    choice = s.get("auto_%s" % kind) or "rip"
    if choice not in ("rip", "show", "ignore"):
        choice = "rip"
    if choice == "ignore" and job.get("manual"):
        return "rip"
    if choice == "show" and job.get("confirmed"):
        return "rip"
    return choice


def _leave_alone(job, kind):
    """Eject a disc whose kind Auto Rip is set to ignore, and say so in History."""
    msg = ("Left alone: Auto Rip is set to ignore %s. Press Rip to rip this one anyway."
           % KIND_WORDS.get(kind, "this kind of disc"))
    db.stage_end(job["id"])
    db.update_job(job["id"], state="cancelled", phase=None, kind=kind,
                  finished_at=int(time.time()), error=msg)
    log.info("Job %d: %s", job["id"], msg)
    P.eject()
    return None


def _identify(job, s):
    db.update_job(job["id"], state="identifying",
                  phase=_reading_phase(job.get("disc_family")),
                  started_at=job.get("started_at") or int(time.time()))
    db.stage_enter(job["id"], "identify")
    drives = P.optical_drives()
    d = next((x for x in drives if x.get("present")), None)
    if not d:
        raise RipFailed("The disc was removed before Riparr could read it.")

    if job.get("output") in (MU.MUSIC, MU.FILES):
        return _identify_music(job, s, d)

    # Full-disc backup takes the whole disc, so there is no title to choose and no
    # season to work out -- and no reason to spend minutes scanning for them. All it
    # needs is a name. If the disc cannot be backed up right now (a DVD on a box whose
    # DVD tools have not installed yet), it is ripped as a film instead and the user is
    # told: on an auto-ripping box a refused disc is one somebody has to come back for.
    fallback = None
    if s.get("rip_mode") == BACKUP or job.get("output") == BACKUP:
        ok, why = BK.can_backup(disc_family(d))
        if ok:
            return _identify_backup(job, s, d)
        if job.get("beside"):
            # There is an MKV of this disc already; another is not a fallback.
            raise RipFailed("The whole disc couldn't be backed up, because %s." % why)
        fallback = ("Rips are set to full-disc backup, but %s, so this disc was ripped "
                    "as a film file instead." % why)
        log.warning("Job %d: %s", job["id"], fallback)
        db.update_job(job["id"], warning=fallback, output=MKV)

    # Report the scan as it goes. Nine minutes of "Reading the disc" with a sweeping
    # bar is honest but it is not company: makemkvcon knows how far through it is, and
    # the user should too.
    def identify_progress(frac, msg=None):
        fields = {}
        if frac is not None:
            fields["stage_pct"] = round(frac, 4)
        if msg:
            fields["phase"] = msg
        if fields:
            db.update_job(job["id"], **fields)

    titles = read_titles(d.get("device"), d, on_progress=identify_progress)
    if not titles:
        guard_no_titles(d.get("device"))
    if not titles and s.get("music_enabled", True):
        # Nothing MakeMKV can read -- but a burned DVD of MP3s is still a disc of music,
        # and somebody who put it in wants it in their library, not an error.
        if MU.ready(data=True)[0] and MU.data_audio_files(MU.source(d.get("device"))):
            db.update_job(job["id"], output=MU.FILES, kind="music")
            job = db.get_job(job["id"])
            return _identify_music(job, s, d)
    if not titles:
        # Not a film, not a season, not music: a game disc, a disc of files. Saved
        # whole as an ISO image rather than refused.
        return _identify_data(job, s, d)

    remembered = db.get_disc(job.get("fingerprint") or "") or {}
    chosen_index = job.get("chosen_title")
    if chosen_index is None:
        chosen_index = remembered.get("title_index")

    # Television is decided before the film path runs, because the two answers are
    # different shapes: a film disc resolves to one title and a season disc resolves to
    # a list of them. Once `_identify_season` has taken the disc, nothing below here
    # applies to it -- `choose_title` in particular would pick the play-all.
    handled, season_job = _identify_season(job, s, d, titles, remembered)
    if handled:
        return season_job

    if chosen_index is not None:
        chosen = next((t for t in titles if t["index"] == int(chosen_index)), None)
    else:
        chosen = choose_title(titles, s["min_title_seconds"], s.get("rip_mode", "main"),
                              prefer_3d=s.get("title_3d") == "3d")
    if not chosen:
        raise RipFailed("Nothing on this disc is longer than %d seconds, so there is "
                        "nothing worth ripping." % s["min_title_seconds"])

    disc_name = next((t.get("disc_name") for t in titles if t.get("disc_name")), "")
    name = (job.get("title") or remembered.get("title")
            or _film_name(disc_name, d.get("label")))

    # Two separate questions, and they were one setting until a 3D Blu-ray walked into
    # it. "What do I call this" is answered by the volume label; "which title is the
    # film" is answered by the runtimes. A disc can need either, both or neither, and
    # conflating them meant that answering the naming question with "use the label"
    # also silently answered the title question -- with longest-wins, which on a 3D
    # disc is the wrong cut.
    choice = _kind_choice(job, s, "movie")
    if choice == "ignore":
        return _leave_alone(job, "movie")
    ask_name = not name
    ask_title = (chosen_index is None
                 and looks_obfuscated(titles, s["min_title_seconds"])
                 and s.get("on_ambiguous_title", "auto") == "ask")
    show = choice == "show"

    if ask_name:
        behaviour = s.get("on_unknown_disc", "label")
        if behaviour == "skip":
            db.stage_end(job["id"])
            db.update_job(job["id"], state="cancelled", finished_at=int(time.time()),
                          error="Couldn't identify the disc, and the setting is to skip.")
            P.eject()
            return None
        # "label" with no label to use is not an answer, so it falls through and asks.
        if behaviour == "label" and (d.get("label") or disc_name):
            name = _film_name(disc_name, d.get("label")) or d.get("label") or disc_name
            ask_name = False

    if ask_name or ask_title or show:
        question = (_identify_question(ask_name, titles, s["min_title_seconds"])
                    if ask_name or ask_title else
                    "Here's what Riparr found. Check the name and the title, then rip it.")
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you",
                      titles=titles, title=name or None,
                      chosen_title=chosen["index"],
                      disc_label=d.get("label") or job.get("disc_label"))
        log.info("Job %d needs a human: %s", job["id"], question)
        notify.send("needs_you", title=name or d.get("label") or "A disc",
                    body=question)
        return None

    title_name, year = _split_year(name)
    # The UHD hedge is recorded, not acted on: MakeMKV is the only thing that can say
    # for certain whether this drive will decode the disc, and it answers in a minute.
    warning = uhd_warning(d, P.libredrive_status(d, block=True))
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
    warning = " ".join(w for w in (fallback, warning) if w) or None
    extras = (film_extras(titles, chosen, s["min_title_seconds"])
              if s.get("movie_extras") == "all" else [])
    db.stage_end(job["id"])
    db.update_job(job["id"], title=title_name, chosen_title=chosen["index"], output=MKV,
                  year=year, extras=extras,
                  titles=titles, bytes_total=chosen.get("bytes") or 0,
                  warning=warning, disc_family=disc_family(d),
                  # The whole disc, not the title. `bytes_total` is the film; this is
                  # what the drive says is in the tray, and it is half of how the disc
                  # gets recognised next time without a three-minute scan.
                  disc_bytes=int(d.get("size_bytes") or 0),
                  disc_label=d.get("label") or job.get("disc_label"))
    job = db.get_job(job["id"])
    job["_title"] = chosen
    job["_year"] = year
    job["_device"] = d.get("device")
    return job


# ── data discs: anything that is not a film, a season or music ──
#
# A Windows XP game, a disc of photos, a driver CD. MakeMKV finds no titles on it and
# there is no music on it, and before this existed that was an error -- "couldn't read
# any titles" -- on a disc that reads perfectly well. It is saved as one ISO image:
# every sector, in order, which is the one form that keeps everything (the boot sector
# an installer needs, the volume name a game checks for, the file layout) and which
# every OS can open, burn or hand to an emulator. Copying the files out would lose the
# first two and needs root to mount the disc.

ISO = "iso"
SECTOR = 2048


def _disc_image_size(d):
    """Bytes in the disc's data area, from the device itself where possible."""
    if not P.MOCK:
        try:
            fd = os.open(d.get("device") or "/dev/sr0", os.O_RDONLY)
            try:
                size = os.lseek(fd, 0, os.SEEK_END)
            finally:
                os.close(fd)
            if size:
                return size
        except OSError as e:
            log.info("Couldn't size %s directly (%s); using the drive's figure.",
                     d.get("device"), e)
    return int(d.get("size_bytes") or 0)


def _identify_data(job, s, d):
    choice = _kind_choice(job, s, "data")
    if choice == "ignore":
        return _leave_alone(job, "data")
    label = d.get("label") or job.get("disc_label") or ""
    remembered = db.get_disc(job.get("fingerprint") or "") or {}
    name = (job.get("title") or remembered.get("title") or pretty_label(label) or label
            or "Data disc %s" % time.strftime("%Y-%m-%d"))
    size = _disc_image_size(d)
    if not size:
        raise RipFailed("Riparr couldn't tell how much is on this disc, so it can't be "
                        "saved. If it's dirty or scratched, clean it and try again.")
    fields = dict(kind="data", output=ISO, title=name, bytes_total=size,
                  disc_family=disc_family(d) or d.get("media_kind"),
                  disc_bytes=size, disc_label=label or None, titles=[])
    if choice == "show":
        question = ("This isn't a film, a TV season or music, so Riparr will save the "
                    "whole disc as an ISO image named “%s.iso”. Change the name "
                    "if you like, then save it." % sanitise(name))
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you", **fields)
        notify.send("needs_you", title=name, body=question)
        return None
    db.stage_end(job["id"])
    db.update_job(job["id"], **fields)
    log.info("Job %d is a data disc: %s, %d MiB, saved as an ISO image.", job["id"],
             name, size // 2 ** 20)
    job = db.get_job(job["id"])
    job["_device"] = d.get("device")
    return job


def _rip_data(job, s, cancel_ev):
    """Read the whole disc into one .iso. Returns its path.

    Sectors that will not read are retried, then filled with zeros and counted -- an
    old game disc with a scratch near the end is still worth keeping, and the count is
    reported so nobody mistakes a damaged image for a perfect one.
    """
    kind = "data"
    direct = use_direct(s, kind)
    out_dir = _job_dir(job["id"], direct=direct, kind=kind)
    path = os.path.join(out_dir, "%s.iso" % sanitise(job.get("title") or "disc"))
    size = int(job.get("bytes_total") or 0)
    if job.get("fingerprint"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind=kind, size_bytes=size,
                       disc_family=job.get("disc_family"))
    db.update_job(job["id"], state="ripping", phase="Copying the disc",
                  bytes_ripped=0, stage_pct=0)
    db.stage_start(job["id"], "save")
    started, bad = time.time(), [0]

    def report(done):
        frac = done / float(size) if size else 0
        elapsed = time.time() - started
        db.update_job(job["id"], bytes_ripped=done, stage_pct=round(frac, 4),
                      eta_seconds=int(elapsed / frac - elapsed) if frac > 0.02 else None)

    if P.MOCK:
        size = min(size, 16 * 2 ** 20)
        with open(path, "wb") as f:
            for i in range(16):
                if cancel_ev.is_set():
                    raise Cancelled()
                f.write(bytes([i]) * (size // 16))
                report(f.tell())
    else:
        chunk = 512 * SECTOR
        last = 0
        with open(job.get("_device") or "/dev/sr0", "rb", buffering=0) as src, \
                open(path, "wb") as dst:
            pos = 0
            while pos < size:
                if cancel_ev.is_set():
                    raise Cancelled()
                want = min(chunk, size - pos)
                buf = _read_at(src, pos, want)
                if buf is None or len(buf) < want:
                    buf = _read_sectors(src, pos, want, bad)
                dst.write(buf)
                pos += len(buf)
                if time.time() - last > 1:
                    report(pos)
                    last = time.time()
            report(pos)
    db.stage_end(job["id"])
    total = os.path.getsize(path)
    if bad[0] and bad[0] * SECTOR >= total:
        raise RipFailed("None of this disc could be read. If it's dirty or scratched, "
                        "clean it and try again.")
    warning = None
    if bad[0]:
        warning = ("%d sector%s couldn't be read and %s filled with zeros, so the image "
                   "may not work completely." % (bad[0], "" if bad[0] == 1 else "s",
                                                 "was" if bad[0] == 1 else "were"))
        log.warning("Job %d: %s", job["id"], warning)
    db.update_job(job["id"], local_path=path, bytes_ripped=total, bytes_total=total,
                  warning=warning, eta_seconds=None)
    log.info("Job %d: disc saved as %s (%d MiB)", job["id"], path, total // 2 ** 20)
    return path


def _read_at(src, pos, n):
    try:
        src.seek(pos)
        return src.read(n)
    except OSError:
        return None


def _read_sectors(src, pos, n, bad):
    """Read a span one sector at a time, twice each, zero-filling what will not read."""
    out = bytearray()
    for off in range(pos, pos + n, SECTOR):
        want = min(SECTOR, pos + n - off)
        got = None
        for _ in range(2):
            got = _read_at(src, off, want)
            if got and len(got) == want:
                break
        if not got or len(got) != want:
            bad[0] += 1
            got = b"\0" * want
        out += got
    return bytes(out)


# ── stage 2: get it off the disc ──

PRGV = re.compile(r"^PRGV:(\d+),(\d+),(\d+)")
PRGC = re.compile(r'^PRGC:\d+,\d+,"(.*)"')
MSG = re.compile(r'^MSG:(\d+),\d+,\d+,"(.*?)"')


def _output_size(out_dir):
    """How big the MKV being written is right now, or 0 before it exists.

    MakeMKV names the file from the title, so this takes whatever .mkv turned up
    rather than assuming a name.
    """
    try:
        return max((os.path.getsize(os.path.join(out_dir, f))
                    for f in os.listdir(out_dir) if f.endswith(".mkv")), default=0)
    except OSError:
        return 0


def _rip(job, s, cancel_ev):
    kind = job.get("kind") or "movie"
    direct = use_direct(s, kind)
    out_dir = _job_dir(job["id"], direct=direct, kind=kind)
    title = job["_title"]
    # Remember the disc now that we know what it is. record_disc used to happen only in
    # _finish(), after verification -- so a disc that ripped, uploaded and landed in the
    # library but failed the read-back left no trace anywhere, and the Discs page stayed
    # empty after a rip the user watched happen. `ripped_at` is still set only by
    # _finish(), so duplicate refusal continues to mean "verified", not "attempted".
    if job.get("fingerprint"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind=kind,
                       size_bytes=job.get("disc_bytes") or 0,
                       disc_family=job.get("disc_family"),
                       title_index=job.get("chosen_title"))
    db.update_job(job["id"], state="ripping",
                  phase="Reading the disc",
                  local_path=None, bytes_ripped=0, stage_pct=0)
    # Two stages wearing one state. MakeMKV analyses and decrypts for minutes before it
    # opens the output file, and that silent stretch is the one users read as a hang --
    # so it is timed separately, and the split point is the moment a byte lands.
    db.stage_start(job["id"], "decrypt")

    if P.MOCK:
        path = _mock_rip(job, out_dir, cancel_ev)
        _rip_film_extras(job, s, out_dir, cancel_ev)
        return path

    total = job.get("bytes_total") or title.get("bytes") or 0

    def progress(done, eta, phase):
        db.update_job(job["id"], bytes_ripped=done, eta_seconds=eta,
                      stage_pct=round((done / total) if total else 0, 4),
                      phase=phase)

    path = _run_makemkv(job, s, title["index"], out_dir, cancel_ev, total,
                        on_progress=progress,
                        on_first_byte=lambda: db.stage_start(job["id"], "save"))
    db.stage_end(job["id"])
    db.update_job(job["id"], local_path=path, bytes_ripped=os.path.getsize(path),
                  bytes_total=os.path.getsize(path), eta_seconds=None)
    _rip_film_extras(job, s, out_dir, cancel_ev)
    return path


def film_extras_of(job):
    raw = job.get("extras")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    return raw if isinstance(raw, list) else []


def _rip_film_extras(job, s, out_dir, cancel_ev):
    """Read a film's chosen extras into `<job dir>/extras/tNN`, after the film.

    After, not before: the film is what the disc is for, and a run of featurettes that
    fails or is cancelled must not cost it. An extra that won't read is left out and
    logged -- it is never a reason to fail a film that ripped.
    """
    extras = film_extras_of(job)
    if not extras:
        return
    for n, x in enumerate(extras, 1):
        if cancel_ev.is_set():
            raise Cancelled()
        where = "Extra %d of %d" % (n, len(extras))
        _cool_down(job, s, cancel_ev, where)
        db.update_job(job["id"], phase=where)
        x_dir = os.path.join(out_dir, "extras", "t%02d" % int(x["index"]))
        os.makedirs(x_dir, exist_ok=True)
        try:
            if P.MOCK:
                x["path"] = _mock_rip_episode(job, x_dir, cancel_ev,
                                              {"title_index": x["index"], "extra": True,
                                               "name": x["name"]},
                                              lambda *a: None, lambda: None)
            else:
                x["path"] = _run_makemkv(job, s, x["index"], x_dir, cancel_ev,
                                         x.get("bytes") or 0,
                                         on_progress=lambda done, eta, phase, _w=where:
                                         db.update_job(job["id"], phase=_w))
            x["state"] = "ripped"
        except RipFailed as e:
            x["state"], x["error"] = "failed", str(e)
            log.warning("Job %d: extra %s left out: %s", job["id"], x["name"], e)
    db.update_job(job["id"], extras=extras)
    job["extras"] = extras


def _file_film_extras(job, s, transport, name, kind="movie"):
    """Put a film's ripped extras in `<film folder>/Featurettes/`. Never fails the film.

    Only when the film has a folder of its own. With a template that files every film
    loose in one folder, a Featurettes folder beside them would be everybody's, and Plex
    would hang one film's extras on all of them.
    """
    # From the database, not `job`: the worker's copy was taken before the extras were
    # read, and in direct mode it is that copy that arrives here. Card mode worked only
    # because the sender reloads the job -- direct mode filed no extras at all.
    all_x = film_extras_of(db.get_job(job["id"]) or job)
    extras = [x for x in all_x
              if x.get("state") == "ripped" and x.get("path") and os.path.exists(x["path"])]
    if not extras:
        return
    _, folder = db.destination(kind)
    film_dir = os.path.dirname(name)
    if not film_dir or film_dir == folder:
        log.warning("Job %d: extras not filed -- this naming template puts films in "
                    "one shared folder, so there's no film folder to put them in.",
                    job["id"])
        return
    root = _library_root(kind)
    for x in extras:
        rel = _free_extra_name(transport, "%s/%s/%s.mkv" % (
            film_dir, EXTRAS_FOLDER, sanitise(x.get("name") or "Extra")))
        try:
            if use_direct(s, kind) and x["path"].startswith(root):
                dest = os.path.join(root, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                os.replace(x["path"], dest)
            else:
                r = transport.put(x["path"], rel)
                if not r.get("ok"):
                    raise OSError(r.get("error"))
            x["state"], x["remote_name"] = "done", rel
        except OSError as e:
            x["state"], x["error"] = "failed", str(e)
            log.warning("Job %d: couldn't file extra %s: %s", job["id"], x["name"], e)
        for y in all_x:
            if y["index"] == x["index"]:
                y.update(x)
    db.update_job(job["id"], extras=all_x)
    log.info("Job %d: %d extra%s filed beside the film", job["id"], len(extras),
             "" if len(extras) == 1 else "s")


def scan_minlength():
    """The shortest title MakeMKV is told to list, in the scan and in the rip alike.

    The same for both, because it decides the *numbering*: MakeMKV numbers the titles
    that pass, so a rip that filtered at 600 seconds after a scan that filtered at 120
    asked for title 1 and got a different title 1. On a real Blu-ray that was a 21-minute
    featurette instead of the film. Riparr does its own filtering on the setting; this
    only has to be low enough not to hide anything the setting allows.
    """
    return min(DEFAULT_MIN_TITLE, int(_settings().get("min_title_seconds")
                                      or DEFAULT_MIN_TITLE))


def _apply_tracks(job, s, title_index):
    """Tell MakeMKV which of this title's tracks to keep. Never fails a rip: the worst
    a problem here may do is keep too much."""
    from . import makemkv as MK
    try:
        title = next((t for t in _titles_cache["titles"] or []
                      if int(t["index"]) == int(title_index)), None)
        rules, said = TR.selection((title or {}).get("tracks"), s)
        MK.set_selection(rules)
        if rules or said:
            log.info("Job %d: tracks for title %s: %s", job["id"], title_index,
                     "; ".join(x for x in (rules, said) if x))
    except Exception:
        log.exception("Job %d: couldn't set which tracks to keep; keeping all of them",
                      job["id"])
        try:
            MK.set_selection("")
        except Exception:
            pass


def _run_makemkv(job, s, title_index, out_dir, cancel_ev, total_bytes,
                 on_progress=None, on_first_byte=None):
    """One `makemkvcon` run for one title. Returns the .mkv it wrote.

    Extracted from `_rip` when television arrived and one job started producing more
    than one file. Everything about driving the process is identical for a film and for
    an episode -- what differs is only how the numbers are reported, which is why the
    two progress callbacks are the whole of the interface.
    """
    binary = shutil.which("makemkvcon") or "/usr/local/bin/makemkvcon"
    cmd = [binary, "-r", "--progress=-same",
           "--minlength=%d" % scan_minlength(),
           "mkv", _disc_arg(job.get("_device")), str(title_index), out_dir]
    _apply_tracks(job, s, title_index)
    log.info("Job %d: %s", job["id"], " ".join(cmd))

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    last_msg = ""
    failure = []                    # (where, text) from the first MSG that means it failed
    first_byte_at = None
    try:
        for line in proc.stdout:
            if cancel_ev.is_set():
                proc.terminate()
                raise Cancelled()
            line = line.strip()
            m = PRGV.match(line)
            if m:
                # Progress comes from the file that is actually growing, not from
                # MakeMKV's operation counter. Neither PRGV field can drive one
                # continuous bar: field 1 restarts on every sub-operation (title sets,
                # contents, decrypt, save) and field 2 restarts once, when the save
                # begins. Both read past 90% while the process had written literally
                # zero bytes and staging was empty -- a bar that is smooth and wrong.
                #
                # The output file's size against the title's expected size is what a
                # person means by "how far along is it". PRGV still drives this branch
                # because it is MakeMKV's heartbeat; it just no longer supplies the
                # number. Before the file exists this reports 0, which the interface
                # already renders as an indeterminate sweep.
                done = _output_size(out_dir)
                if done and not first_byte_at:
                    first_byte_at = time.time()
                    if on_first_byte:
                        on_first_byte()
                # `total_bytes` is MakeMKV's estimate, so the finished file can
                # overshoot it. Hold just short of full until the process has actually
                # exited: a bar that sits at 100% while work continues is the same lie
                # as one that sits at zero while work happens.
                if total_bytes and done > total_bytes:
                    done = int(total_bytes * 0.99)
                # Rate is measured from the first byte on disk, so the minutes of
                # decryption before the save do not drag the estimate down.
                eta = None
                frac = (done / total_bytes) if total_bytes else 0
                if first_byte_at and frac > 0.01:
                    writing = time.time() - first_byte_at
                    if writing > 5:
                        eta = int(writing / frac - writing)
                if on_progress:
                    on_progress(done, eta, last_msg or "Reading the disc")
                continue
            m = PRGC.match(line)
            if m:
                last_msg = m.group(1)
                continue
            # MSG lines are MakeMKV's running commentary -- "Automatic SDF downloading
            # is disabled or failed", "Title #22 has length of 33 seconds which is less
            # than minimum". Accurate, addressed to somebody debugging MakeMKV, and
            # alarming on an appliance: the word "failed" during a healthy rip is how
            # you get someone pulling the cable. PRGC (the operation name) is what the
            # phase line shows; MSG stays in the log where it is useful.
            m = MSG.match(line)
            if m:
                log.info("Job %d: %s", job["id"], m.group(2))
                why = _makemkv_failure(m.group(2))
                if why and not failure:
                    failure.append(why)
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
    rc = proc.wait()

    produced = sorted(f for f in os.listdir(out_dir) if f.lower().endswith(".mkv"))
    if rc != 0 or not produced or failure:
        # A failed save leaves the part it wrote. Gone now, so a retry into the same
        # folder cannot pick up 800 MB of a broken file as its answer.
        for f in produced:
            try:
                os.remove(os.path.join(out_dir, f))
            except OSError:
                pass
        where, text = failure[0] if failure else ("read", None)
        err = RipFailed(text or "MakeMKV couldn't read this disc. If it's dirty or "
                                "scratched, clean it and try again.")
        err.where = where
        raise err
    return os.path.join(out_dir, produced[0])


def _makemkv_failure(msg):
    """(where, what to tell a person) for a MakeMKV message that means the save failed.

    The phase label -- "Saving to MKV file" -- is what used to be reported, which says
    what MakeMKV was doing and nothing about what went wrong. The MSG lines say: found
    on a real rip, a NAS that stalled mid-episode printed "Error 'Internal error -
    Operation result is incorrect (178)' occurred while writing data to '...'". A
    write failure is the destination's fault and worth retrying elsewhere; a read
    failure is the disc's.
    """
    low = msg.lower()
    if "while writing data" in low or "no space left" in low:
        return ("write", "Couldn't write to %s: it stopped accepting data partway "
                         "through." % ("your library" if P.LIBRARY_MOUNT in msg
                                       else "the card"))
    if ("read error" in low or "scsi error" in low or "while reading" in low
            or "medium error" in low):
        return ("read", "The drive couldn't read part of the disc. If it's dirty or "
                        "scratched, clean it and put it back in.")
    return None


def season_rows(plan):
    """Everything a season job writes: the ticked episodes, then any ticked extras.

    Extras live in their own list on the plan rather than as rows among the episodes,
    because every piece of numbering -- renumbering after an untick, where the next
    disc starts, what a gap in the set looks like -- reads the episodes and must not
    have to step around rows that have no episode number.
    """
    return ([e for e in plan.get("episodes") or [] if e.get("include", True)]
            + [x for x in plan.get("extras") or [] if x.get("include")])


def _row_dir(row):
    if row.get("extra"):
        return "extra-t%02d" % int(row["title_index"])
    return "ep-%02d" % int(row["episode"])


# Plex and Jellyfin both read this folder name inside a show's folder as its extras.
EXTRAS_FOLDER = "Featurettes"


def episode_label(row):
    """`S01E03`, or `S01E03-E04` for a two-episode file. For progress lines and logs."""
    if row.get("extra") and row.get("special"):
        return "S%02dE%02d" % (int(row["special"]["season"]), int(row["special"]["episode"]))
    if row.get("extra"):
        return row.get("name") or "an extra"
    season = row.get("season")
    head = "S%02dE%02d" % (int(season), int(row["episode"])) if season is not None \
        else "E%02d" % int(row["episode"])
    if row.get("episode_last") and int(row["episode_last"]) > int(row["episode"]):
        head += "-E%02d" % int(row["episode_last"])
    return head


def _rip_season(job, s, cancel_ev):
    """Read every ticked episode off the disc, one `makemkvcon` run each.

    One run per episode rather than one run for the whole disc, which MakeMKV would
    also do. The disc is re-opened each time and that costs a few seconds per episode,
    and it buys three things worth more than the seconds: a cancel that takes effect
    within one episode instead of at the end of the disc, a progress bar that can say
    which episode it is on, and -- the one that matters -- a failure that loses one
    episode instead of the whole season. A scratch that kills episode four still leaves
    one, two, three, five and six in the library.

    Each episode writes into its own directory so `_output_size` has exactly one file to
    look at, and so a retry can tell what is already done from what is not.
    """
    plan = job["_plan"]
    rows = season_rows(plan)
    kind = "tv"
    direct = use_direct(s, kind)
    base = _job_dir(job["id"], direct=direct, kind=kind)

    if job.get("fingerprint"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind="tv",
                       size_bytes=job.get("disc_bytes") or 0,
                       disc_family=job.get("disc_family"),
                       series_id=plan.get("series_id"), season=plan.get("season"),
                       series_name=plan.get("series"),
                       first_episode=next((db.row_span(r)[0] for r in rows
                                           if not r.get("extra")), None))

    db.update_job(job["id"], state="ripping", phase="Reading the disc",
                  local_path=base, bytes_ripped=0, stage_pct=0)
    db.stage_start(job["id"], "decrypt")

    total = sum(e.get("bytes") or 0 for e in rows) or 1
    done_before = [0]
    saved = [False]

    for n, row in enumerate(rows, 1):
        if cancel_ev.is_set():
            raise Cancelled()
        if row.get("state") == "done" or (row.get("state") == "ripped"
                                          and row.get("path")
                                          and os.path.exists(row["path"])):
            # Filed already, or read by an earlier attempt at this disc and waiting.
            done_before[0] += row.get("bytes") or 0
            continue
        out_dir = os.path.join(base, _row_dir(row))
        os.makedirs(out_dir, exist_ok=True)
        # Counted within their own kind: "Episode 1 of 15" on a 13-episode disc reads
        # as two episodes that aren't on it.
        same = [r for r in rows if bool(r.get("extra")) == bool(row.get("extra"))]
        where = "%s %d of %d — %s" % ("Extra" if row.get("extra") else "Episode",
                                      same.index(row) + 1, len(same), episode_label(row))

        def progress(done, eta, phase, _where=where):
            overall = done_before[0] + done
            db.update_job(job["id"], bytes_ripped=overall, eta_seconds=eta,
                          stage_pct=round(overall / float(total), 4), phase=_where)

        def first_byte():
            if not saved[0]:
                saved[0] = True
                db.stage_start(job["id"], "save")

        _cool_down(job, s, cancel_ev, where)
        db.update_job(job["id"], phase=where)
        path, err = None, None
        for attempt in range(3):
            if cancel_ev.is_set():
                raise Cancelled()
            try:
                if P.MOCK:
                    path = _mock_rip_episode(job, out_dir, cancel_ev, row, progress,
                                             first_byte)
                else:
                    path = _run_makemkv(job, s, row["title_index"], out_dir, cancel_ev,
                                        row.get("bytes") or 0, on_progress=progress,
                                        on_first_byte=first_byte)
                break
            except Cancelled:
                raise
            except RipFailed as e:
                err = e
                log.warning("Job %d: %s failed (attempt %d): %s", job["id"],
                            episode_label(row), attempt + 1, e)
                # A share that stalled once may stall again. Write the retry to the
                # card when there is room, and let the sender upload it like any card
                # rip -- `_transfer_season` handles a season that is part each.
                if (getattr(e, "where", "") == "write" and out_dir.startswith(base)
                        and direct and _card_has_room(row.get("bytes") or 0)):
                    out_dir = os.path.join(STAGING, "job-%d" % job["id"], _row_dir(row))
                    os.makedirs(out_dir, exist_ok=True)
                    log.info("Job %d: retrying %s onto the card", job["id"],
                             episode_label(row))
                db.update_job(job["id"], phase="%s — trying again" % where)
        if path is None:
            # One bad episode is one missing episode, not a lost season. The rest are
            # read and filed; the job ends saying which are missing, and putting the
            # disc back in reads only those (`_resume_partial`).
            row["state"] = "failed"
            row["error"] = str(err)
            row.pop("path", None)
            db.update_job(job["id"], episode_plan=plan)
            continue
        row["state"] = "ripped"
        row.pop("error", None)
        row["path"] = path
        row["bytes"] = os.path.getsize(path)
        done_before[0] += row["bytes"]
        db.update_job(job["id"], episode_plan=plan, bytes_ripped=done_before[0])
        log.info("Job %d: %s read (%s)", job["id"], episode_label(row), path)

    db.stage_end(job["id"])
    db.update_job(job["id"], episode_plan=plan, eta_seconds=None,
                  bytes_ripped=done_before[0],
                  bytes_total=sum(e.get("bytes") or 0 for e in rows))
    if all(r.get("state") == "failed" for r in rows):
        raise RipFailed(rows[0].get("error") or "Nothing on this disc could be read.")
    return base


COOL_HOT, COOL_RESUME, COOL_MAX_WAIT = 85.0, 78.0, 600


def _cool_down(job, s, cancel_ev, where):
    """Before reading the next title, let a hot box cool off.

    The third part of "Keep the box cool" (packaging/thermal.sh has the other two). On
    the Orange Pi Zero 2W a rip holds the board near 90 C with nothing throttling it,
    and when ripping stopped it fell from 88 to 79 C in about ninety seconds -- so a
    pause in the gap between two episodes, only when it is actually hot, keeps it out
    of the range where its Wi-Fi chip failed twice in a night. Capped, so a box in a hot
    room still finishes; cancellable like everything else.
    """
    if not s.get("cool_running", True):
        return
    t = P.board_temp()
    if t is None or t < COOL_HOT:
        return
    started = time.time()
    log.info("Job %d: %.0f C before %s; pausing to cool down.", job["id"], t, where)
    while t is not None and t > COOL_RESUME and time.time() - started < COOL_MAX_WAIT:
        if cancel_ev.is_set():
            raise Cancelled()
        db.update_job(job["id"], phase="%s \u2014 letting the box cool down (%d \u00b0C)"
                      % (where, round(t)), eta_seconds=None)
        time.sleep(0.05 if P.MOCK else 5)
        t = P.board_temp()
    log.info("Job %d: cooled to %s C in %d s; carrying on.", job["id"],
             "?" if t is None else "%.0f" % t, time.time() - started)
    db.update_job(job["id"], phase=where)


def _card_has_room(need):
    try:
        return shutil.disk_usage(STAGING).free > int(need * 1.1) + 2 * 2 ** 30
    except OSError:
        return False


def _mock_rip(job, out_dir, cancel_ev):
    """A rip that takes a believable amount of time and produces a real file.

    Small (32 MiB) but genuinely written, hashed and transferred, so every stage
    downstream of here is exercised for real off-hardware rather than stubbed.
    """
    path = os.path.join(out_dir, "title_t00.mkv")
    # `_rip` already opened "decrypt". Stand in for MakeMKV's silent analysis pass so
    # the stage breakdown off-hardware has the same shape it has on the box.
    _mock_pause(1.5)
    db.stage_start(job["id"], "save")
    total = 32 * 2 ** 20
    chunk = total // 40
    written = 0
    started = time.time()
    with open(path, "wb") as f:
        while written < total:
            if cancel_ev.is_set():
                raise Cancelled()
            n = min(chunk, total - written)
            f.write(b"\0" * n)
            f.flush()
            written += n
            elapsed = time.time() - started
            frac = written / total
            db.update_job(job["id"], bytes_ripped=written, bytes_total=total,
                          stage_pct=round(frac, 4),
                          phase="Reading title %d" % job["_title"]["index"],
                          eta_seconds=int(elapsed / frac - elapsed) if frac > 0.05 else None)
            _mock_pause(0.25)
    db.stage_end(job["id"])
    db.update_job(job["id"], local_path=path, bytes_ripped=total, bytes_total=total,
                  eta_seconds=None)
    return path


# The mock rips sleep so that the interface can be watched behaving like a real rip --
# progress that climbs, an ETA that settles. A test does not want that: the pipeline
# suite rips seven seasons and the pacing was most of two minutes of it.
MOCK_FAST = bool(os.environ.get("RIPARR_MOCK_FAST"))


def _mock_pause(seconds):
    if not MOCK_FAST:
        time.sleep(seconds)


def _mock_rip_episode(job, out_dir, cancel_ev, row, progress, first_byte):
    """One mock episode. Smaller and quicker than the film mock -- there are six."""
    path = os.path.join(out_dir, "title_t%02d.mkv" % int(row["title_index"]))
    _mock_pause(0.4)
    first_byte()
    total = 8 * 2 ** 20
    chunk = total // 12
    written = 0
    started = time.time()
    with open(path, "wb") as f:
        while written < total:
            if cancel_ev.is_set():
                raise Cancelled()
            n = min(chunk, total - written)
            f.write(b"\0" * n)
            f.flush()
            written += n
            elapsed = time.time() - started
            frac = written / total
            progress(written, int(elapsed / frac - elapsed) if frac > 0.1 else None,
                     "Reading %s" % episode_label(row))
            _mock_pause(0.12)
    return path


# ── stage 3: get it onto the share ──

# Which template and which default folder each kind uses. The share and the folder
# come from db.destination(); this is only the naming half.
_TEMPLATES = {
    "movie": ("movie_template", "{Title} ({Year})/{Title} ({Year}).mkv"),
    "data":  ("data_template", "{Title}.iso"),
    "tv":    ("tv_template",
              "{Title} ({Year})/Season {Season:00}/"
              "{Title} - S{Season:00}E{Episode:00} - {EpisodeTitle}.mkv"),
}


def _transfer(job, s, local_path, cancel_ev):
    kind = job.get("kind") or "movie"
    share, folder = db.destination(kind)
    if not share:
        raise RipFailed("There's no library share configured, so the rip has nowhere "
                        "to go. It's still on the card.")

    title = job.get("title") or job.get("disc_label") or "Unknown"
    year = job.get("_year")
    key, fallback = _TEMPLATES.get(kind) or _TEMPLATES["movie"]
    rel = _render_template(s.get(key) or fallback,
                           title, year, source=job.get("disc_family"))
    name = "%s/%s" % (folder, rel) if folder else rel

    transport = SH.Transport(share)

    # Direct mode: the film is already on the share -- MakeMKV wrote it there. What is
    # left is a rename inside one filesystem, which is instant, instead of pushing 22
    # gigabytes back over a network they are already on. `_library_root(kind)` has to
    # be the same root `_job_dir` wrote into, or this silently falls through to a full
    # re-upload of a file that is already where it needs to be.
    if use_direct(s, kind) and local_path.startswith(_library_root(kind)):
        # Extras first: placing the film tidies the job folder they are sitting in.
        _file_film_extras(job, s, transport, name, kind)
        return _place_directly(job, s, local_path, name, transport, kind)


    name, warning = _avoid_clobbering(transport, name, job, s)
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
        db.update_job(job["id"], warning=warning)

    total = os.path.getsize(local_path)
    db.stage_start(job["id"], "upload")
    db.update_job(job["id"], state="transferring", phase="Sending to your library",
                  dest_path=transport.describe(name), remote_name=name,
                  bytes_sent=0, bytes_total=total)

    started = time.time()

    def progress(sent, of):
        elapsed = time.time() - started
        frac = (sent / of) if of else 0
        # Put the phase back. A share that went away sets "Waiting for your library to
        # come back", and nothing cleared it once bytes started moving again -- so the
        # box sat there claiming to be waiting while the bar climbed past 10%.
        db.update_job(job["id"], bytes_sent=sent, phase="Sending to your library",
                      stage_pct=round(frac, 4),
                      eta_seconds=int(elapsed / frac - elapsed) if frac > 0.02 else None)

    # D11's backpressure, in the form this build can honour: the rip is already safe on
    # the card, so a sleeping NAS is a wait, never a failure. The disc is not held --
    # it has already been read -- so the user can carry on feeding the machine.
    waited = 0
    while not transport.reachable():
        if cancel_ev.is_set():
            raise Cancelled()
        if waited == 0:
            log.info("Job %d: the share is unreachable; waiting.", job["id"])
            notify.send("share_lost", title=title,
                        body="Your library share isn't answering. The rip is safe on "
                             "the card and will finish on its own when the share is back.")
            db.update_job(job["id"], phase="Waiting for your library to come back")
        if waited > 6 * 3600:
            raise RipFailed("Your library share hasn't answered in six hours. The rip "
                            "is safe on the card — fix the share and retry this job.")
        time.sleep(min(60, 5 + waited // 10))
        waited += 30

    r = transport.put(local_path, name, progress=progress, cancel=cancel_ev)
    if cancel_ev.is_set():
        raise Cancelled()
    if not r.get("ok"):
        raise RipFailed("Couldn't write to your library: %s" % r.get("error"))
    _file_film_extras(job, s, transport, name, kind)
    db.stage_end(job["id"])
    db.update_job(job["id"], bytes_sent=total, eta_seconds=None)
    # The third value is where the file is *now*. In direct mode the transfer moves it,
    # and everything downstream -- verification especially -- was still being handed
    # the path it used to be at. That is how a finished 23 GiB rip failed with
    # "No such file or directory" pointing at its own staging directory.
    return transport, name, local_path


def _avoid_clobbering(transport, name, job, s):
    """Never overwrite somebody else's copy of the film. Returns (name, warning).

    The destination is built from the *title*, so the DVD and the Blu-ray of the same
    film render to exactly the same path -- and an SMB write to an existing path simply
    replaces it. Ripping one after the other silently destroyed the first, with nothing
    anywhere saying so. That is the worst class of bug this project can have: it looks
    like success.

    Overwriting is right in one case and one only: the same disc, ripped again, which
    is what Re-rip is for. Anything else gets a source tag on the end -- Plex and
    Jellyfin both read several files in one movie folder as versions of the same film,
    so the two copies sit side by side and the user picks.
    """
    try:
        if transport.size(name) is None:
            return name, None                      # nothing there; nothing to protect
    except Exception:
        return name, None                          # cannot ask: proceed as before

    prior = db.job_for_remote_name(name)
    mine = job.get("fingerprint") or ""
    if prior and (prior.get("fingerprint") or "") == mine and mine:
        return name, None                          # the same disc, ripped again

    tag = SOURCE_TAG.get(job.get("disc_family") or "")
    if not tag:
        # An unknown family cannot be tagged usefully, and a numbered suffix is a
        # filename nobody can read. Say what is happening and let it replace: the user
        # started this rip deliberately, and the alternative is a file called "(2)".
        return name, ("There was already a file at %s. It has been replaced."
                      % transport.describe(name))

    stem, dot, ext = name.rpartition(".")
    tagged = "%s - %s%s%s" % (stem, tag, dot, ext) if dot else "%s - %s" % (name, tag)
    if tagged == name:
        return name, None
    prior_what = (prior.get("title") if prior else None) or "another copy"
    return tagged, ("Your library already has %s at this name, from a different disc. "
                    "This one has been saved as \u201c%s\u201d instead, so both are kept."
                    % (prior_what, os.path.basename(tagged)))


def _place_directly(job, s, local_path, name, transport, kind="movie"):
    """Move a rip that is already on the share into its final folder.

    The whole transfer stage collapses to a rename, so this reports the truth about
    that -- an upload that takes no time is not a bug and the interface should not
    claim six minutes of work that did not happen.
    """
    total = os.path.getsize(local_path)
    db.stage_start(job["id"], "upload")
    db.update_job(job["id"], state="transferring",
                  phase="Filing it in your library", bytes_sent=0, bytes_total=total)

    name, warning = _avoid_clobbering(transport, name, job, s)
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
        db.update_job(job["id"], warning=warning)

    # `name` is relative to the *configured library path*, which is
    # "SHARE/subdirectory" -- and the mount is only the share. Joining it to the mount
    # root drops the subdirectory and files the film one level too high: a 23 GiB
    # Blu-ray landed in //host/OTHER/Movies instead of //host/OTHER/RiparrDumps/Movies,
    # next to the user's own folders. `_library_root()` is the same path `_job_dir`
    # writes into, which is why the two must agree.
    dest = os.path.join(_library_root(kind), name)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        os.replace(local_path, dest)
    except OSError as e:
        # Different filesystems, or a share that went away mid-rename. Copying is the
        # honest fallback and is still cheaper than a re-rip.
        log.warning("Job %d: could not rename into place (%s); copying instead.",
                    job["id"], e)
        try:
            shutil.move(local_path, dest)
        except OSError as e2:
            raise RipFailed("The rip finished but couldn't be filed in your library: %s"
                            % e2)

    db.stage_end(job["id"])
    db.update_job(job["id"], bytes_sent=total, eta_seconds=None,
                  local_path=dest, remote_name=name,
                  dest_path=transport.describe(name))
    _cleanup_staging(job)               # the empty .riparr-incoming/job-N
    log.info("Job %d written straight to the library: %s", job["id"], dest)
    return transport, name, dest


def _episode_name(job, s, plan, row):
    """The share-relative path one episode lands at.

    An extra goes in the show's folder under `Featurettes`, which is where Plex and
    Jellyfin both look. The show's folder is whatever the TV template makes of it, read
    off a rendered episode path rather than assumed, so a custom template moves the
    extras with the episodes.
    """
    if row.get("extra") and row.get("special"):
        sp = row["special"]
        return _episode_name(job, s, plan, dict(
            season=int(sp["season"]), episode=int(sp["episode"]),
            episode_last=int(sp["episode"]), episode_title=row.get("name") or "",
            extra=False))
    if row.get("extra"):
        probe = dict(season=plan.get("season") if plan.get("season") is not None else 1,
                     episode=1, episode_last=1, episode_title="", extra=False)
        show = _episode_name(job, s, plan, probe)
        _share, folder = db.destination("tv")
        rel = show[len(folder) + 1:] if folder and show.startswith(folder + "/") else show
        parts = rel.split("/")
        series_dir = parts[0] if len(parts) > 1 else ""
        leaf = "%s.mkv" % sanitise((row.get("name") or "Extra").strip() or "Extra")
        rel = "/".join(p for p in (series_dir, EXTRAS_FOLDER, leaf) if p)
        return "%s/%s" % (folder, rel) if folder else rel
    _share, folder = db.destination("tv")
    title = plan.get("series") or job.get("title") or job.get("disc_label") or "Unknown"
    rel = _render_template(
        s.get("tv_template") or _TEMPLATES["tv"][1], title,
        plan.get("series_year"), source=job.get("disc_family"),
        season=row.get("season"), episode=row.get("episode"),
        episode_last=row.get("episode_last"), episode_title=row.get("episode_title"))
    # Season zero is where both Plex and Jellyfin file a special, but the folder they
    # show it under is a matter of taste and Jellyfin's own documentation uses
    # "Specials". The template has already rendered "Season 00"; swap that one segment
    # rather than making the user maintain a second template for the case.
    want = (s.get("tv_specials_folder") or "Season 00").strip()
    if row.get("season") == 0 and want and want != "Season 00":
        rel = rel.replace("/Season 00/", "/%s/" % sanitise(want))
    return "%s/%s" % (folder, rel) if folder else rel


def _transfer_season(job, s, base, cancel_ev):
    """Put every ripped episode into the library, one at a time.

    Each episode is transferred and verified on its own and its row is marked done
    before the next one starts. That is what makes a season resumable: a share that
    disappears after episode three leaves three episodes in the library, three files on
    the card, and a plan that says exactly which is which -- so a retry sends the
    remaining three and does not re-send the ones already there.
    """
    plan = job["_plan"]
    rows = season_rows(plan)
    share, _folder = db.destination("tv")
    if not share:
        raise RipFailed("There's no library share configured, so the rip has nowhere "
                        "to go. It's still on the card.")
    transport = SH.Transport(share)
    direct = use_direct(s, "tv")
    root = _library_root("tv")

    pending = [r for r in rows if r.get("state") not in ("done", "failed")]
    for n, row in enumerate(pending, 1):
        if cancel_ev.is_set():
            raise Cancelled()
        local = row.get("path")
        if not local or not os.path.exists(local):
            raise RipFailed("%s went missing from the card before it could be sent."
                            % episode_label(row))
        name = _episode_name(job, s, plan, row)
        if row.get("extra"):
            name = _free_extra_name(transport, name)
        where = "Sending %s — %d of %d" % (episode_label(row), n, len(pending))

        db.stage_start(job["id"], "upload")
        db.update_job(job["id"], state="transferring", phase=where,
                      bytes_sent=0, bytes_total=os.path.getsize(local),
                      dest_path=transport.describe(name), remote_name=name)

        if direct and local.startswith(root):
            # Already on the share -- MakeMKV wrote it there. A rename inside one
            # filesystem, not a re-upload. `_place_directly` is not reused here because
            # it tidies the whole job directory afterwards, which on a season disc
            # would delete the episodes still waiting to be sent.
            dest = os.path.join(root, name)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                os.replace(local, dest)
            except OSError:
                shutil.move(local, dest)
            row["path"] = dest
            local = dest
            log.info("Job %d: %s filed directly (%s)", job["id"],
                     episode_label(row), dest)
        else:
            name, warning = _avoid_clobbering(transport, name, job, s)
            if warning:
                log.warning("Job %d: %s", job["id"], warning)
            total = os.path.getsize(local)
            started = time.time()

            def progress(sent, of, _where=where, _started=started):
                frac = (sent / of) if of else 0
                db.update_job(job["id"], bytes_sent=sent, phase=_where,
                              stage_pct=round(frac, 4),
                              eta_seconds=int((time.time() - _started) / frac
                                              - (time.time() - _started))
                              if frac > 0.02 else None)

            waited = 0
            while not transport.reachable():
                if cancel_ev.is_set():
                    raise Cancelled()
                if waited == 0:
                    log.info("Job %d: the share is unreachable; waiting.", job["id"])
                    db.update_job(job["id"],
                                  phase="Waiting for your library to come back")
                if waited > 6 * 3600:
                    raise RipFailed("Your library share hasn't answered in six hours. "
                                    "The episodes are safe on the card — fix the share "
                                    "and retry this job.")
                time.sleep(min(60, 5 + waited // 10))
                waited += 30

            r = transport.put(local, name, progress=progress, cancel=cancel_ev)
            if cancel_ev.is_set():
                raise Cancelled()
            if not r.get("ok"):
                raise RipFailed("Couldn't write %s to your library: %s"
                                % (episode_label(row), r.get("error")))
            db.update_job(job["id"], bytes_sent=total)
        db.stage_end(job["id"])

        _verify(job, s, transport, name, local)

        row["state"] = "done"
        row["remote_name"] = name
        row["dest"] = transport.describe(name)
        db.update_job(job["id"], episode_plan=plan)
        log.info("Job %d: %s is in the library (%s)", job["id"],
                 episode_label(row), name)

    if direct:
        # Every episode has been renamed out of .riparr-incoming/job-N, which leaves
        # its empty ep-NN folders sitting in the library share. The card copy is a
        # different place and is kept or not by keep_local_copy, as for a film.
        shutil.rmtree(os.path.join(root, ".riparr-incoming", "job-%d" % job["id"]),
                      ignore_errors=True)
    return transport, _season_folder(job, s, plan, rows), base


def _free_extra_name(transport, name):
    """`name`, or `name (2)`, `(3)`... -- whichever is not taken.

    Every season of a show shares one Featurettes folder, and extras are named by hand
    or by number, so season 3's "Extra 2" is season 2's path too. An episode path that
    exists is that episode ripped again and is replaced; an extra's is somebody else's
    featurette, and a direct-mode rename would have replaced it without a word.
    """
    stem, ext = os.path.splitext(name)
    candidate, n = name, 1
    while True:
        try:
            if transport.size(candidate) is None:
                return candidate
        except Exception:
            return candidate                 # cannot ask: proceed as before
        n += 1
        candidate = "%s (%d)%s" % (stem, n, ext)


def _season_folder(job, s, plan, rows):
    """The folder the season landed in, for History and the finished notification.

    A season job has no single destination file, and reporting the last episode's path
    as though it were the job's answer reads as though only one thing was written.
    """
    rows = [r for r in rows if not r.get("extra")] or rows
    if not rows:
        return ""
    name = rows[0].get("remote_name") or _episode_name(job, s, plan, rows[0])
    return os.path.dirname(name) or name


# ── stage 4: prove it arrived ──

def _verify(job, s, transport, name, local_path):
    # Old boolean setting, honoured so an upgrade does not silently change behaviour.
    mode = s.get("verify_mode") or ("deep" if s.get("verify_after_transfer", True)
                                    else "off")
    if mode == "off":
        db.update_job(job["id"], verified_mode="off")
        return

    # Direct mode has only one copy of the film, so "read it back and compare" has
    # nothing to compare against -- deep verification would hash the file against
    # itself and report a triumphant success it did not earn. The size check still
    # means something, because smbclient asks the server independently of the mount
    # the file was written through, so a truncated write shows up. Say which one
    # actually ran rather than quietly doing less than was asked.
    if local_path.startswith(P.LIBRARY_MOUNT) and mode == "deep":
        log.info("Job %d: deep verification is not possible on a direct rip; "
                 "checking the size instead.", job["id"])
        db.update_job(job["id"], warning="Written straight to your library, so there "
                                         "is no second copy to hash. Riparr checked "
                                         "the size instead.")
        mode = "quick"

    db.stage_start(job["id"], "verify")
    db.update_job(job["id"], state="verifying", bytes_verified=0,
                  phase=("Checking the size on your library" if mode == "quick"
                         else "Reading it back to check every byte"))

    def progress(done, total):
        db.update_job(job["id"], bytes_verified=done,
                      stage_pct=round(done / total, 4) if total else None)

    r = SH.verify_remote(transport, name, local_path, progress=progress, mode=mode)
    db.stage_end(job["id"])
    if not r.get("ok"):
        raise RipFailed("The file reached your library but didn't verify: %s"
                        % r.get("error"))
    db.update_job(job["id"], verified_mode=r.get("mode") or mode)


# ── stage 5: tidy up ──

def _handoff(job_id, transport, name, files=None):
    """What a finished rip's webhook says about it, for whatever encodes or files it next.

    Paths are inside the share, because the machine reading this has the share mounted
    somewhere of its own and only that part is the same for both. `path` is the film, or
    the folder when there is one; `files` is every video or track, when they are known.
    """
    job = db.get_job(job_id) or {}
    output = job.get("output") or MKV
    kind = {BACKUP: "backup", ISO: "iso", MU.FILES: "files"}.get(output) \
        or job.get("kind") or "movie"
    if files is None:
        files = [name] if output in (MKV, ISO) else []
    return {"id": job.get("id"), "type": kind,
            "title": job.get("title") or job.get("disc_label"),
            "year": job.get("year"), "season": job.get("season"),
            "disc": job.get("disc_family"), "disc_label": job.get("disc_label"),
            "share": SH.describe(transport.host, transport.share),
            "path": transport.inside(name), "files": [transport.inside(f) for f in files]}


def _finish(job, s, transport, name, local_path, sent_from_card=False):
    now = int(time.time())
    db.stage_end(job["id"], at=now)
    if job.get("fingerprint") and not job.get("beside"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind=job.get("kind") or "movie",
                       ripped_at=now,
                       size_bytes=job.get("disc_bytes") or 0,
                       disc_family=job.get("disc_family"),
                       title_index=job.get("chosen_title"), job_id=job["id"])

    # D6: a verified copy is kept until the space is needed, so a downstream problem
    # is a re-copy rather than a re-rip. "Not now" is the only correct time to delete
    # something that took forty minutes to make.
    if not s.get("keep_local_copy", True):
        _cleanup_staging(job)

    db.update_job(job["id"], state="done", phase=None, finished_at=now,
                  eta_seconds=None, error=None,
                  dest_path=transport.describe(name))
    # In cache mode the tray was opened the moment the disc was read, and the disc is
    # very likely already back on a shelf -- or replaced by the next one, which would
    # be spat out by an eject that thinks it is being helpful.
    if not sent_from_card:
        _give_back(job, s)
    log.info("Job %d finished: %s", job["id"], transport.describe(name))
    try:
        sweep_incoming()
    except Exception as e:
        log.warning("Couldn't sweep the incoming folders: %s", e)
    what = ("Backed up, menus and all, and verified" if job.get("output") == BACKUP
            else "Saved as a disc image and verified" if job.get("output") == ISO
            else "Ripped and verified")
    notify.send("done", title=job.get("title") or job.get("disc_label") or "A disc",
                body="%s. It's in your library at %s." % (what, transport.describe(name)),
                job=_handoff(job["id"], transport, name))


def _hold_after_rip(job):
    """Park a season that has been read but can't be named yet.

    The disc is already out. The job waits as `needs_input` with its episodes on the
    card (or in the share's incoming folder), which `db.drive_busy` does not count as
    holding the drive -- so the next disc rips straight away. An answer, or the missing
    earlier disc finishing, sends it on to the library (`_release_held`).
    """
    plan = job["_plan"]
    hold = plan["hold"]
    db.stage_end(job["id"])
    db.update_job(job["id"], state="needs_input", question=hold["question"],
                  phase="Ripped — waiting to be named", eta_seconds=None,
                  episode_plan=plan)
    log.info("Job %d ripped and held: %s", job["id"], hold["question"])
    if not _settle_held(job["id"]):
        notify.send("needs_you", title=plan.get("series") or job.get("title") or "A disc",
                    body=hold["question"])


def _release_held(job_id, plan):
    """Send a held season on to the library under the plan it now has."""
    plan.pop("hold", None)
    db.update_job(job_id, state="transferring", question=None, episode_plan=plan,
                  phase="Waiting to send to your library", bytes_sent=0,
                  bytes_verified=0, error=None)
    _send_wake.set()


def _settle_held(job_id=None):
    """Name any held season whose start the library can now vouch for. Returns True if
    `job_id` (or, with None, any job) was released.

    The case this exists for is disc 3 going in before disc 2. Disc 3 is read and held,
    because where its episodes start is a guess; when disc 2 finishes, where disc 3
    starts is a fact, and the held job is renumbered from it and sent with nobody asked.
    Run after every finished season and whenever a season is held -- the disc it was
    waiting for may already be in the library by then.
    """
    released = False
    for job in db.list_jobs(states=["needs_input"], limit=50):
        if job_id is not None and job["id"] != job_id:
            continue
        plan = db.episode_plan(job)
        hold = plan.get("hold") or {}
        if hold.get("reason") != "guessed" or not job.get("local_path"):
            continue
        rows = [r for r in plan.get("episodes") or [] if r.get("include", True)]
        count = sum(int(r.get("span") or 1) for r in rows)
        first, sure = db.season_start(plan.get("series_id"), plan.get("season"),
                                      series_name=plan.get("series"),
                                      disc=plan.get("disc"), count=count)
        if not sure or first is None:
            continue
        plan, message = _apply_season_answer(job, plan, None, first, None, None, None,
                                             None)
        if message:
            continue
        plan["warnings"] = [w for w in plan.get("warnings") or []
                            if not w.startswith("This is disc ")]
        log.info("Job %d: disc %s now starts at E%02d, from the discs around it; "
                 "filing it.", job["id"], plan.get("disc"), first)
        _release_held(job["id"], plan)
        released = True
    return released


def _finish_season(job, s, transport, folder, base, sent_from_card=False):
    now = int(time.time())
    plan = job["_plan"]
    rows = [e for e in plan["episodes"] if e.get("include", True)]
    extras = [x for x in plan.get("extras") or [] if x.get("include")]
    db.stage_end(job["id"], at=now)
    missing = [r for r in season_rows(plan) if r.get("state") == "failed"]
    if missing:
        _finish_partial_season(job, plan, missing, transport, folder)
        return
    if job.get("fingerprint"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind="tv", ripped_at=now,
                       size_bytes=job.get("disc_bytes") or 0,
                       disc_family=job.get("disc_family"),
                       series_id=plan.get("series_id"), season=plan.get("season"),
                       series_name=plan.get("series"),
                       first_episode=db.row_span(rows[0])[0] if rows else None,
                       job_id=job["id"])
    if not s.get("keep_local_copy", True):
        _cleanup_staging(job)
    if plan.get("resumed_from"):
        # Episodes the earlier attempt read were filed from its folder; it's empty now.
        _cleanup_staging({"id": plan["resumed_from"]})

    db.update_job(job["id"], state="done", phase=None, finished_at=now,
                  eta_seconds=None, error=None, episode_plan=plan,
                  dest_path=transport.describe(folder))
    # No eject here. The disc came out the moment the last episode was read, and by now
    # the next disc of the box set may well be in -- a cache-mode transfer takes long
    # enough to swap -- so an eject that thinks it is being helpful would spit it out.
    span = ""
    if rows:
        first, last = rows[0], rows[-1]
        span = (" (%s)" % episode_label(first) if len(rows) == 1
                else " (%s to %s)" % (episode_label(first), episode_label(last)))
    log.info("Job %d finished: %d episodes into %s", job["id"], len(rows), folder)
    try:
        _settle_held()
        sweep_incoming()
    except Exception as e:                  # never let a neighbour fail this job
        log.warning("Couldn't re-check held seasons: %s", e)
    notify.send("done", title=plan.get("series") or job.get("title") or "A disc",
                body="%d episode%s%s ripped and verified%s. They're in your library at %s."
                     % (len(rows), "" if len(rows) == 1 else "s",
                        (" and %d extra%s" % (len(extras), "" if len(extras) == 1 else "s"))
                        if extras else "", span, transport.describe(folder)),
                job=_handoff(job["id"], transport, folder,
                             [r["remote_name"] for r in season_rows(plan)
                              if r.get("remote_name")]))


def _finish_partial_season(job, plan, missing, transport, folder):
    """End a season that filed most of its episodes and couldn't read the rest.

    Failed, because something needs doing -- but with the filed episodes left where they
    are and named in the message, and the disc *not* recorded as ripped: putting it back
    in is not a duplicate, it is the fix, and `_resume_partial` reads only what is
    missing under the same numbering.
    """
    now = int(time.time())
    filed = [r for r in season_rows(plan) if r.get("state") == "done"]
    names = ", ".join(episode_label(r) for r in missing)
    reason = missing[0].get("error") or "it couldn't be read"
    msg = ("%s couldn't be ripped: %s %d other%s %s in your library. Put the disc back "
           "in and Riparr rips only what's missing." % (
               names, reason.rstrip(".") + ".", len(filed),
               "" if len(filed) == 1 else "s", "is" if len(filed) == 1 else "are"))
    db.update_job(job["id"], state="failed", phase=None, finished_at=now,
                  eta_seconds=None, error=msg, episode_plan=plan,
                  dest_path=transport.describe(folder) if filed else None)
    log.warning("Job %d partly ripped: %s", job["id"], msg)
    notify.send("failed", title=plan.get("series") or job.get("title") or "A disc",
                body=msg)


def _resume_partial(job):
    """The plan of an earlier rip of this same disc that filed some episodes and not
    others, ready to read only the rest -- or None.

    Same disc means same titles, so the earlier plan applies as it stands: its numbering,
    names and choices were settled then, and re-deriving them could number the missing
    episodes differently from the ones already in the library.
    """
    fp = job.get("fingerprint")
    if not fp:
        return None
    for prev in db.list_jobs(states=["failed"], limit=50):
        if prev["id"] == job["id"] or prev.get("fingerprint") != fp:
            continue
        plan = db.episode_plan(prev)
        rows = season_rows(plan)

        def kept(r):
            # Filed, or read and still sitting where it was read to: either way the
            # disc doesn't need to give it up again.
            return r.get("state") == "done" or (
                r.get("state") == "ripped" and bool(r.get("path"))
                and os.path.exists(r["path"]))
        if not any(kept(r) for r in rows) or all(r.get("state") == "done" for r in rows):
            continue
        for r in rows:
            if not kept(r):
                r["state"] = "pending"
                r.pop("path", None)
                r.pop("error", None)
        plan.pop("hold", None)
        plan["resumed_from"] = prev["id"]
        db.update_job(prev["id"], error=(prev.get("error") or "")
                      + " (Carried on by job %d.)" % job["id"])
        return plan
    return None


# ─────────────────────────── full-disc backup ───────────────────────────
#
# The disc's own folder -- VIDEO_TS or BDMV, menus and all -- instead of one MKV. The
# tools are driven by backup.py; what lives here is the same five stages a film goes
# through, reshaped for a job whose output is a folder of a few hundred files rather
# than one. The rules do not change shape: nothing half-written appears in a library,
# nothing belonging to another disc is overwritten, and "done" means it was checked.
#
# A backup always files as a film. It is the whole disc, so there is no episode list
# to split it into, and naming a box-set disc after its label is more honest than
# guessing which episodes a folder of menus holds.

def _identify_backup(job, s, d):
    """The film path's identify, minus everything about titles. Returns the job, or
    None when it is waiting for a name or was skipped."""
    remembered = db.get_disc(job.get("fingerprint") or "") or {}
    name = job.get("title") or remembered.get("title") or pretty_label(d.get("label"))
    family = disc_family(d)

    if not name:
        behaviour = s.get("on_unknown_disc", "label")
        if behaviour == "skip":
            db.stage_end(job["id"])
            db.update_job(job["id"], state="cancelled", finished_at=int(time.time()),
                          error="Couldn't identify the disc, and the setting is to skip.")
            P.eject()
            return None
        if behaviour == "label" and d.get("label"):
            name = d.get("label")
    if not name:
        question = _identify_question(True, [], s["min_title_seconds"])
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you", titles=[], output=BACKUP,
                      disc_family=family,
                      disc_label=d.get("label") or job.get("disc_label"))
        log.info("Job %d needs a human: %s", job["id"], question)
        notify.send("needs_you", title=d.get("label") or "A disc", body=question)
        return None

    title_name, year = _split_year(name)
    warning = uhd_warning(d, P.libredrive_status(d, block=True))
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
    disc_bytes = int(d.get("size_bytes") or 0)
    db.stage_end(job["id"])
    db.update_job(job["id"], title=title_name, output=BACKUP, kind="movie", year=year,
                  chosen_title=None, bytes_total=disc_bytes, warning=warning,
                  disc_family=family, disc_bytes=disc_bytes,
                  disc_label=d.get("label") or job.get("disc_label"))
    job = db.get_job(job["id"])
    job["_year"] = year
    job["_device"] = d.get("device")
    return job


def _rip_backup(job, s, cancel_ev):
    """Copy the whole disc into the job's scratch folder. Returns the folder."""
    direct = use_direct(s, "movie")
    job_dir = _job_dir(job["id"], direct=direct, kind="movie")
    if job.get("fingerprint") and not job.get("beside"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind="movie",
                       size_bytes=job.get("disc_bytes") or 0,
                       disc_family=job.get("disc_family"))
    db.update_job(job["id"], state="ripping", phase="Reading the disc",
                  local_path=None, bytes_ripped=0, stage_pct=0)
    db.stage_start(job["id"], "decrypt")

    total = job.get("disc_bytes") or job.get("bytes_total") or 0

    def progress(done, eta, phase):
        db.update_job(job["id"], bytes_ripped=done, eta_seconds=eta,
                      stage_pct=round((done / total) if total else 0, 4), phase=phase)

    try:
        folder, warning = BK.run(job.get("disc_family") or "bluray", job.get("_device"),
                                 job_dir, cancel_ev, total, on_progress=progress,
                                 on_first_byte=lambda: db.stage_start(job["id"], "save"),
                                 log=log)
    except BK.BackupCancelled:
        raise Cancelled()
    except BK.BackupFailed as e:
        raise RipFailed(str(e))

    if s.get("backup_format") == "iso":
        said = _backup_to_iso(job, s, job_dir, folder, cancel_ev)
        warning = " ".join(x for x in (warning, said) if x) or None

    size = BK.tree_size(folder)
    db.stage_end(job["id"])
    fields = {"local_path": folder, "bytes_ripped": size, "bytes_total": size,
              "eta_seconds": None}
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
        fields["warning"] = " ".join(w for w in (job.get("warning"), warning) if w)
    db.update_job(job["id"], **fields)
    return folder


def _backup_to_iso(job, s, job_dir, folder, cancel_ev):
    """Replace a finished backup folder's contents with one image of them. Returns a
    warning when it was left as it is.

    The image sits in the same folder the disc's files were in, so everything after this
    -- sending, verifying, filing, the purge -- is the same tree of files it always was,
    and it lands as `Film (Year)/Film (Year).iso`, which is where media servers look.
    """
    if not BK.iso_tool():
        return ("Kept as a folder: the tool that makes disc images isn't installed yet "
                "(Settings → Ripping).")
    # Nothing more is needed from the disc, and packing 40 GB takes a while.
    job["_ejected"] = True
    P.eject()
    name = sanitise(os.path.basename(_backup_name(job, s))) or "Disc"
    out = os.path.join(job_dir, "image", name + ".iso")
    total = BK.tree_size(folder)

    def progress(done, eta):
        db.update_job(job["id"], phase="Packing the disc into one ISO file",
                      eta_seconds=eta, bytes_ripped=done,
                      stage_pct=round((done / total) if total else 0, 4))

    try:
        BK.make_iso(folder, out, job.get("disc_family") or "bluray",
                    job.get("disc_label"), cancel_ev, progress, log)
    except BK.BackupCancelled:
        raise Cancelled()
    except BK.BackupFailed as e:
        shutil.rmtree(os.path.join(job_dir, "image"), ignore_errors=True)
        log.warning("Job %d: %s", job["id"], e)
        return "Kept as a folder. %s" % e
    shutil.rmtree(folder)
    os.rename(os.path.join(job_dir, "image"), folder)
    return None


def _backup_name(job, s):
    """The share-relative folder a backup lands in: the film's folder from the movie
    template, so a backup sits where the MKV would have -- `Movies/The Matrix (1999)`
    holding `VIDEO_TS` or `BDMV`, which is the layout Jellyfin and Kodi read as a disc.
    A template with no folder in it uses the file's name, without the extension."""
    _share, folder = db.destination("movie")
    title = job.get("title") or job.get("disc_label") or "Unknown"
    rel = _render_template(s.get("movie_template") or _TEMPLATES["movie"][1],
                           title, job.get("_year"), source=job.get("disc_family"))
    base = os.path.dirname(rel) or os.path.splitext(rel)[0] or sanitise(title)
    if job.get("beside"):
        folder = db.clean_folder(s.get("backup_folder")) or "Disc Backups"
    return "%s/%s" % (folder, base) if folder else base


def _backup_destination(name, job, exists):
    """Never put a backup in a folder that already holds something. Returns
    (name, warning, replace).

    Stricter than `_avoid_clobbering`, and on purpose. Two files can share a film's
    folder as versions; a disc folder cannot share it with anything -- a media server
    that finds VIDEO_TS in a folder treats the whole folder as that disc, and the MKV
    beside it is hidden. So an occupied folder is left alone unless it is this same
    disc's earlier backup, which is what Re-rip is for, and `replace` says so.
    """
    tag = SOURCE_TAG.get(job.get("disc_family") or "")
    candidates = [name]
    if tag:
        candidates.append("%s - %s" % (name, tag))
    candidates += ["%s - Backup" % name] + ["%s - Backup %d" % (name, n)
                                            for n in range(2, 10)]
    mine = job.get("fingerprint") or ""
    for cand in candidates:
        if not exists(cand):
            if cand == name:
                return cand, None, False
            return cand, ("Your library already has a folder called “%s”. "
                          "This backup went into “%s” beside it, so nothing "
                          "was overwritten." % (os.path.basename(name),
                                                os.path.basename(cand))), False
        prior = db.job_for_remote_name(cand)
        if (mine and prior and prior.get("output") == BACKUP
                and (prior.get("fingerprint") or "") == mine):
            return cand, None, True
    raise RipFailed("Every folder name Riparr would use for this backup is already taken "
                    "in your library. The backup is still on the card.")


def _wait_for_share(job, transport, title, cancel_ev):
    """D11's backpressure for a backup: the copy is safe on the card, so a sleeping NAS
    is a wait, never a failure. The same patience `_transfer` has."""
    waited = 0
    while not transport.reachable():
        if cancel_ev.is_set():
            raise Cancelled()
        if waited == 0:
            log.info("Job %d: the share is unreachable; waiting.", job["id"])
            notify.send("share_lost", title=title,
                        body="Your library share isn't answering. The backup is safe on "
                             "the card and will finish on its own when the share is back.")
            db.update_job(job["id"], phase="Waiting for your library to come back")
        if waited > 6 * 3600:
            raise RipFailed("Your library share hasn't answered in six hours. The backup "
                            "is safe on the card — fix the share and retry this job.")
        time.sleep(min(60, 5 + waited // 10))
        waited += 30


def _transfer_backup(job, s, local_dir, cancel_ev):
    """Put the backup folder in the library. Returns (transport, name, where it is now).

    Direct mode is one rename of the whole folder -- it is already on the share. Staged
    mode sends it a file at a time, with one progress bar across all of them.
    """
    share, _ = db.destination("movie")
    if not share:
        raise RipFailed("There's no library share configured, so the backup has nowhere "
                        "to go. It's still on the card.")
    transport = SH.Transport(share)
    title = job.get("title") or job.get("disc_label") or "Unknown"
    base = _backup_name(job, s)
    root = _library_root("movie")
    total = BK.tree_size(local_dir)

    if use_direct(s, "movie") and local_dir.startswith(root):
        name, warning, replace = _backup_destination(
            base, job, lambda n: os.path.exists(os.path.join(root, n)))
        db.stage_start(job["id"], "upload")
        db.update_job(job["id"], state="transferring", phase="Filing it in your library",
                      bytes_sent=0, bytes_total=total)
        dest = os.path.join(root, name)
        if replace and os.path.isdir(dest):
            shutil.rmtree(dest)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            os.replace(local_dir, dest)
        except OSError as e:
            log.warning("Job %d: could not rename the backup into place (%s); copying.",
                        job["id"], e)
            try:
                shutil.move(local_dir, dest)
            except OSError as e2:
                raise RipFailed("The backup finished but couldn't be filed in your "
                                "library: %s" % e2)
        db.stage_end(job["id"])
        fields = {"bytes_sent": total, "eta_seconds": None, "local_path": dest,
                  "remote_name": name, "dest_path": transport.describe(name)}
        if warning:
            log.warning("Job %d: %s", job["id"], warning)
            fields["warning"] = " ".join(w for w in (job.get("warning"), warning) if w)
        db.update_job(job["id"], **fields)
        _cleanup_staging(job)
        log.info("Job %d backup filed straight into the library: %s", job["id"], dest)
        return transport, name, dest

    _wait_for_share(job, transport, title, cancel_ev)
    name, warning, _replace = _backup_destination(
        base, job, lambda n: transport.size(n) is not None)
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
        db.update_job(job["id"],
                      warning=" ".join(w for w in (job.get("warning"), warning) if w))

    files = BK.tree_files(local_dir)
    db.stage_start(job["id"], "upload")
    db.update_job(job["id"], state="transferring", phase="Sending to your library",
                  dest_path=transport.describe(name), remote_name=name,
                  bytes_sent=0, bytes_total=total)
    started, sent = time.time(), 0
    for n, (rel, size) in enumerate(files, 1):
        if cancel_ev.is_set():
            raise Cancelled()
        where = "Sending to your library — file %d of %d" % (n, len(files))

        def progress(got, _of, _base=sent, _where=where):
            done = _base + got
            frac = (done / total) if total else 0
            el = time.time() - started
            db.update_job(job["id"], bytes_sent=done, phase=_where,
                          stage_pct=round(frac, 4),
                          eta_seconds=int(el / frac - el) if frac > 0.02 else None)

        r = transport.put(os.path.join(local_dir, *rel.split("/")),
                          "%s/%s" % (name, rel), progress=progress, cancel=cancel_ev)
        if cancel_ev.is_set():
            raise Cancelled()
        if not r.get("ok"):
            raise RipFailed("Couldn't write %s to your library: %s" % (rel, r.get("error")))
        sent += size
    db.stage_end(job["id"])
    db.update_job(job["id"], bytes_sent=total, eta_seconds=None)
    return transport, name, local_dir


def _backup_verify_mode(mode, local_dir):
    """Deep needs two copies. A direct backup has one, so it is checked by size --
    asked of the server over smbclient, independently of the mount it was written
    through, which is what makes even that check mean something."""
    if mode == "deep" and local_dir.startswith(P.LIBRARY_MOUNT):
        return "quick"
    return mode


def _verify_backup(job, s, transport, name, local_dir):
    mode = s.get("verify_mode") or ("deep" if s.get("verify_after_transfer", True)
                                    else "off")
    if mode == "off":
        db.update_job(job["id"], verified_mode="off")
        return
    if _backup_verify_mode(mode, local_dir) != mode:
        log.info("Job %d: deep verification is not possible on a direct backup; "
                 "checking every file's size instead.", job["id"])
        mode = "quick"
        db.update_job(job["id"], warning=" ".join(w for w in (
            (db.get_job(job["id"]) or {}).get("warning"),
            "Written straight to your library, so there is no second copy to hash. "
            "Riparr checked every file's size instead.") if w))

    db.stage_start(job["id"], "verify")
    db.update_job(job["id"], state="verifying", bytes_verified=0,
                  phase=("Checking every file arrived" if mode == "quick"
                         else "Reading every file back to check every byte"))

    def progress(done, total):
        db.update_job(job["id"], bytes_verified=done,
                      stage_pct=round(done / total, 4) if total else None)

    r = SH.verify_remote_tree(transport, name, local_dir, progress=progress, mode=mode)
    db.stage_end(job["id"])
    if not r.get("ok"):
        raise RipFailed("The backup reached your library but didn't verify: %s"
                        % r.get("error"))
    db.update_job(job["id"], verified_mode=r.get("mode") or mode)


# ─────────────────────────────── music CDs ───────────────────────────────
#
# A music CD is one job that produces one album folder: a track per file, tagged, with
# its cover beside them. The folder is built on the card (or, in direct mode, in the
# share's .riparr-incoming) in exactly the shape it will have in the library, so the
# transfer is "put these files there" and verification is "are these files there".
#
# Several discs of one album share one folder -- disc 2's tracks are named 2-01, 2-02 --
# so unlike a backup an album folder that already exists is not a refusal. What is
# protected is the *files*: a track already at the name this disc would use, written by
# a different disc, sends this album to a folder of its own beside it.

MUSIC_DEST_TRIES = 9


def _music_format(s):
    return MU.fmt_of(s.get("music_format"))


def _music_estimate(toc, fmt, s=None):
    """How big the album will be, from the format and quality. Preflight only needs to
    be in the right neighbourhood."""
    pcm = sum(t["sectors"] for t in toc["audio"]) * MU.SECTOR_BYTES
    return int(pcm * MU.size_ratio(fmt, (s or {}).get("music_quality")))


def _enqueue_cd(d, force=False, expect=None, manual=False):
    """`enqueue()` for a CD. The table of contents is read in milliseconds and is the
    disc's identity, so there is no slow scan to put a job row in front of, and a
    duplicate is recognised before anything else happens."""
    s = _settings()
    if not s.get("music_enabled", True):
        return None, "Ripping music CDs is switched off in Settings → Ripping."
    device = MU.source(d.get("device"))
    toc = MU.read_toc(device)
    if not toc:
        msg = ("Riparr couldn't read this CD's track list. A blank or unfinished CD-R "
               "has nothing on it to rip; anything else, clean it and try again.")
        log.info("Refused a CD with no readable TOC.")
        notify.send("failed", title=d.get("label") or "A CD", body=msg)
        P.eject()
        return None, msg

    if toc["audio"]:
        fp, output = MU.fingerprint(toc), MU.MUSIC
    else:
        import hashlib
        fp = "cdd:" + hashlib.sha1(("%s|%s|%s" % (d.get("label") or "", d.get(
            "size_bytes") or 0, toc["leadout"])).encode("utf-8", "replace")).hexdigest()
        output = MU.FILES

    if expect and fp != expect:
        return None, "The disc in the tray isn't the one you asked to re-rip."
    if not force:
        force = _consume_arm(fp)
    if not force:
        known = db.get_disc(fp)
        if _already_have(known, want=output):
            d = dict(d, cd_kind=d.get("cd_kind") or MU.OPT.cd_kind(toc))
            return None, _refuse_duplicate(known, d, d.get("label") or "")
        existing = db.job_for_fingerprint(fp, states=db.ACTIVE_STATES)
        if existing:
            return existing["id"], None

    if not hold_disc(d["device"]):
        return None, "There's no disc in the tray."

    fmt = _music_format(s)
    job_id = db.create_job(
        title=None, disc_label=d.get("label") or "", kind="music", fingerprint=fp,
        manual=1 if manual else 0,
        output=output, state="queued", phase="Waiting to start", mode=None,
        disc_family="cd", disc_bytes=int(d.get("size_bytes") or 0),
        bytes_total=_music_estimate(toc, fmt, s) if toc["audio"]
        else int(d.get("size_bytes") or 0))
    log.info("Queued a %s as job %d (%s).", MU.OPT.cd_kind(toc), job_id, fp)
    _wake.set()
    return job_id, None


def _identify_music(job, s, d):
    """Work out the album. Returns the job, ready to rip, or None if it was cancelled
    while waiting for the tools."""
    device = MU.source(d.get("device"))
    data = job.get("output") == MU.FILES
    fmt = _music_format(s)

    def cancelled():
        return (db.get_job(job["id"]) or {}).get("state") == "cancelled"

    ok, why = MU.wait_for_tools(
        fmt, data, cancelled,
        on_wait=lambda: db.update_job(job["id"], phase=(
            "Installing the CD tools — only the first CD waits for this")))
    if not ok:
        if why == "cancelled":
            return None
        raise RipFailed("This CD can't be ripped yet: %s." % why)

    label = d.get("label") or job.get("disc_label") or ""
    if data:
        db.update_job(job["id"], phase="Looking for music on the disc")
        files = MU.data_audio_files(device)
        if not files:
            # No music on it after all: it is a data disc, and saved as one.
            db.update_job(job["id"], output=None, kind="data")
            return _identify_data(db.get_job(job["id"]), s, d)
        name = (job.get("title") or pretty_label(label) or label
                or "Data CD %s" % time.strftime("%Y-%m-%d"))
        total = sum(size for _, size in files)
        plan = {"source": "files", "album": name, "folder": sanitise(name),
                "files": len(files), "warnings": []}
        db.stage_end(job["id"])
        db.update_job(job["id"], kind="music", output=MU.FILES, title=name, album=plan,
                      bytes_total=total, disc_label=label or None,
                      disc_family=disc_family(d) or "cd",
                      disc_bytes=int(d.get("size_bytes") or 0))
        job = db.get_job(job["id"])
        job["_album"], job["_device"] = plan, device
        return job

    db.update_job(job["id"], phase="Reading the track list")
    toc = MU.read_toc(device)
    if not toc or not toc["audio"]:
        raise RipFailed("Riparr couldn't read this CD's track list. Clean it and try "
                        "again.")
    fp = MU.fingerprint(toc)
    if (job.get("fingerprint") or "").startswith("cd:") and fp != job["fingerprint"]:
        raise RipFailed("A different CD went in before this one could be read.")

    db.update_job(job["id"], phase="Looking the album up")
    remembered = db.get_disc(fp) or {}
    plan = MU.identify(toc, device, s, remembered=remembered, log=log)
    if plan.get("unknown"):
        # Nothing knew the disc. A name somebody typed -- just now, or for this disc
        # before -- beats "Unknown Album [discid]"; failing that, the same setting that
        # decides what happens to a film nothing recognises decides here too. It was
        # ignored for CDs at first, which made "Ask me" and "Skip it" quietly mean "rip
        # it as Unknown" for music only.
        typed = job.get("title") or remembered.get("title") or ""
        if typed.startswith("Unknown Album ["):
            typed = ""
        if typed:
            MU.apply_name(plan, typed)
        else:
            behaviour = s.get("on_unknown_disc", "label")
            if behaviour == "skip":
                db.stage_end(job["id"])
                db.update_job(job["id"], state="cancelled", finished_at=int(time.time()),
                              album=plan,
                              error="Nothing knew this CD, and the setting is to skip.")
                P.eject()
                return None
            if behaviour == "ask":
                question = ("Riparr couldn't find this CD on MusicBrainz and there are no "
                            "names on the disc. What's it called?")
                db.stage_end(job["id"])
                db.update_job(job["id"], state="needs_input", question=question,
                              phase="Waiting for you", titles=[], album=plan,
                              kind="music", output=MU.MUSIC, disc_family="cd",
                              disc_label=label or None)
                log.info("Job %d needs a human: %s", job["id"], question)
                notify.send("needs_you", title="A music CD", body=question)
                return None
    choice = _kind_choice(job, s, "music")
    if choice == "ignore":
        return _leave_alone(job, "music")
    proposed = ("%s - %s" % (plan["album_artist"], plan["album"])
                if not plan.get("unknown") else "")
    if choice == "show":
        question = ("Riparr thinks this is %s. Check the match, correct it if it's wrong, "
                    "then rip it." % proposed if proposed else
                    "Riparr couldn't match this CD. What's it called?")
        db.stage_end(job["id"])
        db.update_job(job["id"], state="needs_input", question=question,
                      phase="Waiting for you", titles=[], album=plan,
                      title=proposed or None,
                      kind="music", output=MU.MUSIC, disc_family="cd",
                      disc_label=label or None)
        log.info("Job %d shown first: %s", job["id"], question)
        notify.send("needs_you", title=proposed or "A music CD", body=question)
        return None
    typed = (job.get("title") or "").strip()
    if job.get("confirmed") and typed and typed != proposed and not plan.get("unknown"):
        # Shown first and corrected: the person who looked at it knows better. A
        # corrected artist moves the tracks credited to the old one with it; apply_name
        # alone only fills blanks, which suits an unknown CD and not a wrong match.
        was = plan.get("album_artist")
        MU.apply_name(plan, typed)
        if plan.get("album_artist") != was:
            for row in plan.get("tracks") or []:
                if row.get("artist") == was:
                    row["artist"] = plan["album_artist"]
    title = ("%s — %s" % (plan["album_artist"], plan["album"])
             if not plan.get("unknown") else plan["album"])
    year = str(plan.get("year") or "")
    warning = " ".join(plan.get("warnings") or []) or None
    if warning:
        log.info("Job %d: %s", job["id"], warning)
    db.stage_end(job["id"])
    db.update_job(job["id"], kind="music", output=MU.MUSIC, title=title, album=plan,
                  year=int(year) if year.isdigit() else None, warning=warning,
                  bytes_total=_music_estimate(toc, fmt, s), disc_family="cd",
                  disc_bytes=int(d.get("size_bytes") or 0), disc_label=label or None)
    log.info("Job %d is %s (%s, %d tracks).", job["id"], title, plan["source"],
             len(plan["tracks"]))
    job = db.get_job(job["id"])
    job["_album"], job["_device"] = plan, device
    return job


def _rip_music(job, s, cancel_ev):
    """Read every track and encode it into the album folder. Returns the folder.

    The next track is read while the previous one encodes, so the encoder's time is
    hidden behind the drive's. A track that will not read is tried once more with
    lighter checking, and if it still fails it is left out and the rest of the album
    carries on -- the same principle as a season disc, where a scratch should cost one
    episode and not six.
    """
    plan = job["_album"]
    device = job["_device"]
    direct = use_direct(s, "music")
    base = _job_dir(job["id"], direct=direct, kind="music")
    album_dir = os.path.join(base, "album")
    os.makedirs(album_dir, exist_ok=True)
    if job.get("fingerprint"):
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind="music",
                       size_bytes=job.get("disc_bytes") or 0, disc_family="cd",
                       release_id=plan.get("release_id") or None)
    db.update_job(job["id"], state="ripping", phase="Reading the disc",
                  local_path=album_dir, bytes_ripped=0, stage_pct=0)
    db.stage_start(job["id"], "save")

    if job.get("output") == MU.FILES:
        total = job.get("bytes_total") or 0

        def copied(done, of):
            db.update_job(job["id"], bytes_ripped=done, phase="Copying the music off the disc",
                          stage_pct=round(done / float(of), 4) if of else None)
        try:
            kept = MU.copy_data_disc(device, album_dir, cancel_ev, on_progress=copied,
                                     total=total)
        except MU.MusicCancelled:
            raise Cancelled()
        except MU.MusicFailed as e:
            raise RipFailed(str(e))
        size = BK.tree_size(album_dir)
        plan["files"] = len(kept)
        db.stage_end(job["id"])
        db.update_job(job["id"], album=plan, bytes_ripped=size, bytes_total=size,
                      eta_seconds=None)
        return album_dir

    fmt = _music_format(s)
    quality = MU.quality_of(fmt, s.get("music_quality"))
    plan["format"], plan["quality"] = fmt, quality
    template = s.get("music_template") or MU.DEFAULT_TEMPLATE
    wav_dir = os.path.join(STAGING, "job-%d" % job["id"], "wav")
    os.makedirs(wav_dir, exist_ok=True)

    cover = None
    if plan.get("release_id") and plan.get("has_art") and s.get("music_cover_art", True):
        db.update_job(job["id"], phase="Fetching the cover")
        cover = MU.cover_art(plan["release_id"], album_dir)
        if not cover:
            log.info("Job %d: no cover art could be fetched.", job["id"])

    rows = plan["tracks"]
    total = sum(r["sectors"] for r in rows) * MU.SECTOR_BYTES or 1
    done_before = [0]
    started = time.time()
    pending = []

    bare = []                                # tracks the cover wouldn't embed in

    def collect():
        while pending:
            proc, out, row, wav = pending.pop(0)
            try:
                MU.finish_encode(proc, out)
            except MU.MusicFailed as e:
                # flac refuses a picture it cannot parse ("unable to extract resolution
                # and color info"), and the archive's art is whatever somebody uploaded.
                # The music is the point: encode the track again without it.
                if not cover:
                    raise RipFailed(str(e))
                log.warning("Job %d: %s; encoding without the cover.", job["id"], e)
                try:
                    MU.finish_encode(MU.encode(fmt, wav, out, plan, row, None, quality),
                                     out)
                except MU.MusicFailed as e2:
                    raise RipFailed(str(e2))
                bare.append(row)
            row["state"] = "ripped"
            row["bytes"] = os.path.getsize(out)
            try:
                os.unlink(wav)
            except OSError:
                pass

    try:
        for n, row in enumerate(rows, 1):
            if cancel_ev.is_set():
                raise Cancelled()
            folder, fname = MU.track_path(template, plan, row, fmt, sanitise)
            plan["folder"], row["file"] = folder, fname
            where = "Track %d of %d — %s" % (n, len(rows), row["title"])
            wav = os.path.join(wav_dir, "track%02d.wav" % int(row["number"]))

            def progress(done, _of, _where=where):
                overall = done_before[0] + done
                frac = overall / float(total)
                el = time.time() - started
                db.update_job(job["id"], bytes_ripped=int(overall * (job.get(
                    "bytes_total") or total) / total), phase=_where,
                    stage_pct=round(min(frac, 0.999), 4),
                    eta_seconds=int(el / frac - el) if frac > 0.03 and el > 10 else None)

            db.update_job(job["id"], phase=where)
            try:
                got = MU.rip_track(device, row, wav, cancel_ev, progress, log=log)
            except MU.MusicCancelled:
                raise Cancelled()
            except MU.MusicFailed as e:
                log.warning("Job %d: %s; trying once more, gently.", job["id"], e)
                try:
                    got = MU.rip_track(device, row, wav, cancel_ev, progress, gentle=True,
                                       log=log)
                    got["gentle"] = True
                except MU.MusicCancelled:
                    raise Cancelled()
                except MU.MusicFailed as e2:
                    log.error("Job %d: giving up on track %d: %s", job["id"],
                              row["number"], e2)
                    row["state"], row["error"] = "failed", str(e2)
                    done_before[0] += row["sectors"] * MU.SECTOR_BYTES
                    continue
            row["skips"] = got.get("skips", 0)
            row["notes"] = got.get("notes") or {}
            row["gentle"] = bool(got.get("gentle"))
            collect()                        # the previous track's encode
            out = os.path.join(album_dir, fname)
            pending.append((MU.encode(fmt, wav, out, plan, row, cover, quality), out,
                            row, wav))
            done_before[0] += row["sectors"] * MU.SECTOR_BYTES
            db.update_job(job["id"], album=plan)
        db.update_job(job["id"], phase="Finishing the last track")
        collect()
    finally:
        for proc, _out, _row, _wav in pending:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(wav_dir, ignore_errors=True)

    failed = [r for r in rows if r.get("state") == "failed"]
    if len(failed) == len(rows):
        raise RipFailed("None of the tracks on this CD could be read. Clean it and try "
                        "again.")
    notes = []
    if failed:
        notes.append("%s couldn't be read and %s left out. Put the disc back in to try "
                     "again — it won't be refused as a duplicate."
                     % (_track_list(failed), "was" if len(failed) == 1 else "were"))
    if bare:
        notes.append("The album's cover couldn't be embedded in the files, so it is only "
                     "beside them as a picture.")
    rough = [r for r in rows if r.get("skips")]
    if rough:
        notes.append("%s had spots the drive couldn't read cleanly and may click there."
                     % _track_list(rough))
    size = BK.tree_size(album_dir)
    fields = {"album": plan, "bytes_ripped": size, "bytes_total": size,
              "eta_seconds": None}
    if notes:
        msg = " ".join(notes)
        log.warning("Job %d: %s", job["id"], msg)
        fields["warning"] = " ".join(w for w in ((db.get_job(job["id"]) or {}).get(
            "warning"), msg) if w)
    db.stage_end(job["id"])
    db.update_job(job["id"], **fields)
    return album_dir


def _track_list(rows):
    nums = [str(r["position"]) for r in rows]
    if len(nums) == 1:
        return "Track %s" % nums[0]
    return "Tracks %s and %s" % (", ".join(nums[:-1]), nums[-1])


def _music_name(job, s, plan):
    """The share-relative album folder: the music folder, then the template's folders."""
    _share, folder = db.destination("music")
    rel = plan.get("folder") or sanitise(plan.get("album") or job.get("title")
                                         or "Unknown Album")
    return "%s/%s" % (folder, rel) if folder else rel


def _music_destination(base, job, files, exists):
    """Where this album's files may go without overwriting anybody else's. Returns
    (name, warning).

    The album folder is shared between the discs of a set, so a folder that exists is
    fine; a *track* that exists is the question. If one of this disc's files is already
    there and was not written by this same disc (which is Re-rip), the album goes to a
    numbered folder beside it. Cover art is not a clash: every disc of a set carries the
    same picture."""
    mine = job.get("fingerprint") or ""
    # Where this same job already started writing. A send interrupted by a power cut
    # leaves its first few tracks on the share, and without this they read as somebody
    # else's -- so the resumed send filed the album a second time, in "Album (2)".
    started = (db.get_job(job["id"]) or {}).get("remote_name")
    tracks = [rel for rel, _ in files if not rel.lower().startswith("cover.")]
    for n in range(1, MUSIC_DEST_TRIES + 1):
        cand = base if n == 1 else "%s (%d)" % (base, n)
        clash = [rel for rel in tracks if exists("%s/%s" % (cand, rel))]
        if (not clash or cand == started
                or (mine and db.job_with_remote_name(cand, mine))):
            if cand == base:
                return cand, None
            return cand, ("Your library already had tracks at “%s” from a "
                          "different disc. This one went into “%s” beside it, "
                          "so nothing was overwritten."
                          % (os.path.basename(base), os.path.basename(cand)))
    raise RipFailed("Every folder name Riparr would use for this album is already taken "
                    "in your library. The rip is still on the card.")


def _transfer_music(job, s, local_dir, cancel_ev):
    """Put the album's files in the library. Returns (transport, name, where they are).

    Direct mode moves each file, not the folder, because the album folder may already
    exist holding the other discs of the set."""
    share, _ = db.destination("music")
    if not share:
        raise RipFailed("There's no library share configured, so the music has nowhere "
                        "to go. It's still on the card.")
    transport = SH.Transport(share)
    plan = job.get("_album") or db.album_plan(job)
    title = job.get("title") or "A CD"
    base = _music_name(job, s, plan)
    files = BK.tree_files(local_dir)
    if not files:
        raise RipFailed("Nothing was ripped off this CD.")
    total = sum(size for _, size in files)
    root = _library_root("music")

    if use_direct(s, "music") and local_dir.startswith(root):
        name, warning = _music_destination(
            base, job, files, lambda n: os.path.exists(os.path.join(root, n)))
        # Recorded before the first file moves, so an interrupted filing resumes into the
        # same folder and still knows about the files it had already moved.
        plan["sent"] = _merge_sent(plan.get("sent"), files)
        db.stage_start(job["id"], "upload")
        db.update_job(job["id"], state="transferring", phase="Filing it in your library",
                      bytes_sent=0, bytes_total=total, remote_name=name, album=plan)
        for rel, _size in files:
            src = os.path.join(local_dir, *rel.split("/"))
            dest = os.path.join(root, name, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                os.replace(src, dest)
            except OSError:
                try:
                    shutil.move(src, dest)
                except OSError as e:
                    raise RipFailed("The music was ripped but couldn't be filed in your "
                                    "library: %s" % e)
        dest_dir = os.path.join(root, name)
        db.stage_end(job["id"])
        fields = {"bytes_sent": total, "eta_seconds": None, "local_path": dest_dir,
                  "remote_name": name, "dest_path": transport.describe(name),
                  "album": plan}
        if warning:
            log.warning("Job %d: %s", job["id"], warning)
            fields["warning"] = " ".join(w for w in ((db.get_job(job["id"]) or {}).get(
                "warning"), warning) if w)
        db.update_job(job["id"], **fields)
        _cleanup_staging(job)
        log.info("Job %d filed straight into the library: %s", job["id"], dest_dir)
        return transport, name, dest_dir

    _wait_for_share(job, transport, title, cancel_ev)
    name, warning = _music_destination(base, job, files,
                                       lambda n: transport.size(n) is not None)
    if warning:
        log.warning("Job %d: %s", job["id"], warning)
        db.update_job(job["id"], warning=" ".join(w for w in (
            (db.get_job(job["id"]) or {}).get("warning"), warning) if w))
    db.stage_start(job["id"], "upload")
    db.update_job(job["id"], state="transferring", phase="Sending to your library",
                  dest_path=transport.describe(name), remote_name=name,
                  bytes_sent=0, bytes_total=total)
    started, sent = time.time(), 0
    for n, (rel, size) in enumerate(files, 1):
        if cancel_ev.is_set():
            raise Cancelled()
        where = "Sending to your library — file %d of %d" % (n, len(files))

        def progress(got, _of, _base=sent, _where=where):
            done = _base + got
            frac = (done / float(total)) if total else 0
            el = time.time() - started
            db.update_job(job["id"], bytes_sent=done, phase=_where,
                          stage_pct=round(frac, 4),
                          eta_seconds=int(el / frac - el) if frac > 0.02 else None)

        r = transport.put(os.path.join(local_dir, *rel.split("/")),
                          "%s/%s" % (name, rel), progress=progress, cancel=cancel_ev)
        if cancel_ev.is_set():
            raise Cancelled()
        if not r.get("ok"):
            raise RipFailed("Couldn't write %s to your library: %s" % (rel, r.get("error")))
        sent += size
    plan["sent"] = _merge_sent(plan.get("sent"), files)
    db.stage_end(job["id"])
    db.update_job(job["id"], bytes_sent=total, eta_seconds=None, album=plan)
    return transport, name, local_dir


def _merge_sent(before, files):
    """The files this job has written, across however many attempts it took."""
    out = {rel: size for rel, size in (before or [])}
    out.update({rel: size for rel, size in files})
    return [[rel, out[rel]] for rel in sorted(out)]


def _check_music(transport, name, local_dir, entries, mode="quick", progress=None):
    """Are this job's files on the share, at the right size -- and in deep mode, with
    the right bytes? Only this job's files: the album folder may hold other discs'."""
    if not entries:
        return {"ok": False, "error": "Riparr doesn't know which files this rip wrote."}
    listed = {}
    try:
        listed = transport.tree_sizes(name) or {}
    except Exception:
        listed = {}
    wrong = []
    for rel, size in entries:
        got = listed.get(rel)
        if got is None:
            got = transport.size("%s/%s" % (name, rel))
        if got != size:
            wrong.append("%s (%s on the share, %d here)"
                         % (rel, "missing" if got is None else "%d bytes" % got, size))
    if wrong:
        more = "" if len(wrong) <= 3 else " and %d more" % (len(wrong) - 3)
        return {"ok": False, "error": "%d file%s didn't arrive intact: %s%s"
                % (len(wrong), "" if len(wrong) == 1 else "s", "; ".join(wrong[:3]),
                   more)}
    if mode != "deep":
        return {"ok": True, "mode": "quick"}
    total = sum(size for _, size in entries) or 1
    done = 0
    for rel, size in entries:
        local = os.path.join(local_dir, *rel.split("/"))
        if not os.path.exists(local):
            return {"ok": False, "error": "%s is no longer on the card" % rel}

        def step(d, _t, _base=done):
            if progress:
                progress(_base + d, total)

        r = SH.verify_remote(transport, "%s/%s" % (name, rel), local, progress=step,
                             mode="deep")
        if not r.get("ok"):
            return {"ok": False, "error": "%s: %s" % (rel, r.get("error"))}
        done += size
    return {"ok": True, "mode": "deep"}


def _verify_music(job, s, transport, name, local_dir):
    mode = s.get("verify_mode") or ("deep" if s.get("verify_after_transfer", True)
                                    else "off")
    if mode == "off":
        db.update_job(job["id"], verified_mode="off")
        return
    if mode == "deep" and local_dir.startswith(P.LIBRARY_MOUNT):
        mode = "quick"                 # one copy: see _verify
    plan = db.album_plan(db.get_job(job["id"]))
    db.stage_start(job["id"], "verify")
    db.update_job(job["id"], state="verifying", bytes_verified=0,
                  phase=("Checking every file arrived" if mode == "quick"
                         else "Reading every file back to check every byte"))

    def progress(done, total):
        db.update_job(job["id"], bytes_verified=done,
                      stage_pct=round(done / float(total), 4) if total else None)

    r = _check_music(transport, name, local_dir, plan.get("sent"), mode, progress)
    db.stage_end(job["id"])
    if not r.get("ok"):
        raise RipFailed("The music reached your library but didn't verify: %s"
                        % r.get("error"))
    db.update_job(job["id"], verified_mode=r.get("mode") or mode)


def _finish_music(job, s, transport, name, local_dir, sent_from_card=False):
    now = int(time.time())
    db.stage_end(job["id"], at=now)
    plan = db.album_plan(db.get_job(job["id"]))
    rows = plan.get("tracks") or []
    failed = [r for r in rows if r.get("state") == "failed"]
    if job.get("fingerprint"):
        # A disc with a track left out is recorded but not "ripped", so putting it back
        # in -- after a clean, or in a better drive -- rips it again instead of being
        # refused as something already in the library.
        db.record_disc(job["fingerprint"], label=job.get("disc_label"),
                       title=job.get("title"), kind="music",
                       ripped_at=None if failed else now, disc_family="cd",
                       size_bytes=job.get("disc_bytes") or 0, job_id=job["id"],
                       release_id=plan.get("release_id") or None)
    if not s.get("keep_local_copy", True):
        _cleanup_staging(job)
    db.update_job(job["id"], state="done", phase=None, finished_at=now,
                  eta_seconds=None, error=None, dest_path=transport.describe(name))
    if not sent_from_card:
        P.eject()
    if job.get("output") == MU.FILES:
        what = "%d music file%s copied and verified" % (
            plan.get("files") or 0, "" if plan.get("files") == 1 else "s")
    else:
        ok = len(rows) - len(failed)
        what = "%d track%s ripped and verified" % (ok, "" if ok == 1 else "s")
        if failed:
            what += " (%d couldn't be read)" % len(failed)
    log.info("Job %d finished: %s into %s", job["id"], what, name)
    notify.send("done", title=job.get("title") or "A CD",
                body="%s. They're in your library at %s." % (what, transport.describe(name)),
                job=_handoff(job["id"], transport, name,
                             ["%s/%s" % (name, r["file"]) for r in rows
                              if r.get("file") and r.get("state") != "failed"]))


class RipFailed(Exception):
    pass


class Cancelled(Exception):
    pass


def _run_job(job):
    s = _settings()
    job_id = job["id"]                   # `job` is rebound below; the id must not be
    cancel_ev = threading.Event()
    _cancel[job_id] = cancel_ev
    _worker_jobs.add(job_id)
    try:
        job = _identify(job, s)
        if job is None:
            return                       # needs_input, skipped, or ejected

        need = job.get("bytes_total") or 0
        if job.get("output") == BACKUP and s.get("backup_format") == "iso":
            need *= 2                        # the folder and its image, for a while
        mode, refusal = _plan_transfer(need, job.get("kind") or "movie")
        if refusal:
            raise RipFailed(refusal)
        db.update_job(job["id"], mode=mode)
        job["mode"] = mode

        # A music CD is one album folder of tracks: its own read stage, then the same
        # hand-off to the sender a film gets when it is staged on the card.
        if job.get("output") in (MU.MUSIC, MU.FILES):
            local_dir = _rip_music(job, s, cancel_ev)
            if not use_direct(s, "music"):
                db.update_job(job["id"], state="transferring", bytes_sent=0,
                              phase="Waiting to send to your library")
                P.eject()
                notify.send("ripped", title=job.get("title") or "A CD",
                            body="Read and ejected. It's crossing to your library now "
                                 "— you can put the next disc in.")
                _send_wake.set()
                return
            transport, name, local_dir = _transfer_music(job, s, local_dir, cancel_ev)
            _verify_music(job, s, transport, name, local_dir)
            _finish_music(job, s, transport, name, local_dir)
            return

        # A season disc is one job with many files, which is a different shape all the
        # way down -- so it gets its own three stages rather than being threaded through
        # the film's. It also does not take the cache-mode early eject below: every
        # episode has to come off the disc before anything is sent, so there is no
        # moment mid-job where the tray is free.
        if job.get("kind") == "tv" and job.get("_plan"):
            base = _rip_season(job, s, cancel_ev)
            _give_back(job, s)
            if job["_plan"].get("hold"):
                _hold_after_rip(job)
                return
            transport, folder, base = _transfer_season(job, s, base, cancel_ev)
            _finish_season(job, s, transport, folder, base)
            return

        backup = job.get("output") == BACKUP
        local_path = (_rip_data if job.get("output") == ISO
                      else _rip_backup if backup else _rip)(job, s, cancel_ev)

        # The disc has been read. In cache mode everything left to do happens from the
        # card, so the tray opens *now* rather than twenty minutes from now -- the user
        # can load the next disc while this one is still crossing the Wi-Fi. That is
        # D11's "burst", and it is the whole reason burst was ever a mode.
        #
        # Direct mode gets no such moment: the film is being written to the library as
        # it is read, so there is nothing to hand off and `_finish` ejects as before.
        if not use_direct(s, job.get("kind") or "movie"):
            db.update_job(job["id"], state="transferring", bytes_sent=0,
                          phase="Waiting to send to your library")
            kept = _give_back(job, s)
            log.info("Job %d: disc read%s; sending in the background.", job["id"],
                     "" if kept else " and ejected")
            notify.send("ripped", title=job.get("title") or "A disc",
                        body="Read. It's crossing to your library now, and the whole "
                             "disc is being backed up next." if kept else
                             "Read and ejected. It's crossing to your library now — "
                             "you can put the next disc in.")
            _send_wake.set()
            return

        if backup:
            transport, name, local_path = _transfer_backup(job, s, local_path, cancel_ev)
            _verify_backup(job, s, transport, name, local_path)
        else:
            transport, name, local_path = _transfer(job, s, local_path, cancel_ev)
            _verify(job, s, transport, name, local_path)
        _finish(job, s, transport, name, local_path)

    except Cancelled:
        log.info("Job %d cancelled.", job_id)
        db.stage_end(job_id)
        db.update_job(job_id, state="cancelled", phase=None,
                      finished_at=int(time.time()), error="Cancelled")
        _cleanup_staging({"id": job_id})
    except RipFailed as e:
        log.error("Job %d failed: %s", job_id, e)
        db.stage_end(job_id)
        row = db.get_job(job_id) or {}
        db.update_job(job_id, state="failed", phase=None,
                      finished_at=int(time.time()), error=str(e))
        P.eject()
        notify.send("failed",
                    title=row.get("title") or row.get("disc_label") or "A disc",
                    body=str(e))
    except Exception as e:
        log.exception("Job %d hit an unexpected error", job_id)
        db.stage_end(job_id)
        row = db.get_job(job_id) or {}
        db.update_job(job_id, state="failed", phase=None,
                      finished_at=int(time.time()),
                      error="Something went wrong: %s" % e)
        notify.send("failed", title=row.get("title") or "A disc", body=str(e))
    finally:
        _worker_jobs.discard(job_id)
        _cancel.pop(job_id, None)


# ─────────────────────────────── boot recovery ───────────────────────────────

def recover():
    """Resolve anything that was mid-flight when the power went (D4).

    A rip cannot be resumed -- MakeMKV has no such notion -- but a *transfer* can be
    retried, because the file it was sending is still on the card. Distinguishing the
    two is the difference between "we lost your forty minutes" and "carrying on".
    """
    for job in db.list_jobs(states=db.INTERRUPTIBLE, limit=50):
        local = job.get("local_path")
        if job["state"] in ("transferring", "verifying") and local and os.path.exists(local):
            log.info("Job %d was interrupted mid-transfer; the sender will pick it up.",
                     job["id"])
            db.update_job(job["id"], state="transferring",
                          phase="Waiting to send to your library",
                          bytes_sent=0, bytes_verified=0,
                          attempts=(job.get("attempts") or 0) + 1)
            continue
        plan = db.episode_plan(job)
        read = [r for r in season_rows(plan) if r.get("state") in ("ripped", "done")
                and (r.get("state") == "done"
                     or (r.get("path") and os.path.exists(r["path"])))]
        if job.get("kind") == "tv" and read:
            # A season keeps what it had read. Found 2026-10-12: the box froze seven
            # episodes into a thirteen-episode disc, and this used to delete the seven
            # (it only failed to because the share was not mounted yet). Kept, a
            # re-insert reads the other six -- `_resume_partial`.
            left = [r for r in season_rows(plan) if r not in read]
            log.info("Job %d was interrupted mid-season; keeping %d read episodes.",
                     job["id"], len(read))
            db.update_job(
                job["id"], state="failed", phase=None, finished_at=int(time.time()),
                error="The box stopped partway through. The %d episode%s it had read "
                      "are kept — put the disc back in and Riparr reads the other %d."
                      % (len(read), "" if len(read) == 1 else "s", len(left)))
            continue
        log.info("Job %d was interrupted mid-rip and can't be resumed.", job["id"])
        db.update_job(
            job["id"], state="failed", phase=None, finished_at=int(time.time()),
            error="The power went out partway through. Nothing was left in your "
                  "library — put the disc back in to start it again.")
        _cleanup_staging(job)


def resume_transfer(job_id):
    """Retry a failed job whose rip is still on the card. Cheap; no re-read."""
    job = db.get_job(job_id)
    if not job:
        return False, "No such job."
    local = job.get("local_path")
    if not local or not os.path.exists(local):
        return False, "That rip is no longer on the card, so it has to be re-ripped."
    # Straight to the sender. Routing this through the rip worker's queue would make
    # a re-send block the drive, which is exactly what early eject exists to prevent.
    db.update_job(job_id, state="transferring", phase="Waiting to send to your library",
                  error=None, bytes_sent=0, bytes_verified=0, finished_at=None,
                  attempts=(job.get("attempts") or 0) + 1)
    _send_wake.set()
    return True, "Retrying the transfer."


def _reverify_season(job, plan, share, mode):
    """Re-check every episode of a season against the share.

    Reports as one stage covering the lot rather than one per episode: History has one
    row for this job, and six `verify` entries against it would make the stage timings
    meaningless for every other job they are averaged with.
    """
    rows = [e for e in (plan.get("episodes") or []) + (plan.get("extras") or [])
            if e.get("state") == "done" and e.get("remote_name")]
    if not rows:
        return False, "Riparr doesn't know where the episodes on this one landed."
    job_id = job["id"]

    def run():
        transport = SH.Transport(share)
        db.stage_start(job_id, "verify")
        failed = []
        for n, row in enumerate(rows, 1):
            db.update_job(job_id, state="verifying", error=None, bytes_verified=0,
                          phase="Checking %s — %d of %d"
                                % (episode_label(row), n, len(rows)))
            local = row.get("path")
            if not local or not os.path.exists(local):
                failed.append("%s is no longer on the card" % episode_label(row))
                continue
            try:
                r = SH.verify_remote(transport, row["remote_name"], local, mode=mode)
            except Exception as e:
                r = {"ok": False, "error": str(e)}
            if not r.get("ok"):
                failed.append("%s: %s" % (episode_label(row), r.get("error")))
            db.update_job(job_id, stage_pct=round(n / float(len(rows)), 4))
        db.stage_end(job_id)
        done_at = job.get("finished_at") or int(time.time())
        if failed:
            db.update_job(job_id, state="failed", phase=None, stage_pct=None,
                          finished_at=done_at,
                          error="Verification failed again: %s" % "; ".join(failed))
            log.warning("Job %d failed re-verification: %s", job_id, "; ".join(failed))
            return
        db.update_job(job_id, state="done", phase=None, error=None, stage_pct=None,
                      verified_mode=mode, finished_at=done_at)
        if job.get("fingerprint"):
            db.record_disc(job["fingerprint"], ripped_at=done_at, job_id=job_id,
                           title=job.get("title"), label=job.get("disc_label"))
        log.info("Job %d: %d episodes re-verified (%s).", job_id, len(rows), mode)

    threading.Thread(target=run, name="riparr-reverify", daemon=True).start()
    return True, ("Checking %d episodes against your library." % len(rows))


def reverify(job_id, mode="quick"):
    """Re-check a job's file against the share. No disc, no re-rip.

    Runs on its own thread and writes its progress to the job like any other stage, so
    the History row shows it happening and the timings gain another `verify` run. The
    job's recorded state is left alone until it finishes: a `done` job being re-checked
    is still done, and a `failed` one becomes done only if the check now passes.
    """
    job = db.get_job(job_id)
    if not job:
        return False, "No such job."
    local = job.get("local_path")
    if not local or not os.path.exists(local):
        return False, ("The staged copy is gone, so there is nothing to compare "
                       "against. Re-rip the disc to check it.")
    share, _ = db.destination(job.get("kind") or "movie")
    if not share:
        return False, "There's no library share configured."
    if db.active_job():
        return False, "Riparr is busy with a disc. Try again when it's finished."

    # A season job has many files and one row in History, so re-checking it means
    # re-checking all of them. Each episode carries the name it was written under, so
    # this needs no template rendering and cannot drift from where the files went.
    plan = db.episode_plan(job)
    if (job.get("kind") == "tv") and plan.get("episodes"):
        return _reverify_season(job, plan, share, mode)

    name = _remote_name(job)
    if not name:
        return False, "Riparr doesn't know where this one landed."

    def run():
        transport = SH.Transport(share)
        db.stage_start(job_id, "verify")
        db.update_job(job_id, state="verifying", bytes_verified=0, error=None,
                      phase=("Checking the size on your library" if mode == "quick"
                             else "Reading it back to check every byte"))

        def progress(done, total):
            db.update_job(job_id, bytes_verified=done,
                          stage_pct=round(done / total, 4) if total else None)

        try:
            if job.get("output") in (MU.MUSIC, MU.FILES):
                r = _check_music(transport, name, local,
                                 db.album_plan(job).get("sent"),
                                 _backup_verify_mode(mode, local), progress)
            elif job.get("output") == BACKUP:
                r = SH.verify_remote_tree(transport, name, local, progress=progress,
                                          mode=_backup_verify_mode(mode, local))
            else:
                r = SH.verify_remote(transport, name, local, progress=progress,
                                     mode=mode)
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        db.stage_end(job_id)
        # `finished_at` is when the *rip* finished, and it is what History dates the row
        # by. Re-checking a rip from last week does not make it a rip from just now, so
        # this only fills it in when it was never set.
        done_at = job.get("finished_at") or int(time.time())
        if r.get("ok"):
            db.update_job(job_id, state="done", phase=None, error=None,
                          verified_mode=r.get("mode") or mode,
                          finished_at=done_at, stage_pct=None)
            # Reaching `done` has to mean the same thing however a job got here.
            # `_finish` marks the disc as ripped and this did not, so a job rescued by
            # Retry verification left its disc recorded but never *ripped* -- and
            # putting that disc back in would have started the whole rip again instead
            # of being refused. Found on the Blu-ray of Arthur Christmas, which spent
            # 26 minutes ripping and was still offering to do it a second time.
            if job.get("fingerprint"):
                db.record_disc(job["fingerprint"], ripped_at=done_at,
                               job_id=job_id, title=job.get("title"),
                               label=job.get("disc_label"))
            log.info("Job %d re-verified (%s).", job_id, mode)
        else:
            db.update_job(job_id, state="failed", phase=None, stage_pct=None,
                          finished_at=done_at,
                          error="Verification failed again: %s" % r.get("error"))
            log.warning("Job %d failed re-verification: %s", job_id, r.get("error"))

    threading.Thread(target=run, name="riparr-reverify", daemon=True).start()
    return True, ("Checking the size on your library."
                  if mode == "quick" else
                  "Reading the whole file back. This takes about as long as the "
                  "upload did.")


def _remote_name(job):
    """The share-relative path this job's file was written to.

    Recorded by `_transfer`, because it is the only place that knows it for certain.
    Jobs that predate the column fall back to the tail of `dest_path`, which is the
    same string with the share prefix on the front -- correct for every transport
    whose `describe()` is "//host/share/" + name.
    """
    name = job.get("remote_name")
    if name:
        return name
    dest = job.get("dest_path") or ""
    _, folder = db.destination(job.get("kind") or "movie")
    at = dest.find("/%s/" % folder) if folder else -1
    return dest[at + 1:] if at >= 0 else None


# ─────────────────────────────── the worker ───────────────────────────────

def _loop():
    while not _stop.is_set():
        job = db.next_queued_job()
        if not job:
            _wake.wait(5)
            _wake.clear()
            continue
        try:
            _run_job(job)
        except Exception as e:
            log.exception("Worker error on job %s: %s", job.get("id"), e)
            db.update_job(job["id"], state="failed", finished_at=int(time.time()),
                          error="Something went wrong: %s" % e)


def _send_loop():
    """Push finished rips from the card to the library, alongside whatever is ripping.

    A second worker, and only a second one: the drive can read one disc at a time and
    the network can sensibly push one file at a time, but those are different
    resources and tying them together is what made a user wait twenty minutes with
    their next disc in hand. The rip worker hands over here the moment the tray opens.
    """
    while not _stop.is_set():
        job = db.next_sending_job(exclude=_worker_jobs)
        if not job:
            _send_wake.wait(5)
            _send_wake.clear()
            continue
        _send_one(job)


def _send_one(job):
    s = _settings()
    cancel_ev = threading.Event()
    _cancel[job["id"]] = cancel_ev
    local = job.get("local_path")
    try:
        if not local or not os.path.exists(local):
            raise RipFailed("The rip is no longer on the card, so it has to be "
                            "re-ripped.")
        # A season job's `local_path` is the directory the episodes are in, not a file.
        # Handing that to `_transfer` gets the size of a directory entry and uploads it,
        # which is how a resumed season disc would have "succeeded" with a 96-byte MKV.
        # `_transfer_season` skips the rows already marked done, so a reboot in the
        # middle of a season sends only what is left.
        plan = db.episode_plan(job)
        if (job.get("kind") == "tv") and plan.get("episodes"):
            job["_plan"] = plan
            transport, folder, local = _transfer_season(job, s, local, cancel_ev)
            _finish_season(job, s, transport, folder, local, sent_from_card=True)
            return
        if job.get("output") in (MU.MUSIC, MU.FILES):
            job["_album"] = db.album_plan(job)
            transport, name, local = _transfer_music(job, s, local, cancel_ev)
            _verify_music(job, s, transport, name, local)
            _finish_music(job, s, transport, name, local, sent_from_card=True)
            return
        job["_year"] = job.get("year") or _split_year(job.get("title") or "")[1]
        if job.get("output") == BACKUP:
            transport, name, local = _transfer_backup(job, s, local, cancel_ev)
            _verify_backup(job, s, transport, name, local)
        else:
            transport, name, local = _transfer(job, s, local, cancel_ev)
            _verify(job, s, transport, name, local)
        _finish(job, s, transport, name, local, sent_from_card=True)
    except Cancelled:
        log.info("Job %d cancelled while sending.", job["id"])
        db.stage_end(job["id"])
        db.update_job(job["id"], state="cancelled", phase=None,
                      finished_at=int(time.time()), error="Cancelled")
    except RipFailed as e:
        log.error("Job %d failed while sending: %s", job["id"], e)
        db.stage_end(job["id"])
        db.update_job(job["id"], state="failed", phase=None,
                      finished_at=int(time.time()), error=str(e))
        notify.send("failed", title=job.get("title") or "A disc", body=str(e))
    except Exception as e:
        log.exception("Job %d hit an unexpected error while sending", job["id"])
        db.stage_end(job["id"])
        db.update_job(job["id"], state="failed", phase=None,
                      finished_at=int(time.time()),
                      error="Something went wrong: %s" % e)
        notify.send("failed", title=job.get("title") or "A disc", body=str(e))
    finally:
        _cancel.pop(job["id"], None)


def sweep_incoming():
    """Clear `.riparr-incoming/job-N` folders that nothing will ever come back for.

    A box that froze mid-write leaves the file it was writing on the share, and the NAS
    keeps it open for a connection that died with the box -- so the cleanup at the time
    fails ("Input/output error") and nothing ever tries again. Found twice on 2026-10-13:
    5 GB half-episodes sitting in the hidden folder long after their seasons were filed.
    Run at start-up and after every finished job; whatever still refuses is tried again
    next time.

    Only the share's incoming folder: the card's copies are kept on purpose (D6). And
    only folders whose job is finished with (done, cancelled), superseded by another job
    that carried it on, or unknown -- never a failed season's read episodes that are
    waiting for the disc to go back in, and never anything in flight.
    """
    removed = 0
    for kind in db.KINDS:
        base = os.path.join(_library_root(kind), ".riparr-incoming")
        try:
            names = os.listdir(base)
        except OSError:
            continue                         # not mounted, or nothing there
        for name in names:
            m = re.match(r"^job-(\d+)$", name)
            if not m:
                continue
            job = db.get_job(int(m.group(1)))
            if job and job["state"] not in ("done", "cancelled", "failed"):
                continue
            if job and job["state"] == "failed" and "Carried on by job" not in (
                    job.get("error") or ""):
                plan = db.episode_plan(job)
                if any(r.get("state") == "ripped" and r.get("path")
                       and os.path.exists(r["path"]) for r in season_rows(plan)):
                    continue                 # kept for the disc going back in
            path = os.path.join(base, name)
            shutil.rmtree(path, ignore_errors=True)
            if not os.path.exists(path):
                removed += 1
                log.info("Cleared leftover %s", path)
    return removed


def start():
    os.makedirs(STAGING, exist_ok=True)
    recover()
    try:
        sweep_incoming()
    except Exception as e:
        log.warning("Couldn't sweep the incoming folders: %s", e)
    threading.Thread(target=_loop, name="riparr-rip", daemon=True).start()
    threading.Thread(target=_send_loop, name="riparr-send", daemon=True).start()
    threading.Thread(target=_watch_discs, name="riparr-disc-watch", daemon=True).start()
    log.info("Rip engine started.")


def stop():
    _stop.set()
    _wake.set()
    _send_wake.set()
