# Changelog

What changed, in the order it changed, in terms of what you'd actually notice.

The section for each version is pulled straight into that version's release notes, so
this file is the release notes. Write it for somebody who wants to know whether to
bother updating.

---

## 0.9.0

**Riparr runs in Docker,** on Unraid or any Linux server with an optical drive. There is
[a new guide page](https://github.com/jackharvest/riparr/blob/main/docs/guide/09-docker.md). A folder on the same computer can be the
library, with no network share needed. It has only been tried with a simulated drive so
far, so if you use it with a real one, please say how it goes.

**Upload a KEYDB.cfg from the web page.** Settings, General, under MakeMKV. For 4K discs,
when MakeMKV can't fetch the keys by itself.

**The finished-rip webhook says which files it made and where,** so another computer can
pick them up and encode them. The settings reference has the details.

**A disc you already have is refused at once.** The page used to hang, for minutes on some
drives, while the drive's light blinked.

**MQTT's eject button closes an open tray,** like the page's. Thanks to Maxklos.

**A guide for boards that already run Debian,** and one for an Orange Pi Zero 2W that shows
a red light and nothing else.

**Preparer:**

- **Linux: it starts on more than the newest Ubuntu.** 0.8.0 stopped with "OPENSSL_3.3.0 not
  found" on Ubuntu 24.04 and Mint 22. It is for Ubuntu 22.04, Mint 21, Debian 12 or anything
  newer. If yours doesn't open, it can't update itself: download it again.
- **Windows: Raspberry Pi cards.** Writing one could end in "contents don't match" or
  "Access is denied", because Windows opened the card halfway through. The card now stays
  hidden from Windows until it is written and checked.
- **Windows: it can update itself.** Until now it closed and nothing was replaced, so this
  one time, download the new version yourself. The part that did it was a hidden script,
  the kind of thing antivirus programs object to, and it's gone.
- **It no longer hangs** when a box stops answering during setup, when Windows is asked to
  forget an old card's key, or on a Mac or Linux PC with a network share that has gone
  away.
- **Mac: cards in a built-in SD slot are found.** Thanks to michaellunzer.
- **Orange Pi Zero 2W: a second choice of system,** Armbian's 2025 release, for boards that
  won't start the current one.

---

## 0.8.0

**Choose which languages a rip keeps.** The four Tracks settings now work: audio
languages, subtitle languages, forced subtitles and commentary. Out of the box every track
is still kept. A disc with none of the languages you asked for keeps all its audio, so
nothing comes out silent.

**The film and the whole disc, from one insert.** Set Titles to **Main title and full disc
backup** and Riparr rips the film or season, then backs up the disc, then ejects. Backups
can also be saved as **one ISO file**. Either way it's the whole disc: menus, extras and
all, with the copy protection removed.

**Updating from the web page works again when it stopped with "Permission denied:
'/opt/riparr/packaging'".** It could also leave the box half updated while saying nothing
had changed. A failed update now puts everything back. *If you're seeing that error, the
old updater can't fix itself: update once with the Preparer's "Set up a box that's already
running".*

**A Blu-ray backup that lost a file now fails instead of passing.** If the library stopped
answering partway through, MakeMKV dropped that file and said it had finished.

**The wrong title with a changed minimum length.** With **Minimum title length** set above
120 seconds, a rip could take a different title from the one chosen.

**DVD box sets are read properly.** Premieres aren't mistaken for a play-all, cut-down
copies aren't numbered as episodes, bonus discs and finale discs go where they belong, and
a film that looked like two episodes is a film. A disc MakeMKV can't read stops with the
reason instead of becoming an ISO of zeros. An optional TMDB key matches Jellyfin's and
Plex's episode numbers. Thanks to JKutac.

**On the episode plan:** changing the first episode, season or show renames the episodes
too, any disc can be **filed as a film** instead, and a row can be marked as a special.
Names you typed stay.

**MQTT and Home Assistant.** Settings, Connect, MQTT. Job, progress, drive, library,
temperature and health, plus an Auto Rip switch and an eject button. Off until you name a
broker. Thanks to Maxklos.

**Eject closes the tray too.** With the tray open the button reads **Close tray**. Thanks to
Maxklos.

**The Status LED section is gone.** It was left over from hardware that was never built.
Thanks to Maxklos.

**Older NASes:** a share that refuses the usual options ("Invalid argument") is tried again
with plainer ones.

**A guide for external USB drives,** and clearer advice when a drive isn't found.

**Preparer:**

- **Windows: "Access is denied" on a card that's been used before.** You don't have to wipe
  the card first any more. Settings are also written when Windows gives the card no drive
  letter.

---

## 0.7.2

**Accented names reach your library intact.** Umlauts and other accented letters came
out mangled in file names (`Ã¼` instead of `ü`), and the rip then failed its check.
Thanks to Maxklos. Restart the box once after updating so its shares reconnect this
way. Files that were already saved with a mangled name keep it.

**Several discs waiting for a name no longer get mixed up.** With more than one waiting,
the button on one disc could read another disc's boxes, so filing it failed with "Give it
a season number" or "That order doesn't list the same episodes". Each disc now uses its
own form. Thanks to Maxklos.

**Folders can be typed with backslashes.** `Riparr\Movies` in a folder box is now read as
`Riparr/Movies`. Before, the rip ran and then failed with "Invalid argument". If you
already have one saved, updating fixes it.

**A Wi-Fi name with a space no longer stops the installer.**

**The Tracks settings say they don't work yet.** Audio languages, subtitle languages,
forced subtitles and commentary are saved but don't change a rip. The page and the guide
now say so.

**Preparer:**

- **Linux and Windows: updating from inside the app.** The download was deleted as the
  window closed, before it could be installed. The old version can't fix itself, so
  download 0.7.2 by hand this once.

---

## 0.7.1

**Shares on older NASes now connect.** Riparr used to try SMB 3.1.1, 3.0 and 2.1 when
connecting a share, and nothing older. NASes running an older Samba (Buffalo
LinkStations, older WD and Zyxel units) speak SMB 2.0 at most, so the share's **Test**
passed while the share itself never connected, and the page said the NAS was "probably
asleep". Riparr now tries down to SMB 2.0, and SMB 1 as a last resort.

**Data discs get their own share connected.** If data discs went to a different share
from your films, that share was never connected, and data discs always went to the SD
card first.

**When a share won't connect, the page says why.** A wrong password, a share name the
NAS doesn't have, an SMB version mismatch, or a NAS that isn't answering each get their
own message under the share. Before, they all read "probably asleep". **Reconnect** also
no longer says "Reconnected" while some of your shares are still down.

**Download diagnostics.** One file to send when you need help, from **System → Log
Files** or from under a share that won't connect. It has the logs, every attempt to
connect a share with the NAS's own error, and whether the box can reach your NAS by name
and on which ports. Passwords, keys and tokens are taken out before it's written, and
nothing is sent anywhere unless you send it.

**Preparer:**

- **Linux: the window no longer opens blank.** On some machines (older Intel and NVIDIA
  graphics especially) the Preparer showed its title bar and nothing inside. It now
  turns off the two graphics features in the system's web view that cause that.
- **The Preparer keeps a log.** `preparer-log.txt` in your `riparr-build` folder, with
  the previous run kept beside it. If the Preparer won't start, that is the file to send.

---

## 0.7.0

**TV seasons on Blu-ray, tested on real discs.** The first fidelity tests with real
Blu-ray TV box sets are passing: every season of Samurai Jack and Avatar: The Last
Airbender's Book One and Book Two. Put a season disc in and each episode comes out as
its own file, in the order the disc plays them, named and numbered for Plex and
Jellyfin. Disc 2 carries on where disc 1 stopped. Put disc 3 in before disc 2 and it's
ripped anyway, then filed by itself as soon as disc 2 is done.

**TV on DVD gets checked by you before it's filed.** DVDs come from an older, more
archaic way of building disc menus, and they don't keep a reliable record of what order
the episodes go in. So a DVD season is ripped and ejected as usual, then waits on the
Queue page for you to confirm the order before anything lands in your library. If you'd
rather it guessed, set **When Riparr isn't sure about a season** to *Never*.

**Episode names are double-checked.** TVmaze names the episodes and Wikidata checks
them. When the two agree, the plan says so. When they disagree about the show, or count
the season differently, the filing waits for you instead of guessing.

**The details a real box set throws at you:**

- Two shows with the same name (the 2005 Avatar and the 2024 one) are told apart by
  episode length and season count.
- A disc called "Book One" or "Volume 2" is read as a season, and the disc's own full
  name is used instead of its 32-character label.
- Commentary-only copies of an episode are skipped. You get the version with the real
  soundtrack, and the commentary comes along as an extra track when the disc has one.
- Two episodes stored as one video are filed as one file, like `S02E12-E13`, carrying
  both episode names.
- Bonus episodes and featurettes are offered as extras. Tick them and they go in the
  show's Featurettes folder.
- A single episode that fails to rip costs that episode, not the season. Put the disc
  back in and only what's missing is read.

**Auto Rip by kind of disc.** Settings has a row each for films, TV seasons, music CDs
and data discs: rip it, show me first, or leave it alone. Films and TV can bring their
extras along too.

**Data discs are saved as ISO images,** in a Data folder with its own destination.

**The box looks after itself.**

- **Keep the box cool** holds the Orange Pi at a lower clock while it reads a disc. It
  costs nothing in rip speed and keeps it well clear of its temperature limit. A hot box
  pauses between episodes to cool down.
- A frozen box now reboots itself, and takes riparr.local back afterwards instead of
  turning up as riparr-2.local.
- On the Orange Pi Zero 2W, Bluetooth is switched off. It shares a chip with the Wi-Fi,
  and it was taking the Wi-Fi down with it.
- Half-written files left on your share by a crash are cleaned up.

## 0.6.1

**Pick your format and quality for music CDs.** Settings → Ripping → Music CDs now offers
FLAC, ALAC (Apple Music), WAV, MP3, AAC, Opus and Ogg Vorbis, each with its own quality
choices: MP3 at VBR V0 or V2 or a constant 128 to 320 kbps, AAC from 128 to 320 kbps,
and so on. AAC and ALAC need an extra download of about 150 MB, which the box fetches
by itself the first time you rip in one of them.

**"When a disc can't be identified" now covers CDs.** Set it to Ask me and a CD nothing
recognises asks for "Artist - Album" instead of being saved as Unknown Album. Skip
leaves it alone. The name you give is remembered if the CD comes back.

**A rip never picks up leftovers from an older one.** After restoring an older backup
of your settings, a new rip could end up with files from a previous rip mixed into it.

**Garbled names on burned CDs are ignored** instead of becoming an artist called "?".

## 0.6.0

**Music CDs.** Put a CD in and it comes out as an album in your library: one FLAC per
track, named and tagged from MusicBrainz, with the album cover beside the tracks and
inside each file. Store-bought and burned CDs both work. A burned CD MusicBrainz doesn't
know is named from the names written on the disc, if it has them, and otherwise saved as
"Unknown Album" so nothing gets turned away. A burned data CD full of MP3s is copied
over as it is.

**Music has its own place.** Settings → Library has a Music row next to Films and
Television, so albums can go to the share your music server reads. Settings → Ripping
has the rest: MP3 instead of FLAC, MusicBrainz on or off, cover art on or off.

**A two-CD album lands in one folder,** numbered 1-01, 2-01 and so on.

**A scratched track costs that track, not the album.** The job tells you which track
couldn't be read, and putting the disc back in tries again instead of being refused as a
duplicate.

The box installs its CD tools by itself a couple of minutes after this update. A CD put
in before then waits for them.

## 0.5.0

**Full disc backups.** Settings → Ripping → Titles → **Full disc backup** keeps the whole
disc instead of one MKV: the `VIDEO_TS` or `BDMV` folder with the menus, extras and every
audio track, decrypted. It lands in your Movies folder where the film would have gone.
Jellyfin and Kodi play it as a disc, and you can make an ISO from it later. Blu-rays and
4K discs go through MakeMKV. DVDs use dvdbackup, which installs itself on the box a few
minutes after this update. Until it has, DVDs rip as MKV and the job tells you so.

**Raspberry Pi 3, 4 and 5.** The Preparer's board list now has the Pi 3 Model A+, 3
Model B, 3 Model B+, 4 / 400 and 5. They won't fit the printed case, but the card setup
is the same as every other board. All marked beta.

**Raspberry Pi cards set themselves up again.** Current Raspberry Pi OS stopped reading
the settings file the Preparer wrote, so a Pi card booted with no Wi-Fi and no login.
The Preparer now writes the files Raspberry Pi OS actually reads. That fixes the Zero 2 W
too.

**The Wi-Fi list matches your board.** On a 2.4 GHz-only board (the Pi Zero 2 W and the
Pi 3 Model B) the Preparer greys out networks its radio can't see.

**Staged rips keep their year.** A film you named with a year, like "Spirited Away
(2001)", lost the year if it was ripped to the card first and sent to your library later.

One thing to know on a Raspberry Pi: adding extra Wi-Fi networks from Settings → Network
isn't supported there yet. The network you set up with keeps working.

## 0.4.5

**The Linux Preparer works.** Before this, it closed the moment you opened it. It now
writes the card, finds the box and installs Riparr, the same as on a Mac or PC. It uses
the GTK and WebKit your desktop already has.

**Linux on ARM gets its own download**, for Raspberry Pi desktops and ARM laptops.

**Cards written on newer Ubuntu boot.** Ubuntu 25.10 and later ship a `dd` that can
write a damaged card while reporting success. The Preparer writes the card itself now,
and its read-back check reads the card rather than a copy in memory.

**Setup finds the box faster on busy networks.** If your box doesn't answer to its
name, setup goes looking for it by address. On a network with lots of devices that
search could run out of time before reaching the box. It's quicker now, and it tries
the address the box was last seen at first.

**Your SD card reader shows up on Linux** even when Linux doesn't report it as
removable hardware.

---

## 0.4.4

**The Preparer works on Windows, start to finish.** It writes the Orange Pi card, finds
the box on your network and installs Riparr on it, the same as on a Mac. Windows will
warn you that the app isn't commonly downloaded and that its publisher is unknown. It's
unsigned; choose Keep, then Yes.

**No more hanging at 100%.** After checking a freshly written card, the Preparer could
sit on "Checking the card" forever even though the card was done. That happened on Macs
too. It now moves straight on to the next step.

**Fresh installs start properly.** A new box could fail its first start with a
"readonly database" error. It doesn't any more.

**The window fits the screen on Windows**, at any display scaling, and the wording talks
about your PC rather than a Mac.

---

## 0.4.3

**The Windows Preparer can put MakeMKV on the card.** With the MakeMKV download in your
build folder, writing a card on Windows failed unless you were an administrator or had
Developer Mode on. It now works for everyone.

---

## 0.4.2

**Riparr reads the key from makemkv.com itself.** While GuinpinSoft isn't selling
licences, its purchase page publishes the current beta key, and that is now the first
place Riparr looks. It is their own site and it answers in about a second. The backup
key service is asked alongside it for the expiry date and as a second opinion, and the
forum, which can take minutes, only when those two don't settle it. Riparr renews a key
by itself only when makemkv.com or its forum stands behind it.

**No Buy button when there's nothing to buy.** When makemkv.com isn't selling licences,
the renewal message says so, and that their site asks everyone to use the free key for
now. When sales reopen, the Buy button comes back.

**No more false "The install stopped unexpectedly".** Installing or upgrading MakeMKV
could show that for a moment while it was working fine, and the page stopped following
the build. It no longer does.

---

## 0.4.1

**The MakeMKV key renews itself.** The free beta key runs out at the end of every month,
and until now a box stopped reading discs until somebody pasted in the new one. Riparr
now checks every six hours and, when GuinpinSoft publishes the next key, puts it in for
you. It only ever swaps a beta key for a beta key: a bought key is never touched, and if
the forum and the backup source disagree about the new key, nothing changes. You can
turn this off in **Settings → General**.

The next time you open the web page after a renewal, Riparr tells you once, along with a
link to buy MakeMKV. Riparr reads discs because of MakeMKV, and buying a licence is how
the people who make it get paid. A bought key also never runs out. Dismiss the message
and it stays away until the next renewal.

**MakeMKV 2.0.0, and a way to upgrade to it.** New boxes install 2.0.0. A box that
already has an older MakeMKV shows **MakeMKV 2.0.0 is available** under
**System → Updates** and **Settings → General**, with one button to upgrade. The build
runs on the box and takes about half an hour. The version you have keeps working until
the new one has finished building, and a disc going in while it builds is asked to wait.

**Installing MakeMKV from the web page works on every box.** It used to work only if the
Preparer had put the MakeMKV download on the card. Without it, the box had nothing to
download and gave up.

**The Preparer only copies the MakeMKV version the box will install.** An older download
in your build folder is left off the card instead of being copied and ignored. When it
finds a box that is already running, it also says if that box's MakeMKV or key is out of
date.

---

## 0.4.0

**TV box sets work.** Put a season disc in and Riparr rips every episode on it, in
order, numbered and named — instead of ripping one file and quietly discarding the rest,
which is what it did before.

Six titles of about the same length is a season disc, not a film with five decoys.
Riparr finds the episodes, throws out the "play all" title and the duplicate playlists
most discs carry, and works out what order the episodes go in.

**The order comes from the disc.** Most Blu-ray season discs carry a hidden "play all"
playlist, and it is the disc's own record of what order its episodes go in — so when
it's there, the order is a fact, not a guess, and Riparr gets it right without asking.
When it isn't there, Riparr falls back to the disc's playlist numbering and shows you
the plan before it rips anything.

**Episode names come from [TVmaze](https://www.tvmaze.com)**, which needs no account and
no API key.

**Disc order and broadcast order don't always agree,** and Riparr always keeps the
disc's. Firefly is the famous case — the disc opens with "Serenity", which aired second.
Riparr takes the sequence from the disc and only the names from the lookup, so you see
the disagreement on the plan, before anything is written, rather than a year later.
Changing **first episode** renumbers and renames the whole disc in one move.

**Correct the first disc of a season and the rest follow.** Riparr shows you the plan
once per season, on the first disc; disc two carries on from where disc one stopped with
nothing to answer.

The episode plan is a table, one row per file that will be written. Untick a duplicate,
move an episode with the arrows, type over a name, change where the numbering starts —
the numbers update as you go, so what's on screen is what will be written.

New settings under **Settings → Ripping → Television**: whether to look for season discs
at all, when to stop and show you the plan (the default asks only when Riparr isn't
sure), whether to look up episode names, and where specials go.

**The naming templates fill `{Season:00}`, `{Episode:00}` and `{EpisodeTitle}`,** which
the settings page has listed as "not yet" since the first release. A double-length
premiere or finale becomes `S01E01-E02` on its own, which is what Plex and Jellyfin read
as one file holding two episodes.

**Two things a season disc can do that Riparr still can't.** A season welded into a
single four-hour title gets ripped as one file — Riparr says so, but splitting it needs
MKVToolNix on another machine. And nothing here reads production or DVD ordering; the
disc's own order is what you get, which is usually what you want from a disc.

---

## 0.3.9

**A 3D Blu-ray no longer rips the 3D version by mistake.** A 3D disc carries both cuts
of the film at exactly the same length, and Riparr picked the longest title — so it
picked the 3D one, which is roughly twice the size and which most players will not use.
It now takes the smaller of two titles that are the same length, which is the 2D cut.
**Settings → Ripping → On a disc with a 3D version** switches it back if you want 3D.

**Riparr stops less.** "When a disc can't be identified" was one setting doing two
jobs — what to call the film, *and* which title on the disc is the film. So a 3D disc
stopped the queue and asked, saying the studio was probably hiding the real title,
which was not what was happening.

They are two settings now:

- **Ripping → When Riparr can't tell which title is the film.** New, and it defaults to
  **use the most likely one** rather than asking. Riparr remembers what you pick for a
  disc, so a wrong guess costs one correction, not one per disc.
- **Naming → When a disc can't be identified.** Now only about the name, and it now
  defaults to **use the disc label**. Most rips land somewhere that gets tidied later
  rather than straight into a library, and a folder you rename in ten seconds beats a
  queue that stopped overnight waiting for you.

**Both defaults only apply to a box that never set them.** If you have been through
setup, your existing choices stand — change them on those two pages if you want the new
behaviour.

**And when it does ask, it says which thing is unclear** — whether it can't name the
disc, or can't tell which title is the film, and whether the two titles it is looking at
are a 2D/3D pair rather than a studio hiding something.

---

## 0.3.8

**The page now waits for the box and reloads itself after an update.** It used to hand
back "Riparr is restarting" and then sit there showing the old version number, so the
only way to see whether it had worked was to reload by hand — which looks exactly like
the bug where it genuinely hadn't.

It covers the page while the box is away and comes back on the new version by itself.
A service restart is about two seconds and a whole-box restart about a minute, and it
now waits the right amount for each rather than always assuming the slow one.

**Also fixes the "restart it yourself" button never appearing.** On a box that can't
restart itself, the update is finished and one restart away — that case had a button and
the button was wired into the wrong place on the page, so nobody ever saw it.

---

## 0.3.7

**The Wi-Fi recovery is yours to tune now.** It was fixed at three minutes, which is a
guess about your network rather than a fact about it. **Settings → Network → If the
connection drops** has a switch, a number of minutes, and a separate switch for whether
Riparr may restart the box as a last resort.

Everything follows from the one number: it reconnects at **N** minutes, reloads the
Wi-Fi driver at **2N**, and restarts the box at **4N**.

**Shorten it if your access point changes channel often.** On 5 GHz the higher channels
are shared with radar, and an access point on one has to move when it detects any —
this board's Wi-Fi driver does not reliably follow, which leaves the box sitting on a
channel nothing is using. **Lengthen it if your router reboots on a schedule**, or the
box will spend its time recovering from outages that were going to end by themselves.

Changes apply within the minute; nothing needs restarting. And a restart still never
interrupts a rip — it waits for the disc.

---

## 0.3.6

**Fixes an update that failed with "Could not install packages due to an OSError".**
Nothing was wrong with the box, the virtualenv or the download — the update was being
run from a directory that no longer existed.

Riparr runs from `/opt/riparr/server`, and installing an update *moves* that directory
aside before putting the new one in place. A running program follows the directory it is
standing in, so Riparr ended up inside the backup copy — and the next update deleted that
backup, leaving it standing nowhere. Everything it then tried to run failed instantly,
including `pip`, so the update rolled itself back.

It now steps somewhere stable before it starts, which also protects rips: `makemkvcon`
would have failed the same way in the same window.

**If you already have a box in this state**, restart Riparr once from the account menu
before updating — that puts it back on solid ground. This release then prevents it
recurring.

This only bit boxes where the previous bug (0.3.5) stopped updates restarting, because
that is what left the old program running long enough to have its floor removed twice.

---

## 0.3.5

**In-place updates from the web page actually restart now.** They have been swapping the
code correctly and then not restarting, so the box kept serving the old version and the
page kept showing the old version number. The message said *"Riparr is restarting"* and
nothing was restarting.

The cause: Riparr runs as an unprivileged account and cannot restart itself — both
`systemctl restart` and `systemd-run` come back *Access denied*. The updater tried those
two and fell back to a backgrounded shell, which **exits 0 whether or not the command
inside it works**, with the refusal sent to `/dev/null`. So it always looked like it had
succeeded. Three updates in a row failed this way with three successes in the log.

Restarting now goes through a privileged request, like every other thing Riparr needs
root for. If that isn't installed yet it restarts the whole box instead, which works on
every box. And if neither is possible it **says so** and gives you a Restart button,
rather than claiming a restart it never arranged.

Nothing was ever lost to this. The new version was always correctly on the box — it just
wasn't running yet, and the next restart would have picked it up.

---

## 0.3.4

**System → Tasks now checks itself.** Riparr is two halves: the application, which
updates itself, and a set of systemd units and root-side scripts that mount your share,
recover the Wi-Fi and let the web page ask for privileged things. Riparr cannot update
that second half on its own — it runs unprivileged and cannot write a system file — so
until now the two could drift apart with nothing anywhere saying so.

That is not hypothetical. `riparr-library.service` had never been installed by any
installer, on any box, so no share was mounted at boot — and the only symptom was a
perfectly good share reported as permanently lost, which looks like a network fault and
sends you to re-enter credentials that were never wrong.

There's a **System components** panel at the top of the Tasks page now. It lists any
part that is missing or out of date, says what each one does in plain terms, and has a
button that installs them. No terminal.

**The one case the button can't fix, and why.** If the part that installs the other
parts is itself missing, it cannot install itself — that's the security model, not an
oversight: Riparr runs as an unprivileged account with no sudo, and every privileged
action goes through a fixed, root-owned script it cannot modify. Weakening that would
mean a web service that can run anything as root. On such a box the panel says so and
points you at the fix, which is **"Update it in place" in the Riparr Preparer** on your
computer — a button in the app you already have, not an SSH session. It keeps your
settings, shares and history.

Boxes set up with 0.3.4 or later never hit that case.

---

## 0.3.3

**Your share can be reconnected from the page now.** If the NAS slept, the router
rebooted, or a cable moved, a configured share went to "not mounted" and stayed there —
and the only way back the interface offered was deleting the share and typing its
password in again, to fix something that was never wrong with it. There's a
**Reconnect** button on the Library page and next to the warning on the Queue page. It
takes about a second.

**And the underlying reason it dropped is fixed.** The unit that mounts your shares at
boot, `riparr-library.service`, existed but *nothing had ever installed it* — on the
reference box `/srv/library` did not exist at all. So shares were mounted only by
whatever had mounted them last, and never came back after a reboot. They mount at boot
now, and after every update.

**The Wi-Fi can die without telling anyone, and now the box notices.** On the reference
unit the radio stopped passing traffic and stayed that way for 17.5 hours. The box was
never down — it logged an unbroken hourly heartbeat the whole time — but nothing could
reach it. The kernel logged nothing about the radio in a seven-day boot, and
systemd-networkd logged nothing either: the driver leaves the link looking connected
when its firmware wedges, so there is no event to react to.

There's now a watchdog that pings your router once a minute. If nothing answers it
re-associates after 3 minutes, reloads the Wi-Fi driver after 5, and reboots after 10.
**It will not reboot during a rip** — it waits for the disc to finish, because the box
is already unreachable and rebooting would additionally cost you the work in progress.

Wi-Fi power saving was already off, and wasn't the cause. If this keeps happening, check
whether your router has put the 5 GHz band on a **DFS channel** (100–140): a radar event
makes the access point change channel, and this board's Wi-Fi driver does not always
follow. Channels 36–48 or 149–165 avoid it.

**Rips now go straight to your library by default.** They used to land on the SD card
first and get sent afterwards. Writing to your share directly is about twice as fast on
this hardware (18 MB/s against the card's 9.4), there's no size ceiling — a 22 GB Blu-ray
never did fit on a 32 GB card — and the card stops having tens of gigabytes pushed
through it every disc.

Nothing to set up, and nothing to switch back. **If your library isn't connected when a
disc goes in, that rip stages on the card by itself** and is sent when the share
reappears. If you'd rather always stage — a NAS that sleeps, patchy Wi-Fi — *Each rip
goes → onto the card first* on the Queue page. If you'd already chosen a mode, yours is
kept. **So an 8 GB card is genuinely enough**, and a bigger one buys nothing unless you
want deep verification.

**Deep verification is no longer offered when rips go straight to your library.** It
works by reading the file back off the share and comparing it against the original, and
going direct leaves one copy rather than two — so it was hashing a file against itself
and reporting a success it hadn't earned. It's still there for staged rips. Choosing it
alongside direct rips now switches it to the size check and says so.

**Storage says the card isn't the limit** when rips go direct, instead of counting how
many Blu-rays fit on a card the films never touch. And a disc refused for space tells
you your share is away, rather than telling you to buy a bigger card.

**Updates from the web page now install system changes.** This is the one behind several
of the above. The in-app updater replaced Riparr itself but never touched systemd units
or the root-side helper scripts — so any release that added one shipped the file and
installed nothing, on every box that updated from the web page. A freshly written card
got it; an updated box didn't. That is why the mount unit was missing. There's one
definition now, used by both the installer and the updater.

**One-time step for existing boxes.** Yours predates the piece that applies system
changes, so this update will tell you to finish it by running the installer once over
SSH: `sudo bash /opt/riparr/tools/install.sh`. It keeps your database, settings and
shares, and it's what installs the mount unit, the Reconnect bridge and the watchdog.
From the next release onward this is automatic.

**Guide corrected.** It described a "Riparr Slim" and a "Riparr Full" — two products that
were never built — and quoted 30 W and 100 W supplies, both guesses. The measured unit
peaks at **18 W**, and what matters is voltage: the trigger board needs to ask your brick
for 15 V or 20 V, which USB-C only guarantees at **45 W and above**. 12 V isn't a standard
USB-C voltage at all. The parts are all named now, including the data-only SATA bridge
and the right-angle cable.

---

## 0.3.1

**Small SD cards work now.** The Preparer was reserving 8.5 GB for the system and calling
anything under about 12 GB "too small". The system actually uses 2.3 GB — measured on a
running box, where a 32 GB card has 26 GB free. **An 8 GB card runs Riparr fine.** Card
size only decides how much room there is to stage a rip, and if you set *Each rip goes →
straight to your library* it stops mattering at all.

**Guide rewritten** around building one: what it costs, what's inside, how it's wired,
then the walkthrough. The reference pages are still there, further down, for when
something surprises you.

**The macOS install instructions were wrong.** Right-click → Open hasn't been enough for a
while. You have to let it get refused, then approve it in System Settings → Privacy &
Security.

---

## 0.3.0

**One version number.** The box and the Preparer used to have separate versions, which
was confusing and caused three update failures in a row. They're the same number now.

**The Preparer tells you what it's about to do.** Point it at a box that's already
running and it now says which version is on there, which version it's going to install,
and that your login, settings, rip history and MakeMKV build all survive. Button reads
**Update to 0.3.0** instead of a vague "set it up".

**Check for updates without restarting the app.** There's a **now** button next to the
checkbox in the Preparer's sidebar. It answers even when there's nothing to install.

**Updating the box actually works.** The old updater couldn't replace itself and, worse,
could delete the box's Python environment while reporting that nothing had changed. A box
that hit that kept running but wouldn't have survived its next reboot. Fixed, and covered
by a test that runs on every build.

**Card writing works from the packaged app.** It never had — the app couldn't reach its
own card writer, and reported it as a permissions problem, which it wasn't.

**Wi-Fi bands show up.** The button that asks macOS for Location Services was there all
along and was being hidden. Remembered networks are folded away separately from the ones
actually in range, so you're not scrolling past thirty hotel networks.

**The "your card is ready" screen makes sense now.** What's done on the left, what you
need to do on the right, and the Continue button stays locked until the box actually
appears on the network — no more clicking it before you've plugged anything in.

**macOS will say your card is unreadable after writing it.** That's normal and it's now
said up front. Click **Ignore**. Never **Initialise**.

---

## 0.2.x

Groundwork, mostly invisible: self-update on both halves, the appliance payload shipped
inside the Preparer, MakeMKV fetched and verified at setup instead of by hand, and a
first pass at the Wi-Fi and update plumbing that 0.3.0 finished.

---

## 0.1.x

First public releases. Card writing, unattended setup over SSH, the web interface, Auto
Rip, library shares, notifications, and the LED.
