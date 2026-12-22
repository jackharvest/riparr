#!/usr/bin/env python3
"""Uploading a KEYDB.cfg: what is taken, what is refused, and that it never comes back.

Every entry in here is made up -- the format with zeros in it. Run through the real API,
because the interesting parts are at its edges: an upload that lies about its length, one
that is refused half way and must leave the old file alone, a signed-out request.

Run: python3 server/keydb.test.py
"""
import http.cookiejar
import io
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

_tmp = tempfile.mkdtemp(prefix="riparr-keydb-test-")
os.environ["RIPARR_DB"] = os.path.join(_tmp, "test.db")
os.environ["RIPARR_APPLIANCE"] = "0"
os.environ["HOME"] = _tmp

import uvicorn  # noqa: E402
from riparr import db, diagnostics, keydb, main, makemkv as MK  # noqa: E402

failures = []


def check(name, got, want):
    if got == want:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s: got %r, wanted %r" % (name, got, want))
        failures.append(name)


db.init()
srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=0, log_level="error"))
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
port = sock.getsockname()[1]
threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True).start()
while not srv.started:
    time.sleep(0.05)
base = "http://127.0.0.1:%d" % port
opener = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method, path, body=None, who=opener, headers=None):
    req = urllib.request.Request(base + path, data=body, method=method,
                                 headers=headers or {})
    try:
        with who.open(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


DISC = "0x%040X = A Film (A Film) | D | 2020-01-01 | V | 0x%s | ; MKBv0\n"
GOOD = ("; a comment\n\n| DK | DEVICE_KEY 0x0 | DEVICE_NODE 0x0 ; made up\n"
        + "".join(DISC % (n, "5EC2E7" + "0" * 26) for n in range(3))).encode()
URL = "/api/makemkv/keydb"
where = os.path.join(_tmp, ".MakeMKV", "KEYDB.cfg")

print("signing in")
SIGNUP = json.dumps({"username": "me", "password": "correct-horse"}).encode()
JSON = {"Content-Type": "application/json"}
check("an account", call("POST", "/api/setup/user", SIGNUP, headers=JSON)[0], 200)
check("signed out, it is refused", call("PUT", URL, GOOD, urllib.request.build_opener())[0],
      401)
check("and nothing was written", os.path.exists(where), False)

print("a good file")
check("none to begin with", call("GET", URL)[1]["present"], False)
code, got = call("PUT", URL, GOOD)
check("taken", (code, got["present"], got["discs"], got["keys"]), (200, True, 3, 1))
check("it is where MakeMKV looks", open(where, "rb").read(), GOOD)
check("and only the service can read it", stat.S_IMODE(os.stat(where).st_mode), 0o600)
crlf = b"\xef\xbb\xbf" + GOOD.replace(b"\n", b"\r\n") + "0x{:040X} = Ça | V | 0x0\r\n".format(
    9).encode("latin-1")
check("Windows line ends and any encoding are fine", call("PUT", URL, crlf)[1].get("discs"), 4)
call("PUT", URL, GOOD)

print("files that are something else leave it alone")
z = io.BytesIO()
with zipfile.ZipFile(z, "w") as f:
    f.writestr("KEYDB.cfg", GOOD)
for name, body, word in (
        ("a zip", z.getvalue(), "Unpack it first"),
        ("an empty file", b"\n\n", "empty"),
        ("a picture", b"\x89PNG\r\n\x1a\n\0\0\0\r" + os.urandom(500), "text file"),
        ("a web page", b"<!doctype html>\n<p>Not found</p>\n", "doesn't look like"),
        ("a log with one lucky line", b"hello\n" * 500 + GOOD, "doesn't look like")):
    code, got = call("PUT", URL, body)
    check(name, (code, word in got["detail"]), (400, True))
had = keydb.MAX_BYTES
keydb.MAX_BYTES = 1000
check("too big, by its own account", call("PUT", URL, GOOD * 9)[0], 400)


def pieces():
    for _ in range(50):
        yield GOOD


try:
    code = call("PUT", URL, pieces())[0]
except urllib.error.URLError:
    code = 400                   # it hung up before all of it was sent
check("too big, and not saying so", code, 400)
keydb.MAX_BYTES = had
had, keydb.ROOM_LEFT = keydb.ROOM_LEFT, 2 ** 60
check("no room on the card", "room" in call("PUT", URL, GOOD)[1]["detail"], True)
keydb.ROOM_LEFT = had
check("the old one is untouched", open(where, "rb").read(), GOOD)
check("and nothing was left lying about", os.listdir(os.path.dirname(where)), ["KEYDB.cfg"])

print("it never comes back out")
check("the status has no contents", "5EC2E7" in json.dumps(call("GET", URL)[1]), False)
_, blob = diagnostics.build()
with zipfile.ZipFile(io.BytesIO(blob)) as f:
    check("nor do the diagnostics", any(b"5EC2E7" in f.read(n) or "KEYDB" in n
                                        for n in f.namelist()), False)

print("a data folder of its own")
other = os.path.join(_tmp, "mkv data")
os.mkdir(other)
MK._write_conf(MK.settings_conf_path(), "app_DataDir", other)
call("PUT", URL, GOOD)
check("is followed", os.listdir(other), ["KEYDB.cfg"])
check("removed", call("DELETE", URL)[1]["present"], False)
check("and gone", os.listdir(other), [])
check("removing nothing is fine", call("DELETE", URL)[0], 200)

print()
if failures:
    print("FAILED: %s" % ", ".join(failures))
    sys.exit(1)
print("All KEYDB checks passed.")
