# 7. Settings Reference

[← Ripping discs](06-ripping-discs.md) · [Guide index](README.md) · [Next: Troubleshooting →](08-troubleshooting.md)

Every setting, and whether you should care. **Most people never open this page.** The one
exception is [the MakeMKV key](#makemkv-key).

---

## MakeMKV key

**The only setting that needs periodic attention, and Riparr tries hard to make it not
your problem.**

MakeMKV does the actual disc reading. Its free beta key **expires on a month boundary** —
not a fixed number of days after you enter one, so a key issued mid-month may last a day
or five weeks. Riparr says which month yours is good for rather than counting down to a
date it cannot know, and **puts in the new key itself** when GuinpinSoft publishes it.
It checks makemkv.com every six hours, and only ever swaps a beta key for a beta key: a
bought key is never touched, and if makemkv.com, its forum and the backup key service
disagree about the new key, nothing changes. The next time you open the web page, Riparr
tells you it renewed the key.

| Setting | Notes |
|---|---|
| **Key** | Paste a free beta key or a purchased permanent key |
| **Renew the beta key automatically** | Default: on. Turn it off to replace the key yourself |
| **Expires** | The month this key is good for, and the date it stops. Never a countdown to a date GuinpinSoft has not published |
| **Warn me before expiry** | Default: 7 days |
| **Notify via** | Web banner, plus any [notification channel](#notifications) you've set up |

**Riparr warns you before it breaks, never after.** It will not let a key silently expire
mid-rip on a box with no screen.

**Buy the permanent key** if you rip regularly. It's a one-time purchase, it never
expires, and it pays the people who make MakeMKV. When makemkv.com isn't selling licences,
as happens, its own site asks everyone to use the free beta key, and Riparr says so
rather than showing a Buy button that leads nowhere.

> MakeMKV is made by GuinpinSoft, not by Riparr, and its licence agreement is between
> you and them. Riparr asks you to read and accept it during setup, then downloads and
> installs it for you.

**KEYDB.cfg**, on the same page, is for 4K discs. MakeMKV looks up what it needs for one
online and usually gets it. When it can't, it reads a file called `KEYDB.cfg`, and if you
have one of your own you can upload it here instead of copying it over SSH. Riparr checks
that it is one, keeps it where MakeMKV looks, and uses it from the next disc on. It never
shows it again or puts it in a backup or the diagnostics, only how many discs it covers.
Riparr doesn't come with one and can't tell you where to find one.

**makemkv.com goes down for weeks at a time**, so Riparr does not depend on it. It tries
makemkv.com first, then Launchpad's `~heyarje/makemkv-beta` PPA, then the Internet
Archive's capture of makemkv.com's own download URL — in that order, until one works.
Every download is checked against a checksum pinned in Riparr's source, so a mirror can
only give Riparr the right file or none at all.

**Settings → General** also tracks makemkv.com and its forum separately, because they are
different machines and fail independently. Both publish the free key, and one is usually
up when the other is not.

**A new version of MakeMKV** shows under **System → Updates** once a Riparr release
carries it. Riparr only installs a version whose checksums are pinned in its own source,
so a new MakeMKV always arrives in a Riparr update first. Then one button builds it on
the box, which takes about half an hour, and the version you have keeps working until
the new one is ready.

## Library

### Where things go

One block per kind of disc, each naming a **share** and a **folder inside it**. Because
both halves are choosable, "two folders on one server" and "two completely different
machines" are the same control.

| Setting | Notes |
|---|---|
| **Films → Share** | Which share. Defaults to the one you set up first |
| **Films → Folder** | The folder inside it, e.g. `Movies` or `Films/Bluray`. Several levels deep is fine |
| **Television → Share** | Can be the same share, or a different one entirely |
| **Television → Folder** | e.g. `TV` or `Shows` |
| **Music → Share** | Point it at the share your music server reads. Defaults to the first share |
| **Music → Folder** | e.g. `Music` |
| **Data discs → Share / Folder** | Where ISO images of data discs go. `Data` by default |

Under each block Riparr shows the full path it adds up to, and whether that share is
**mounted** — which is what lets a rip be written straight into your library instead of
being staged on the card first. A share added since the last restart is mounted on the
next one.

### Shares

| Setting | Notes |
|---|---|
| **Server** | A name or an address. `.local` names work if your NAS advertises one |
| **Share** | The top-level name your server publishes. One word, no slashes |
| **Folder** | Everything below it. Riparr creates it if it does not exist |
| **Username** | Optional. A domain account goes in as `DOMAIN\name`, `DOMAIN/name` or `name@domain` |
| **Test and save** | Writes a real file into the folder, reads it back, compares it, deletes it. A share is not saved until that passes |

The first share you add becomes the default, and adding more does not change that — so
adding a share for box sets cannot quietly redirect your films.

> **`NT_STATUS_LOGON_FAILURE` usually is not the password.** Many NAS boxes answer a
> share name they do not recognise with the same error they use for a bad password,
> rather than confirm which shares exist. Check the **Share** box first. Riparr's error
> message says so, and prints the exact path it was trying to write to.

## Naming

| Setting | Default |
|---|---|
| **Film template** | `{Title} ({Year})/{Title} ({Year}).mkv` |
| **TV template** | `{Title} ({Year})/Season {Season:00}/{Title} - S{Season:00}E{Episode:00} - {EpisodeTitle}.mkv` |
| **Music template** | `{AlbumArtist}/{Album} ({Year})/{DiscTrack} - {Title}` — no extension, Riparr adds `.flac` or `.mp3`. `{DiscTrack}` is `03` on a single disc and `2-03` on disc two of a set. Also `{Artist}`, `{Track:00}`, `{Disc}` |
| **On unknown disc** | **Use the disc label** *(default)* / Ask me / Skip. Applies to music CDs too: a CD nothing knows is ripped as `Unknown Album [id]`, asks you for "Artist - Album", or is left alone |

**This is only about the *name*.** Which title gets ripped is a separate setting, under
[Ripping](#ripping) — they used to be one, and answering the naming question also
silently answered the other one.

`Use the disc label` is the default because the box's promise is that you put a disc in
and walk away, and most rips land in a folder that gets tidied or compressed later
rather than straight into a library somebody is browsing. A folder named off the disc
label is something you can fix in ten seconds; a queue that stopped at 2am waiting for
you is not. Switch it to `Ask me` if your rips go directly into a library you browse.

## Auto Rip, by kind of disc

What Auto Rip does once it knows what's in the tray. Riparr has to read a disc to know
what it is, so **Show me first** reads it and then waits on the Queue page, and **Leave
it alone** reads it and ejects it. Pressing **Rip** yourself always rips, whatever the
row says.

| Setting | Choices | Notes |
|---|---|---|
| **Films** | **Rip it** *(default)* / Show me first / Leave it alone | Show me first lets you check the name and which title is the film before anything is ripped |
| **Film extras** | **Don't rip extras** *(default)* / Rip all of them | Into a `Featurettes` folder inside the film's own folder. Duplicates, alternate cuts and the decoy playlists some discs carry are left out. Needs a naming template that gives each film its own folder (the default does) |
| **TV seasons** | **Rip it** *(default)* / Show me first / Leave it alone | Rip it never holds the drive (see Television below). Show me first stops before ripping so you can untick episodes or pick extras |
| **TV extras** | **Don't rip extras** *(default)* / Rip all of them | Into the show's `Featurettes` folder, named for their season |
| **Music CDs** | **Rip it** *(default)* / Show me first / Leave it alone | Show me first shows the album match before ripping. Correct it and the corrected name is used |
| **Data discs** | **Rip it** *(default)* / Show me first / Leave it alone | Anything that isn't a film, a season or music: an old game, a disc of photos. Saved whole as one ISO image, which keeps everything an installer needs, and opens on any computer. Unreadable sectors are filled with zeros and counted in a warning |

## Track selection

Out of the box every track is kept. These apply to films and TV saved as MKV; a full disc
backup is the whole disc.

| Setting | Default |
|---|---|
| **Audio languages** | Empty — every language. List the ones you want as codes or names (`eng, fra` or `English, French`). A disc with none of them keeps all its audio, so nothing comes out silent |
| **Subtitle languages** | Empty — every language. `none` for no subtitles |
| **Keep forced subtitles** | On — these are the subtitles for alien/foreign dialogue. Kept in your audio languages as well as your subtitle languages |
| **Keep commentary tracks** | On. Off leaves out the tracks the disc marks as commentary. Many discs don't mark theirs, and those stay |
| **Minimum title length** | 120 seconds — filters menus and logo stings |
| **Rip mode** | Main title *(default)* / All titles / **Full disc backup** — the whole disc as a `VIDEO_TS` or `BDMV` folder, menus and all. DVDs need two extra tools, which install by themselves; until they have, DVDs are ripped as MKV and the job says so / **Main title and full disc backup** — both from one insert; the disc is read twice and ejected at the end |
| **Save a full disc backup as** | **A folder** *(default)* / **One ISO file**, packed after the disc is out. It needs room for the disc twice over while it works |
| **Folder for backups made alongside an MKV** | `Disc Backups`, on your films share. Kept out of the films folder so a media server doesn't list the film twice |
| **When Riparr can't tell which title is the film** | **Use the most likely one** *(default)* / Ask me |
| **On a disc with a 3D version** | **Rip the 2D version** *(default)* / Rip the 3D version |

## Music CDs

| Setting | Notes |
|---|---|
| **Rip music CDs** | On. Store-bought or burned. A burned data CD of MP3s is copied as it is, folders and all |
| **Format** | Lossless: **FLAC** *(default)*, **ALAC** (Apple Music, `.m4a`), **WAV** (no tags). Smaller: **MP3**, **AAC** (`.m4a`), **Opus**, **Ogg Vorbis**. AAC and ALAC need ffmpeg, an extra ~150 MB the box installs itself the first time it's needed |
| **Quality** | Per format. MP3: VBR V0 *(default)* or V2, or constant 320/256/192/128. AAC: 256 *(default)*, 320, 192, 128 kbps. Opus: 160 *(default)*, 256, 192, 128, 96 kbps. Ogg: quality 6 *(default)*, 8, 10, 5, 3. FLAC: 5 *(default)*, 8 or 0 — same sound, only file size and speed change. Not shown for ALAC or WAV |
| **Look albums up on MusicBrainz** | On. Names every track and tags the files with MusicBrainz IDs. Off names albums from the CD-Text on the disc (most burned CDs have it) or `Unknown Album [id]` |
| **Add the album cover** | On. From the Cover Art Archive, saved as `cover.jpg` and embedded in each file |

## Television

| Setting | Notes |
|---|---|
| **Look for season discs** | On. A disc with several titles of the same length is read as a season rather than a film with decoys. Turn it off if you only own films. |
| **When Riparr isn't sure about a season** | **Rip it, and hold the filing for me** *(default)* / Never, file its best guess. Riparr never holds the drive: a disc it can read and name is ripped and filed without stopping. When something can't be worked out (no season on the label, an earlier disc of the set not ripped yet, or no internet to check the episode guide), the default still rips and ejects, and only the filing waits for you on the Queue page. A disc ripped before the one ahead of it files itself once that disc is done. Seasons on DVD are held for you, because a DVD doesn't record its episode order, until you have filed a disc of the set: later discs with the same label pattern (`SHOWS1D1`, then `SHOWS1D2`) take the show you chose and carry on the numbering. If TVmaze and Wikidata disagree about the show, both are offered in the Series list. To see every plan before it rips, set TV seasons to **Show me first** under Auto Rip. |
| **Look up episode names** | On. From [TVmaze](https://www.tvmaze.com), no account needed. Off gives correctly numbered files with no names — Plex and Jellyfin match on the numbers, so they still land correctly. |
| **TMDB API key** | Empty. Optional. With a key, episode numbers and names come from TMDB, which Jellyfin and Plex read by default, because TVmaze can count a show differently. TVmaze still finds the show. If TMDB can't answer, Riparr uses TVmaze's numbers and holds the filing for you to check. Create a key in your [TMDB account settings](https://www.themoviedb.org/settings/api). |
| **Specials go in** | `Season 00` *(default)* / `Specials`. Both are read as season zero. Set the season to 0 on the episode plan to file a disc here. |

The episode plan is a table, one row per file that will be written. Untick a row to skip
it, use the arrows to move an episode, type over a name to correct it, or change **first
episode** to shift the whole disc — the numbers and names update together as you go.
Later discs of the same season carry on from where the last one stopped without asking. A plan that waits after ripping works the same way, except it says **File** instead of **Rip**, and only the extras that were read can be ticked.

Keeping every language and commentary can roughly double file size for no benefit most
people notice.

## Storage & transfer

| Setting | Notes |
|---|---|
| **Mode** | `Straight to your library` *(default)* — MakeMKV writes onto your share as the disc is read, and nothing is staged on the card. Faster on this hardware (about 18 MB/s against the card's 9.4), no size ceiling, and no wear on the card. If the share isn't mounted when a disc goes in, that rip stages on the card by itself and is sent when the share comes back — so it is safe to leave on. `Onto the card first` is the answer if your NAS sleeps, your Wi-Fi is patchy, or you want deep verification. `Always burst` and `always stream` force one staged behaviour or the other. |
| **Verify after transfer** | `Quick` *(default)* — asks your library how big the file is and compares it with what was sent. Nearly free, and it catches what actually goes wrong: a truncated transfer, a share that filled up, a write that was refused. `Deep` also reads every byte back and hashes it, so it catches silent corruption too. `Don't verify` trusts the upload. Applies to automatic and manual rips alike. |
| **Keep local copy** | On. Riparr retains the local copy until it needs the room, so a downstream problem is a re-copy instead of a re-rip. |
| **Space remaining** | Shown in discs, not gigabytes |

**Deep verification is only offered when rips stage on the card.** It works by reading
the file back off the share and comparing it with the original, so it needs two copies.
Going straight to your library leaves one — hashing it against itself would pass every
time and prove nothing. Switch **Mode** to *onto the card first* if you want it, and give
the card room for two copies of the largest title you rip: the read-back has to land
somewhere, because `smbclient` cannot stream it.

That second copy is the only reason to buy a card bigger than 8 GB.

## If the connection drops

This board's Wi-Fi can stop passing traffic **while still reporting itself as
connected**. The radio wedges, the link still looks up, nothing is logged, and the box
sits there unreachable while otherwise running perfectly — on the reference unit, once,
for 17.5 hours. There is no event to react to, so the only way to catch it is to send a
packet and see whether anything answers.

Riparr pings your router once a minute and works up a ladder if nothing comes back.

| Setting | Notes |
|---|---|
| **Recover the connection automatically** | On. Off means Riparr notices nothing and does nothing — only worth it if something else on your network already watches this box |
| **Wait this long first** | `3` minutes *(default)*. Minutes of no answer before Riparr acts. Everything else follows from it: reconnect at **N**, reload the Wi-Fi driver at **2N**, restart the box at **4N** |
| **Restart the box as a last resort** | On. Only after reconnecting and reloading the driver have both failed |

**A restart never interrupts a rip.** If a disc is in progress Riparr waits for it to
finish — the box is already unreachable, so waiting costs nothing that isn't already
lost, whereas restarting would cost you the rip as well.

### Which way to move the number

**Shorter if your access point changes channel often.** On 5 GHz the higher channels are
shared with weather and military radar, and an access point using one is required to
move whenever it detects any. This board's Wi-Fi driver does not reliably follow that
move, so it can be left sitting on a channel nothing is using any more. If your router
picks channels automatically it may be doing this without telling you. A shorter wait
gets the box back sooner.

**Longer if your router reboots on a schedule**, or if your network drops briefly and
often for reasons you already know about. Otherwise the box spends its time recovering
from outages that were going to end on their own — and at the bottom of the ladder, that
means restarting itself for no reason.

Changes take effect within the minute. Nothing needs restarting.

## Handoff

**Riparr does not transcode.** This class of board would take days and the result would be
poor. Hand off to a real machine, in whichever of these ways suits it.

**A watched folder.** Under **Settings → Library**, set the folder films or shows go to (or
add a second share and send them there) to one that Tdarr, Unmanic or FileFlows watches.
Riparr writes in a hidden `.riparr-incoming` folder at the top of the share and moves the
finished file across, so the watcher never sees half a film. The transcoder puts its result
in your real library. A disc still counts as ripped after the file has moved on.

**The webhook.** Under **Settings → Connect → Webhook**. When a rip finishes, Riparr POSTs:

```json
{"event": "done", "title": "Arthur Christmas",
 "body": "Ripped and verified. It's in your library at //nas/Media/Movies/…",
 "hostname": "riparr",
 "job": {"id": 12, "type": "movie", "title": "Arthur Christmas", "year": 2011,
         "season": null, "disc": "bluray", "disc_label": "ARTHUR_CHRISTMAS",
         "share": "//nas/Media",
         "path": "Movies/Arthur Christmas (2011)/Arthur Christmas (2011).mkv",
         "files": ["Movies/Arthur Christmas (2011)/Arthur Christmas (2011).mkv"]}}
```

| Field | |
|---|---|
| `type` | `movie`, `tv`, `music`, `backup` (a whole disc), `iso` (a data disc), or `files` (music copied off a data CD) |
| `share`, `path` | The share, and where in it. Put your own mount point in front of `path`. For a season, an album or a backup it is the folder |
| `files` | Every episode, extra or track that was written. Empty for a backup or copied files: use `path` |
| `disc` | `dvd`, `bluray`, `uhd` or `cd` |

The listener is yours: an n8n flow, a Home Assistant automation, or a few lines of script
that check `event` is `done` and start `HandBrakeCLI` on each of `files`. **Save and send a
test** sends the same shape with `event` set to `test`.

**MQTT.** `job/state` turns `done` and `job/attributes` then has the `path`. See
[MQTT](#mqtt).

**There's no "run this command" box, on purpose.** It would let anyone who gets into the
web page run anything on the box, next to your NAS password. A webhook does the same job
and runs on the machine that's doing the encoding.

## Notifications

On **Settings → Connect**. This is how the box reaches you once you have walked away
from it — anything on the box itself only helps if you are in the room.

**Tell me when** is the list of events, at the top of the page. Riparr sends every one
you tick to every channel you set up. Four are on by default.

**Channels** below it is four rows, each wearing the mark of the service it configures.
Click a row to open its setup instructions and fields; only one is open at a time. A
channel Riparr has what it needs for shows its mark in full colour with a tick on the
corner, and the row says what it is pointed at — the topic, the address, the host — so
you can see which account you wired it to without opening it.

| Channel | Notes |
|---|---|
| **ntfy** | Least work by far: pick an unguessable topic, install the app, subscribe. No account, no signup |
| **Discord** | A webhook URL, plus your own user ID if you want it to ping you — see below |
| **Email** | SMTP. The most configuration, and works everywhere. Almost certainly needs an *app password*, not your normal one |
| **Webhook** | POSTs JSON — event, title, body, hostname, and the files a finished rip made — for Home Assistant, n8n, anything. The fields are under [Handoff](#handoff) |

Each has a **Save and send a test** button, which saves what is on screen before it
sends, so you are testing what you just typed.

One channel is enough. Setting up two is only worth it if you want a copy of everything
somewhere permanent as well as a notification on your phone.

**The one worth having on:** *The MakeMKV key is about to expire*. A lapsed key is the
usual way a working box quietly stops working, and it always happens while you are not
looking at the web page.

*A new version of Riparr is available* is on by default too, and is quiet by nature —
each version is announced once, so it amounts to a handful of messages a year. It is
sent at a lower priority than the rest, because nothing is broken.

### Discord, if you want the box to tell *you*

A Discord webhook posts into a **channel**, which is a thing you find later. What
makes a phone buzz is being **mentioned**. Riparr does both, and they are separate
settings.

1. **Somewhere to post.** In Discord, **+** at the bottom of the server list →
   **Create My Own** → **For me and my friends**. Nobody else can see it, and a channel
   in it is a private feed your phone treats like any other.
2. **The webhook.** Hover the channel → the gear (**Edit Channel**) → **Integrations**
   → **Create Webhook** → **Copy Webhook URL**. *That URL is a password* — anyone
   holding it can post as Riparr.
3. **Check it.** Press **Check this webhook**. Riparr asks Discord whether it is real
   and tells you what it posts as. A URL that lost its tail in a clipboard otherwise
   fails silently forever.
4. **Mention me.** Turn on **Developer Mode** (User Settings → Advanced), right-click
   your own name → **Copy User ID**, paste it in. For a household, use a *role* ID with
   an `&` in front: `&123…`.

**Ping me for** is deliberately not the same list as **Tell me when**. Everything you
enable above still posts to the channel; only these light up your phone. *A rip
finished* is off by default because it is good news, and good news can wait.

## MQTT

*Settings → Connect → MQTT*

Notifications tell you something happened. MQTT says what the box is doing, all the
time, to a broker — so Home Assistant, Node-RED or a script of your own can decide what
that is worth: a phone notification when the tray opens, a light while a disc is being
read, a dashboard tile with the progress.

| Setting | Notes |
|---|---|
| **Publish to an MQTT broker** | Off by default. Nothing is sent until this is on and a broker is named |
| **Broker**, **Port** | A name or IP address. 1883 normally, 8883 with TLS |
| **Username**, **Password** | Only if your broker asks for them. The password is left out of backups and exports, and is entered again after a restore |
| **Use TLS** | Encrypts the connection. **Accept a self-signed certificate** is for a broker with a certificate of its own making — still encrypted, but its identity is not checked |
| **Base topic** | Everything is published beneath it. Empty means `riparr/<hostname>`. With more than one box on a broker, give each its own |
| **Home Assistant discovery** | On by default. The box appears in Home Assistant by itself as one device. Turning it off removes the entities again |
| **Discovery prefix** | `homeassistant`, unless you changed it in Home Assistant |
| **Show "done" for (seconds)** | How long `job/state` reads `done` after a rip finishes, before it goes back to `idle`. 600 by default. A new disc ends it sooner; 0 skips `done` |

**Save and test the connection** saves what is on screen, connects once and tells you
what the broker said — a wrong password and a wrong port give different answers. The
badge beside the heading says whether the box is connected right now. A broker that
goes away is retried by itself.

### What is published

Every value has its own topic, and all of them are retained: a client sees the current
state the moment it subscribes. A value with nothing to report is the word `None`.

| Topic | Value |
|---|---|
| `availability` | `online`, or `offline` — also if the box loses power |
| `job/state` | `idle`, `queued`, `identifying`, `ripping`, `transferring`, `verifying`, `needs_input`, `done`, `failed` |
| `job/title` | What is being ripped |
| `job/progress` | 0–100, through the current stage. 0 when idle, 100 when done |
| `job/attributes` | JSON: the job's id, kind, phase, time remaining and error, where it landed once it's `done`, and how many earlier rips are still uploading |
| `autorip/state` | `ON` or `OFF` |
| `drive/detected`, `drive/disc_present` | `ON` or `OFF` |
| `drive/disc_type` | `dvd`, `bluray`, `uhd` or `cd` |
| `drive/attributes` | JSON: the drive's vendor and model, the tray's state, the disc's label |
| `system/health` | `ok`, `warning` or `error` — the Health table on System → Status. `system/attributes` lists the problems |
| `system/cpu_temperature` | °C |
| `storage/free`, `storage/total` | GiB on the card |
| `library/state` | `ready`, `error` or `not_configured`. `library/attributes` says which share and what is wrong |
| `library/free` | GiB free on the share, when it is mounted |
| `network/connected`, `network/ssid`, `network/signal`, `network/ip` | The Wi-Fi link |
| `update/available` | `ON` when a newer Riparr is published. `update/state` carries both version numbers |

`done` stays on `job/state` for the time set above, then gives way to `idle`. `failed`
stays until the next disc goes in, so an automation that looks
a minute late still sees it. The job in the drive is the one reported; a rip that has
given its disc back and is still uploading is reported once the drive is free.

### What it listens for

| Topic | Send | Does |
|---|---|---|
| `autorip/set` | `ON` or `OFF` | The Auto Rip switch. `ON` is refused, exactly as on the page, while Auto Rip's checklist has a red row |
| `drive/eject` | anything | Opens the tray — unless a rip is using the disc — or, when the tray is already open, closes it, like the page's **Eject** |

Anybody who may publish to your broker can send these. Retained messages are ignored,
so a command left behind on the broker is not obeyed again on every reconnect.

### In Home Assistant

With discovery on there is nothing to configure: a **Riparr** device appears under
*Settings → Devices & services → MQTT* with a sensor for each topic above, an **Auto
Rip** switch, an **Eject disc** button and an update entity. An automation for "the
disc is out, put the next one in" is a trigger on the **Disc** sensor turning off.

## History

Every attempt, newest first — one row per try, not one per film. If a disc took five
goes, all five are here with what went wrong each time.

| Column | Notes |
|---|---|
| **Attempt** | "try 3 of 5" — the other four are rows you can read |
| **Size** | What actually landed |
| **Took** | Work done, not wall clock: retrying a job a day later does not make it a day long |
| **Where the time went** | The five stages, to scale. The bar under *Typical on this box* is the key |

**Where the time went** is the interesting column. About half of a DVD rip happens
before a single byte is written — MakeMKV decrypts in software and this class of board
is the constraint — so a box that looks idle for ten minutes is a box working hard, and
this is where you can see that.

### The four retries

Each one appears only when Riparr can actually do it.

| Button | When it shows | What it costs |
|---|---|---|
| **Retry upload** | The rip is still on the card | A re-copy. Minutes, and the disc stays on the shelf |
| **Retry fast verification** | The file is on your library | Seconds. Compares the size — catches a truncated transfer |
| **Retry deep verification** | The file is on your library | As long as the upload took, plus as much free space again as the film. Reads it all back and hashes it |
| **Retry rip** | The rip is gone or never finished | The whole thing. Put the disc back in the tray first |

## Discs

Every disc Riparr has seen, by fingerprint, with its poster.

| Action | Effect |
|---|---|
| **Re-rip** | Rips it again, duplicate flag and all. Leave the disc on the tray — Riparr pulls the tray in itself |
| **Forget** | Drops Riparr's memory of the disc entirely, including any correction you made |

This is what makes Riparr only ask you about a problem disc once, ever. A tile with a
warning triangle is a disc Riparr has seen but never finished a verified rip of.

**Put an already-ripped disc back in** and this page is where you land, with the film
highlighted and the date it went into your library. See
[Ripping discs](06-ripping-discs.md#putting-a-disc-back-in-that-youve-already-ripped) for
what the box does when no browser is open — including why the drive's front light can be
blinked but never switched on.

### Already-ripped discs

On **Settings → Ripping**.

| Setting | Notes |
|---|---|
| **Tell me with** | `The drive's own light` (default), `The tray`, `Both`, or `Nothing — just eject` |
| **Try the light** / **Try the tray** | Fires the signal now, with whatever disc is in the tray. Riparr cannot see the result, so watching it is the only test |

## Network

On **Settings → Network**. Riparr keeps a **list** of Wi-Fi networks rather than one, in
the order it should try them, the way a phone does.

The reason is the box is meant to be carried. Taking it to a friend's house to show it
off means their network has to be in it *before* you get there — there is no screen, and
you cannot type a password into a box that cannot reach the network your browser is on.

| Setting | Notes |
|---|---|
| **Known networks** | Best first. The box joins the highest one it can see |
| **Add a network** | Type a name and password for a network you are nowhere near. It joins when it can see it |
| **↑ ↓** | Reorder. Nothing is written until you press **Save this order** |
| **Forget** | Removes one. Riparr refuses to remove the last, which would strand the box |
| **Scan** | Everything in range now. Anything already saved says so |

The network the card was written with appears in this list automatically, so adding a
second one cannot lose it. Passwords are turned into a key before they are stored and
the password itself is never written down.

> Changing Wi-Fi is the one setting that can move the box somewhere your browser cannot
> follow. If nothing associates within twenty seconds, Riparr puts the previous settings
> back by itself.

## System

| Setting | Notes |
|---|---|
| **Export settings** | Downloads a JSON file. **Do this once you're set up.** Rebuilding a card becomes a 30-second job. |
| **Import settings** | Restore from that file |
| **Change password** | Web interface login. Forgotten it? Put an empty file called `riparr-reset` on the card's boot partition — no re-flash, and nothing else is lost |
| **Update** | Check now, and install. See [Updates](#updates) below |
| **Logs** | Download a log bundle for bug reports |
| **Restart / shut down** | In the account menu (the person icon, top right), not on a page. Rarely needed — the box is built to survive losing power, but shutting down here is the safe way to stop it before unplugging |

### Updates

Riparr looks for a new version every six hours and **tells you when it finds one — once
per version, not every six hours.** It does not install anything on its own.

When you say yes, on **System → Updates**, the box downloads the new version, checks it
against the checksum published with the release, swaps it in and restarts itself. If the
download does not match, nothing is changed. If the new version cannot start, the
previous one is put back. You do not need a terminal and you do not need to be near it.

| Setting | Notes |
|---|---|
| **Check for updates automatically** | On by default. Turning it off stops the checking *and* the notification — nothing else changes, and **System → Updates** still works whenever you go looking |
| *A new version of Riparr is available* | A notification event like any other, on by default, and it can be turned off on its own under Notifications if you would rather find updates yourself |

The Preparer works the same way: it tells you in the corner when there is a newer
version, and one click downloads it, verifies it, replaces itself and reopens. The
checkbox next to the version number turns the checking off.

> **Updating is always a nudge, never a surprise.** Nothing is downloaded and nothing is
> replaced until you click. A box that quietly replaced its own software while you were
> halfway through a disc would not be doing you a favour.

---

[← Ripping discs](06-ripping-discs.md) · [Guide index](README.md) · [Next: Troubleshooting →](08-troubleshooting.md)
