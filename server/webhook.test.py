#!/usr/bin/env python3
"""The "a rip finished" webhook carries enough to start an encode with.

A person can read "It's in your library at ..."; a script on another machine needs the
path, as it is inside the share, for every shape a rip comes in. A real HTTP listener
receives what Riparr really sends, and each file it is told about has to exist.

Run: python3 server/webhook.test.py
"""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

_tmp = tempfile.mkdtemp(prefix="riparr-hook-test-")
os.environ["RIPARR_DB"] = os.path.join(_tmp, "test.db")
os.environ["RIPARR_APPLIANCE"] = "0"
os.environ["RIPARR_MOCK_FAST"] = "1"
os.environ["RIPARR_LIBRARY_MOUNT"] = "/tmp/riparr-mock-share/nas/Media"

from riparr import db, notify, rip, shares as SH  # noqa: E402

failures = []


def check(name, got, want):
    if got == want:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s: got %r, wanted %r" % (name, got, want))
        failures.append(name)


got = []


class Listener(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        got.append(json.loads(body))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


srv = http.server.HTTPServer(("127.0.0.1", 0), Listener)
threading.Thread(target=srv.serve_forever, daemon=True).start()

db.init()
db.set("setup_complete", True)
db.set("tv_metadata", False)
db.set("on_season_disc", "auto")
db.set("verify_mode", "quick")
db.set("webhook_url", "http://127.0.0.1:%d/" % srv.server_port)
db.set("notify_events", ["done"])


def finished(label, content, path="Media", **settings):
    """Rip a disc the way the worker does; the one webhook that came of it."""
    del got[:]
    shutil.rmtree(SH.MOCK_SHARE_ROOT, ignore_errors=True)
    os.makedirs(os.environ["RIPARR_LIBRARY_MOUNT"], exist_ok=True)
    for row in db.list_shares():
        db.delete_share(row["id"])
    db.add_share("Media", "nas", path, None, None, make_default=True)
    os.environ["RIPARR_MOCK_LABEL"] = label
    os.environ["RIPARR_MOCK_CONTENT"] = content
    for k, v in settings.items():
        db.set(k, v)
    job_id = db.create_job(state="queued", disc_label=label, fingerprint="fp-" + label)
    rip._run_job(db.get_job(job_id))
    if db.get_job(job_id)["state"] == "transferring":
        rip._send_one(db.get_job(job_id))
    check("the job is done", db.get_job(job_id)["state"], "done")
    end = time.time() + 5
    while not got and time.time() < end:
        time.sleep(0.02)
    check("one webhook", len(got), 1)
    return got[0] if got else {"job": {}}


def on_share(rel):
    return os.path.exists(os.path.join(SH.MOCK_SHARE_ROOT, "nas", "Media", rel))


for mode in ("burst", "direct"):
    print("a film, %s" % mode)
    m = finished("THE_MATRIX", "movie", transfer_mode=mode)
    j = m["job"]
    check("the old fields are still there", (m["event"], m["title"], "body" in m,
                                             "hostname" in m), ("done", "The Matrix", True, True))
    check("what it is", (j["type"], j["title"], j["share"]),
          ("movie", "The Matrix", "//nas/Media"))
    check("its path, inside the share", j["path"], "Movies/The Matrix/The Matrix.mkv")
    check("which is the one file", (j["files"], on_share(j["path"])), ([j["path"]], True))

print("a library in a folder of its share")
j = finished("THE_MATRIX", "movie", path="Media/Video", transfer_mode="burst")["job"]
check("the folder is part of the path", j["path"],
      "Video/Movies/The Matrix/The Matrix.mkv")
check("and it is there", on_share(j["path"]), True)

print("a season")
j = finished("SAMURAI_JACK_S1_D1", "tv", transfer_mode="direct")["job"]
check("what it is", (j["type"], j["season"]), ("tv", 1))
check("path is the folder", os.path.isdir(os.path.join(
    SH.MOCK_SHARE_ROOT, "nas", "Media", j["path"])), True)
check("with every episode in files", (len(j["files"]) > 1, all(map(on_share, j["files"])),
                                      all(f.startswith(j["path"] + "/") for f in j["files"])),
      (True, True, True))

print("a full disc backup")
j = finished("THE_MATRIX_2", "movie", rip_mode="backup")["job"]
check("what it is", j["type"], "backup")
check("path is there", on_share(j["path"]), True)

print("the test button")
del got[:]
check("sends", notify.test("webhook")["ok"], True)
check("something shaped like the real thing, called a test",
      (got[0]["event"], set(got[0]["job"]) == set(j)), ("test", True))

print()
if failures:
    print("FAILED: %s" % ", ".join(failures))
    sys.exit(1)
print("All webhook checks passed.")
