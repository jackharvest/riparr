/* Riparr web UI. A client of the same public API everything else uses. */

const $  = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const api = {
  async call(method, path, body) {
    const r = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401) { showGate(); throw new Error("Not signed in"); }
    const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
    if (!r.ok) throw new Error(data?.detail || `Request failed (${r.status})`);
    return data;
  },
  get:  (p)    => api.call("GET", p),
  post: (p, b) => api.call("POST", p, b),
  put:  (p, b) => api.call("PUT", p, b),
  del:  (p)    => api.call("DELETE", p),
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 250); }, 3200);
}

const state = { status: null, settings: null };

/* Null on the box, and the mapped library folder when Riparr runs in a container. There
   the host has the power button, the Wi-Fi and the updates, so those are not drawn. */
let container = null;

/* ── formatting: the user should never see a gigabyte ───── */
/* ── the current beta key ───────────────────────────────── */
/* Fetched from the forum GuinpinSoft publishes it on, so the user can paste it in one
   click and can see when it lapses instead of finding out mid-rip. Every failure ends
   at "here is the link", which is exactly where they were before this existed. */
async function offerBetaKey(intoSel, inputSel, opts = {}) {
  const into = $(intoSel);
  if (!into) return;
  into.innerHTML = `<span class="muted">Looking up the current beta key…</span>`;
  let r;
  try { r = await api.get("/api/makemkv/beta-key" + (opts.refresh ? "?refresh=true" : "")); }
  catch (e) { r = { error: e.message }; }

  if (!r.key) {
    into.innerHTML = `<span class="muted">${esc(r.error || "Couldn't fetch the beta key.")}
      </span> <a href="${esc(r.source || "https://forum.makemkv.com/forum/viewtopic.php?t=1053")}"
      target="_blank" rel="noopener">Open the forum post</a>`;
    return;
  }
  into.innerHTML = `
    <div class="keyoffer">
      <div class="grow">
        <div class="keyval mono">${esc(r.key)}</div>
        <div class="muted">Current beta key${
          r.expires ? ` · valid until <b>${esc(r.expires)}</b>` : ""}
          · <a href="${esc(r.source)}" target="_blank" rel="noopener">source</a></div>
      </div>
      <button class="btn primary" id="mk-usekey">Use this key</button>
    </div>`;
  $("#mk-usekey").onclick = () => {
    const el = $(inputSel);
    if (!el) return;
    el.value = r.key;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    toast("Beta key filled in" + (r.expires ? ` — valid until ${r.expires}` : ""), "ok");
  };
}

/* Poll until the box answers again after a restart, then reload. The service is gone
   for most of this, so every failure here is expected and silent. */
/* `startAfter` because the two things this waits for are an order of magnitude apart. A
   whole-box reboot takes about a minute and the box answers for a few seconds after
   being asked, so polling immediately would reload into a page that is about to be torn
   down -- hence the original 12s. A service restart is about two seconds, and making
   somebody stare at a stale page for twelve of them to guard against the first case is
   how "did that work?" happens. */
async function waitForBoxBack({ startAfter = 12000 } = {}) {
  const started = Date.now();
  const tick = async () => {
    if (Date.now() - started > 5 * 60 * 1000) {
      showWaiting("Still not back. Check the box has power, then reload this page.",
                  { retry: true, spin: false });
      return;
    }
    try {
      const r = await fetch("/api/setup/state", { cache: "no-store" });
      if (r.ok) { location.reload(); return; }
    } catch (e) { /* expected while it is down */ }
    setTimeout(tick, 3000);
  };
  // Never poll instantly: the box is still up for the moment after being asked and
  // would answer straight away, reloading into a page about to be torn down.
  setTimeout(tick, startAfter);
}

function signalBars(pct) {
  const n = pct == null ? 0 : pct >= 75 ? 4 : pct >= 55 ? 3 : pct >= 35 ? 2 : 1;
  return `<span class="sig">${[1, 2, 3, 4]
    .map(i => `<i class="${i <= n ? "lit" : ""}"></i>`).join("")}</span>`;
}

function capacityPhrase(st) {
  // The server decides the wording, because the meaning depends on D11's rip mode and
  // on how many of each kind of disc actually fit. Re-deriving it here is how the
  // interface ended up saying "1 more disc" without ever saying which kind — a number
  // that silently meant Blu-ray and was wrong eightfold for a DVD.
  if (!st) return "";
  if (st.phrase) {
    const m = st.phrase.match(/^Room for (\d+) (.*)$/);
    return m ? `Room for <b>${m[1]}</b> ${esc(m[2])}` : esc(st.phrase);
  }
  if (st.mode === "stream") return `<b>Streaming</b> — discs are never refused for space`;
  if (st.mode === "full") return `<b>Not enough room</b> for another disc`;
  return `<b>Not enough room</b> to rip safely`;
}
/* ── formatting for the System tables ─────────────────────
   Prowlarr's wording, because these tables are read the same way: a relative time for
   anything within a few days, an absolute one past that. */
function since(ts) {
  if (!ts) return "—";
  const d = ts - Date.now() / 1000;
  const fut = d > 0, s = Math.abs(d);
  if (s < 45) return fut ? "in a moment" : "just now";
  const n = (v, u) => `${Math.round(v)} ${u}${Math.round(v) === 1 ? "" : "s"}`;
  const t = s < 3600 ? n(s / 60, "minute")
          : s < 86400 ? n(s / 3600, "hour")
          : n(s / 86400, "day");
  return fut ? `in ${t}` : `${t} ago`;
}

function hms(sec) {
  if (sec == null) return "—";
  const s = Math.max(0, Math.round(sec));
  const p = (n) => String(n).padStart(2, "0");
  return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}

function interval(sec) {
  if (!sec) return "—";
  if (sec % 86400 === 0) return `${sec / 86400} day${sec === 86400 ? "" : "s"}`;
  if (sec % 3600 === 0) return `${sec / 3600} hour${sec === 3600 ? "" : "s"}`;
  return `${Math.round(sec / 60)} minutes`;
}

/* Today gets a clock time, yesterday gets a word, anything older gets a date -- the
   same three-way split the *arrs use, and the reason their tables stay scannable. */
function stamp(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000), now = new Date();
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = (day(now) - day(d)) / 86400000;
  if (diff === 0) return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
                          .replace(" ", "").toLowerCase();
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
}

function filesize(b) {
  if (b == null) return "—";
  if (b < 1024) return `${b} B`;
  const u = ["KiB", "MiB", "GiB", "TiB"];
  let v = b / 1024, i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v < 10 ? v.toFixed(1) : Math.round(v)} ${u[i]}`;
}

function uptime(sec) {
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}
function ago(ts) {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} hours ago`;
  return `${Math.round(s / 86400)} days ago`;
}

/* ════════════════════ sign in ════════════════════ */
function showGate(sub) {
  $("#shell").classList.add("hidden");
  $("#wizard").classList.add("hidden");
  $("#gate").classList.remove("hidden");
  $("#gate-waiting")?.classList.add("hidden");
  $("#login-form")?.classList.remove("hidden");
  if (sub) $("#gate-sub").textContent = sub;
}

$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  $("#gate-err").textContent = "";
  try {
    await api.post("/api/auth/login", {
      username: $("#gate-user").value, password: $("#gate-pass").value,
    });
    await boot();
  } catch (err) { $("#gate-err").textContent = err.message; }
};

/* ════════════════════ first run ════════════════════ */
const wizard = {
  step: 0,
  data: { username: "", password: "", host: "", share: "", path: "", user: "", pass: "" },
  steps: ["account", "makemkv", "share", "layout", "done"],

  render() {
    const name = this.steps[this.step];
    $("#gate").classList.add("hidden");
    $("#shell").classList.add("hidden");
    const w = $("#wizard");
    w.classList.remove("hidden");
    w.innerHTML = `
      <div class="wz-head">
        <div class="logo"><img class="logo-mark" src="/static/img/riparr-mark.png" alt=""> <span class="logo-word">Riparr</span></div>
        <div class="wz-rail">${this.steps.map((_, i) =>
          `<div class="${i <= this.step ? "done" : ""}"></div>`).join("")}</div>
      </div>
      <div class="wz-body" id="wz-body"></div>`;
    this[name]();

    // Enter finishes the step. These inputs are not in a <form> -- each step is plain
    // markup with an onclick on one primary button -- so nothing submits on its own,
    // and typing the last field then pressing Enter appeared to do nothing.
    // Bound on the body rather than per-input so every step gets it, including the
    // async ones that fill this element after we return.
    $("#wz-body").onkeydown = (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      // A field with its own Enter handler (the share step has two) has already acted
      // and called preventDefault; do not also fire the step's primary button.
      if (e.defaultPrevented) return;
      const t = e.target;
      if (!t || t.tagName !== "INPUT" || t.type === "checkbox" || t.type === "radio") return;
      const btn = $("#wz-body").querySelector(".wz-actions .btn.primary:not([disabled])");
      if (btn) { e.preventDefault(); btn.click(); }
    };
  },

  next() { this.step++; this.render(); },

  account() {
    $("#wz-body").innerHTML = `
      <div class="wz-step">Step 1 of 5</div>
      <h1>Create your login</h1>
      <p class="muted">This protects the web interface. It is separate from the system
        account you set when preparing the card.</p>
      <div class="section"><div>
        <label class="f"><span>Username</span><input id="w-user" value="admin"></label>
        <label class="f"><span>Password</span><input id="w-pass" type="password">
          <span class="help">At least 8 characters.</span></label>
        <label class="f"><span>Confirm password</span><input id="w-pass2" type="password"></label>
        <div class="result bad hidden" id="w-err"></div>
      </div></div>
      <div class="wz-actions">
        <div class="grow"></div>
        <button class="btn primary" id="w-go">Create account</button>
      </div>`;
    $("#w-go").onclick = async () => {
      const u = $("#w-user").value.trim(), p = $("#w-pass").value, p2 = $("#w-pass2").value;
      const err = $("#w-err");
      const fail = (m) => { err.textContent = m; err.classList.remove("hidden"); };
      if (!u) return fail("Pick a username.");
      if (p.length < 8) return fail("Use at least 8 characters.");
      if (p !== p2) return fail("The two passwords don't match.");
      try {
        await api.post("/api/setup/user", { username: u, password: p });
        this.next();
      } catch (e) { fail(e.message); }
    };
  },

  async makemkv() {
    const i = await api.get("/api/makemkv");
    const st = i.status;
    // The drive belongs on this step. Setup used to run to completion without ever
    // mentioning it, so someone whose drive was in the socket that cannot host got
    // five green steps and an empty tray at the end -- with the explanation sitting on
    // a dashboard they had not reached yet.
    let opt = null;
    try { opt = (await api.get("/api/status")).optical; } catch (e) {}
    const ready = st.installed && st.eula_accepted;
    $("#wz-body").innerHTML = `
      <div class="wz-step">Step 2 of 5</div>
      <h1>Disc reading</h1>
      <p class="muted">Riparr doesn't read discs itself — <b>MakeMKV</b> does, and it's
        made by GuinpinSoft, not by us. Its licence is an agreement between you and them,
        so Riparr won't download it until you've accepted it.</p>

      <div class="section"><h2>MakeMKV
        <span class="grow"></span>
        <span class="badge ${ready ? "ok" : "warn"}">${ready ? "Installed" : "Not installed"}</span></h2>
        <div>
          ${ready ? `<div class="kv">
              <div class="k">Version</div><div class="v">${esc(st.version || "—")}</div>
              <div class="k">Key</div><div class="v">${st.key_expires
                ? `${esc(st.key_type || "beta")} — expires ${esc(st.key_expires)} (${st.days_left} days)`
                : "none yet"}</div>
            </div>`
          : `<p class="muted" style="margin-bottom:12px">Version ${esc(i.manifest.version)}
               will be downloaded from
               <a href="${esc(i.homepage)}" target="_blank" rel="noopener">makemkv.com</a>
               and checked against a known checksum.</p>
             <ul class="terms">${i.eula_points.map(t => `<li>${esc(t)}</li>`).join("")}</ul>
             <p class="muted" style="font-size:12px">This is a summary.
               <a href="${esc(i.eula_url)}" target="_blank" rel="noopener">Read the full
               licence agreement</a> before accepting.</p>
             <label class="switch" style="margin-top:16px">
               <input type="checkbox" id="mk-accept"><span class="track"></span>
               <span class="lbl">I have read and accept MakeMKV's licence agreement</span>
             </label>
             <div class="btn-row">
               <button class="btn primary" id="mk-install" disabled>Download and install</button>
             </div>
             ${i.installable ? "" : `<p class="help muted" style="margin-top:8px">
               This process isn't running on the appliance, so the install will stop
               after the checks.</p>`}
             <div id="mk-progress"></div>`}
        </div>
      </div>

      ${opt ? `<div class="section"><h2>Your drive
        <span class="grow"></span>
        <span class="badge ${opt.drives && opt.drives.length ? "ok" : "warn"}">${
          opt.drives && opt.drives.length ? "Found" : "Not found"}</span></h2>
        <div>${opt.drives && opt.drives.length
          ? `<div class="kv">
               <div class="k">Drive</div><div class="v">${esc(
                 [opt.drives[0].vendor, opt.drives[0].model].filter(Boolean).join(" ")
                 || opt.drives[0].device)}</div>
               <div class="k">Reads</div><div class="v">${esc(
                 opt.drives[0].reads || "—")}</div>
             </div>`
          : `<p class="muted">Riparr can't see an optical drive yet. You can finish
               setting up and come back to this — but nothing can be ripped until a
               drive appears.</p>
             ${opt.hint ? `<p class="why">${mdBold(opt.hint)}</p>` : ""}
             ${opt.fixable === "usb-host" ? `<div class="btn-row">
               <button class="btn" id="wz-usb-fix">Make both USB-C sockets work</button>
             </div>
             <p class="help">Reconfigures the second socket and restarts the box, so it
                stops mattering which one you used.</p>` : ""}`}
        </div>
      </div>` : ""}

      <div class="section"><h2>Key</h2><div>
        <div class="f"><span></span><div class="grow" id="wz-key-offer"></div></div>
        <label class="f"><span>MakeMKV key</span>
          <input id="w-key" placeholder="Paste a beta or purchased key">
          <span class="help">The free beta key expires at the end of a month rather
            than a fixed number of days after you enter one, so Riparr says which month
            yours is good for and fetches the next one for you. A
            <a href="${esc(i.homepage)}" target="_blank" rel="noopener">purchased key</a>
            removes the only recurring chore in the product. You can add this later.</span>
        </label>
      </div></div>

      <div class="wz-actions">
        <div class="grow"></div>
        <button class="btn" id="w-skip">Do this later</button>
        <button class="btn primary" id="w-go">Continue</button>
      </div>`;

    offerBetaKey("#wz-key-offer", "#w-key");

    const wzUsbFix = $("#wz-usb-fix");
    if (wzUsbFix) wzUsbFix.onclick = async () => {
      if (!confirm("Make both USB-C sockets work?\n\nThe box will restart and setup "
                   + "will pick up where it left off.")) return;
      wzUsbFix.disabled = true;
      showWaiting("Reconfiguring the USB-C sockets\u2026");
      try { await api.post("/api/system/usb-host", {}); }
      catch (e) { showWaiting(e.message, { retry: true, spin: false }); return; }
      showWaiting("Restarting. This page will come back on its own in a minute or two.",
                  { spin: true });
      waitForBoxBack();
    };

    const accept = $("#mk-accept");
    if (accept) {
      accept.onchange = () => { $("#mk-install").disabled = !accept.checked; };
      $("#mk-install").onclick = async () => {
        $("#mk-install").disabled = true;
        try {
          await api.post("/api/makemkv/install", { accept_eula: accept.checked });
        } catch (e) {
          $("#mk-progress").innerHTML = `<div class="result bad">${esc(e.message)}</div>`;
          return;
        }
        pollMakeMKV();
        watchMakeMKV();
      };
    }

    const save = async () => {
      const k = $("#w-key").value.trim();
      if (k) { try { await api.post("/api/makemkv/key", { key: k }); } catch (e) {} }
      this.next();
    };
    $("#w-go").onclick = save;
    $("#w-skip").onclick = () => this.next();
  },

  share() {
    $("#wz-body").innerHTML = `
      <div class="wz-step">Step 3 of 5</div>
      <h1>Where should finished rips go?</h1>
      <p class="muted">Riparr looks for network shares on your LAN, then writes a real
        test file and reads it back. A wrong path found now is a wrong path you never
        discover at 3am on your first rip.</p>
      ${container ? `<div class="section"><h2>A folder on this computer</h2><div>
        ${folderForm("w")}</div></div>` : ""}
      <div class="section"><h2>Network shares<span class="grow"></span><button class="btn" id="w-scan">Scan again</button></h2>
        <div class="body" id="w-hosts"><div class="result busy"><span class="spin"></span>Looking for shares…</div></div>
        <div class="manual-row">
          <input id="w-manual" placeholder="server name or IP — e.g. mothership.example.lan">
          <button class="btn" id="w-manual-go">Use this server</button>
        </div>
        <p class="help">Discovery only finds servers that advertise themselves. Type one
          in if yours doesn't, or if it's on another subnet.</p>
      </div>
      <div id="w-detail"></div>
      <div class="wz-actions">
        <div class="grow"></div>
        <button class="btn" id="w-skip">Set this up later</button>
        <button class="btn primary" id="w-go" disabled>Continue</button>
      </div>`;
    $("#w-skip").onclick = () => this.next();
    $("#w-go").onclick = () => this.next();
    $("#w-scan").onclick = () => this.scanHosts();
    $("#w-manual-go").onclick = () => this.pickHost($("#w-manual").value.trim());
    $("#w-manual").onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); $("#w-manual-go").click(); }
    };
    bindFolderForm("w", () => { $("#w-go").disabled = false; });
    this.scanHosts();
  },

  async scanHosts() {
    const box = $("#w-hosts");
    box.innerHTML = `<div class="result busy"><span class="spin"></span>Looking for shares…</div>`;
    let hosts = [];
    try { hosts = (await api.post("/api/shares/discover")).hosts; } catch (e) {}
    if (!hosts.length) {
      box.innerHTML = `<div class="result">Nothing advertised itself. Type the server
        name below — discovery finding nothing does not mean there is nothing there.</div>`;
      return;
    }
    box.innerHTML = hosts.map(h => `
      <div class="rowitem" data-host="${esc(h.host)}">
        <div class="grow">
          <div class="t">${esc(h.host)}</div>
          <div class="s">${esc(h.address)} · found by ${esc(h.via === "mdns" ? "Bonjour" : "network scan")}</div>
        </div>
        <span class="badge">SMB</span>
      </div>`).join("");
    $$("#w-hosts .rowitem").forEach(n => n.onclick = () => {
      $$("#w-hosts .rowitem").forEach(x => x.classList.remove("on"));
      n.classList.add("on");
      this.pickHost(n.dataset.host);
    });
  },

  async pickHost(host, creds) {
    if (!host) return;
    this.data.host = host;
    // Carry credentials across a re-browse. The share list itself is behind
    // authentication on most servers, so asking anonymously and only then offering a
    // username means the list is empty exactly when it matters.
    const user = creds ? creds.user : (this.data.suser || "");
    const pass = creds ? creds.pass : (this.data.spass || "");
    this.data.suser = user;
    this.data.spass = pass;

    const d = $("#w-detail");
    // Same shell as the loaded state below -- header, .card, .body. Rendering a
    // .section here and a .card a moment later made the panel change component
    // type mid-flight, which reads as a jump exactly where the eye is waiting.
    d.innerHTML = `<div class="card">
      <header><h3>${esc(host)}</h3></header>
      <div class="body">
        <div class="result busy"><span class="spin"></span>Asking ${esc(host)} what it offers…</div>
      </div></div>`;
    let res;
    try {
      res = await api.post("/api/shares/browse",
                           { host, username: user, password: pass });
    } catch (e) { res = { ok: false, error: e.message, shares: [] }; }

    const needsAuth = !res.ok && /LOGON_FAILURE|ACCESS_DENIED|NT_STATUS_ACCESS/i.test(res.error || "");
    d.innerHTML = `<div class="card">
      <header><h3>${esc(host)}</h3></header>
      <div class="body">
        ${res.ok ? "" : `<div class="result ${needsAuth ? "" : "bad"}"><b>${
            needsAuth ? "This server wants a username and password"
                      : "Couldn't list shares"}</b>
           <div class="why">${esc(res.error)}</div></div>`}
        <label class="f"><span>Username</span>
          <input id="w-suser" value="${esc(user)}" autocomplete="off"
                 placeholder="DOMAIN\\user or user"></label>
        <label class="f"><span>Password</span>
          <input id="w-spass" type="password" value="${esc(pass)}"
                 autocomplete="new-password"></label>
        <div class="btn-row">
          <button class="btn" id="w-recheck">List shares with these credentials</button>
        </div>
        <label class="f"><span>Share</span>
          <input id="w-share" list="w-sharelist" placeholder="OTHER">
          <datalist id="w-sharelist">${
            res.shares.map(s => `<option value="${esc(s)}"></option>`).join("")}</datalist>
          <span class="help">${res.shares.length
            ? "Pick one, or type a share that wasn't listed."
            : "Type the share name — it doesn't have to be one we could list."}</span>
        </label>
        <label class="f"><span>Folder inside the share</span>
          <input id="w-path" placeholder="RiparrDumps">
          <span class="help">Leave empty to use the top level.</span></label>
        <div class="btn-row">
          <button class="btn primary" id="w-test">Test write</button>
        </div>
        <div id="w-testres"></div>
      </div></div>`;

    // Re-ask the server, this time as somebody. Keeps whatever share and folder were
    // already typed, so entering a password does not throw the rest away.
    $("#w-recheck").onclick = () => {
      this.data.share = $("#w-share").value.trim();
      this.data.path = $("#w-path").value.trim();
      this.pickHost(host, { user: $("#w-suser").value.trim(),
                            pass: $("#w-spass").value });
    };
    if (this.data.share) $("#w-share").value = this.data.share;
    if (this.data.path) $("#w-path").value = this.data.path;
    $$("#w-detail input").forEach(i => {
      i.onkeydown = (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        (i.id === "w-suser" || i.id === "w-spass" ? $("#w-recheck") : $("#w-test")).click();
      };
    });

    $("#w-test").onclick = async () => {
      const body = {
        host, share: $("#w-share").value.trim(), path: $("#w-path").value.trim(),
        username: $("#w-suser").value.trim(), password: $("#w-spass").value,
      };
      if (!body.share) {
        $("#w-testres").innerHTML =
          `<div class="result bad"><b>Which share?</b>
           Enter the share name — for \\\\server\\OTHER\\RiparrDumps that is
           <code>OTHER</code>, with <code>RiparrDumps</code> as the folder.</div>`;
        return;
      }
      const out = $("#w-testres");
      out.innerHTML = `<div class="result busy"><span class="spin"></span>Writing a test
        file and reading it back…</div>`;
      try {
        const r = await api.post("/api/shares/test", body);
        if (r.ok) {
          out.innerHTML = `<div class="result ok"><b>The share works</b>
            Wrote a file to ${esc(r.target)}, read it back and deleted it.</div>`;
          await api.post("/api/shares", { ...body, name: `${host}/${body.share}` });
          $("#w-go").disabled = false;
          toast("Share saved", "ok");
        } else {
          out.innerHTML = `<div class="result bad"><b>That didn't work</b>
            Failed at the ${esc(r.stage)} step.<div class="why">${esc(r.error)}</div></div>`;
        }
      } catch (e) {
        out.innerHTML = `<div class="result bad"><b>That didn't work</b>
          <div class="why">${esc(e.message)}</div></div>`;
      }
    };
  },

  async layout() {
    const s = await api.get("/api/settings");
    $("#wz-body").innerHTML = `
      <div class="wz-step">Step 4 of 5</div>
      <h1>How should files be named?</h1>
      <p class="muted">These defaults follow Plex and Jellyfin conventions. You can
        change them later in Settings.</p>
      <div class="section"><div>
        <div class="grid2">
          <label class="f"><span>Movie folder</span>
            <input id="s-movie-folder" value="${esc(s.movie_folder)}"></label>
          <label class="f"><span>TV folder</span>
            <input id="s-tv-folder" value="${esc(s.tv_folder)}"></label>
          <label class="f"><span>Music folder</span>
            <input id="s-music-folder" value="${esc(s.music_folder)}"></label>
        </div>
        <label class="f"><span>Movie file name</span>
          <input id="s-movie" value="${esc(s.movie_template)}"></label>
        <label class="f"><span>Episode file name</span>
          <input id="s-tv" value="${esc(s.tv_template)}"></label>
        <label class="f"><span>When Riparr can't identify a disc</span>
          <select id="s-unknown">
            <option value="label" ${s.on_unknown_disc === "label" ? "selected" : ""}>Use the disc label (default)</option>
            <option value="ask" ${s.on_unknown_disc === "ask" ? "selected" : ""}>Ask me</option>
            <option value="skip" ${s.on_unknown_disc === "skip" ? "selected" : ""}>Skip the disc</option>
          </select>
          <span class="help">Only about the name. The disc label is the better answer
            if rips land in a folder you tidy up later; pick "Ask me" if they go
            straight into a library you browse.</span></label>
      </div></div>
      <div class="wz-actions">
        <div class="grow"></div>
        <button class="btn primary" id="w-go">Continue</button>
      </div>`;
    $("#w-go").onclick = async () => {
      await api.put("/api/settings", {
        movie_folder: $("#s-movie-folder").value, tv_folder: $("#s-tv-folder").value,
        music_folder: $("#s-music-folder").value,
        movie_template: $("#s-movie").value, tv_template: $("#s-tv").value,
        on_unknown_disc: $("#s-unknown").value,
      });
      this.next();
    };
  },

  /* Says what will actually happen next, rather than what the product does in general.
     The old copy promised "insert a disc, close the tray, walk away" and the very next
     screen showed Auto Rip switched off and greyed out — because MakeMKV was still
     compiling and Auto Rip is gated on it being installed. Being sold a feature by the
     page immediately before the page that says you cannot have it yet reads as a broken
     box, not as a build in progress. */
  async done() {
    // Painted twice on purpose: once immediately so the panel is never blank, then again
    // when the box has said what state it is actually in. render() does not await the
    // step, so anything that needs a fetch has to draw something first.
    const paint = (lede, first) => {
      $("#wz-body").innerHTML = `
      <div class="wz-step">All set</div>
      <h1>Riparr is ready</h1>
      <p class="muted">${lede}</p>
      <div class="section"><div>
        <div class="kv">
          <div class="k">${first[0]}</div><div class="v">${first[1]}</div>
          <div class="k">When it's finished</div><div class="v">The disc comes back out</div>
          <div class="k">Everything else</div><div class="v">Lives in Settings, and most people never open it</div>
        </div>
      </div></div>
      <div class="wz-actions">
        <div class="grow"></div>
        <button class="btn primary" id="w-go">Open Riparr</button>
      </div>`;
      $("#w-go").onclick = async () => {
        await api.post("/api/setup/complete");
        location.hash = "#/queue";
        await boot();
      };
    };

    paint(`Everything is configured. One moment — checking what the box can already do.`,
          ["Insert a disc", "Riparr works out what it is"]);

    let st = null;
    try { st = await api.get("/api/status"); } catch (e) { /* offline: keep the neutral copy */ }
    if (!st) return;
    const ar = st.autorip || {};
    const building = !!(st.makemkv && !st.makemkv.installed);

    const lede =
      ar.enabled ? `From here the loop is: insert a disc, close the tray, walk away.
                    The disc ejects when it's done.`
    : ar.ready   ? `Turn on <b>Auto Rip</b> on the next screen and the loop becomes:
                    insert a disc, close the tray, walk away.`
    : building   ? `MakeMKV is still compiling in the background — several minutes, and you
                    can leave this page. <b>Auto Rip</b> becomes available the moment it
                    finishes, and the sidebar tracks it until then.`
    :              `<b>Auto Rip</b> needs one or two more things first. The queue page lists
                    exactly what, and each one links to where to fix it.`;

    paint(lede, ar.enabled
      ? ["Insert a disc", "Riparr identifies it and starts on its own"]
      : building
      ? ["While it builds", "Nothing to watch — carry on, or leave the page entirely"]
      : ["Insert a disc", "Then press Rip. Auto Rip can start it for you once it is on"]);
  },
};

/* A newer MakeMKV than the one built on this box. Installing it is agreeing to its
   licence again -- the same terms, but the agreement is per version and between the
   user and GuinpinSoft, so the button says so rather than carrying the old consent
   over silently. */
function mkUpgradeBlock(mk) {
  if (!mk.upgrade) return "";
  return `
    <div class="alert warn" style="margin-bottom:14px">
      <b>MakeMKV ${esc(mk.upgrade)} is available</b> — this box has
      ${esc(mk.status.version || "an older version")}. The new version is built on this
      device, which takes around half an hour. The one you have keeps working until the
      new one has finished building, and discs wait while it does.
      <div class="btn-row" style="margin-top:10px">
        <button class="btn primary" id="mk-upgrade">Accept licence and upgrade</button>
        <a class="btn" href="${esc(mk.eula_url)}" target="_blank" rel="noopener">Read the licence</a>
      </div>
      <div id="mk-upgrade-progress" style="margin-top:10px"></div>
    </div>`;
}

/* Said once, on the first visit after the box renewed the beta key on its own. The
   renewal keeps a box working while makemkv.com's shop is down, which it often is; it
   is not a substitute for buying MakeMKV, and the dialog says so. Dismissing it is
   remembered on the box, so it comes back only with the next renewal. */
async function showRenewalNotice() {
  let r;
  try { r = (await api.get("/api/makemkv/renewal")).renewal; } catch (e) { return; }
  if (!r || document.getElementById("renewal-dialog")) return;
  const until = r.expires
    ? new Date(r.expires + "T12:00:00").toLocaleDateString(undefined,
        { day: "numeric", month: "long", year: "numeric" })
    : "";
  const d = document.createElement("dialog");
  d.id = "renewal-dialog";
  d.className = "notice-dialog";
  d.innerHTML = `
    <h2>${icon("circle-check", "ok")} MakeMKV key renewed</h2>
    <p>Your MakeMKV beta key ran out, so Riparr put in the new free one that
      GuinpinSoft publishes each month${until ? `. It works until <b>${esc(until)}</b>` : ""}.
      Your discs keep ripping without you having to do anything.</p>
    ${r.shop_open === false ? `
    <p>Riparr can only read your discs because of MakeMKV. GuinpinSoft isn't selling
      licences right now, and their own site asks everyone to use the free beta key
      until they are. When sales reopen, buying one pays the people who make MakeMKV,
      and a bought key never runs out.</p>
    <div class="btn-row">
      <button class="btn primary" id="renewal-dismiss">OK</button>
    </div>` : `
    <p>Riparr can only read your discs because of MakeMKV. If it's worth it to you,
      please buy a licence. It pays the people who make MakeMKV, and a bought key never
      runs out.</p>
    <div class="btn-row">
      <a class="btn primary" href="${esc(r.buy_url)}" target="_blank" rel="noopener"
         id="renewal-buy">Buy MakeMKV</a>
      <button class="btn" id="renewal-dismiss">Dismiss</button>
    </div>`}`;
  document.body.appendChild(d);
  paintIcons(d);
  const close = async () => {
    try { await api.post("/api/makemkv/renewal/dismiss", {}); } catch (e) { /* asked again next visit */ }
    d.close();
    d.remove();
  };
  d.querySelector("#renewal-dismiss").onclick = close;
  const buy = d.querySelector("#renewal-buy");
  if (buy) buy.addEventListener("click", close);
  d.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
  d.showModal();
}

function pollMakeMKV(into = "#mk-progress") {
  const box = $(into);
  if (!box) return;
  const timer = setInterval(async () => {
    let st;
    try { st = await api.get("/api/makemkv/install"); } catch (e) { return; }
    if (st.phase === "done") {
      clearInterval(timer);
      box.innerHTML = `<div class="result ok"><b>Installed</b>${esc(st.message)}</div>`;
      toast("MakeMKV installed", "ok");
      return;
    }
    if (st.phase === "error") {
      clearInterval(timer);
      box.innerHTML = `<div class="result bad"><b>${esc(st.message)}</b>
        ${st.detail ? `<div class="why">${esc(st.detail)}</div>` : ""}</div>`;
      const btn = $("#mk-install") || $("#mk-upgrade");
      if (btn) btn.disabled = false;
      return;
    }
    box.innerHTML = `<div class="result busy"><span class="spin"></span>${esc(st.message || "Working…")}
      <div class="bar" style="margin-top:10px"><i style="width:${(st.progress * 100).toFixed(0)}%"></i></div></div>`;
  }, 700);
}

/* ════════════════════ views ════════════════════ */
const views = {};

/* One page, one thing. The toolbar row of icon-over-label buttons that used to sit
   between Auto Rip and the table is now two actions in the page header: Options and
   Status were links to pages already one click away in the sidebar, and Refresh and
   Eject are the only two verbs this page actually owns.

   The queue and the tray are also one card rather than two sections. "Drive" repeated
   the disc name the empty state had just said, which is the kind of duplication that
   reads as an interface describing its own data model. */
views.queue = async () => {
  // Fetch the drive state rather than reading the snapshot boot() took. The tray is
  // the one thing on this page that changes without the user doing anything -- a disc
  // goes in and nothing on screen knew, and the Refresh button re-rendered the same
  // stale snapshot, so it looked broken rather than slow.
  const [q, st, ar] = await Promise.all([
    api.get("/api/queue"),
    api.get("/api/status"),
    api.get("/api/autorip"),
  ]);
  // A refused duplicate leaves nothing on this page to look at -- no job, no file --
  // so the page it belongs on is Discs, next to the disc in question and the button
  // that overrides the refusal. Checked here because this is the only view that keeps
  // polling, and putting a disc in is the one thing that happens with no user action.
  if (st.duplicate && st.duplicate.fingerprint) {
    goToDuplicate(st.duplicate);
    // Not an empty string. Acknowledging the duplicate is a round trip, and a page
    // that goes blank for even a moment reads as a crash rather than as a redirect.
    return `<div class="card"><div class="empty-state">
      <div class="big">${icon("compact-disc")}</div>
      <h2>You've already ripped ${esc(st.duplicate.title || "this disc")}</h2>
      <p>Taking you to it…</p></div></div>`;
  }
  const jobs = q.jobs;
  const sending = q.sending || [];
  state.typical = q.typical_seconds;
  state.typicalN = q.typical_samples;
  state.typicalStages = q.typical_stages || {};
  state.stageLabels = q.stage_labels || {};
  state.stageOrder = q.stage_order || [];
  state.status = st;
  const drives = state.status.drives || [];
  const inTray = drives.find(d => d.present);
  // Once the disc is identified its job has a real title, which finds a poster where a
  // short volume label ("EXFLM_NA") never would.
  const trayJob = inTray && jobs.find(j => j.title && j.disc_label === inTray.label);
  setDiscArt(inTray && ((trayJob && trayJob.title) || inTray.label));   // fire and forget
  const busy = jobs.some(j => j.state !== "needs_input");
  const loaded = drives.find(d => d.present);
  // One button, both directions. The server decides which from the drive itself; the
  // label only says what it is about to do, so a stale one costs nothing.
  const trayOpen = drives.some(d => d.tray === "open");
  return `
    ${head("Queue", "Ripping and uploading happen as one overlapping operation.",
           `<button class="tool" id="t-refresh"><span class="ti">${icon("arrows-rotate")}</span>Refresh</button>
            <button class="tool" id="t-eject" ${drives.length && !busy ? "" : "disabled"}>
              <span class="ti">${icon("eject")}</span>${trayOpen ? "Close tray" : "Eject"}</button>`)}
    ${autoRipPanel(ar)}
    <div class="card disc-cell${artState.image ? " has-art" : ""}">
      ${artState.image ? `<div class="tray-art" role="presentation"
           style="background-image:url('${artState.image}')"></div>` : ""}
      ${jobs.length ? `${jobs.map(jobRow).join("")}
        ${trayStrip(drives, state.status.optical)}`
      : tray(drives, state.status.optical, loaded && !busy)}
    </div>
    ${sendingStrip(sending)}`;
};

/* ── a job in flight ──
   A table row cannot hold a question, and `needs_input` has to be able to ask one, so
   a job is a block rather than a `<tr>`. That also buys room for the phase line, which
   is the difference between a bar that is moving and a box that has hung -- the
   distinction that decides whether somebody pulls the cable. */

/* ── which disc is this, at a glance ──
   Riparr's three families, in the words on the box. The Queue, History and Discs all
   render this identically, because "is that my DVD or my Blu-ray of the same film" is
   a question the answer to must not change shape depending on where it is asked. */
const FAMILY = {
  dvd:    { label: "DVD",     cls: "fam-dvd" },
  bluray: { label: "Blu-ray", cls: "fam-bluray" },
  uhd:    { label: "4K UHD",  cls: "fam-uhd" },
  cd:     { label: "CD",      cls: "fam-cd" },
};

function familyTag(family, extra = "") {
  const f = FAMILY[family];
  if (!f) return "";
  return `<span class="fam ${f.cls}${extra ? " " + extra : ""}">${esc(f.label)}</span>`;
}

const STATE_LABEL = {
  queued: "Waiting", identifying: "Reading the disc", ripping: "Ripping",
  transferring: "Uploading", verifying: "Verifying", needs_input: "Needs you",
};

/* ── still crossing the network ──
   A disc whose rip is on the card has already been handed back, and the next one may
   well be spinning. These jobs are finished as far as the user is concerned -- they
   just are not *there* yet -- so they get a quiet strip under the drive rather than a
   panel competing with the disc actually in the machine. */
function sendingStrip(sending) {
  if (!sending.length) return "";
  return `<div class="sending">
    <div class="sending-head">${icon("upload")}
      <span>${sending.length === 1 ? "Still crossing to your library"
                                   : `${sending.length} still crossing to your library`}</span>
      <span class="grow"></span>
      <span class="muted">the drive is free — put the next disc in</span></div>
    ${sending.map(j => {
      const done = j.state === "verifying" ? 100 : Number(pct(j.bytes_sent, j.bytes_total));
      return `<div class="send-row">
        <span class="send-name" title="${esc(j.title || j.disc_label || "")}">${
          esc(j.title || j.disc_label || "Unknown disc")}</span>
        ${familyTag(j.disc_family)}
        <div class="send-bar"><i style="width:${done}%"></i></div>
        <span class="send-pct">${
          j.state === "verifying" ? "checking"
          : done > 0 ? `${Math.round(done)}%` : "waiting"}</span>
        <span class="send-size muted">${esc(filesize(j.bytes_total))}</span>
        <button class="icon-btn" data-cancel="${j.id}" title="Cancel">${icon("xmark")}</button>
      </div>`;
    }).join("")}
  </div>`;
}


/* What a season job is, in the four words there is room for next to its title. A TV
   job's own title is the series, which on its own reads exactly like a film -- and the
   difference between "ripping Twin Peaks" and "ripping six episodes of Twin Peaks"
   is the whole reason somebody would look at this panel. */
function seasonTag(j) {
  const plan = j.episode_plan;
  if (!plan || !(plan.episodes || []).length) return "";
  const kept = plan.episodes.filter(e => e.include !== false);
  if (!kept.length) return "";
  const done = kept.filter(e => e.state === "done").length;
  const range = kept.length === 1 ? episodeCode(kept[0])
    : `${episodeCode(kept[0])}–${episodeCode(kept[kept.length - 1]).split("E").pop()}`;
  return ` <span class="season-tag">${esc(range)}${
    done && done < kept.length ? ` · ${done}/${kept.length} done` : ""}</span>`;
}

/* The same four words for a music CD: how many tracks, and how many are through. */
function albumTag(j) {
  const a = j.album;
  if (!a) return "";
  if (a.source === "files") {
    return a.files ? ` <span class="season-tag">${a.files} file${a.files === 1 ? "" : "s"}</span>` : "";
  }
  const rows = a.tracks || [];
  if (!rows.length) return "";
  const done = rows.filter(r => r.state === "ripped").length;
  return ` <span class="season-tag">${rows.length} track${rows.length === 1 ? "" : "s"}${
    done && done < rows.length && j.state === "ripping" ? ` · ${done}/${rows.length} read` : ""}</span>`;
}

function jobRow(j) {
  if (j.state === "needs_input") return identifyPrompt(j);
  const ripPct = pct(j.bytes_ripped, j.bytes_total);
  const sentPct = pct(j.bytes_sent, j.bytes_total);
  const verPct = pct(j.bytes_verified, j.bytes_total);
  // The bar shows the stage that is happening now, which is what a stepper promises.
  // stage_pct is reported by every stage including identification, where there are no
  // bytes to count -- reading an encrypted disc is minutes of CPU before a file exists,
  // and that was the stretch with nothing on screen at all.
  const stage = typeof j.stage_pct === "number" ? j.stage_pct * 100 : null;
  const byBytes = j.state === "ripping" ? ripPct
                : j.state === "transferring" ? sentPct
                : j.state === "verifying" ? verPct : 0;
  const active = stage !== null ? stage : byBytes;
  // Reading the disc reports nothing, and MakeMKV is silent until its first progress
  // line, so a real rip opens with a bar sitting at zero. Sweep it instead: "moving,
  // but I cannot tell you how far" is a different message from "stopped".
  const working = active <= 0
    && ["identifying", "queued", "ripping", "transferring", "verifying"].includes(j.state);

  // Three steps, always all three, so the shape of the job is legible before it starts
  // and the user can see what is still to come. The old version was three spans of
  // 11.5px muted text distinguished only by colour -- the active one was technically
  // marked and practically invisible.
  // In direct mode the bytes coming off the disc are going onto the share *as they
  // are read* -- there is no separate upload, only a rename at the end. So Rip and
  // Upload are genuinely one operation and the stepper says so: both light together,
  // joined, and both carry the same number, because it is the same number. This is
  // what D11 promised and the mount delivered by another route.
  const together = j.mode === "direct";
  const steps = [
    { key: "ripping", label: "Rip", pct: ripPct },
    { key: "transferring", label: together ? "To library" : "Upload",
      pct: together ? ripPct : sentPct },
    { key: "verifying", label: "Verify", pct: verPct },
  ];
  const order = ["queued", "identifying", "ripping", "transferring", "verifying"];
  const at = order.indexOf(j.state);
  // Identification belongs to Rip as far as anyone watching is concerned -- it is the
  // box reading the disc. Without this map no step matched `identifying` at all, so
  // for the first ten minutes of every rip all three pills sat grey and the interface
  // looked idle while the drive was audibly working.
  const stageOf = { queued: "ripping", identifying: "ripping", ripping: "ripping",
                    transferring: "transferring", verifying: "verifying" };
  const nowKey = stageOf[j.state];
  const stepHtml = steps.map((st, i) => {
    const mine = order.indexOf(st.key);
    // Direct mode: while the disc is being read the film is already landing on the
    // share, so "ripping" lights the transfer step too.
    const isNow = nowKey === st.key
      || (together && st.key === "transferring" && nowKey === "ripping")
      || (together && st.key === "ripping" && nowKey === "transferring");
    const done = st.pct >= 100 || (at > mine && at !== -1);
    const cls = [isNow ? "now" : done ? "done" : "todo"];
    if (together && i < 2) cls.push(i === 0 ? "pair-a" : "pair-b");
    const mark = done ? icon("circle-check") : isNow ? `<span class="pip"></span>`
                                                     : `<span class="pip hollow"></span>`;
    // The live pill shows the stage's own number, which during identification is the
    // only number there is.
    const live = isNow && stage !== null ? stage : st.pct;
    const val = isNow && live > 0 ? `${Math.round(live)}%` : "";
    return `<div class="step ${cls.join(" ")}">${mark}<span class="step-l">${st.label}</span>
      ${val ? `<span class="step-v">${val}</span>` : ""}</div>`;
  }).join("");

  return `
    <div class="job">
      <div class="job-head">
        <div class="grow">
          <div class="job-title">${esc(j.title || j.disc_label || "Unknown disc")}${
            seasonTag(j)}${albumTag(j)}</div>
          <div class="job-phase">${esc(j.phase || STATE_LABEL[j.state] || j.state)}</div>
        </div>
        ${familyTag(j.disc_family)}
        ${j.mode ? `<span class="badge ${j.mode === "burst" ? "burst" : ""}">${esc(j.mode)}</span>` : ""}
        <span class="badge state">${esc(STATE_LABEL[j.state] || j.state)}</span>
        <button class="icon-btn" data-cancel="${j.id}" title="Cancel">${icon("xmark")}</button>
      </div>
      ${j.warning ? `<div class="job-warn">${icon("triangle-exclamation")}
        <span>${esc(j.warning)}</span></div>` : ""}
      <div class="job-meter">
        <div class="bar${working ? " working" : ""}"><i style="width:${active}%"></i></div>
        <div class="job-figs">
          <span class="job-pct">${active > 0 ? `${Math.round(active)}%` : ""}</span>
          <span class="grow"></span>
          ${j.eta_seconds
            ? `<span class="job-eta">${esc(duration(j.eta_seconds))} left</span>`
            // No percentage to show means a stage that cannot report one -- reading an
            // encrypted disc is minutes of CPU and MakeMKV emits no progress at all
            // during it. Elapsed time is not progress, but it is true, it moves every
            // second, and it is the difference between "working" and "hung".
            : j.started_at
            ? `<span class="job-eta">${esc(duration(Math.max(0, (Date.now() / 1000) - j.started_at)))} so far${
                state.typical
                  ? ` · <span class="job-guess">usually done by ${esc(clockAt(j.started_at + state.typical))}</span>`
                  : ""}</span>`
            : ""}
        </div>
      </div>
      <div class="job-steps${together ? " paired" : ""}">${stepHtml}${
        together ? `<span class="pair-note">at once</span>` : ""}</div>
      ${stageClock(j)}
    </div>`;
}

/* Point the browser at the disc it already has, once. The acknowledgement is what
   stops it happening again on the next poll -- without it the page would bounce back
   to Discs every five seconds and the user could never leave. */
async function goToDuplicate(dupe) {
  try { await api.post("/api/duplicate/ack", {}); } catch (e) { /* show it anyway */ }
  location.hash = `#/discs/${encodeURIComponent(dupe.fingerprint)}`;
}

/* ── the counting timer ──
   MakeMKV cannot say how far through a disc scan it is, and the kernel cannot see the
   reads because they go through /dev/sg0 -- so for the sixteen minutes before a byte
   is written there is no percentage to show and never will be. What there is: this box
   has done this before and took about as long each time.

   So the slow stages get a clock instead of a bar. It counts up (which is always true)
   against the median (which is a guess, and says so), and the remaining stages are
   added on to answer the question actually being asked -- when can I come back. */
function stageClock(j) {
  const med = state.typicalStages || {};
  const order = state.stageOrder || [];
  const name = j.stage_name;
  if (!name || !j.stage_started) return "";
  const label = (state.stageLabels || {})[name] || name;
  const elapsed = Math.max(0, Date.now() / 1000 - j.stage_started);
  const mine = med[name] && med[name].seconds;

  // Everything after this stage, at its usual cost. Verification is skipped when it
  // is off, because promising a stage that will not run is worse than a vaguer number.
  const at = order.indexOf(name);
  const rest = at < 0 ? [] : order.slice(at + 1)
    .filter(k => med[k] && !(k === "verify" && state.settings
                             && state.settings.verify_mode === "off"));
  const restSecs = rest.reduce((a, k) => a + med[k].seconds, 0);

  if (!mine) {
    return `<div class="clock">
      <span class="clock-stage">${esc(label)}</span>
      <span class="clock-el">${esc(duration(elapsed))}</span>
      <span class="grow"></span>
      <span class="muted">no history for this stage yet</span></div>`;
  }
  const left = mine - elapsed;
  const over = left < 0;
  // A stage that has run long is not a stage that has failed, and saying "0 min left"
  // for six minutes is how an interface loses the user's trust. Say the true thing.
  const rem = over ? `${duration(-left)} over the usual ${duration(mine)}`
                   : `about ${duration(left)} left in this stage`;
  const total = over ? null : left + restSecs;
  return `<div class="clock${over ? " over" : ""}">
    <span class="clock-stage"><i class="sg-${esc(name)}"></i>${esc(label)}</span>
    <span class="clock-el">${esc(duration(elapsed))} of ~${esc(duration(mine))}</span>
    <span class="grow"></span>
    <span class="clock-est">${esc(rem)}${
      total != null && restSecs > 0
        ? ` · <b>done around ${esc(clockAt(Date.now() / 1000 + total))}</b>` : ""}</span>
  </div>
  <div class="clock-bar"><i class="sg-${esc(name)}"
       style="width:${Math.min(100, (elapsed / mine) * 100).toFixed(1)}%"></i></div>`;
}

/* The server is allowed to change a setting you did not send -- see db.reconcile,
   where turning on direct rips takes deep verification with it, because deep has
   nothing to compare against once there is only one copy. Everything it changed comes
   back under `adjusted`, so the fix is to copy it into local state rather than to
   re-fetch, and callers get the map back so they can mention it. */
function applyAdjusted(res) {
  const adj = (res && res.adjusted) || {};
  if (state.settings) Object.assign(state.settings, adj);
  return adj;
}

/* `direct` is passed rather than read, because the caller has already worked out
   whether this rip has two copies and the answer changes what "quick" is worth saying
   about. On a direct rip the size check is not the cheap half of a choice -- it is the
   whole of what can honestly be checked, and the note should say why rather than
   leaving somebody hunting for a deep option that is deliberately absent. */
function verifyNote(direct) {
  const s = state.settings || {};
  if (s.verify_mode === "off") return "Nothing is checked after the upload.";
  if (s.verify_mode === "deep")
    return "Reads the whole film back off the share — roughly doubles the time and needs as much free space again.";
  return direct
    ? "Compares the size on your library with what was sent. Going straight to your library leaves one copy, so there is nothing to hash it against — this is the whole check."
    : "Compares the size on your library with what was sent.";
}

const leg = (p) => (p >= 100 ? "\u2713" : p > 0 ? `${Math.round(p)}%` : "");

/* Time, not bytes. concept.md says the user should never see a gigabyte and says the
   same about progress and time estimates; the queue did the first half and showed two
   bars that answered "how far" but never "how long". */
/* A wall-clock time, because "usually done by 07:12" is a thing a person can plan
   around and "about 26 minutes" is a thing they have to do arithmetic on. */
function clockAt(epochSeconds) {
  const d = new Date(epochSeconds * 1000);
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function duration(sec) {
  sec = Math.max(0, Math.round(sec));
  if (sec < 90) return `${sec}s`;
  const m = Math.round(sec / 60);
  if (m < 90) return `${m} min`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

/* ── the identify prompt ──
   `on_unknown_disc` has defaulted to "ask" since the beginning and nothing anywhere
   asked. This is the asking. */
/* ── the episode plan ──
   A season disc asks a different question from a film disc. A film asks "what is this
   and which title is it"; a season asks "is this the right order, starting at the right
   number", which is a table, not a radio group.

   The table is the answer to a problem that has no clean automatic solution: the disc
   knows its own episode order and the metadata knows the episode names, and on a
   handful of famous shows the two disagree because the broadcast order was not the
   production order. Riparr takes the sequence from the disc and the names from TVmaze
   and shows both together, so the disagreement is visible in one glance instead of
   being discovered a year later mid-rewatch. Shifting the first episode number
   renumbers and renames in one move, which fixes the whole disc in one control. */

function seasonPrompt(j) {
  const plan = j.episode_plan || {};
  const rows = plan.episodes || [];
  // Read already and ejected, waiting only on its names: nothing here touches the disc,
  // and an extra that wasn't read can't be added now.
  const held = !!(plan.hold && j.local_path);
  const verb = held ? "File" : "Rip";
  const extrasShown = (plan.extras || []).filter(x => !held || x.state === "ripped");
  // Any season plan can turn out to be a film -- two versions of one film can read as
  // two episodes. Plans made before the server offered a choice get
  // the longest title, under the plan's name.
  const filmRows = (plan.episodes || []).filter(e => !held || e.state === "ripped");
  const film = plan.film_option || (filmRows.length ? {
    title_index: filmRows.reduce((a, b) => (b.seconds > a.seconds ? b : a)).title_index,
    name: plan.series || j.title || "",
  } : null);
  const opts = plan.series_options || [];
  const trust = { high: ["Read off the disc", "ok"], medium: ["Very likely right", ""],
                  low: ["A guess", "warn"] }[plan.confidence] || ["", ""];
  return `
    <div class="job needs">
      <div class="job-head">
        <div class="grow">
          <div class="job-title">${esc(plan.series || j.disc_label || "A season disc")}</div>
          <div class="job-phase">${esc(j.question || "Check this before Riparr rips it.")}</div>
        </div>
        <span class="badge warn">${held ? "Ripped — needs a name" : "Needs you"}</span>
      </div>

      ${(plan.warnings || []).length ? `
        <ul class="ep-warnings">
          ${plan.warnings.map(w => `<li>${esc(w)}</li>`).join("")}
        </ul>` : ""}

      <div class="ep-controls">
        <label class="f"><span>Series</span>
          ${opts.length ? `
            <select id="ep-series">
              ${opts.map(o => `<option value="${o.id}" data-name="${esc(o.name || "")}"
                ${o.id === plan.series_id ? "selected" : ""}>${esc(o.name)}${
                  o.year ? ` (${esc(o.year)})` : ""}${
                  o.network ? ` — ${esc(o.network)}` : ""}</option>`).join("")}
              <option value="">Not listed — use the name below</option>
            </select>` : ""}
          <input id="ep-name" value="${esc(plan.series || "")}"
                 placeholder="e.g. Twin Peaks">
          <span class="help">${opts.length
            ? "Picking a different series re-fetches the episode names. The box below "
              + "is the folder name."
            : "This is the folder name."}</span></label>
        <label class="f"><span>Season</span>
          <input id="ep-season" type="number" min="0" max="99" style="width:80px"
                 value="${plan.season === null || plan.season === undefined
                          ? "" : plan.season}">
          <span class="help">Set 0 to file these as specials.</span></label>
        <label class="f"><span>First episode</span>
          <input id="ep-first" type="number" min="1" max="999" style="width:80px"
                 value="${rows.length ? (rows[0].position || rows[0].episode) : 1}">
          <span class="help">Shift this if the disc doesn't start where TVmaze does.</span>
        </label>
      </div>

      ${trust[0] ? `<div class="ep-trust">
        <span class="badge ${trust[1]}">${esc(trust[0])}</span>
        <span class="muted">Episode order ${plan.order_source === "segments"
          ? "came from the disc's own “play all” list, which is as good as it gets."
          : plan.order_source === "source"
          ? "came from the disc's playlist numbering."
          : "could not be read from the disc — this is the order MakeMKV found them in."
        }</span></div>` : ""}

      ${(() => {
        const w = plan.witness || {};
        if (w.show === "agree" && w.verdict === "agree")
          return `<div class="ep-trust"><span class="badge ok">Two sources agree</span>
            <span class="muted">TVmaze and Wikidata both say this is the show, and agree on
            ${w.agree} of these episode names.</span></div>`;
        if (w.show === "agree")
          return `<div class="ep-trust"><span class="badge ok">Show confirmed</span>
            <span class="muted">Wikidata, checked separately, finds the same show.</span></div>`;
        if (w.show === "unavailable" && plan.series_id)
          return `<div class="ep-trust"><span class="muted">Named from TVmaze alone —
            Wikidata couldn't be reached to double-check.</span></div>`;
        return "";
      })()}

      <div class="ep-table" id="ep-rows" data-dvd="${esc(JSON.stringify(plan.dvd_map || {}))}"
           data-names="${esc(JSON.stringify(plan.guide_names || {}))}"
           data-season="${plan.season ?? ""}" data-sid="${plan.series_id || ""}">
        ${rows.map((e, i) => episodeRow(e, i, rows.length)).join("")}
      </div>

      ${extrasShown.length ? `
        <details class="ep-extras"${extrasShown.some(x => x.include) ? " open" : ""}>
          <summary>${extrasShown.length} extra${extrasShown.length === 1 ? "" : "s"} on this
            disc <span class="muted">— tick any you want; they go in the show's
            Featurettes folder, where Plex and Jellyfin look</span></summary>
          <div class="ep-table" id="ep-extras">
            ${extrasShown.map(x => `
              <div class="ep-row ep-extra${x.include ? "" : " dropped"}" data-xi="${x.title_index}">
                <input type="checkbox" class="ep-keep" ${x.include ? "checked" : ""}>
                <span class="ep-num muted">${x.special
                  ? esc(`S${String(x.special.season).padStart(2, "0")}E${String(x.special.episode).padStart(2, "0")}`)
                  : "Extra"}</span>
                <span class="ep-dur">${esc(duration(x.seconds))}</span>
                <input class="ep-title" value="${esc(x.name || "")}" placeholder="What is it?">
                <span class="ep-src muted">Title ${x.title_index}</span>
                <span class="ep-move"></span>
              </div>`).join("")}
          </div>
        </details>` : ""}

      <div class="btn-row">
        <button class="btn primary" data-answer-season="${j.id}" data-verb="${verb}">
          ${verb} ${rows.length} episode${rows.length === 1 ? "" : "s"}</button>
        <button class="btn" data-skip="${j.id}" data-held="${held ? 1 : ""}">${
          held ? "Discard what was read" : "Skip this disc"}</button>
      </div>
      ${film ? `
        <details class="ep-film">
          <summary>Not episodes? File it as a film instead</summary>
          <div class="btn-row">
            <select id="film-title" aria-label="Which title is the film">
              ${[...filmRows, ...extrasShown].map(r => `
                <option value="${r.title_index}"${
                  r.title_index === film.title_index ? " selected" : ""}>
                  Title ${r.title_index} · ${esc(duration(r.seconds))}</option>`).join("")}
            </select>
            <input id="film-name" value="${esc(film.name || "")}"
                   placeholder="Film name (Year)" aria-label="Film name">
            <button class="btn" data-film="${j.id}">File as a film</button>
          </div>
          <div class="muted">Only the chosen title is filed, under Movies. The other
            titles are let go.</div>
        </details>` : ""}
      <div class="ep-credit muted">Episode names from
        <a href="https://www.tvmaze.com" target="_blank" rel="noopener">TVmaze</a>.</div>
    </div>`;
}

function episodeRow(e, i, total) {
  const span = e.episode_last && e.episode_last > e.episode;
  return `
    <div class="ep-row" data-ti="${e.title_index}">
      <input type="checkbox" class="ep-keep" ${e.include === false ? "" : "checked"}>
      <span class="ep-num">${esc(episodeCode(e))}${span ? "" : ""}</span>
      <span class="ep-dur">${esc(duration(e.seconds))}</span>
      <input class="ep-title" value="${esc(e.episode_title || "")}"
             data-orig="${esc(e.episode_title || "")}"
             placeholder="${span ? "Two episodes in one file" : "No name"}">
      <span class="ep-src muted">${esc(e.source || `Title ${e.title_index}`)}</span>
      <span class="ep-move">
        <button class="btn tiny" data-special="${e.title_index}"
                title="File as a special (Season 00), outside the numbering">S00</button>
        <button class="btn tiny" data-up="${e.title_index}" ${i === 0 ? "disabled" : ""}
                title="Move earlier">↑</button>
        <button class="btn tiny" data-down="${e.title_index}"
                ${i === total - 1 ? "disabled" : ""} title="Move later">↓</button>
      </span>
    </div>`;
}

function episodeCode(e) {
  const pad = (n) => String(n).padStart(2, "0");
  const head = (e.season === null || e.season === undefined)
    ? `E${pad(e.episode)}` : `S${pad(e.season)}E${pad(e.episode)}`;
  return (e.episode_last && e.episode_last > e.episode)
    ? `${head}-E${pad(e.episode_last)}` : head;
}

function identifyPrompt(j) {
  if ((j.episode_plan || {}).episodes) return seasonPrompt(j);
  const titles = (j.titles || []).filter(t => t.seconds >= 60);
  const music = j.kind === "music";
  const data = j.kind === "data";
  return `
    <div class="job needs">
      <div class="job-head">
        <div class="grow">
          <div class="job-title">${esc(j.disc_label || (music ? "A music CD" : "A disc"))}</div>
          <div class="job-phase">${esc(j.question || "Riparr needs a hand with this one.")}</div>
        </div>
        <span class="badge warn">Needs you</span>
      </div>
      ${music ? `
      <label class="f wide"><span>What is this album?</span>
        <input id="ni-name" value="${esc(j.title || "")}" placeholder="e.g. Pink Floyd - The Wall">
        <span class="help">The artist, a dash, then the album. The tracks are numbered;
          Riparr remembers the name if this CD comes back.</span></label>` : data ? `
      <label class="f wide"><span>What should the image be called?</span>
        <input id="ni-name" value="${esc(j.title || "")}" placeholder="e.g. Age of Empires II">
        <span class="help">Saved as this name with .iso on the end, in the Data
          folder.</span></label>` : `
      <label class="f wide"><span>What is this film?</span>
        <input id="ni-name" value="${esc(j.title || "")}" placeholder="e.g. The Matrix (1999)">
        <span class="help">A year in brackets is used as the year. Without one Riparr
          won't invent it.</span></label>`}
      ${titles.length > 1 ? `
        <div class="ni-titles">
          <div class="ni-label">Which title is the film?</div>
          ${titles.map(t => `
            <label class="ni-title">
              <input type="radio" name="ni-title-${j.id}" value="${t.index}"
                     ${t.index === j.chosen_title ? "checked" : ""}>
              <span class="ni-dur">${esc(duration(t.seconds))}</span>
              <span class="ni-name">${esc(t.name || `Title ${t.index}`)}</span>
              <span class="ni-size muted">${t.bytes ? esc(gb(t.bytes)) : ""}</span>
            </label>`).join("")}
        </div>` : ""}
      <div class="btn-row">
        <button class="btn primary" data-answer="${j.id}">${data ? "Save it" : "Rip it"}</button>
        <button class="btn" data-skip="${j.id}">Skip this disc</button>
      </div>
    </div>`;
}

const gb = (b) => `${(b / 1073741824).toFixed(1)} GB`;

/* ── the tray ──
   The disc and the drive holding it are one fact, so they are drawn once. Which of
   the three shapes below applies depends only on how far up the chain something is
   missing: no drive at all, a drive with an open tray, or a disc sitting in one. */

function driveName(d) {
  return d.known_as || [d.vendor, d.model].filter(Boolean).join(" ") || "Optical drive";
}

/* ── what the drive can read ──
   Three chips, always all three, lit or not. Showing only what a drive *can* do would
   answer the question people ask ("what have I got?") and not the one that costs them
   money ("can it do the discs on my shelf?") — and 4K is the one that costs money, so
   it is never folded into Blu-ray however tempting the width saving is.

   The server decides the 4K chip. It is the one of the three that hardware cannot
   self-report: there is no MMC profile for UHD, so the answer comes from the drive
   registry and from MakeMKV, and neither of those is in the browser. */
function driveTags(d) {
  const uhdOn = d.uhd === "yes" || d.libredrive === "enabled";
  const chips = [
    ["DVD", !!d.reads_dvd, null],
    ["Blu-ray", !!d.reads_bluray, null],
    ["4K UHD", uhdOn, d.reads_bluray ? d.uhd_label : null],
  ];
  return `<span class="drive-tags">${chips.map(([label, on, title]) =>
    `<span class="tag ${on ? "on" : ""}"${title ? ` title="${esc(title)}"` : ""}>${label}</span>`
  ).join("")}</span>`;
}

/* The drive, its device node and what it reads — one line, used by every tray shape
   so the three cannot drift apart. */
function driveLine(d) {
  return `<p class="tray-drive">${esc(driveName(d))}
    <span class="dev">${esc(d.device)}</span>${driveTags(d)}</p>`;
}

// The diagnosis hints mark their single actionable sentence with **bold**. Escape
// first, then promote -- never the other way round.
function mdBold(text) {
  return esc(text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
}

function tray(drives, optical, canRip) {
  if (!drives.length) {
    // An empty card used to render as nothing at all, so "no drive" was communicated
    // by absence -- the one case where the user most needs to be told something.
    const hint = optical && optical.hint;
    // When the box can put it right itself, offer the button instead of asking the
    // user to understand device trees. The wrong-socket case is the common one and it
    // is invisible: that port logs nothing at all when you plug something into it.
    const fixable = optical && optical.fixable === "usb-host";
    return `<div class="empty-state tray-none">
      <div class="big">${icon("triangle-exclamation")}</div>
      <h2>No optical drive detected</h2>
      <p>Riparr has nothing to read a disc with, so nothing else on this page can
         happen yet.</p>
      ${hint ? `<p class="why">${mdBold(hint)}</p>` : ""}
      ${fixable ? `<div class="btn-row" style="justify-content:center">
        <button class="btn primary" id="usb-host-fix">Make both USB-C sockets work</button>
      </div>
      <p class="micro">This reconfigures the second socket and restarts the box, so it
         stops mattering which one you used. About a minute.</p>` : ""}
    </div>`;
  }
  const d = drives.find(x => x.present) || drives[0];
  if (!d.present) {
    return `<div class="empty-state">
      <div class="big">${icon("compact-disc")}</div>
      <h2>Nothing in the queue</h2>
      <p>Insert a disc and close the tray. Riparr takes it from there.</p>
      ${driveLine(d)}
    </div>`;
  }
  /* A disc this drive cannot read is not an error state to be discovered three
     minutes into a rip. It is the tray, described accurately, with the reason. */
  if (d.cannot_read) {
    return `<div class="empty-state tray-loaded bad">
      <div class="big">${icon("triangle-exclamation")}</div>
      <h2>${esc(d.label || d.disc_word || "Disc loaded")}</h2>
      <p class="why">${esc(d.cannot_read)}</p>
      ${driveLine(d)}
    </div>`;
  }
  /* "BD-ROM" is what the drive calls it. "4K UHD disc" is what is printed on the box
     the user is holding, and the server works out which of the two this is. */
  const what = d.disc_word || d.media;
  return `<div class="empty-state tray-loaded">
    <div class="big spinning">${icon("compact-disc")}</div>
    <h2>${esc(d.label || (d.disc_family === "cd" ? (d.disc_word || "CD") : "Disc loaded"))}</h2>
    <p>${what && (d.label || d.disc_family !== "cd") ? `${esc(what)} \u2014 loaded and ready.` : "Loaded and ready."}</p>
    ${d.space_warning ? `<p class="why warn-text">${esc(d.space_warning)}</p>`
      : d.space_note ? `<p class="why muted">${esc(d.space_note)}</p>` : ""}
    ${canRip ? `<div class="btn-row tray-go">
      <button class="btn primary" id="rip-now">${icon("play")} Rip this disc</button>
    </div>` : ""}
    ${driveLine(d)}
  </div>`;
}

/* When there are rips to look at, the tray is a footer on the same card rather than
   the hero -- present, but not competing with the thing that is actually moving. */
function trayStrip(drives, optical) {
  if (!drives.length) {
    return `<div class="tray-strip bad">${icon("triangle-exclamation")}
      <span>No optical drive detected</span></div>`;
  }
  const d = drives.find(x => x.present) || drives[0];
  return `<div class="tray-strip">${icon("compact-disc")}
    <span>${esc(driveName(d))} <span class="dev">${esc(d.device)}</span></span>
    ${driveTags(d)}
    <span class="grow"></span>
    <span class="${d.present ? "loaded" : "muted"}">${
      d.present ? esc(d.label || d.disc_word || "disc loaded") : "tray empty"}</span></div>`;
}

const pct = (a, b) => (b ? Math.min(100, (a / b) * 100).toFixed(1) : 0);

/* The checklist is the answer to "it isn't auto ripping" -- a question asked most
   often with the switch already ON, when something downstream broke afterwards. So
   every prerequisite is listed whether or not it is met, and each row says what
   currently satisfies it rather than only complaining when it doesn't.

   Closed by default once everything passes: five green rows on the landing page are
   noise until the day they aren't. `<details>` rather than a JS disclosure, so the
   open/closed state survives the poll that re-renders this page. */
const CHECK_ICON = { ok: "circle-check", warn: "triangle-exclamation", fail: "circle-exclamation" };

function autoRipPanel(ar) {
  const on = ar.enabled;
  const checks = ar.checks || [];
  const fails = checks.filter(c => c.state === "fail").length;
  const warns = checks.filter(c => c.state === "warn").length;
  return `
    <div class="autorip ${on ? "on" : ar.ready ? "" : "blocked"}">
      <label class="ar-switch ${ar.ready ? "" : "off"}">
        <input type="checkbox" id="autorip" ${on ? "checked" : ""}
               ${ar.ready ? "" : "disabled"}>
        <span class="track"></span>
      </label>
      <div class="ar-text">
        <div class="ar-title">Auto Rip</div>
        <div class="ar-sub">${
          on ? "Insert a disc and walk away. Riparr does the rest and ejects when it's done."
          : ar.ready ? "Turn this on and Riparr starts ripping the moment a disc is inserted."
          : "Not available yet \u2014 see below."}</div>
        ${checkList(checks, fails, warns)}
      </div>
    </div>
    ${ripOptions()}`;
}

/* ── how every rip behaves ──
   These two settings kept being bolted onto the end of the Auto Rip blurb until it was
   a paragraph with form controls buried in it. They are not part of the switch: they
   govern a rip started by hand too. So they get their own strip, two matched cards,
   each with its control on the top line and the consequence underneath -- the same
   shape twice, which is what makes a panel read as designed rather than accumulated. */
function ripOptions() {
  const s = state.settings || {};
  const lib = (state.status && state.status.library) || {};
  const direct = s.transfer_mode === "direct";
  const card = s.card_speed || {};
  return `
  <div class="rip-opts">
    <div class="ropt">
      <div class="ropt-head">
        <span class="ropt-k">${icon("hard-drive")} Each rip goes</span>
        ${container ? "" : `<button class="btn sm" id="ar-speedtest"
                title="Measures your card and says which of these suits it">Test my card</button>`}
        <select id="ar-route" title="Applies to every rip, automatic or started by hand">
          ${opt("direct", "straight to your library", s.transfer_mode)}
          ${opt("auto", container ? "to the staging folder first, then sent"
                                  : "onto the card first, then sent", s.transfer_mode)}
        </select>
      </div>
      <p class="ropt-why">${
        container
          ? (direct ? `Each file is made in a hidden folder inside your library and moved into
                       place when it's whole.`
                    : `The rip is finished in the staging folder before anything is sent, so
                       that folder needs room for a whole disc.`)
          : direct
          ? `No size limit, so a Blu-ray fits whatever card you have, and the card stops
             wearing out.${card.write_mbs
               ? ` Yours writes at about <b>${esc(String(card.write_mbs))} MB/s</b>.` : ""}`
          : `The rip is safe on the card before anything is sent, so a network that drops
             mid-disc costs a re-send rather than a re-rip.`}</p>
      ${!lib.mounted && direct && container ? `<p class="ropt-warn">
        ${icon("triangle-exclamation")} <span>${esc(lib.reason || "No library yet.")}</span></p>`
      : !lib.mounted && direct ? `<p class="ropt-warn">${icon("triangle-exclamation")}
        <span>Your library isn't connected, so rips will stage on the card until it is.
        <button class="btn tiny" data-remount>Reconnect</button>
        <span class="test-out" data-remount-out></span></span></p>` : ""}
      <span class="test-out ropt-out" id="ar-speed-out"></span>
    </div>

    <div class="ropt">
      <div class="ropt-head">
        <span class="ropt-k">${icon("circle-check")} After each rip</span>
        <select id="ar-verify" title="Applies to every rip, automatic or started by hand">
          ${opt("quick", "quick check", s.verify_mode)}
          ${direct ? "" : opt("deep", "deep check (slow)", s.verify_mode)}
          ${opt("off", "no check", s.verify_mode)}
        </select>
      </div>
      <p class="ropt-why">${verifyNote(direct)}</p>
    </div>
  </div>`;
}

function checkList(checks, fails, warns) {
  if (!checks.length) return "";
  const summary =
    fails && warns ? `${fails} to fix, ${warns} to watch`
    : fails ? `${fails} thing${fails === 1 ? "" : "s"} to fix first`
    : warns ? `${warns} thing${warns === 1 ? "" : "s"} worth knowing about`
    : `All ${checks.length} checks pass`;
  const worst = fails ? "fail" : warns ? "warn" : "ok";
  return `<details class="ar-checks" ${fails || warns ? "open" : ""}>
    <summary><span class="cl-sum ${worst}">${icon(CHECK_ICON[worst])} ${esc(summary)}</span></summary>
    <ul>${checks.map(c => `
      <li class="${esc(c.state)}">
        <span class="cl-mark">${icon(CHECK_ICON[c.state] || "circle-info")}</span>
        <span class="cl-what">${esc(c.what)}</span>
        <span class="cl-detail">${c.where && c.state !== "ok"
          ? `<a href="${esc(c.where)}">${esc(c.detail)}</a>` : esc(c.detail)}</span>
        ${c.state !== "ok" && c.why ? `<span class="cl-why">${esc(c.why)}</span>` : ""}
      </li>`).join("")}</ul>
  </details>`;
}

/* ── History: the data page ──
   The two pages had swapped jobs. History was a wall of posters that answered "what
   have I got" -- which Discs already knew, since Discs *is* the record of what this
   box has seen -- and answered "what happened, and how long did it take" not at all.
   A grouped tile saying "5 attempts" is the exact shape of a number with nowhere to
   go: no way to see what the five were, when, or why four of them failed.

   So History is now one row per attempt, newest first, with the stage breakdown the
   rip engine records and the retries the box can actually perform. Posters moved to
   Discs, where the page had four columns of text and nothing to look at. */

const RETRY_ICON = {
  "upload": "upload", "rip": "compact-disc",
  "verify-quick": "circle-check", "verify-deep": "magnifying-glass",
};

views.history = async () => {
  const h = await api.get("/api/history");
  const jobs = h.jobs || [];
  if (!jobs.length) {
    return `${head("History", "Every attempt, what each stage cost, and what can be retried.")}
      <div class="card"><div class="empty-state"><div class="big">${icon("clock-rotate-left")}</div>
        <h2>No rips yet</h2><p>Finished and failed rips are recorded here with a
          breakdown of where the time went.</p></div></div>`;
  }

  // "5 attempts" was the old page's whole answer. The number is only useful if the
  // five are visible, so each row is numbered within its film and every one of them is
  // on screen -- the count becomes "try 4 of 5" on a row you can read the error of.
  const key = (j) => (j.title || j.disc_label || "?")
    .toLowerCase().replace(/[_.]+/g, " ").replace(/\s+/g, " ").trim();
  const tally = new Map();
  for (const j of jobs) tally.set(key(j), (tally.get(key(j)) || 0) + 1);
  const seen = new Map();
  // `jobs` is newest first, so counting down from the total numbers them in the order
  // they actually happened.
  for (const j of jobs) {
    const k = key(j);
    const n = (seen.get(k) || 0) + 1;
    seen.set(k, n);
    j._try = tally.get(k) - n + 1;
    j._tries = tally.get(k);
  }

  // Per family. A Blu-ray is four times the data of a DVD, so one blended median
  // describes neither -- each row is compared against its own kind.
  const byKind = h.typical_by_kind || {};
  const typicalFor = (j) => byKind[j.disc_family] || h.typical_stages || {};
  const typical = h.typical_stages || {};
  const row = (j) => {
    // data-label carries each cell's column heading, so the narrow layout can put the
    // heading back beside the value when the table stops being a table.
    const size = j.state === "done" ? j.bytes_sent || j.bytes_ripped || j.bytes_total
                                    : j.bytes_ripped || 0;
    // Work done, not wall clock. `finished_at` moves every time a job is retried or
    // re-verified, so the span from start to finish on a job checked again an hour
    // later reads "1h" for thirteen seconds of work. The stages know better, and this
    // is then the same number the bar beside it is drawn from.
    const worked = (j.stages || []).reduce((a, st) => a + st.seconds, 0);
    const took = worked || (j.finished_at && j.started_at
                            ? j.finished_at - j.started_at : null);
    return `<tr class="hist ${j.state}" data-job="${j.id}">
      <td class="stat">${icon(j.state === "done" ? "circle-check"
                             : j.state === "cancelled" ? "ban"
                             : "triangle-exclamation")}</td>
      <td class="hist-name">
        <div class="hist-title">${esc(j.title || j.disc_label || "Unknown disc")}${
          familyTag(j.disc_family)}</div>
        ${j.title && j.disc_label && j.title !== j.disc_label
          ? `<div class="hist-sub">${esc(j.disc_label)}</div>` : ""}
        ${j.error ? `<div class="hist-err">${esc(j.error)}</div>` : ""}
      </td>
      <td class="num" data-label="Attempt">${j._tries > 1
        ? `<span title="This film has been attempted ${j._tries} times. Every attempt is a row here.">try ${j._try} of ${j._tries}</span>`
        : `<span class="muted">1</span>`}</td>
      <td class="num" data-label="Size">${size ? esc(filesize(size)) : `<span class="muted">—</span>`}</td>
      <td class="num" data-label="Took">${took != null ? esc(duration(took)) : `<span class="muted">—</span>`}</td>
      <td class="hist-stages" data-label="Where the time went">${
        stageBar(j.stages, typicalFor(j))}</td>
      <td class="num" data-label="When"><span title="${esc(when(j.finished_at))}">${esc(ago(j.finished_at))}</span></td>
      <td class="act">${(j.retries || []).map(r =>
        `<button class="btn tiny" data-hretry="${j.id}" data-haction="${esc(r.action)}"
                 title="${esc(r.why)}">${icon(RETRY_ICON[r.action] || "arrows-rotate")
                 } ${esc(r.label)}</button>`).join("")}</td>
    </tr>
    ${j.dest_path ? `<tr class="hist-dest ${j.state}"><td></td>
      <td colspan="7"><span class="muted">${icon("hard-drive")} ${esc(j.dest_path)}</span>${
        j.verified_mode && j.verified_mode !== "off"
          ? ` <span class="badge ok">${esc(j.verified_mode)} verified</span>` : ""}</td></tr>` : ""}`;
  };

  return `${head("History", "Every attempt, what each stage cost, and what can be retried.",
                 stageLegend(typical, h.stage_order, h.stage_labels))}
    <div class="card"><table class="hist-table">
      <thead><tr>
        <th class="stat"></th><th>Title</th><th class="num">Attempt</th>
        <th class="num">Size</th><th class="num">Took</th><th>Where the time went</th>
        <th class="num">When</th><th class="act"></th>
      </tr></thead>
      <tbody>${jobs.map(row).join("")}</tbody>
    </table></div>
    ${stageNote(byKind)}`;
};

/* A proportional bar of the stages, because the interesting fact about a rip is not
   that it took thirty minutes -- it is that half of that was spent before a single
   byte was written, and no amount of staring at a total tells you that. */
function stageBar(stages, typical) {
  stages = (stages || []).filter(s => s.seconds > 0);
  if (!stages.length) return `<span class="muted">—</span>`;
  const total = stages.reduce((a, s) => a + s.seconds, 0);
  return `<div class="stagebar">${stages.map(s => {
    const med = typical[s.name] && typical[s.name].seconds;
    const vs = med ? ` — usually ${duration(med)}` : "";
    return `<i class="sg-${esc(s.name)}" style="flex:${s.seconds}"
       title="${esc(s.label)}: ${esc(duration(s.seconds))}${vs}${
         s.runs > 1 ? ` across ${s.runs} runs` : ""}"></i>`;
  }).join("")}</div>
  <div class="stagenums">${stages.map(s =>
    `<span><i class="sg-${esc(s.name)}"></i>${esc(duration(s.seconds))}</span>`).join("")}
  </div>`;
}

/* The key for the stage colours. It belongs in the header row rather than under the
   table: it is what makes every bar on the page readable, and a key you have to scroll
   past the data to reach is a key you look at once and then stop using.

   Doubling as "how long does this box normally take" -- the same medians the queue's
   counting timer is built from -- so it earns the space twice. */
const STAGE_SHORT = {
  identify: "Reading", decrypt: "Decrypting", save: "Saving",
  upload: "Uploading", verify: "Verifying",
};

function stageLegend(typical, order, labels) {
  order = order || Object.keys(STAGE_SHORT);
  return `<div class="stage-key" role="group" aria-label="Stage colours">
    ${order.map(k => {
      const t = typical[k];
      const full = (labels || {})[k] || k;
      return `<span class="sk${t ? "" : " unknown"}" title="${esc(full)}${
        t ? ` — usually ${duration(t.seconds)} on this box, over ${t.samples} rip${
              t.samples === 1 ? "" : "s"}`
          : " — no finished rips to average yet"}">
        <i class="sg-${esc(k)}"></i><b>${esc(STAGE_SHORT[k] || full)}</b>${
        t ? `<span class="sk-t">${esc(duration(t.seconds))}</span>` : ""}</span>`;
    }).join("")}
  </div>`;
}

/* The caveat that does not fit in a header chip, and the per-family numbers, which are
   the honest form of "how long does this take" -- a Blu-ray and a DVD are not the same
   job wearing different labels. */
function stageNote(byKind) {
  const kinds = Object.entries(byKind || {}).filter(([, v]) => Object.keys(v).length);
  const order = ["identify", "decrypt", "save", "upload", "verify"];
  return `
    ${kinds.length ? `<div class="card stage-key-full"><h3>Typical on this box</h3>
      ${kinds.map(([k, v]) => `<div class="kind-row">
        ${familyTag(k)}
        <span class="kind-times">${order.filter(n => v[n]).map(n =>
          `<span><i class="sg-${esc(n)}"></i>${esc(duration(v[n].seconds))}
            <span class="muted">${v[n].samples}&times;</span></span>`).join("")}</span>
      </div>`).join("")}</div>` : ""}
    <p class="muted stage-note">${kinds.length
      ? `Medians over this box's own finished rips, kept separate per kind of disc —
         a Blu-ray is several times the data of a DVD, so one blended number would be
         wrong about both.`
      : `Riparr needs two finished rips <b>of the same kind of disc</b> before it can say
         what is normal. Until then the queue counts up rather than down.`}
      MakeMKV cannot report progress during the disc scan at all — the reads go through
      <code>/dev/sg0</code>, where neither the file accounting nor the block layer can see
      them — so what this machine did last time is the only honest estimate there is.</p>`;
}

function when(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString();
}

/* A date a person would say out loud: no seconds, no am/pm on something months old. */
function day(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleDateString([],
    { weekday: "short", month: "short", day: "numeric", year: "numeric" });
}

/* ── Discs: the shelf ──
   Every disc this box has seen, and the one page in the product with something worth
   looking at. The record was already here; the artwork was being fetched for the tray
   and thrown away the moment the disc came out. */
views.discs = async (highlight) => {
  const { discs } = await api.get("/api/discs");
  const hit = highlight ? discs.find(d => d.fingerprint === highlight) : null;
  if (!discs.length) {
    return `${head("Discs", "Every disc Riparr has seen. Reinsert one and it is refused rather than re-ripped.")}
      <div class="card"><div class="empty-state"><div class="big">${icon("compact-disc")}</div>
        <h2>No discs recorded</h2>
        <p>Once Riparr rips a disc it remembers it, so reinserting it is refused
           instead of costing you forty minutes — and <b>Re-rip</b> is here for when
           you meant it.</p></div></div>`;
  }
  const card = (d) => {
    const name = d.title || pretty(d.label) || "Unknown disc";
    const me = highlight && d.fingerprint === highlight;
    return `<figure class="rip${me ? " dupe" : ""}" id="${me ? "dupe-tile" : ""}"
                    data-art="${esc(d.title || d.label || "")}">
      <div class="rip-art">
        <span class="rip-fallback">${icon("compact-disc")}</span>
        ${familyTag(d.disc_family, "on-art")}
        ${!d.ripped_at ? `<span class="rip-flag" title="Seen, but never finished a verified rip">${
          icon("triangle-exclamation")}</span>` : ""}
      </div>
      <figcaption>
        <div class="rip-title" title="${esc(name)}">${esc(name)}</div>
        <div class="rip-meta">${d.ripped_at ? esc(ago(d.ripped_at))
                                            : `<span class="bad">never finished</span>`}</div>
      </figcaption>
      <div class="rip-acts">
        <button class="btn tiny" data-rerip="${esc(d.fingerprint)}"
                title="Put this disc back in the tray and read it again from the start.">Re-rip</button>
        <button class="btn tiny" data-forget="${esc(d.fingerprint)}"
                title="Forget this disc, so the next time it goes in it is treated as new.">Forget</button>
      </div>
    </figure>`;
  };
  // The banner is the sentence the box would say out loud. It names the film and the
  // date, because "you already have this" is only convincing with evidence, and it
  // points at the button rather than describing a menu path.
  const banner = hit ? `
    <div class="card dupe-note">
      <div class="dupe-ic">${icon("compact-disc")}</div>
      <div class="grow">
        <h2>You've already ripped ${esc(hit.title || pretty(hit.label) || "this disc")}</h2>
        <p>It went into your library ${esc(ago(hit.ripped_at))}${
          // The exact date earns its place only once "3 days ago" stops being an
          // answer. Next to "2 min ago" it is just a timestamp with seconds in it.
          hit.ripped_at && Date.now() / 1000 - hit.ripped_at > 86400
            ? ` — ${esc(day(hit.ripped_at))}` : ""}, so Riparr gave the disc straight
          back rather than spending another half hour on it.</p>
        <p class="muted">Meant it? <b>Re-rip</b> on the highlighted tile pulls the tray
          back in and starts over.</p>
      </div>
      <button class="icon-btn" id="dupe-dismiss" title="Dismiss">${icon("xmark")}</button>
    </div>` : "";
  return `${head("Discs", "Every disc Riparr has seen. Reinsert one and it is refused rather than re-ripped.")}
    ${banner}
    <div class="rips">${discs.map(card).join("")}</div>`;
};

/* The same tidy-up the server does to a volume label, so ALL_CAPS_1999 does not sit
   under a poster shouting. */
function pretty(label) {
  if (!label) return "";
  return label.replace(/[_.]+/g, " ").replace(/\s+/g, " ").trim()
              .replace(/\b\w/g, c => c.toUpperCase());
}

/* Fill the posters in after the grid is on screen. Each lookup is cached server-side by
   normalised title, and a miss simply leaves the disc icon showing -- a film we cannot
   identify is a tile without a picture, never a broken image. */
async function paintRipArt() {
  const cards = $$(".rip[data-art]");
  for (const el of cards) {
    const label = el.dataset.art;
    if (!label || el.dataset.done) continue;
    el.dataset.done = "1";
    let hit;
    try { hit = await api.get(`/api/artwork?label=${encodeURIComponent(label)}`); }
    catch (e) { continue; }
    if (!hit || !hit.ok) continue;
    const art = el.querySelector(".rip-art");
    if (art) {
      art.style.backgroundImage = `url("${hit.image}")`;
      art.classList.add("has");
      art.title = hit.title;
    }
  }
}

/* ── settings ── */
/* Five pages, not Sonarr's twenty. Riparr has no indexers, no download clients, no
   quality profiles and no custom formats, so the settings surface stays something a
   person can read in one sitting.

   Each page says what it is for rather than repeating a slogan. The five subtitles
   used to be one line -- "Configure once. Anything that needs revisiting is a bug." --
   which told somebody who had just opened Connect for the first time nothing at all
   about what Connect was. A subtitle is the only sentence guaranteed to be read on a
   settings page, so it is worth spending on the page rather than on the product. */
const SETTINGS_TABS = [
  ["library", "Library",
   "Where finished rips are written, what they are called, and which share each kind "
   + "of disc goes to."],
  ["ripping", "Ripping",
   "What Riparr takes off a disc, how it gets to your library, and how thoroughly it "
   + "is checked afterwards."],
  ["connect", "Connect",
   "How the box reaches you when you are not looking at this page, and where finished "
   + "files are handed on."],
  ["network", "Network",
   "Which Wi-Fi networks this box will join, and in what order it tries them."],
  ["general", "General",
   "MakeMKV, the look of this interface, your password, and updates."],
];

views.settings = async (sub = "library") => {
  const s = state.settings = await api.get("/api/settings");
  const body = await (settingsPages[sub] || settingsPages.library)(s);
  const tab = SETTINGS_TABS.find(([k]) => k === sub) || SETTINGS_TABS[0];
  return `${head(tab[1], tab[2])}${body}`;
};

const settingsPages = {};

/* Library — where finished rips go and what they are called.

   Two destinations, not one. Films and box sets do not usually belong in the same
   folder and often do not belong on the same machine: a NAS for films and a spare
   drive for television is an ordinary household. Each kind therefore names its own
   share *and* its own folder, which makes "two folders on one share" and "two
   different machines" the same control rather than two features. */
settingsPages.library = async (s) => {
  const { shares, destinations, library } = await api.get("/api/shares");
  state.libShares = shares;
  const dest = (kind) => destinations[kind] || {};
  const shareOf = (id) => shares.find(sh => sh.id === id);

  const row = (kind, label, folderKey, shareKey) => {
    const d = dest(kind);
    const sh = shareOf(d.share_id);
    const lib = (library || {})[kind] || {};
    return `
      <div class="dest" data-dest="${kind}">
        <div class="dest-h">${label}</div>
        <div class="dest-f">
          <label class="f"><span>Share</span>
            <select data-set="${shareKey}" data-dest-share="${kind}" data-int>
              ${shares.map(x => `<option value="${x.id}" ${
                x.id === d.share_id ? "selected" : ""}>${esc(x.name)}</option>`).join("")}
            </select></label>
          <label class="f"><span>Folder</span>
            <input data-set="${folderKey}" data-dest-folder="${kind}"
                   value="${esc(s[folderKey] || "")}" placeholder="${
                     kind === "tv" ? "TV" : kind === "music" ? "Music"
                     : kind === "data" ? "Data" : "Movies"}"></label>
        </div>
        <div class="dest-path" data-dest-path="${kind}">${
          sh ? esc(destPath(sh, s[folderKey])) : "no share configured"}</div>
        <div class="dest-note">${
          !sh ? ""
          : lib.mounted
            ? `${icon("circle-check", "ok")} Mounted at <code>${esc(lib.mount)}</code>,
               so <b>Straight to your library</b> works for this one.`
            : container ? `${icon("circle-info")} ${esc(lib.reason || "")}`
            : `${icon("circle-info")} <b>Not connected.</b> ${lib.reason
                 ? `${esc(lib.reason)} Until then, rips finish on the SD card and are
                    copied across afterwards, so nothing is lost.`
                 : `Rips will finish on the SD card and be copied across afterwards —
                    nothing is lost, it is just slower and uses card space.`}
               <button class="btn tiny" data-remount>Reconnect</button>
               ${lib.reason ? `<a class="btn tiny" href="/api/system/diagnostics"
                  download>Download diagnostics</a>` : ""}
               <span class="test-out" data-remount-out></span>`}
        </div>
      </div>`;
  };

  return `
    <div class="section"><h2>Where things go</h2><div>
      <p class="muted">Each kind of disc has its own share and its own folder inside
        it. Pick the same share twice to keep everything on one machine in two folders,
        or two different shares to split them.</p>
      ${shares.length ? `<div class="dests">
          ${row("movie", "Films", "movie_folder", "movie_share_id")}
          ${row("tv", "Television", "tv_folder", "tv_share_id")}
          ${row("music", "Music", "music_folder", "music_share_id")}
          ${row("data", "Data discs", "data_folder", "data_share_id")}
        </div>`
      : `<div class="empty-state"><div class="big">${icon("hard-drive")}</div>
          <h2>No share configured</h2>
          <p>Finished rips have nowhere to go until you add one below.</p></div>`}
    </div></div>

    <div class="section"><h2>Shares
      <span class="grow"></span>
      ${container ? `<button class="btn" id="add-folder">Add a folder</button>` : ""}
      <button class="btn" id="add-share">Add a share</button></h2>
      <div>
      ${shares.length ? `<div class="shares">${shares.map(sh => `
        <div class="rowitem">
          <div class="grow">
            <div class="t">${esc(sh.name)} ${
              sh.is_default ? '<span class="badge ok">default</span>' : ""}</div>
            <div class="s">${esc(destPath(sh))}
              · ${isFolder(sh) ? "a folder on this computer" : sh.username ? `as ${esc(sh.username)}` : "as a guest"}
              · last verified ${ago(sh.verified_at)}</div>
          </div>
          <button class="btn quiet-danger" data-del-share="${sh.id}">Remove</button>
        </div>`).join("")}</div>` : ""}
      <div id="share-add"></div>
    </div></div>

    <div class="section"><h2>Naming</h2><div>
      <label class="f"><span>Film file name</span>
        <input data-set="movie_template" value="${esc(s.movie_template)}"></label>
      <label class="f"><span>Episode file name</span>
        <input data-set="tv_template" value="${esc(s.tv_template)}">
        <span class="help"><code>{Season:00}</code>, <code>{Episode:00}</code> and
          <code>{EpisodeTitle}</code> as well as <code>{Title}</code>,
          <code>{Year}</code> and <code>{Source}</code>. The zeroes set the padding.
          A file holding two episodes expands <code>E{Episode:00}</code> to
          <code>E01-E02</code> on its own, which is what Plex and Jellyfin read as a
          double.</span></label>
      <label class="f"><span>Music file name</span>
        <input data-set="music_template" value="${esc(s.music_template)}">
        <span class="help">The path inside the music folder, without an extension.
          <code>{AlbumArtist}</code>, <code>{Artist}</code>, <code>{Album}</code>,
          <code>{Year}</code>, <code>{Title}</code>, <code>{Track:00}</code> and
          <code>{Disc}</code>. <code>{DiscTrack}</code> is <code>03</code> on a single
          disc and <code>2-03</code> on disc two of a set, so every disc of an album
          lands in one folder.</span></label>
      <label class="f"><span>When a disc can't be identified</span>
        <select data-set="on_unknown_disc">
          ${opt("label", "Use the disc label (default)", s.on_unknown_disc)}
          ${opt("ask", "Ask me", s.on_unknown_disc)}
          ${opt("skip", "Skip it", s.on_unknown_disc)}
        </select>
        <span class="help">Only about the <em>name</em>. Which title gets ripped is
          <a href="#/settings/ripping">a separate setting</a>. Pick "Ask me" if these
          land straight in a library you browse; the disc label is the better answer
          if they land in a folder you tidy up later.</span></label>
    </div></div>${saveBar()}`;
};

function isFolder(share) {
  return !!(container && share.host === "local");
}

/* The full path a destination adds up to. Shown under the two fields because "share"
   and "folder" are only meaningful together, and because seeing the whole thing is how
   somebody notices they have typed the share name into the folder box. */
function destPath(share, folder) {
  const parts = [String(share.path || "").replace(/^\/+|\/+$/g, ""),
                 String(folder || "").replace(/^\/+|\/+$/g, "")].filter(Boolean);
  if (isFolder(share))
    return [container.library, ...parts.join("/").split("/").slice(1)].join("/");
  return `//${share.host}/${parts.join("/")}`;
}

/* A mapped folder as the library: the container's answer to picking a share. Drawn by
   the wizard and by Settings, so it is written once. */
function folderForm(id) {
  const root = container.library;
  return `<p class="muted">${container.library_mapped
      ? `The folder you mapped to <code>${esc(root)}</code>. Films, television and music
         each get their own folder inside it.`
      : `Nothing is mapped to <code>${esc(root)}</code> yet. Add a folder from this computer
         at that path in the container's settings, then start it again.`}</p>
    <label class="f"><span>Folder inside it</span>
      <input id="${id}-folder" placeholder="optional — leave empty to use all of it"></label>
    <div class="btn-row"><button class="btn primary" id="${id}-folder-go">Test and use</button></div>
    <div id="${id}-folder-res"></div>`;
}

function bindFolderForm(id, saved) {
  const go = $(`#${id}-folder-go`);
  if (!go) return;
  go.onclick = async () => {
    const out = $(`#${id}-folder-res`);
    go.disabled = true;
    try {
      const r = await api.post("/api/shares",
        { host: "local", share: "library", path: $(`#${id}-folder`).value.trim() });
      out.innerHTML = `<div class="result ok"><b>The folder works</b>
        Wrote a file to ${esc(r.test.target)}, read it back and deleted it.</div>`;
      toast("Folder saved", "ok");
      saved();
      return;
    } catch (e) {
      out.innerHTML = `<div class="result bad"><b>That didn't work</b>
        <div class="why">${esc(e.message)}</div></div>`;
    }
    go.disabled = false;
  };
}

/* Full-disc backup's one moving part: the DVD half needs tools MakeMKV does not provide.
   Blu-ray and UHD need nothing extra, so this only speaks up about DVDs, and only when
   backup is the chosen mode -- a line about decryption libraries on a page where
   nobody asked for backups is noise. */
function backupToolsLine(t) {
  if (!t) return "";
  if (t.ready) return `<span class="test-out ok">DVD backups are ready.</span>`;
  if (t.installing) return `<span class="test-out">${esc(t.message || "Installing the DVD backup tools…")}</span>`;
  const why = t.phase === "error"
    ? `<span class="test-out bad">${esc(t.message || "The install didn't finish.")}</span>`
    : `<span class="test-out warn">DVDs need two extra tools, which aren't installed yet.
         Until they are, DVDs are ripped as film files and Blu-rays are backed up as normal.</span>`;
  return `${why}${t.can_install ? `<button class="btn" data-backup-tools>Install them</button>` : ""}`;
}

/* Installing the CD tools is a root oneshot (a minute, or a few with ffmpeg), so the
   button hands over to a poll that repaints the one line, bounded at ten minutes. It
   asks about the format on screen, which may not be saved yet -- the button is how
   somebody gets ffmpeg before their first AAC disc rather than during it. */
function wireMusicTools() {
  $$("[data-music-tools]").forEach(b => b.onclick = async () => {
    const fmt = ($("#music-format") || {}).value || "";
    b.disabled = true;
    try {
      await api.post("/api/music/tools", { format: fmt });
    } catch (e) {
      toast(e.message, "bad");
      b.disabled = false;
      return;
    }
    for (let i = 0; i < 200; i++) {
      await new Promise(r => setTimeout(r, 3000));
      const box = $("#music-tools");
      if (!box) return;                          // navigated away
      let t;
      try { t = await api.get(`/api/music/tools?format=${encodeURIComponent(fmt)}`); }
      catch (e) { continue; }
      box.innerHTML = musicToolsLine(t);
      if (t.ready) { toast("Music CDs are ready", "ok"); return; }
      if (!t.installing && t.phase === "error") return;
    }
  });
}

/* What each format is, in the order the page offers them: lossless first. */
const MUSIC_FORMAT_CHOICES = [
  ["flac", "FLAC — lossless (default)"],
  ["alac", "ALAC — lossless, for Apple Music (.m4a)"],
  ["wav", "WAV — uncompressed, no tags"],
  ["mp3", "MP3 — plays anywhere"],
  ["aac", "AAC — iTunes and Apple devices (.m4a)"],
  ["opus", "Opus — smallest for the quality"],
  ["ogg", "Ogg Vorbis"],
];

/* A stored quality that belongs to another format means "this format's default" --
   the server reads it the same way (music.quality_of) -- so it is shown as such. */
function musicQualityOptions(f, cur) {
  const ids = (f.qualities || []).map(q => q.id);
  const pick = ids.includes(String(cur)) ? String(cur) : f.default;
  return (f.qualities || []).map(q => opt(q.id, q.label, pick)).join("");
}

function musicQualityHelp(f) {
  return {
    flac: "Every setting is the same sound; higher only trades encoding time for "
          + "slightly smaller files.",
    mp3: "VBR spends bits where the music needs them. Constant bitrate is for old "
         + "players that skip or show the wrong length on VBR files.",
    aac: "256 kbps is what the iTunes Store sells.",
    opus: "Opus at 160 kbps is generally as good as MP3 at 256.",
    ogg: "Quality 6 is a good balance; 8 and up are for people who can hear the "
         + "difference.",
  }[f.id] || "";
}

/* The music CD tools come from Debian and install in a minute or so. A CD that arrives
   first simply waits for them, so this line is mostly reassurance. */
function musicToolsLine(t) {
  if (!t) return "";
  if (t.ready) return `<span class="test-out ok">Music CDs are ready.</span>`;
  if (t.extra && !t.installing && t.phase !== "error") {
    return `<span class="test-out warn">AAC and ALAC need ffmpeg, an extra install of
        about 150 MB. It happens by itself when the first CD needs it, or now:</span>
      ${t.can_install ? `<button class="btn" data-music-tools>Install it</button>` : ""}`;
  }
  if (t.installing) return `<span class="test-out">${esc(t.message || "Installing the music CD tools…")}</span>`;
  const why = t.phase === "error"
    ? `<span class="test-out bad">${esc(t.message || "The install didn't finish.")}</span>`
    : `<span class="test-out warn">The CD ripping tools aren't installed yet. They install
         on their own, and a CD put in before then waits for them.</span>`;
  return `${why}${t.can_install ? `<button class="btn" data-music-tools>Install them</button>` : ""}`;
}

/* Ripping — what comes off the disc, and how it gets out. */
settingsPages.ripping = async (s) => {
  let tools = null, cdTools = null;
  if (s.rip_mode === "backup" || s.rip_mode === "both") {
    try { tools = await api.get("/api/backup/tools"); } catch (e) { tools = null; }
  }
  let formats = [];
  try { formats = (await api.get("/api/music/formats")).formats || []; } catch (e) { formats = []; }
  state.musicFormats = formats;
  if (s.music_enabled !== false) {
    try { cdTools = await api.get("/api/music/tools"); } catch (e) { cdTools = null; }
  }
  const fmtNow = formats.find(f => f.id === s.music_format) || formats[0]
    || { id: "flac", qualities: [] };
  const kindRow = (key, label, help) => `
    <label class="f"><span>${label}</span>
      <select data-set="${key}">
        ${opt("rip", "Rip it (default)", s[key] || "rip")}
        ${opt("show", "Show me first", s[key] || "rip")}
        ${opt("ignore", "Leave it alone", s[key] || "rip")}
      </select>
      <span class="help">${help}</span></label>`;
  const extrasRow = (key, label) => `
    <label class="f"><span>${label}</span>
      <select data-set="${key}">
        ${opt("none", "Don't rip extras (default)", s[key] || "none")}
        ${opt("all", "Rip all of them", s[key] || "none")}
      </select>
      <span class="help">Featurettes, deleted scenes and the like, filed in a
        <b>Featurettes</b> folder where Plex and Jellyfin look. Duplicates, alternate
        cuts and the decoy playlists some discs carry are left out.</span></label>`;
  return `
  <div class="section"><h2>Auto Rip, by kind of disc</h2><div>
    <p class="muted">What Auto Rip does once it knows what's in the tray. Riparr has to
      read a disc to know what it is, so <b>Show me first</b> reads it and then waits
      for you, and <b>Leave it alone</b> reads it and ejects it. Pressing <b>Rip</b>
      yourself always rips.</p>
    ${kindRow("auto_movie", "Films", "Show me first lets you check the name and which "
      + "title is the film before anything is ripped.")}
    ${extrasRow("movie_extras", "Film extras")}
    ${kindRow("auto_tv", "TV seasons", "Rip it never stops the drive — if something "
      + "can't be worked out, the disc is ripped anyway and only the filing waits (see "
      + "Television below). Show me first lets you untick episodes and pick extras "
      + "before it rips.")}
    ${extrasRow("tv_extras", "TV extras")}
    ${kindRow("auto_music", "Music CDs", "Show me first lets you check the album "
      + "match before ripping.")}
    ${kindRow("auto_data", "Data discs", "Anything that isn't a film, a season or "
      + "music — an old game, a disc of photos. Saved whole as one ISO image in the "
      + "Data folder, which keeps everything, including what an installer needs to "
      + "boot.")}
  </div></div>

  <div class="section"><h2>What to rip</h2><div>
    <label class="f"><span>Titles</span>
      <select data-set="rip_mode">
        ${opt("main", "Main title (default)", s.rip_mode)}
        ${opt("all", "All titles", s.rip_mode)}
        ${opt("backup", "Full disc backup", s.rip_mode)}
        ${opt("both", "Main title and full disc backup", s.rip_mode)}
      </select>
      <span class="help"><b>Full disc backup</b> keeps the whole disc instead of one
        film file: a <code>VIDEO_TS</code> or <code>BDMV</code> folder with the menus,
        extras and every audio track, decrypted, so it plays from the folder and can be
        made into an ISO later. It lands where the film would have, in
        <code>Movies/Film (Year)/</code>. Expect the size of the disc itself: around
        4–8 GB for a DVD, 25–50 GB for a Blu-ray. <b>Main title and full disc backup</b>
        makes both from one insert: the film or season first, then the whole disc, and
        ejects at the end. It reads the disc twice, so allow about double the time.</span>
      <div class="btn-row" id="backup-tools">${backupToolsLine(tools)}</div></label>
    <label class="f"><span>Save a full disc backup as</span>
      <select data-set="backup_format">
        ${opt("folder", "A folder (default)", s.backup_format || "folder")}
        ${opt("iso", "One ISO file", s.backup_format || "folder")}
      </select>
      <span class="help">An ISO is one tidy file that opens in VLC, Kodi or Jellyfin with
        its menus. It's packed after the disc is out, which needs room for the disc twice
        over while it works and adds roughly the time of another copy.</span></label>
    <label class="f"><span>Folder for backups made alongside an MKV</span>
      <input data-set="backup_folder" value="${esc(s.backup_folder || "")}"
             placeholder="Disc Backups">
      <span class="help">On your films share, outside the films folder, so your media
        server doesn't list the film twice. Only for <b>Main title and full disc
        backup</b>.</span></label>
    <label class="f"><span>Minimum title length (seconds)</span>
      <input type="number" data-set="min_title_seconds" value="${s.min_title_seconds}">
      <span class="help">Filters menus and logo stings.</span></label>
    <label class="f"><span>When Riparr can't tell which title is the film</span>
      <select data-set="on_ambiguous_title">
        ${opt("auto", "Use the most likely one (default)", s.on_ambiguous_title)}
        ${opt("ask", "Ask me", s.on_ambiguous_title)}
      </select>
      <span class="help">The longest title wins, and where two are the same length the
        smaller file wins. Riparr remembers what you pick for a disc, so a wrong guess
        is corrected once rather than every time.</span></label>
    <label class="f"><span>On a disc with a 3D version</span>
      <select data-set="title_3d">
        ${opt("2d", "Rip the 2D version (default)", s.title_3d)}
        ${opt("3d", "Rip the 3D version", s.title_3d)}
      </select>
      <span class="help">Both cuts are the same length, so length alone can't separate
        them. The 3D one is roughly twice the size and most players won't use it.</span></label>
  </div></div>

  <div class="section"><h2>Television</h2><div>
    ${sw("tv_detect", "Look for season discs", s.tv_detect,
        "A disc with six titles of the same length is a season disc, not a film with "
        + "five decoys. Turn this off if you only own films — every test that finds "
        + "television is a test that can be wrong about a film.")}
    <label class="f"><span>When Riparr isn't sure about a season</span>
      <select data-set="on_season_disc">
        ${opt("unsure", "Rip it, and hold the filing for me (default)",
              s.on_season_disc)}
        ${opt("auto", "Never — file its best guess", s.on_season_disc)}
      </select>
      <span class="help">The default never holds the drive. A disc Riparr can read and
        name is ripped and filed without stopping. If something can't be worked out —
        no season number on the label, an earlier disc of the set not ripped yet, or no
        internet to check the episode guide — the disc is still ripped and ejected, and
        only the filing waits for you. A disc that came in before the one ahead of it
        files itself once that one is done. Seasons on DVD are always held for you:
        a DVD doesn't record its episode order the way a Blu-ray does.
        <br><br>Episode order is read off the disc's "play all" list. Whether a show was
        released on disc in a different order from how it aired (Firefly is the famous
        one) is looked up on TVmaze, and the files are named by the episode each one
        really is. To see every plan before it rips, set TV seasons to <b>Show me
        first</b> under Auto Rip.</span></label>
    ${sw("tv_metadata", "Look up episode names", s.tv_metadata,
        "From TVmaze, which needs no account. Off gives you correctly numbered files "
        + "with no names — Plex and Jellyfin still match those perfectly, because they "
        + "match on the numbers.")}
    <label class="f"><span>TMDB API key</span>
      <input data-set="tmdb_api_key" type="password" value="${esc(s.tmdb_api_key || "")}"
             placeholder="optional">
      <span class="help">Numbers and names episodes the way TMDB does, which is what Jellyfin
        and Plex read by default. TVmaze can count a show differently: it splits a
        feature-length opener into two episodes, and then every later number is one off.
        Without a key, TVmaze is used.</span></label>
    <label class="f"><span>Specials go in</span>
      <select data-set="tv_specials_folder">
        ${opt("Season 00", "Season 00 (default)", s.tv_specials_folder)}
        ${opt("Specials", "Specials", s.tv_specials_folder)}
      </select>
      <span class="help">Both are read as season zero by Plex and Jellyfin. Set the
        season to 0 on the episode plan to file a disc here.</span></label>
  </div></div>

  <div class="section"><h2>Music CDs</h2><div>
    ${sw("music_enabled", "Rip music CDs", s.music_enabled !== false,
        "Store-bought or burned. Each album lands in the Music folder (Settings → "
        + "Library), as one file per track with the album's cover.")}
    <label class="f"><span>Format</span>
      <select data-set="music_format" id="music-format">
        ${MUSIC_FORMAT_CHOICES.map(([id, label]) =>
          opt(id, label, fmtNow.id)).join("")}
      </select>
      <span class="help">The three lossless ones are exact copies of the CD. FLAC is
        about half the size and is what Plex, Jellyfin and Navidrome prefer. ALAC is the
        same idea for Apple's Music app. WAV is the CD as it is, full size, with no tags
        — the names are in the folder and file names only. The rest are smaller and
        lose detail you'd struggle to hear at their default settings.</span>
      <div class="btn-row" id="music-tools">${musicToolsLine(cdTools)}</div></label>
    <label class="f" id="music-quality-row" ${fmtNow.qualities.length ? "" : "hidden"}>
      <span>Quality</span>
      <select data-set="music_quality" id="music-quality">
        ${musicQualityOptions(fmtNow, s.music_quality)}
      </select>
      <span class="help" id="music-quality-help">${esc(musicQualityHelp(fmtNow))}</span></label>
    ${sw("music_metadata", "Look albums up on MusicBrainz", s.music_metadata !== false,
        "Names every track, and tags the files so music servers match them exactly. "
        + "Off names albums from the disc itself, which works for most burned CDs.")}
    ${sw("music_cover_art", "Add the album cover", s.music_cover_art !== false,
        "From the Cover Art Archive. Saved beside the tracks and inside each file.")}
  </div></div>

  <div class="section"><h2>Tracks
    <span class="grow"></span>
    <span class="badge warn">Not working yet</span></h2><div>
    <p class="muted">For films and TV saved as MKV. A full disc backup keeps everything.</p>
    <label class="f"><span>Audio languages</span>
      <input data-set="audio_languages" data-list placeholder="All languages"
             value="${esc((s.audio_languages || []).join(", "))}">
      <span class="help">Leave it empty to keep every language, or list the ones you want:
        <code>eng, fra</code> or <code>English, French</code>. A disc with none of them keeps
        all its audio.</span></label>
    <label class="f"><span>Subtitle languages</span>
      <input data-set="subtitle_languages" data-list placeholder="All languages"
             value="${esc((s.subtitle_languages || []).join(", "))}">
      <span class="help">The same, or <code>none</code> for no subtitles.</span></label>
    ${sw("keep_forced_subtitles", "Keep forced subtitles", s.keep_forced_subtitles,
        "The subtitles for alien or foreign dialogue. Almost always wanted. Kept in your audio languages too.")}
    ${sw("keep_commentary", "Keep commentary tracks", s.keep_commentary,
        "Off leaves out the tracks a disc marks as commentary. Many discs don't mark theirs, and those stay.")}
  </div></div>

  <div class="section"><h2>Transfer</h2><div>
    ${container ? "" : sw("cool_running", "Keep the box cool while ripping", s.cool_running !== false,
        "Small boards run hot when ripping, and some (the Orange Pi Zero 2W among them) "
        + "never slow themselves down. While a disc is being read, this holds the CPU "
        + "at a lower speed on two cores — which doesn't slow a rip, because the drive "
        + "and the network are the limit — and pauses between episodes if the box gets "
        + "above 85 °C, until it's back under 78 °C. Riparr steps the CPU down above "
        + "85 °C whatever this says.")}
    <label class="f"><span>Mode</span>
      <select data-set="transfer_mode">
        ${opt("direct", "Straight to your library (recommended)", s.transfer_mode)}
        ${opt("auto", container ? "To the staging folder first, then sent"
                                : "Onto the card first, then sent", s.transfer_mode)}
        ${opt("burst", "Always burst", s.transfer_mode)}
        ${opt("stream", "Always stream", s.transfer_mode)}
      </select>
      <span class="help">${container ? `<b>Straight to your library</b> makes each file in
        a hidden folder inside your library and moves it into place when it's whole. It
        works for a mapped folder. A network share always goes through the staging folder,
        which then needs room for a whole disc.` : `<b>Straight to your library</b> writes the film to your share
        as it comes off the disc, so nothing is staged on the card. On the reference
        board that is about <b>18 MB/s against the card's 9.4</b> — so it is roughly
        twice as fast — and it removes the card as a size limit, which is the only
        reason a 22 GB Blu-ray will not fit on a 32 GB card. It also stops writing tens
        of gigabytes per disc through flash that wears out. That is why it is the
        default, and why an 8 GB card is enough to run the whole box.
        <br><br>It is also safe to leave on: if your library isn't mounted when a disc
        goes in, that rip stages on the card by itself rather than failing.
        <br><br>The trade: the rip needs the network for its whole length rather than
        only at the end, and there is one copy rather than two, so verification checks
        the size rather than hashing. <b>Onto the card first</b> is the answer if your
        NAS sleeps, your Wi-Fi is patchy, or you want deep verification.`}</span></label>
    <label class="f"><span>Verify after transfer</span>
      <select data-set="verify_mode">
        ${opt("quick", "Quick — check the size", s.verify_mode)}
        ${s.transfer_mode === "direct" ? ""
          : opt("deep", "Deep — read every byte back", s.verify_mode)}
        ${opt("off", "Don't verify", s.verify_mode)}
      </select>
      <span class="help">Quick asks the share how big the file is and compares it with
        what was sent. It is nearly free and catches what actually goes wrong — a
        truncated transfer, a share that filled up, a write that was refused.
        ${s.transfer_mode === "direct"
          ? `<br><br><b>Deep checking isn't offered while rips go straight to your
             library</b>, because it works by reading the file back and comparing it
             with the original — and going direct leaves one copy, not two. Hashing it
             against itself would pass every time and prove nothing. Switch the mode
             above to <b>onto the card first</b> if you want it, and give the card room
             for two copies of the largest title you rip.`
          : `<b>Deep</b> reads the entire file back and hashes it, so it also catches
             silent corruption of bytes that did arrive. That means downloading the
             whole rip again: it roughly doubles the time after a rip and needs
             <b>as much free space on the card as the film itself</b>, on top of the
             rip. It is the one reason to want a big card. Worth it for an archive you
             will never re-rip; overkill for most.`}</span></label>
    ${sw("keep_local_copy", "Keep the local copy", s.keep_local_copy,
        "Retains the rip until the space is needed, so a downstream problem is a re-copy rather than a re-rip.")}
  </div></div>

  <div class="section"><h2>Already-ripped discs</h2><div>
    <p class="muted">Put a disc back in that Riparr has already finished and it gives it
      straight back rather than spending another half hour on it. If a browser is open
      it jumps to <b>Discs</b> and points at the film. If nobody is looking at one, this
      is how the box says so.</p>
    <label class="f" style="margin-top:14px"><span>Tell me with</span>
      <select data-set="duplicate_signal">
        ${opt("flash", "The drive's own light", s.duplicate_signal)}
        ${opt("tray", "The tray — open and close it", s.duplicate_signal)}
        ${opt("both", "Both", s.duplicate_signal)}
        ${opt("off", "Nothing — just eject", s.duplicate_signal)}
      </select>
      <span class="help">Nothing can address the light on the front of an optical
        drive — there is no such command, in any standard. What the light reports is
        the drive <i>reading</i>, so Riparr reads the disc in a rhythm: three short
        flashes, three times. It works on any drive and needs no vendor knowledge, and
        it is the gentler of the two. <b>The tray</b> is unmissable across a room and
        is machinery, so it does two cycles and stops.</span></label>
    <div class="btn-row">
      <button class="btn" data-signal-test="flash">Try the light</button>
      <button class="btn" data-signal-test="tray">Try the tray</button>
      <span class="test-out" id="signal-out"></span></div>
    <p class="help">Put a disc in first — the light is blinked by reading one. Riparr
      cannot see the result, so this is the only way to find out whether your drive
      blinks the way you would want: watch it.</p>
  </div></div>${saveBar()}`;
};

/* Connect — how Riparr reaches you, and how finished files reach everything else.
   The notification half exists because a box whose entire promise is "walk away" had
   no way to tell you to come back: an LED covers the person walking past it and
   nothing covered the person at work.

   Four channels, each with its own setup story of six to ten steps in somebody else's
   application. Laid out flat, that is a page you scroll through four times to find the
   one you want, and every reader pays the cost of the three they will never use. So
   each channel is a row wearing its own mark, and opening one is what asks for the
   instructions. The mark matters more than it looks: people recognise Discord's face
   long before they read the word, and a channel that is already working says so on the
   mark itself rather than in a word at the other end of the row. */
const CHANNELS = [
  {key: "ntfy", name: "ntfy", icon: "ntfy",
   blurb: "Push straight to your phone. No account, no signup — the least work of the four."},
  {key: "discord", name: "Discord", icon: "discord",
   blurb: "Posts into a channel, and can @-mention you so your phone actually buzzes."},
  {key: "email", name: "Email", icon: "envelope",
   blurb: "Any SMTP server: your provider's, your NAS's, or your own."},
  {key: "webhook", name: "Webhook", icon: "circle-nodes",
   blurb: "POSTs JSON to anything that speaks HTTP — Home Assistant, n8n, a script of your own."},
];

/* One channel: the row you click, and the panel it opens.

   `summary` is what this channel is actually pointed at — the topic, the address, the
   host. A row that says only "set up" is a row you have to open to check, and the one
   thing somebody comes back to this page for is *which* account they wired it to. */
function channelRow(c, on, summary, body) {
  return `
  <div class="chan ${on ? "on" : ""}" data-chan="${c.key}">
    <button class="chan-head" type="button" aria-expanded="false" aria-controls="chan-${c.key}">
      <span class="chan-ic chan-${c.key}">${icon(c.icon)}${
        on ? `<span class="chan-tick" title="Set up">${icon("circle-check")}</span>` : ""}</span>
      <span class="chan-txt">
        <span class="chan-name">${esc(c.name)}</span>
        <span class="chan-blurb">${esc(on && summary ? summary : c.blurb)}</span>
      </span>
      <span class="chan-state">${on ? "Set up" : "Not set up"}</span>
      <span class="chan-caret">${icon("chevron-down")}</span>
    </button>
    <div class="chan-body" id="chan-${c.key}" hidden>${body}</div>
  </div>`;
}

/* MQTT is not a fifth channel, which is why it is not in the list above. A channel is
   told that something happened; a broker is told what the box is doing, all the time,
   and decides for itself what that is worth. It also talks back -- two commands --
   which no channel does. So it gets its own section and its own state badge: "set up"
   is not the interesting fact about a connection that is supposed to stay open. */
function mqttSection(s, m) {
  const badge = !m.available ? ["bad", "library missing"]
    : !m.enabled ? ["", "off"]
    : m.connected ? ["ok", "connected"]
    : ["warn", "not connected"];
  const note = !m.available
    ? `<p class="ropt-warn">${icon("triangle-exclamation")}<span>The MQTT library isn't
        installed on this box, so nothing can be published. Installing an update from
        <a href="#/system/updates">System → Updates</a> fetches it.</span></p>`
    : (m.enabled && !m.connected && m.error)
      ? `<p class="ropt-warn">${icon("triangle-exclamation")}<span>${esc(m.error)}
          Riparr keeps trying by itself.</span></p>`
      : "";
  // Rows, so the columns line up whatever the base topic is. The same list is in
  // mqtt.py's docstring and in the settings reference; a new topic goes in all three.
  const row = ([t, d]) => (t ? `${m.base_topic}/${t}` : "").padEnd(m.base_topic.length + 29) + d;
  const topics = [
    ["availability", "online | offline"],
    ["job/state", "idle | queued | identifying | ripping | done |"],
    ["", "transferring | verifying | needs_input | failed"],
    ["job/title", "what is being ripped"],
    ["job/progress", "0–100, through the current stage (0 idle, 100 done)"],
    ["job/attributes", "JSON: id, kind, phase, eta, error"],
    ["autorip/state", "ON | OFF"],
    ["drive/detected", "ON | OFF"],
    ["drive/disc_present", "ON | OFF"],
    ["drive/disc_type", "dvd | bluray | uhd | cd"],
    ["drive/attributes", "JSON: vendor, model, tray, label"],
    ["system/health", "ok | warning | error"],
    ["system/attributes", "JSON: what is wrong"],
    ["system/cpu_temperature", "°C"],
    ["storage/free, /total", "GiB on the card"],
    ["library/state", "ready | error | not_configured"],
    ["library/free", "GiB on the share"],
    ["library/attributes", "JSON: which share, what is wrong"],
    ["network/connected", "ON | OFF"],
    ["network/ssid, /signal, /ip", "the Wi-Fi link"],
    ["update/available", "ON | OFF"],
    ["update/state", "JSON: installed_version, latest_version"],
  ].map(row).join("\n")
    + "\n\nCommands (retained messages are ignored):\n"
    + [["autorip/set", "ON | OFF"], ["drive/eject", "anything"]].map(row).join("\n");

  return `
  <div class="section"><h2>MQTT
    <span class="grow"></span>
    <span class="badge ${badge[0]}">${badge[1]}</span></h2><div>
    <p class="muted">Publishes what the box is doing to an MQTT broker, continuously —
      the job and its progress, the disc in the tray, health, temperature, free space,
      the network — and listens for two commands: turn Auto Rip on or off, and eject.
      With discovery on, Home Assistant finds all of it by itself as one device.</p>
    ${note}
    ${sw("mqtt_enabled", "Publish to an MQTT broker", s.mqtt_enabled,
         "Nothing is sent until this is on and a broker is named below.")}
    <div class="grid2" style="margin-top:14px">
      <label class="f"><span>Broker</span>
        <input data-set="mqtt_host" value="${esc(s.mqtt_host || "")}" placeholder="homeassistant.local">
        <span class="help">A name or an IP address, without <code>mqtt://</code>.</span></label>
      <label class="f"><span>Port</span>
        <input data-set="mqtt_port" type="number" value="${esc(String(s.mqtt_port ?? 1883))}">
        <span class="help">1883 normally, 8883 with TLS.</span></label>
      <label class="f"><span>Username</span>
        <input data-set="mqtt_username" value="${esc(s.mqtt_username || "")}" autocomplete="off"></label>
      <label class="f"><span>Password</span>
        <input data-set="mqtt_password" type="password" value="${esc(s.mqtt_password || "")}"
               autocomplete="new-password"></label>
    </div>
    ${sw("mqtt_tls", "Use TLS", s.mqtt_tls, "Encrypts the connection. The broker has to offer it on the port above.")}
    ${sw("mqtt_tls_insecure", "Accept a self-signed certificate", s.mqtt_tls_insecure,
         "Only with TLS on. Still encrypted, but the broker's identity is not checked.")}
    <label class="f" style="margin-top:14px"><span>Base topic</span>
      <input data-set="mqtt_base_topic" value="${esc(s.mqtt_base_topic || "")}"
             placeholder="${esc(m.default_base_topic || m.base_topic)}">
      <span class="help">Everything is published beneath this. Leave it empty for
        <code>${esc(m.default_base_topic || m.base_topic)}</code>. If you run more than one box on the same broker,
        change the topic so each has its own.</span></label>
    ${sw("mqtt_discovery", "Home Assistant discovery", s.mqtt_discovery,
         "Announces the box to Home Assistant.")}
    <label class="f"><span>Discovery prefix</span>
      <input data-set="mqtt_discovery_prefix" value="${esc(s.mqtt_discovery_prefix || "homeassistant")}">
      <span class="help">Home Assistant's default is <code>homeassistant</code>. Change
        it only if you changed it there.</span></label>
    <label class="f"><span>Show "done" for (seconds)</span>
      <input data-set="mqtt_done_seconds" type="number" min="0" step="1"
             value="${esc(String(s.mqtt_done_seconds ?? 600))}">
      <span class="help">After a rip finishes the job state reads <code>done</code> this long,
        then <code>idle</code>. Inserting a new disc ends it sooner. 0 goes straight to
        <code>idle</code>.</span></label>
    ${testRow("mqtt", "Save and test the connection", "/api/mqtt/test", "Connecting…")}
    <details class="mqtt-topics"><summary>Topics</summary>
      <p class="muted">All retained, so a client sees the current state the moment it
        subscribes. A value with nothing to report is <code>None</code>.</p>
      <code class="block">${esc(topics)}</code>
    </details>
  </div></div>`;
}

settingsPages.connect = async (s) => {
  // Older servers have no /api/mqtt; the page must still draw without it.
  const [n, mq] = await Promise.all([
    api.get("/api/notifications"), api.get("/api/mqtt").catch(() => null)]);
  const on = new Set(n.enabled || []);
  const ch = n.configured || {};
  const live = Object.values(ch).filter(Boolean).length;

  const summary = {
    ntfy: s.ntfy_topic
      ? `${(s.ntfy_server || "https://ntfy.sh").replace(/^https?:\/\//, "").replace(/\/$/, "")}/${s.ntfy_topic}`
      : "",
    discord: s.discord_webhook
      ? (s.discord_mention ? "A channel webhook, mentioning you" : "A channel webhook, posting quietly")
      : "",
    email: s.smtp_to ? `To ${s.smtp_to} via ${s.smtp_host}` : "",
    webhook: s.webhook_url ? s.webhook_url.replace(/^https?:\/\//, "").slice(0, 60) : "",
  };

  const bodies = {};

  bodies.ntfy = `
    <ol class="steps">
      <li><b>Install ntfy.</b> It is free and on both app stores, or you can leave
        <a href="https://ntfy.sh/app" target="_blank" rel="noopener">ntfy.sh/app</a>
        open in a browser tab.</li>
      <li><b>Invent a topic.</b> A topic is just a name, and there is no password on
        one — anyone who guesses it reads your notifications. So make it
        <i>unguessable</i> rather than memorable: <code>riparr-3f9a2b7c</code>, not
        <code>riparr</code>.</li>
      <li><b>Subscribe to it</b> in the app: <b>+</b> → type the same topic → Subscribe.</li>
      <li><b>Paste it below</b> and send a test. The test arrives on your phone or it
        does not, which is the whole of the answer.</li>
    </ol>
    <label class="f"><span>Topic</span>
      <input data-set="ntfy_topic" value="${esc(s.ntfy_topic || "")}" placeholder="riparr-3f9a2b7c">
      <span class="help">Must match what you subscribed to in the app, exactly.</span></label>
    <label class="f"><span>Server</span>
      <input data-set="ntfy_server" value="${esc(s.ntfy_server || "")}">
      <span class="help">Leave this alone unless you run your own ntfy — a self-hosted
        one on your NAS works and never leaves your network.</span></label>
    <label class="f"><span>Access token</span>
      <input data-set="ntfy_token" type="password" value="${esc(s.ntfy_token || "")}"
             placeholder="only for a private server">
      <span class="help">Public ntfy.sh topics need no token. A private server that
        requires sign-in does.</span></label>
    ${testRow("ntfy")}`;

  bodies.discord = `
    <p class="muted">A Discord webhook posts into a <b>channel</b>. If you want the box
      to tell <i>you</i> — a notification on your phone rather than a line in a channel
      somebody might read on Tuesday — make a server of one and have Riparr mention you
      in it. Both halves are below.</p>
    <ol class="steps">
      <li><b>Make somewhere for it to post.</b> In Discord, click <b>+</b> at the bottom
        of the server list → <b>Create My Own</b> → <b>For me and my friends</b>. Call it
        anything. Nobody else can see it. A channel there is a private feed, and Discord
        pushes it to your phone like any other.</li>
      <li><b>Make the webhook.</b> Hover the channel → the gear (<b>Edit Channel</b>) →
        <b>Integrations</b> → <b>Create Webhook</b> → <b>Copy Webhook URL</b>. That URL
        is the password: anyone holding it can post as Riparr, so treat it like one.</li>
      <li><b>Paste it below</b> and press Check. Riparr asks Discord whether the webhook
        is real before trusting it — a URL that got truncated on the way through a
        clipboard fails silently forever otherwise.</li>
      <li><b>Optional but the point:</b> turn on <b>Developer Mode</b>
        (User Settings → Advanced), then right-click your own name →
        <b>Copy User ID</b>, and paste that in "Mention me". Riparr will @-mention you,
        which is the thing that actually buzzes a phone.</li>
    </ol>
    <label class="f"><span>Webhook URL</span>
      <input data-set="discord_webhook" id="dc-url" value="${esc(s.discord_webhook || "")}"
             placeholder="https://discord.com/api/webhooks/…">
      <span class="help">Nothing is sent anywhere until this is filled in.</span></label>
    <div class="btn-row"><button class="btn" id="dc-check">Check this webhook</button>
      <span class="test-out" id="dc-out"></span></div>

    <label class="f"><span>Mention me</span>
      <input data-set="discord_mention" value="${esc(s.discord_mention || "")}"
             placeholder="your Discord user ID, e.g. 218411284957167616">
      <span class="help">A user ID pings you. Prefix a <b>role</b> ID with
        <code>&amp;</code> — <code>&amp;123…</code> — to ping a role instead, for a
        household that shares the box. Leave empty to post quietly.</span></label>

    <div class="dc-when">
      <div class="dc-when-l">Ping me for</div>
      <div class="notify-events">
        ${n.events.map(e => `
          <label class="switch"><input type="checkbox" data-set="discord_mention_events"
                  data-multi value="${esc(e.key)}"
                  ${(s.discord_mention_events || []).includes(e.key) ? "checked" : ""}>
            <span class="track"></span><span class="lbl">${esc(e.label)}</span></label>`).join("")}
      </div>
      <p class="help">Everything else still posts to the channel — it just does not
        make your phone light up. "A rip finished" is off by default for exactly that
        reason: it is good news, and good news can wait.</p>
    </div>
    ${testRow("discord")}`;

  bodies.email = `
    <ol class="steps">
      <li><b>Find your provider's outgoing (SMTP) server.</b> Gmail is
        <code>smtp.gmail.com</code>, Outlook <code>smtp.office365.com</code>, Fastmail
        <code>smtp.fastmail.com</code>. Your NAS almost certainly has one too.</li>
      <li><b>Make an app password.</b> Any account with two-factor turned on — which is
        all of them now — will reject your ordinary password here and give no useful
        reason. Google calls it an <i>App password</i>; most others use the same words.
        Use that, not the password you sign in with.</li>
      <li><b>Port 587 with STARTTLS</b> is the usual pairing. If your provider says port
        <b>465</b>, use it and turn STARTTLS <i>off</i>: 465 is encrypted from the first
        byte, and asking it to start again fails.</li>
      <li><b>From</b> normally has to be the same address you signed in as. Providers
        refuse to send mail claiming to be somebody else.</li>
    </ol>
    <div class="grid2">
      <label class="f"><span>SMTP server</span>
        <input data-set="smtp_host" value="${esc(s.smtp_host || "")}" placeholder="smtp.gmail.com"></label>
      <label class="f"><span>Port</span>
        <input data-set="smtp_port" type="number" value="${esc(String(s.smtp_port ?? 587))}"></label>
      <label class="f"><span>Username</span>
        <input data-set="smtp_username" value="${esc(s.smtp_username || "")}"></label>
      <label class="f"><span>Password</span>
        <input data-set="smtp_password" type="password" value="${esc(s.smtp_password || "")}"></label>
      <label class="f"><span>From</span>
        <input data-set="smtp_from" value="${esc(s.smtp_from || "")}" placeholder="riparr@example.com"></label>
      <label class="f"><span>To</span>
        <input data-set="smtp_to" value="${esc(s.smtp_to || "")}" placeholder="you@example.com"></label>
    </div>
    ${sw("smtp_tls", "Use STARTTLS", s.smtp_tls, "Leave on unless the port is 465, which is TLS from the start.")}
    ${testRow("email")}`;

  bodies.webhook = `
    <p class="muted">The general-purpose escape hatch. Every event is POSTed as JSON to
      one URL, so anything that can receive an HTTP request can act on it — a Home
      Assistant automation, an n8n flow, a shell script behind a tiny listener.</p>
    <ol class="steps">
      <li><b>Get a URL that accepts a POST.</b> In Home Assistant that is a webhook
        trigger; in n8n, a Webhook node; anywhere else, whatever you already use.</li>
      <li><b>Paste it below and send a test.</b> The body looks like this:
        <code class="block">{"event":"done","title":"Arthur Christmas",
"body":"Ripped and verified. It's in your library at …","hostname":"riparr",
"job":{"id":12,"type":"movie","title":"Arthur Christmas","year":2011,
"season":null,"disc":"bluray","disc_label":"ARTHUR_CHRISTMAS",
"share":"//nas/Media","path":"Movies/Arthur Christmas (2011)/….mkv",
"files":["Movies/Arthur Christmas (2011)/….mkv"]}}</code>
        <code>job</code> comes with <code>done</code> only. Its paths are inside the
        share, so put your own mount point in front of them.</li>
      <li><b>Events are the ones ticked at the top of this page.</b> <code>event</code>
        is one of <code>${n.events.map(e => e.key).join("</code>, <code>")}</code>.</li>
    </ol>
    <label class="f"><span>URL</span>
      <input data-set="webhook_url" value="${esc(s.webhook_url)}" placeholder="https://…">
      <span class="help">Must be <code>http://</code> or <code>https://</code>. A
        service on your own network is fine and is the common case.</span></label>
    ${testRow("webhook")}`;

  return `
  <div class="section"><h2>Tell me when</h2><div>
    <p class="muted">Riparr sends every event ticked here to every channel set up
      below. Until at least one channel is configured, nothing is sent anywhere and
      these have no effect.</p>
    <div class="notify-events">
      ${n.events.map(e => `
        <label class="switch"><input type="checkbox" data-set="notify_events" data-multi
                value="${esc(e.key)}" ${on.has(e.key) ? "checked" : ""}>
          <span class="track"></span><span class="lbl">${esc(e.label)}</span></label>`).join("")}
    </div>
  </div></div>

  <div class="section"><h2>Channels
    <span class="grow"></span>
    <span class="badge ${live ? "ok" : "warn"}">${
      live ? `${live} of ${CHANNELS.length} set up` : "none set up"}</span></h2><div>
    <p class="muted">Pick whichever you already use — one is enough, and setting up two
      is only worth it if you want a copy somewhere permanent. Open a channel to see
      what it needs. ${live ? "A tick on the mark means Riparr has what it needs to "
        + "send; the test button is how you find out whether it arrives."
      : "Nothing is set up yet, so the box currently has no way to reach you when you "
        + "are not on this page."}</p>
    <div class="channels">
      ${CHANNELS.map(c => channelRow(c, !!ch[c.key], summary[c.key], bodies[c.key])).join("")}
    </div>
  </div></div>

  ${mq ? mqttSection(s, mq) : ""}

  <div class="section"><h2>Handoff</h2><div>
    <p class="muted">Riparr does not transcode — a board this size would take days and
      the result would be poor. A faster machine can take over in one of two ways, and
      neither needs anything installed on the box.</p>
    <ul class="steps">
      <li><b>A watched folder.</b> On the <a href="#/settings/library">Library</a> page,
        make the folder films or shows go to the one Tdarr, Unmanic or FileFlows is
        watching. A file only appears there once it is complete.</li>
      <li><b>The webhook above.</b> <i>A rip finished</i> says which files were written
        and where, so a listener on the other machine can start HandBrake or FFmpeg on
        exactly those.</li>
    </ul>
  </div></div>${saveBar()}`;
};

/* ── is MakeMKV's own infrastructure up? ──
   Not decoration. makemkv.com has been down for weeks, and the free key is published
   on the *forum*, which is a different host and is usually fine. "The site is down but
   the forum is up" is the difference between "you are stuck" and "go here, copy the
   key, paste it above" -- so the two are tracked separately and each says what its
   being down actually costs the person reading.

   The panel draws before the answer exists. It used to draw *after*, which meant
   opening General waited on two of somebody else's web servers -- and a host that is
   down burns the whole timeout, so the sidebar link looked broken for ten seconds and
   people clicked it again. Now the page appears immediately, this says "checking", and
   the answer arrives when it arrives. */
function sitesPanel(mk) {
  return `
  <div class="section" id="sites-panel"><h2>MakeMKV's website
    <span class="grow"></span>
    ${sitesBadge(mk.sites, mk.sites_checking)}</h2><div>
    <p class="muted">Riparr checks these because they are how MakeMKV gets installed and
      how its free key gets renewed. Neither affects a copy that is already working.</p>
    <div id="sites-inner">${sitesBody(mk.sites, mk.sites_checking, mk.key_topic)}</div>
    <div class="btn-row"><button class="btn" id="sites-recheck">Check again</button>
      <span class="test-out" id="sites-out"></span></div>
  </div></div>`;
}

function sitesBadge(sites, checking) {
  if (!sites || !sites.length)
    return `<span class="badge" id="sites-badge">${checking ? "checking…" : "not checked"}</span>`;
  const down = sites.filter(x => !x.up).length;
  return `<span class="badge ${down ? "warn" : "ok"}" id="sites-badge">${
    down === 0 ? "both reachable"
    : down === sites.length ? "both unreachable"
    : `${down} unreachable`}</span>`;
}

function sitesBody(sites, checking, keyTopic) {
  if (!sites || !sites.length)
    return `<div class="sites-wait">${checking
      ? `<span class="spin"></span>Asking makemkv.com and its forum whether they are
         answering. A host that is down takes a few seconds to admit it.`
      : `Nothing checked yet.`}</div>`;
  return `
    <div class="sites">
      ${sites.map(x => `
        <div class="site ${x.up ? "up" : "down"}">
          <span class="site-dot">${icon(x.up ? "circle-check" : "circle-exclamation")}</span>
          <div class="grow">
            <div class="site-name"><a href="${esc(x.url)}" target="_blank" rel="noopener">${
              esc(x.name)}</a>
              <span class="site-state">${x.up
                ? (x.note ? esc(x.note) : `answering in ${x.ms} ms`)
                : "not answering"}</span></div>
            <div class="site-why">${esc(x.why)}</div>
            ${!x.up && x.key === "site" ? `
              <div class="site-do">${icon("circle-info")} <span>An installed MakeMKV
                keeps working — this only stops Riparr <b>installing or updating</b> it.
                If you need a key, the forum below is a separate machine and is usually
                still up.</span></div>` : ""}
            ${!x.up && x.key === "forum" ? `
              <div class="site-do">${icon("circle-info")} <span>This is where the free
                key lives. If it is down and your key has lapsed, Blu-ray decryption
                will stop until it comes back. DVDs are unaffected.</span></div>` : ""}
          </div>
          ${x.key === "forum" && x.up ? `<a class="btn" href="${esc(keyTopic)}"
             target="_blank" rel="noopener">Get the current key</a>` : ""}
        </div>`).join("")}
    </div>`;
}

/* Replace the panel's contents in place rather than re-rendering the page. General
   holds a key field and a password field; blowing the page away underneath somebody
   who is halfway through typing one is not an acceptable price for a status dot. */
function paintSites(r, keyTopic) {
  const inner = $("#sites-inner"), badge = $("#sites-badge");
  if (!inner) return false;
  inner.innerHTML = sitesBody(r.sites, r.checking, keyTopic);
  if (badge) badge.outerHTML = sitesBadge(r.sites, r.checking);
  return true;
}

/* Poll until the probe finishes. Bounded: after a minute something is wrong with the
   probe itself, and a page that polls forever is a page that keeps a dead box busy. */
async function followSites(keyTopic) {
  for (let i = 0; i < 20; i++) {
    await new Promise(r => setTimeout(r, 1500));
    if (!$("#sites-inner")) return;            // navigated away
    let r;
    try { r = await api.get("/api/makemkv/sites"); } catch (e) { return; }
    if (!paintSites(r, keyTopic)) return;
    if (!r.checking) return;
  }
}

/* Save first, then send. A test button that tests the values already stored rather
   than the ones on screen answers a question nobody asked. */
function testRow(channel, label = "Save and send a test",
                 url = "/api/notifications/test", doing = "Sending…") {
  return `<div class="btn-row"><button class="btn" data-test-notify="${channel}"
    data-test-url="${url}" data-test-doing="${doing}">
    ${label}</button><span class="test-out" id="test-${channel}"></span></div>`;
}

/* Network — every network the box will join, in the order it should try them.
   One network is the wrong shape for a thing you carry. Taking it to a friend's house
   to show it off means their SSID and password have to be in it *before* you get
   there: there is no screen, no keyboard, and no way to type a password into a box
   that cannot reach the network your browser is on. So this is a list, the way a
   phone's has been since about 2007, and wpa_supplicant joins the best one it can
   see. */
settingsPages.network = async (s) => {
  if (container) return `<div class="section"><h2>Network</h2><div>
    <p class="muted">Riparr is running in a container, so it uses the network of the
      computer it runs on. There is nothing to set here.</p></div></div>`;
  const w = await api.get("/api/wifi");
  // Clamped for display only -- the value is validated server-side too. Without this a
  // half-typed "" in the box makes the derived ladder read "reconnects at NaN".
  const n = Math.max(1, Math.min(120, Number(s.netwatch_minutes) || 3));
  state.wifiSaved = w.saved || [];
  state.wifiHere = w.ssid || "";
  state.wifiOrder = null;
  const here = state.wifiHere;
  return `
    <div class="section"><h2>Right now
      <span class="grow"></span>
      <span class="badge ${w.connected ? "ok" : "bad"}">${w.connected ? "Connected" : "Offline"}</span></h2>
      <div><div class="kv">
        <div class="k">Network</div><div class="v">${esc(here || "—")}</div>
        <div class="k">Signal</div><div class="v">${
          w.signal == null ? "—"
            : `${signalBars(w.signal)} ${w.signal}%${
                w.signal_dbm != null ? ` <span class="muted">(${w.signal_dbm} dBm)</span>` : ""}`}</div>
        <div class="k">Band</div><div class="v">${
          w.band ? `${esc(w.band)} GHz${w.freq_mhz ? ` <span class="muted">· ${w.freq_mhz} MHz</span>` : ""}` : "—"}</div>
        <div class="k">Link rate</div><div class="v">${
          w.bitrate_mbps ? `${w.bitrate_mbps} Mbit/s` : "—"}</div>
        <div class="k">Address</div><div class="v">${esc(w.ip || "—")}${
          w.iface ? ` <span class="muted">· ${esc(w.iface)}</span>` : ""}</div>
      </div></div>
    </div>

    <div class="section"><h2>If the connection drops</h2><div>
      <p class="muted">This board's Wi-Fi can stop passing traffic while still reporting
        itself as connected — the radio wedges, nothing is logged, and the box sits there
        unreachable while otherwise running perfectly. Riparr guards against that by
        pinging your router once a minute and, if nothing answers, working through
        reconnecting, reloading the Wi-Fi driver, and finally restarting the box.</p>
      ${sw("netwatch_enabled", "Recover the connection automatically", s.netwatch_enabled,
           "Off means Riparr will notice nothing and do nothing. Only worth turning off if something else on your network already watches this box.")}
      <label class="f"><span>Wait this long first</span>
        <input type="number" min="1" max="120" data-set="netwatch_minutes"
               value="${esc(String(s.netwatch_minutes ?? 3))}">
        <span class="help">Minutes of no answer before Riparr does anything about it.
          The rest follows from this number: it reconnects at <b>${n}</b>, reloads the
          Wi-Fi driver at <b>${n * 2}</b>, and restarts the box at <b>${n * 4}</b>
          minutes.
          <br><br><b>Shorter if your access point changes channel often.</b> On 5&nbsp;GHz
          the higher channels are shared with radar, and an access point using one has to
          move when it detects any — this board's Wi-Fi driver does not always follow, and
          a shorter wait gets you back sooner. <b>Longer if your router reboots on a
          schedule</b>, or you will have the box recovering from an outage that was going
          to end on its own.</span></label>
      ${sw("netwatch_reboot", "Restart the box as a last resort", s.netwatch_reboot,
           "Only after reconnecting and reloading the driver have both failed. Never during a rip — Riparr waits for the disc to finish, because the box is already unreachable and restarting would cost you the rip as well.")}
    </div></div>

    <div class="section"><h2>Known networks
      <span class="grow"></span>
      <button class="btn" id="wifi-add">Add a network</button></h2><div>
      <p class="muted">The box tries these from the top down and joins the first one it
        can see, so put the network it lives on first. A network can be added before
        you are anywhere near it — that is the point: type a friend's name and password
        in here at home, and the box joins their Wi-Fi on its own when you arrive.</p>
      ${w.can_edit ? "" : `<div class="alert warn" style="margin-bottom:14px"><b>This
        copy of Riparr can't change Wi-Fi yet.</b> The part that writes the network
        list runs as root and is installed separately. Re-run the installer to add it:
        <code>sudo bash /opt/riparr/tools/install.sh</code></div>`}
      <div id="wifi-add-form"></div>
      <div id="wifi-list">${wifiListHTML(w.saved, here)}</div>
      <div class="btn-row" id="wifi-order-bar" hidden>
        <button class="btn primary" id="wifi-save-order">Save this order</button>
        <button class="btn" id="wifi-cancel-order">Cancel</button>
        <span class="test-out" id="wifi-order-out"></span></div>
      <div id="wifi-apply-out"></div>
    </div></div>

    <div class="section"><h2>In range now
      <span class="grow"></span>
      <button class="btn" id="wifi-scan">Scan</button></h2>
      <div id="wifi-results">
        <p class="muted">A scan takes a few seconds. Anything found here can be added
          with one click — you will still need the password.</p>
      </div>
    </div>
    ${saveBar()}`;
};

/* The saved list. Reordering is arrows rather than drag: this page is read on a phone
   as often as a laptop, the list is three or four entries, and a drag target that
   small is a coin toss. */
/* The network the card was written with is *live* but not *listed*.
   First boot writes it straight into wpa_supplicant's config, and the database only
   learns about a network when the root-side apply script merges the two and hands the
   result back — which happens the first time somebody saves a network from here. So on
   a box that has never been edited, the list is empty while the box is plainly connected,
   and the page said "No networks saved" to somebody looking at a working Wi-Fi link.

   The connection is shown for what it is, with the one action that fixes it. Importing
   runs the ordinary apply, which merges the live config in and preserves the key — the
   list cannot be edited or reordered until it does, because Riparr would otherwise be
   reordering a list with the box's only network missing from it. */
function wifiListHTML(saved, here) {
  if (!saved || !saved.length)
    return `<div class="wifi-saved">
      ${here ? `<div class="wifi-row on">
        <span class="wifi-rank">1</span>
        <span class="wifi-lock">${icon("wifi")}</span>
        <div class="grow">
          <div class="t">${esc(here)}</div>
          <div class="s">Connected now — from the card, not yet in Riparr's list</div>
        </div>
        <button class="btn" id="wifi-import">Add it to the list</button>
      </div>` : ""}
      <p class="muted" style="margin-top:12px">${here
        ? `Riparr can see this connection but does not manage it yet. Adding it takes a
           few seconds and briefly reconnects the Wi-Fi — after that it can be reordered,
           and other networks can be added around it.`
        : `Nothing saved, and the box is not on Wi-Fi. Add a network above, or connect it
           by Ethernet.`}</p>
    </div>`;
  return `<div class="wifi-saved">
    ${saved.map((n, i) => `
      <div class="wifi-row${n.ssid === here ? " on" : ""}" data-ssid="${esc(n.ssid)}">
        <span class="wifi-rank">${i + 1}</span>
        <span class="wifi-lock" title="${n.secure ? "Password protected" : "Open network"}">${
          icon(n.secure ? "lock" : "wifi")}</span>
        <div class="grow">
          <div class="t">${esc(n.ssid)}</div>
          <div class="s">${n.ssid === here
            ? "Connected now"
            : (i === 0 ? "Tried first" : `Tried ${ordinal(i + 1)}`)}</div>
        </div>
        <button class="icon-btn" data-wifi-up="${esc(n.ssid)}" title="Move up"
                ${i === 0 ? "disabled" : ""}>${icon("arrow-up")}</button>
        <button class="icon-btn" data-wifi-down="${esc(n.ssid)}" title="Move down"
                ${i === saved.length - 1 ? "disabled" : ""}>${icon("arrow-down")}</button>
        <button class="icon-btn danger" data-wifi-del="${esc(n.ssid)}" title="Forget"
                ${saved.length === 1 ? "disabled" : ""}>${icon("trash-can")}</button>
      </div>`).join("")}
  </div>`;
}

const ordinal = (n) => n + (["th", "st", "nd", "rd"][(n % 100 - 20) % 10] || ["th", "st", "nd", "rd"][n % 100] || "th");

/* Rebound after every repaint: the rows are replaced wholesale, so the handlers go
   with them. */
function wireWifiRows(repaint) {
  $$("[data-wifi-up]").forEach(b => b.onclick = () => window.__wifiMove(b.dataset.wifiUp, -1));
  $$("[data-wifi-down]").forEach(b => b.onclick = () => window.__wifiMove(b.dataset.wifiDown, 1));
  $$("[data-wifi-del]").forEach(b => b.onclick = () => window.__wifiDrop(b.dataset.wifiDel));

  // Importing the card's network. The apply reconnects the Wi-Fi, which on a box being
  // administered over that same Wi-Fi means this page goes quiet for a few seconds — so
  // say that before it happens rather than looking broken while it does.
  const imp = $("#wifi-import");
  if (imp) imp.onclick = async () => {
    imp.disabled = true;
    imp.textContent = "Adding…";
    try {
      await api.post("/api/wifi/import");
    } catch (e) {
      imp.disabled = false;
      imp.textContent = "Add it to the list";
      toast(e.message || "Could not add it", "bad");
      return;
    }
    toast("Adding the network — the Wi-Fi reconnects, this takes a few seconds", "ok");
    // The root side merges, publishes, and the next read adopts it. Give it time to
    // finish associating before asking, or the page repaints on the old empty list.
    setTimeout(() => { if (typeof repaint === "function") repaint(); }, 9000);
  };
}

/* Adding a network. The name is typed, not only picked from a scan, because the whole
   reason this list exists is networks that are not in range yet. */
function showWifiForm(ssid = "", isOpen = false) {
  const into = $("#wifi-add-form");
  if (!into) return;
  into.innerHTML = `
    <div class="wifi-form">
      <div class="grid2">
        <label class="f"><span>Network name</span>
          <input id="wf-ssid" value="${esc(ssid)}" placeholder="exactly as it appears, capitals and all">
          <span class="help">SSIDs are case sensitive and a trailing space counts.</span></label>
        <label class="f"><span>Password</span>
          <input id="wf-pass" type="password" placeholder="${isOpen ? "none — this one is open" : "8 to 63 characters"}">
          <span class="help">Turned into a key here and stored as one. The password
            itself is never written to the card.</span></label>
      </div>
      <div class="btn-row">
        <button class="btn primary" id="wf-go">Save it</button>
        <button class="btn" id="wf-cancel">Cancel</button>
        <span class="test-out" id="wf-out"></span></div>
      <p class="help">New networks go to the top of the list. If this one is not in
        range the box stays where it is and joins when it can see it.</p>
    </div>`;
  $("#wf-cancel").onclick = () => { into.innerHTML = ""; };
  const go = $("#wf-go");
  go.onclick = async () => {
    const out = $("#wf-out");
    const name = $("#wf-ssid").value.trim();
    if (!name) { out.className = "test-out bad"; out.textContent = "A name is required."; return; }
    go.disabled = true;
    out.className = "test-out";
    out.textContent = "Saving…";
    try {
      const r = await api.post("/api/wifi/networks",
                               { ssid: name, password: $("#wf-pass").value });
      state.wifiSaved = r.saved || [];
      state.wifiOrder = null;
      into.innerHTML = "";
      $("#wifi-list").innerHTML = wifiListHTML(state.wifiSaved, state.wifiHere);
      wireWifiRows();
      followWifiApply();
    } catch (e) {
      out.className = "test-out bad";
      out.textContent = e.message;
    }
    go.disabled = false;
  };
  $("#wf-ssid").focus();
}

/* Applying is the one change that can move the box somewhere the browser cannot
   follow, so it reports rather than assuming. The root side publishes what it is
   doing; this reads that until it settles. */
async function followWifiApply(quiet = false) {
  const out = $("#wifi-apply-out");
  if (!out) return;
  if (!quiet) {
    out.innerHTML = `<div class="result busy"><span class="spin"></span>
      Writing the list and reloading Wi-Fi. If the box moves to a different network,
      this page will stop responding — reopen it at
      <b>${esc(state.status ? state.status.hostname + ".local" : "the box's name")}</b>.</div>`;
  }
  for (let i = 0; i < 25; i++) {
    await new Promise(r => setTimeout(r, 1500));
    if (!$("#wifi-apply-out")) return;
    let r;
    try { r = await api.get("/api/wifi/apply"); } catch (e) { continue; }
    const a = r.apply;
    if (!a) continue;
    if (a.phase === "done") {
      out.innerHTML = `<div class="result ok"><b>${esc(a.message)}</b></div>`;
      state.wifiHere = r.connected || state.wifiHere;
      const list = $("#wifi-list");
      if (list) {
        try {
          const w = await api.get("/api/wifi");
          state.wifiSaved = w.saved || [];
          list.innerHTML = wifiListHTML(state.wifiSaved, state.wifiHere);
          wireWifiRows();
        } catch (e) { /* the list on screen is still correct */ }
      }
      return;
    }
    if (a.phase === "error") {
      out.innerHTML = `<div class="result bad"><b>${esc(a.message)}</b>
        ${a.detail ? `<div class="why">${esc(a.detail)}</div>` : ""}</div>`;
      return;
    }
    if (!quiet) {
      out.innerHTML = `<div class="result busy"><span class="spin"></span>${esc(a.message)}</div>`;
    }
  }
}

/* A file of the user's own. Riparr neither ships one nor says where to find one. */
function keydbRow(kd) {
  const has = kd.present
    ? `${icon("circle-check", "ok")} <b>${Number(kd.discs).toLocaleString()}</b>
       disc${kd.discs === 1 ? "" : "s"}, ${(kd.bytes / 1e6).toFixed(1)} MB, added ${esc(ago(kd.at))}`
    : "None. Most people never need one.";
  return `
      <div class="f" id="keydb-row" style="margin-top:16px"><span>KEYDB.cfg</span>
        <div class="grow"><div class="keydb-has">${has}</div>
          <div class="btn-row">
            <button class="btn" id="keydb-pick">${kd.present ? "Replace" : "Upload"} KEYDB.cfg</button>
            ${kd.present ? `<button class="btn" id="keydb-del">Remove</button>` : ""}
            <input type="file" id="keydb-file" class="hidden">
          </div>
          <div id="keydb-res"></div>
          <span class="help">For 4K discs. MakeMKV looks up what it needs online, and uses
            this file when it can't. If you have a KEYDB.cfg of your own, put it here and
            it's used from the next disc on. Riparr doesn't supply one.</span></div></div>`;
}

function wireKeydb() {
  const row = $("#keydb-row"), file = $("#keydb-file");
  if (!row) return;
  const redraw = (kd) => { row.outerHTML = keydbRow(kd); wireKeydb(); };
  $("#keydb-pick").onclick = () => file.click();
  file.onchange = async () => {
    const f = file.files[0];
    if (!f) return;
    // Checked on the box as well, but it hangs up partway, which only reads as an error.
    if (f.size > 128 * 2 ** 20) {
      $("#keydb-res").innerHTML = `<div class="result bad"><b>${esc(f.name)} is far bigger
        than a KEYDB.cfg gets. Check it's the right one.</b></div>`;
      file.value = "";
      return;
    }
    $("#keydb-res").innerHTML =
      `<div class="result busy"><span class="spin"></span>Sending ${esc(f.name)}…</div>`;
    try {
      // The file is the body. No FormData: the box writes it to disk as it arrives.
      const r = await fetch("/api/makemkv/keydb", { method: "PUT", body: f });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "The upload failed.");
      redraw(d);
      toast("MakeMKV will use it from the next disc on.", "ok");
    } catch (e) {
      $("#keydb-res").innerHTML = `<div class="result bad"><b>${esc(e.message)}</b></div>`;
      file.value = "";
    }
  };
  const del = $("#keydb-del");
  if (del) del.onclick = async () => {
    if (!confirm("Remove KEYDB.cfg from the box?")) return;
    try { redraw(await api.del("/api/makemkv/keydb")); }
    catch (e) { toast(e.message, "bad"); }
  };
}

settingsPages.general = async (s) => {
  const [mk, kd] = await Promise.all([api.get("/api/makemkv"),
                                      api.get("/api/makemkv/keydb")]);
  const st = mk.status;
  state.mkKeyTopic = mk.key_topic;
  const expiringSoon = st.days_left != null && st.days_left < 8;
  const themes = ["servarr", "organizr", "dark", "nord", "dracula", "plex",
                  "space-gray", "aquamarine", "hotline", "hotpink", "maroon", "overseerr"];
  return `
    <div class="section"><h2>MakeMKV
      <span class="grow"></span>
      <span class="badge ${!st.installed ? "bad" : expiringSoon ? "warn" : "ok"}">${
        !st.installed ? "Not installed"
        : st.days_left != null ? `${st.days_left} days left` : "Installed"}</span></h2>
      <div>
      ${mkUpgradeBlock(mk)}
      ${st.installed ? "" : `
        <p class="muted" style="margin-bottom:10px">MakeMKV is made by GuinpinSoft. Its
          licence is between you and them.
          <a href="${esc(mk.eula_url)}" target="_blank" rel="noopener">Read it</a>.
          Riparr installs version <b>${esc(mk.manifest.version)}</b>, built on this
          device — the build is the slow part, around half an hour.</p>
        ${mk.local_source ? `
        <p class="muted" style="margin-bottom:10px">${icon("circle-check", "ok")}
          A copy is already on this device, at <code>${esc(mk.local_source)}</code>.
          Nothing will be downloaded.</p>`
        : `
        <p class="muted" style="margin-bottom:10px">Downloaded from
          <b>${(mk.manifest.sources || []).map(esc).join("</b>, <b>")}</b> — in that
          order, until one works. makemkv.com goes down for weeks at a time, which is
          why there is more than one. Every download is checked against a checksum
          pinned in Riparr's own source, so a mirror can only give Riparr the right
          file or none at all.</p>`}
        <label class="switch"><input type="checkbox" id="mk-accept"><span class="track"></span>
          <span class="lbl">I have read and accept MakeMKV's licence agreement</span></label>
        <div class="btn-row"><button class="btn primary" id="mk-install" disabled>
          Download and install</button></div>
        <div id="mk-progress"></div>`}
      <label class="f" style="margin-top:${st.installed ? 0 : 16}px"><span>Key</span>
        <input data-set="makemkv_key" id="mk-key-input" value="${esc(s.makemkv_key)}" placeholder="Beta or purchased key">
        <span class="help">MakeMKV is free while it is in beta, behind a key GuinpinSoft
          publishes on the forum. ${esc((mk.key_advice || {}).note || "")}
          ${mk.shop_open === false
            ? `GuinpinSoft isn't selling licences at the moment and asks everyone to use
               the beta key until they are.`
            : `<a href="${esc(mk.buy_url)}" target="_blank" rel="noopener">Buying a licence</a>
               supports the people who make it, and a bought key never runs out.`}</span></label>
      <div class="f"><span></span><div class="grow" id="mk-key-offer"></div></div>
      ${sw("auto_renew_beta_key", "Renew the beta key automatically", s.auto_renew_beta_key !== false,
          "When the free beta key runs out, put in the new one GuinpinSoft publishes. "
          + "A bought key is never changed.")}
      ${keydbRow(kd)}
    </div></div>

    ${sitesPanel(mk)}

    <div class="section"><h2>Appearance</h2><div>
      <p class="muted">Riparr uses the theme.park variable set, so a theme you already run
        on your *arr stack applies here too.</p>
      <label class="f" style="margin-top:14px"><span>Theme</span>
        <select id="theme-pick">${themes.map(t =>
          `<option value="${t}" ${s.theme === t ? "selected" : ""}>${t}</option>`).join("")}</select>
      </label>
    </div></div>

    <div class="section"><h2>Password</h2><div>
      <label class="f"><span>Current password</span><input type="password" id="pw-cur"></label>
      <label class="f"><span>New password</span><input type="password" id="pw-new"></label>
      <label class="f"><span>Confirm new password</span><input type="password" id="pw-new2"></label>
      <div id="pw-res"></div>
      <div class="btn-row"><button class="btn" id="pw-go">Change password</button></div>
    </div></div>

    <div class="section"><h2>Updates</h2><div>
      ${sw("auto_check_updates", "Check for updates automatically", s.auto_check_updates,
          "Checks the official repository once a day. Nothing installs without you asking.")}
      <div class="btn-row"><a class="btn" href="#/system/updates">Open updates</a></div>
    </div></div>${saveBar()}`;
};

/* ── system ──────────────────────────────────────────────────────────────────
   Six pages in Prowlarr's order. The shape is copied deliberately: full-width
   sections stacked down the page, a 21px heading with a rule under it, a toolbar of
   icon-over-label buttons where a page has actions, and tables at 14px with bold
   sentence-case headers. The *arrs put nothing side by side here and neither do we. */
const SYSTEM_TABS = [
  ["status",  "Status"],
  ["tasks",   "Tasks"],
  ["backup",  "Backup"],
  ["updates", "Updates"],
  ["events",  "Events"],
  ["logs",    "Log Files"],
];

views.system = async (sub = "status") => {
  const body = await (systemPages[sub] || systemPages.status)();
  const label = (SYSTEM_TABS.find(([k]) => k === sub) || SYSTEM_TABS[0])[1];
  return `${head(`System — ${label}`, "")}${body}`;
};

const systemPages = {};

/* ── Status ── */
systemPages.status = async () => {
  const st = await api.get("/api/status");
  state.status = st;
  const sys = st.system, m = st.makemkv, s = st.storage;

  // Derived by the server (system.health), which MQTT reads too. Plain text: escape it.
  const health = st.health || [];
  const healthRows = health.length
    ? health.map(h => `<tr>
        <td class="stat">${icon(h.level === "bad" ? "circle-exclamation" : "triangle-exclamation",
                                h.level === "bad" ? "bad" : "warn")}</td>
        <td>${esc(h.message)}</td>
        <td class="act">${h.href
          ? `<a class="icon-btn" href="${esc(h.href)}" title="${esc(h.action || "Fix")}"
               >${icon("gears")}</a>` : ""}</td></tr>`).join("")
    : `<tr><td class="stat">${icon("circle-check", "ok")}</td>
         <td colspan="2">No issues. Everything Riparr can check is working.</td></tr>`;

  return `
    ${sys.mock ? `<div class="alert warn"><b>Development mode.</b>
      This process isn't running on Pi hardware, so system, drive and share readings
      are simulated.</div>` : ""}

    <div class="section"><h2>Health</h2>
      <table><tbody>${healthRows}</tbody></table>
      <div class="alert">Health checks re-run every six hours, and whenever you open
        this page. You can force one from
        <a href="#/system/tasks">Tasks</a>; anything logged along the way is on
        <a href="#/system/events">Events</a>.</div>
    </div>

    <div class="section"><h2>About</h2>
      <div class="kv">
        <div class="k">Version</div><div class="v">${esc(st.version)}</div>
        <div class="k">Model</div><div class="v">${esc(sys.model)}</div>
        ${sys.board ? `<div class="k">Prepared as</div><div class="v">${esc(sys.board)}</div>` : ""}
        <div class="k">Operating system</div><div class="v">${esc(sys.os)}</div>
        <div class="k">Kernel</div><div class="v">${esc(sys.kernel || "—")}</div>
        <div class="k">Mode</div><div class="v">${sys.mock ? "Development (simulated)" : container ? "Container" : "Appliance"}</div>
        <div class="k">Memory</div><div class="v">${sys.memory_used_mb} of ${sys.memory_total_mb} MB</div>
        ${container ? "" : `<div class="k">Temperature</div><div class="v">${sys.cpu_temp_c ?? "—"} °C${
          (sys.thermal || {}).state && sys.thermal.state !== "normal"
            ? ` <span class="muted">— ${esc(sys.thermal.state)}, CPU at ${sys.thermal.max_mhz} MHz</span>` : ""}
          ${sys.throttled ? '<span class="badge warn">throttled</span>' : ""}</div>`}
        <div class="k">Uptime</div><div class="v">${uptime(sys.uptime_seconds)}</div>
      </div>
    </div>

    <div class="section"><h2>Storage</h2>
      <div class="kv">
        <div class="k">Capacity</div><div class="v">${capacityPhrase(s)}</div>
        <div class="k">Staging path</div><div class="v">${esc(s.path || "—")}
          ${s.dedicated === false ? '<span class="badge bad">shared with root</span>' : ""}</div>
        <div class="k">Used</div><div class="v">${filesize(s.used_bytes)}
          of ${filesize(s.total_bytes)}</div>
      </div>
      <div class="bar" style="margin:4px 0 8px"><i style="width:${pct(s.used_bytes, s.total_bytes)}%"></i></div>
      <p class="muted" style="font-size:13px">Buffer, not permanent storage — files
        leave as they're written.</p>
      ${s.dedicated === false ? `<div class="alert bad"><b>No staging partition.</b>
        Rips are sharing the system filesystem, so a stalled upload queue could fill the
        root filesystem and take the box down.</div>` : ""}
    </div>

    <div class="section"><h2>Disc reading<span class="grow"></span>
      <span class="badge ${m.installed ? "ok" : "bad"}">${m.installed ? "Ready" : "Missing"}</span></h2>
      <div class="kv">
        <div class="k">MakeMKV</div><div class="v">${m.installed ? esc(m.version || "installed") : "not installed"}</div>
        <div class="k">Key</div><div class="v">${m.key_expires
          ? `expires ${esc(m.key_expires)} — ${m.days_left} days`
          : "none"}</div>
        <div class="k">Drive</div><div class="v">${(st.drives && st.drives.length)
          ? st.drives.map(d => `${esc(driveName(d))} <span class="muted">· ${esc(d.reads || "capability unknown")}</span>`).join("<br>")
          : `<span class="muted">${esc((st.optical && st.optical.summary) || "no drive detected")}</span>`}</div>
        <div class="k">4K UHD</div><div class="v">${(() => {
          const d = (st.drives || [])[0];
          if (!d) return `<span class="muted">—</span>`;
          if (!d.reads_bluray) return `<span class="muted">Not applicable — this is a DVD drive</span>`;
          if (d.libredrive === "enabled") return `Yes — MakeMKV reports LibreDrive is active`;
          if (d.libredrive === "no") return `<span class="muted">No — MakeMKV can't get underneath this drive's firmware</span>`;
          if (d.uhd === "yes") return `Expected to work — this drive is on Riparr's list`;
          if (d.uhd === "firmware") return `<span class="muted">Depends on firmware — check MakeMKV's LibreDrive list</span>`;
          return `<span class="muted">Unconfirmed — 4K needs a specific drive, and this one isn't on Riparr's list</span>`;
        })()}</div>
      </div>
    </div>

    <div class="section"><h2>Network</h2>
      <div class="kv">${container ? "" : `
        <div class="k">Wi-Fi</div><div class="v">${st.wifi.ssid
          ? `${esc(st.wifi.ssid)}${st.wifi.band ? ` <span class="muted">· ${esc(st.wifi.band)} GHz</span>` : ""}`
          : "offline"}</div>
        <div class="k">Signal</div><div class="v">${st.wifi.signal == null ? "—"
          : `${signalBars(st.wifi.signal)} ${st.wifi.signal}%`}</div>
        <div class="k">Address</div><div class="v">${esc(st.wifi.ip || "—")}</div>
        <div class="k">Hostname</div><div class="v">${esc(st.hostname)}.local</div>`}
        <div class="k">Share</div><div class="v">${st.share
          ? esc(destPath(st.share)) : "not configured"}</div>
      </div>
    </div>

    <div class="section"><h2>More Info</h2>
      <div class="kv">
        <div class="k">Source</div><div class="v">
          <a href="https://github.com/jackharvest/riparr" target="_blank" rel="noopener">github.com/jackharvest/riparr</a></div>
        <div class="k">Feature requests</div><div class="v">
          <a href="https://github.com/jackharvest/riparr/issues" target="_blank" rel="noopener">github.com/jackharvest/riparr/issues</a></div>
        <div class="k">MakeMKV</div><div class="v">
          <a href="https://www.makemkv.com/forum/" target="_blank" rel="noopener">makemkv.com/forum</a></div>
      </div>
    </div>`;
};

/* Riparr is two halves, and only one of them can update itself. The half in
   /opt/riparr the service replaces on its own; the half in /etc/systemd/system it
   cannot touch, because it runs unprivileged with NoNewPrivileges=yes.

   So they drift, and until this existed nothing said so. riparr-library.service was
   never installed by any installer -- no box mounted its share at boot, and the only
   visible symptom was a good share reported as permanently lost. That is a whole class
   of fault that can only be found by a user, weeks later, from a misleading symptom.
   This is the panel that names it instead. */
function componentsPanel(c) {
  if (!c || c.mock || c.container) return "";
  const bad = (c.components || []).filter(x => x.state !== "ok");

  if (!bad.length) {
    return `<div class="section"><h2>System components</h2><div>
      <p class="ok-line">${icon("circle-check", "ok")} All
        ${(c.components || []).length} parts installed and current.</p>
      <p class="muted">These live outside Riparr's own folder — the systemd units and
        root-side scripts that mount your share, recover the Wi-Fi and let the web page
        ask for privileged things. Riparr cannot update them by itself, so it checks.</p>
    </div></div>`;
  }

  // Grouped by reason, because "6 parts missing" is a number and "the Reconnect button
  // and the Wi-Fi watchdog are not installed" is a sentence somebody can act on.
  const rows = bad.map(x => `<tr>
      <td class="stat">${icon(x.state === "missing" ? "circle-exclamation" : "clock",
                              x.state === "missing" ? "bad" : "warn")}</td>
      <td><code>${esc(x.name)}</code></td>
      <td>${esc(x.why)}</td>
      <td><span class="badge ${x.state === "missing" ? "bad" : "warn"}">${
        x.state === "missing" ? "not installed" : "out of date"}</span></td>
    </tr>`).join("");

  return `<div class="section"><h2>System components</h2><div>
    <p class="ropt-warn">${icon("triangle-exclamation")}
      <span><b>${bad.length} part${bad.length === 1 ? " is" : "s are"} missing or out of
      date.</b> ${c.missing ? "Anything not installed simply does not happen — no error, "
      + "no log line. " : ""}This is why the check exists.</span></p>
    <table>
      <thead><tr><th class="stat"></th><th>Part</th><th>What it does</th>
        <th>State</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <p class="row-actions">
      <button class="btn" id="fix-components">Install the missing parts</button>
      <span class="test-out" id="fix-components-out"></span>
    </p>
    ${c.repairable ? "" : `<p class="muted">${icon("circle-info")} This box predates the
      part that installs the others, and that one cannot install itself — Riparr runs
      unprivileged and cannot write a system file. The button will explain the one-time
      fix, which is a click in the Riparr Preparer on your computer, not a terminal.</p>`}
  </div></div>`;
}

/* ── Tasks ── */
systemPages.tasks = async () => {
  const t = await api.get("/api/system/tasks");
  // Best effort: an older box has no such endpoint, and the Tasks page should still
  // draw rather than failing whole because the health check is new.
  let comp = null;
  try { comp = await api.get("/api/system/components"); } catch (e) { comp = null; }
  const rows = t.scheduled.map(s => `<tr>
      <td>${esc(s.label)}</td>
      <td>${interval(s.interval)}</td>
      <td>${since(s.last_execution)}</td>
      <td>${s.last_duration == null ? "—" : hms(s.last_duration)}</td>
      <td>${since(s.next_execution)}</td>
      <td class="act"><button class="icon-btn" data-task="${esc(s.name)}"
          title="Run now">${icon("arrows-rotate")}</button></td>
    </tr>`).join("");

  const queue = t.queue.length ? t.queue.map(q => `<tr>
      <td class="stat">${q.error ? icon("circle-exclamation", "bad")
                                 : q.ended_at ? icon("check", "ok") : icon("clock")}</td>
      <td>${esc(q.label)}</td>
      <td>${since(q.queued_at)}</td>
      <td>${since(q.started_at)}</td>
      <td>${since(q.ended_at)}</td>
      <td>${q.ended_at && q.started_at ? hms(q.ended_at - q.started_at) : "—"}</td>
      <td>${q.error ? `<span class="badge bad">${esc(q.error)}</span>` : ""}</td>
    </tr>`).join("")
    : `<tr><td colspan="7" class="muted">Nothing has run yet.</td></tr>`;

  // Above Scheduled, deliberately: a missing part is a fault, and Scheduled is
  // routine. The fault goes where somebody looking at this page will see it first.
  return `
    ${componentsPanel(comp)}
    <div class="section"><h2>Scheduled</h2>
      <table>
        <thead><tr><th>Name</th><th>Interval</th><th>Last Execution</th>
          <th>Last Duration</th><th>Next Execution</th><th class="act"></th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    <div class="section"><h2>Queue</h2>
      <table>
        <thead><tr><th class="stat"></th><th>Name</th><th>Queued</th><th>Started</th>
          <th>Ended</th><th>Duration</th><th></th></tr></thead>
        <tbody>${queue}</tbody>
      </table>
    </div>`;
};

/* ── Backup ── */
systemPages.backup = async () => {
  const b = await api.get("/api/system/backups");
  const rows = b.backups.length ? b.backups.map(x => `<tr>
      <td class="stat">${icon(x.kind === "scheduled" ? "clock" : "file-zipper")}</td>
      <td><a href="/api/system/backups/${encodeURIComponent(x.name)}">${esc(x.name)}</a></td>
      <td>${filesize(x.size)}</td>
      <td>${stamp(x.modified)}</td>
      <td class="act">
        <button class="icon-btn" data-restore="${esc(x.name)}" title="Restore">${icon("clock-rotate-left")}</button>
        <button class="icon-btn" data-delbackup="${esc(x.name)}" title="Delete">${icon("trash-can")}</button>
      </td></tr>`).join("")
    : `<tr><td colspan="5" class="muted">No backups yet.</td></tr>`;

  return `
    <div class="toolbar">
      <button class="tool" id="bk-now"><span class="ti">${icon("file-zipper")}</span>Backup<br>Now</button>
      <button class="tool" id="bk-upload"><span class="ti">${icon("upload")}</span>Restore<br>Backup</button>
      <input type="file" id="bk-file" accept=".zip,application/zip,.json,application/json" class="hidden">
    </div>
    <div class="alert">Backups are written to <code>${esc(b.path)}</code> and hold your
      settings, shares and disc history — everything that is not re-derivable. A backup
      runs on its own every seven days and the last ${b.keep} are kept.
      <br>Share passwords are deliberately left out, so a restore asks for them again.</div>
    <div class="section"><h2>Backups</h2>
      <table>
        <thead><tr><th class="stat"></th><th>Name</th><th>Size</th><th>Time</th>
          <th class="act"></th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
};

/* ── Updates ── */
systemPages.updates = async () => {
  const [u, mk] = await Promise.all([api.get("/api/update"),
                                      api.get("/api/makemkv").catch(() => null)]);
  const kind = u.status === "update" ? "warn" : u.status === "current" ? "ok" : "";
  return `
    <div class="toolbar">
      <button class="tool" id="upd-check"><span class="ti">${icon("arrows-rotate")}</span>Check<br>Again</button>
      <button class="tool" id="upd-install" ${u.can_install ? "" : "disabled"}>
        <span class="ti">${icon("download")}</span>Install<br>Latest</button>
    </div>
    <div class="section"><h2>Riparr updates<span class="grow"></span>
      <span class="badge ${kind}">${esc(u.status)}</span></h2>
      <div class="kv">
        <div class="k">Installed</div><div class="v">${esc(u.current)}
          <span class="badge ok">Currently Installed</span></div>
        <div class="k">Latest</div><div class="v">${esc(u.latest || "—")}</div>
        <div class="k">Source</div><div class="v">
          <a href="https://github.com/${esc(u.repo)}" target="_blank" rel="noopener">github.com/${esc(u.repo)}</a></div>
      </div>
      <div class="alert ${u.status === "update" ? "warn" : ""}">${esc(u.message || "")}</div>
      <!-- Where the result of pressing Install lands, and stays. -->
      <div id="upd-result" hidden></div>
      ${!u.can_install && u.status === "update" && !container
        ? `<p class="muted" style="font-size:13px">Updates install on the appliance
           itself. This process is running in development mode.</p>` : ""}
    </div>
    ${mk && mk.status.installed ? `<div class="section"><h2>MakeMKV<span class="grow"></span>
      <span class="badge ${mk.upgrade ? "warn" : "ok"}">${mk.upgrade ? "update" : "current"}</span></h2>
      ${mkUpgradeBlock(mk)}
      <div class="kv">
        <div class="k">Installed</div><div class="v">${esc(mk.status.version || "—")}</div>
        <div class="k">Latest</div><div class="v">${esc(mk.manifest.version)}</div>
        <div class="k">Key</div><div class="v">${esc(
          mk.status.key_type === "purchased" ? "Bought — never runs out"
          : mk.status.key_stale ? "Older than the published key"
          : mk.status.key_expires ? `Beta, works until ${mk.status.key_expires}`
          : mk.status.key_type ? "Beta" : "None entered")}</div>
      </div></div>` : ""}
    ${u.notes ? `<div class="section"><h2>Release notes</h2>
      <pre class="notes">${esc(u.notes)}</pre></div>` : ""}`;
};

/* ── Events ── */
const EVENT_LEVELS = { info: ["circle-info", ""], warning: ["triangle-exclamation", "warn"],
                       warn: ["triangle-exclamation", "warn"], error: ["circle-exclamation", "bad"],
                       critical: ["circle-exclamation", "bad"], debug: ["circle", "muted"] };

systemPages.events = async () => {
  const e = await api.get("/api/system/events?limit=100");
  const rows = e.events.length ? e.events.map(x => {
    const [ic, cls] = EVENT_LEVELS[x.level] || EVENT_LEVELS.info;
    return `<tr>
      <td class="stat">${icon(ic, cls)}</td>
      <td>${stamp(x.at)}</td>
      <td>${esc(x.component)}</td>
      <td>${esc(x.message)}</td></tr>`;
  }).join("")
    : `<tr><td colspan="4" class="muted">Nothing logged yet.</td></tr>`;

  return `
    <div class="toolbar">
      <button class="tool" id="ev-refresh"><span class="ti">${icon("arrows-rotate")}</span>Refresh</button>
      <button class="tool" id="ev-clear"><span class="ti">${icon("trash-can")}</span>Clear</button>
    </div>
    <div class="section"><h2>Events<span class="grow"></span>
      <span class="muted" style="font-size:13px">${e.total} recorded</span></h2>
      <table>
        <thead><tr><th class="stat"></th><th>Time</th><th>Component</th><th>Message</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
};

/* ── Log Files ── */
systemPages.logs = async () => {
  const l = await api.get("/api/system/logs");
  const rows = l.files.length ? l.files.map(f => `<tr>
      <td>${esc(f.name)}</td>
      <td>${filesize(f.size)}</td>
      <td>${stamp(f.modified)}</td>
      <td class="act"><a href="/api/system/logs/${encodeURIComponent(f.name)}"
        download>Download</a></td></tr>`).join("")
    : `<tr><td colspan="4" class="muted">No log files yet.</td></tr>`;

  return `
    <div class="toolbar">
      <button class="tool" id="lg-refresh"><span class="ti">${icon("arrows-rotate")}</span>Refresh</button>
      <button class="tool" id="lg-delete"><span class="ti">${icon("trash-can")}</span>Delete</button>
      <a class="tool" href="/api/system/diagnostics" download><span class="ti">${icon("download")}</span>Download diagnostics</a>
    </div>
    <div class="alert"><b>Asking for help?</b> Send the <b>Download diagnostics</b> file.
      It has the logs, what happened each time a share tried to connect, and whether
      this box can reach your NAS. Passwords, keys and tokens are taken out first, and
      nothing is sent anywhere until you send it.
      <br><br>Log files are in <code>${esc(l.path)}</code>. <code>riparr.txt</code> is
      the ordinary record, <code>riparr.debug.txt</code> keeps everything, and
      <code>mount.txt</code> records each attempt to connect a share. Each is capped,
      because every write is a write to the SD card.</div>
    <div class="section"><h2>Files</h2>
      <table>
        <thead><tr><th>Filename</th><th>Size</th><th>Last Write Time</th>
          <th class="act"></th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
};

/* ── shared fragments ── */
/* `acts` is raw markup for the right-hand side -- the *arr page toolbar, moved into
   the header row rather than given a band of its own under it. */
function head(title, sub, acts) {
  return `<div class="page-head"><div><h1>${esc(title)}</h1>
    ${sub ? `<div class="sub">${esc(sub)}</div>` : ""}</div>
    ${acts ? `<div class="head-acts">${acts}</div>` : ""}</div>`;
}
function opt(v, label, cur) {
  return `<option value="${v}" ${cur === v ? "selected" : ""}>${esc(label)}</option>`;
}
function sw(key, label, on, help) {
  return `<label class="switch"><input type="checkbox" data-set="${key}" ${on ? "checked" : ""}>
    <span class="track"></span><span class="lbl">${esc(label)}
    ${help ? `<small>${esc(help)}</small>` : ""}</span></label>`;
}
function saveBar() {
  return `<div class="btn-row"><button class="btn primary" id="save-settings">Save changes</button></div>`;
}


/* ════════════════════ navigation ════════════════════
   *arr apps put sub-navigation in the sidebar, expanded under the active section,
   rather than in a tab strip above the content. */
const NAV = [
  { id: "queue",   label: "Queue",   icon: "table", href: "#/queue" },
  { id: "history", label: "History", icon: "clock-rotate-left", href: "#/history" },
  { id: "discs",   label: "Discs",   icon: "compact-disc", href: "#/discs" },
  { id: "settings", label: "Settings", icon: "gears", href: "#/settings/library",
    children: SETTINGS_TABS.map(([k, l]) => ({ key: k, label: l, href: `#/settings/${k}` })) },
  { id: "system",  label: "System",  icon: "laptop", href: "#/system/status",
    children: SYSTEM_TABS.map(([k, l]) => ({ key: k, label: l, href: `#/system/${k}` })) },
];

function navBadges() {
  const st = state.status, b = {};
  if (!st) return b;
  let sys = 0;
  const m = st.makemkv;
  if (!m.installed) sys++;
  else if (m.days_left != null && m.days_left < 8) sys++;
  else if (m.key_stale) sys++;
  if (!st.share) sys++;
  if (!st.wifi.connected) sys++;
  if (sys) b.system = sys;
  return b;
}

function renderSidebar(section, sub) {
  const badges = navBadges();
  const st = state.status;
  $("#sidebar").innerHTML = NAV.map(n => {
    const on = n.id === section;
    const badge = badges[n.id] ? `<span class="nav-badge">${badges[n.id]}</span>` : "";
    let html = `<a class="nav-top ${on ? "on" : ""}" href="${n.href}">
      <span class="ico">${icon(n.icon)}</span>${n.label}${badge}</a>`;
    if (on && n.children) {
      html += n.children.filter(c => !container || c.key !== "network").map(c =>
        `<a class="nav-sub ${c.key === sub ? "on" : ""}" href="${c.href}">${c.label}</a>`).join("");
    }
    return html;
  }).join("") + `<div class="side-foot">
    <div id="side-makemkv"></div>
    <div class="cap">${
      st ? `${capacityPhrase(st.storage)}${container ? ""
            : `<br><span class="muted">${esc(st.hostname)}.local</span>`}` : ""
    }</div>
    <div class="side-ver">${st && st.version ? `Riparr ${esc(st.version)}` : ""}</div>
  </div>`;
  paintMakeMKVStrip();
}

/* ── a build that follows you between pages ──
   Compiling MakeMKV takes several minutes on this hardware, and setup deliberately lets
   you carry on while it runs — the next step is naming shares and needs nothing from it.
   But the progress lived only on the page that started it, so leaving that page made the
   build vanish: no way to tell "still building" from "finished" from "failed", while Auto
   Rip stays unavailable until it is done. That is the one long-running job on the box
   that the user is expected to walk away from, so it reports from the sidebar instead,
   on every page.

   Painted from a variable rather than owned by the poller, because the sidebar is rebuilt
   on every route change and the strip has to survive that. */
const mkState = { phase: null, message: "", progress: 0 };

function paintMakeMKVStrip() {
  const box = $("#side-makemkv");
  if (!box) return;
  const s = mkState;
  if (!s.phase || s.phase === "idle") { box.innerHTML = ""; return; }
  if (s.phase === "done") {
    box.innerHTML = `<div class="mk-strip ok">MakeMKV ready</div>`;
    return;
  }
  if (s.phase === "error") {
    box.innerHTML = `<a class="mk-strip bad" href="#/settings/makemkv">MakeMKV build failed</a>`;
    return;
  }
  const pct = Math.max(0, Math.min(100, Math.round((s.progress || 0) * 100)));
  box.innerHTML = `<a class="mk-strip busy" href="#/settings/makemkv" title="${esc(s.message || "")}">
    <div class="mk-line"><span>Building MakeMKV</span><b>${pct}%</b></div>
    <span class="mk-bar"><i style="width:${pct}%"></i></span></a>`;
}

let mkTimer = null;
function watchMakeMKV() {
  if (mkTimer) return;
  const tick = async () => {
    let st;
    try { st = await api.get("/api/makemkv/install"); } catch (e) { return; }
    const phase = st.phase || "idle";
    // Nothing has ever been started: stop asking rather than polling for ever.
    if (phase === "idle" && !mkState.phase) { clearInterval(mkTimer); mkTimer = null; return; }
    mkState.phase = phase;
    mkState.message = st.message || "";
    mkState.progress = st.progress || 0;
    paintMakeMKVStrip();
    if (phase === "done" || phase === "error") {
      clearInterval(mkTimer); mkTimer = null;
      // A finished build is worth seeing once and is then just clutter beside the
      // hostname. A failed one stays, because it needs somebody to do something.
      if (phase === "done") {
        setTimeout(() => { mkState.phase = null; paintMakeMKVStrip(); }, 25000);
      }
    }
  };
  tick();
  mkTimer = setInterval(tick, 3000);
}

/* ════════════════════ router ════════════════════ */
async function route() {
  const hash = location.hash.replace(/^#\//, "") || "queue";
  const [section, sub] = hash.split("/");
  const view = views[section] || views.queue;

  renderSidebar(section, sub);

  const content = $("#content");
  try {
    content.innerHTML = await view(sub);
  } catch (e) {
    content.innerHTML = `<div class="card"><div class="empty-state">
      <div class="big">${icon("triangle-exclamation")}</div><h2>Couldn't load that</h2><p>${esc(e.message)}</p></div></div>`;
    return;
  }
  paintIcons(content);
  wireContent(section, sub);
  $("#sidebar").classList.remove("open");
  scheduleLiveRefresh(section);
}

/* ── live refresh ──
   A progress bar that only moves when you press Refresh is not a progress bar. The
   queue re-renders itself while something is actually moving, and stops the moment
   nothing is -- an appliance with 512 MB should not be polling itself for no reason.

   `needs_input` deliberately does NOT keep the timer alive: that state has a form in
   it, and re-rendering underneath somebody halfway through typing a film title is a
   worse bug than a stale page. */
let liveTimer = null;

/* ── disc artwork ──
   Plex's trick: the film's poster behind the disc panel, so the box visibly knows what
   you put in. Deliberately quiet -- see .tray-art in app.css.

   It lives *inside* the disc cell rather than behind the whole viewport. Two reasons.
   A page-wide backdrop only shows where the page happens to be empty, so it vanished
   on a narrow window and had to be switched off on mobile entirely; and anchored to
   the panel it is composed against something, which is what makes it read as design
   rather than as a picture that happens to be behind the text.

   State, not DOM: the lookup result is cached here and `tray()` paints it on every
   render. The queue re-renders every 2.5s during a rip, so anything that faded itself
   in on each render would strobe. Painting the same background-image is a no-op for
   the browser, so it simply sits there. */
let artState = { label: null, image: null };

async function setDiscArt(label) {
  if (!label) { artState = { label: null, image: null }; return; }
  if (label === artState.label) return;      // same disc, already decided
  artState = { label: label, image: null };
  let hit;
  try { hit = await api.get(`/api/artwork?label=${encodeURIComponent(label)}`); }
  catch (e) { return; }                       // offline: no backdrop, no complaint
  if (artState.label !== label) return;       // disc changed while we were asking
  if (!hit || !hit.ok) return;                // not sure enough: show nothing
  // Decode before painting, so it appears complete rather than in bands, and so a
  // failed image never leaves a half-painted panel.
  await new Promise((res) => {
    const img = new Image();
    img.onload = img.onerror = res;
    img.src = hit.image;
  });
  if (artState.label !== label) return;
  artState.image = hit.image;
  artState.title = hit.title;
  if (location.hash.replace(/^#\//, "").split("/")[0] === "queue") route();
}

function scheduleLiveRefresh(section) {
  clearTimeout(liveTimer);
  if (section !== "queue") return;
  // Still true: a job waiting for input has a form in it, and re-rendering underneath
  // somebody mid-sentence is worse than a stale page.
  if ($$(".job.needs").length) return;
  // An *idle* queue has to keep looking too. Putting a disc in is the one thing on this
  // page that happens with no user action, and this used to return early whenever the
  // queue was empty -- so the tray stayed empty until the user clicked something, and
  // Refresh re-rendered the same stale snapshot. Slower when idle: nothing is racing.
  // 1.2s while a job is live. The phase line, the legs and the ETA all move on their
  // own during a rip, and at 2.5s the numbers visibly stepped rather than counted.
  const delay = $$(".job").length ? 1200 : 5000;
  liveTimer = setTimeout(() => {
    // A hidden tab must keep the loop alive, not end it. This used to just skip the
    // refresh and never reschedule, so switching away during a rip killed polling for
    // good: you came back to a page frozen on "Saving to MKV file" while the box had
    // long since finished uploading. Nothing was wrong with the box, and nothing was
    // wrong with the job -- the page had simply stopped asking.
    if (document.hidden) { scheduleLiveRefresh(section); return; }
    route();
  }, delay);
}

/* Coming back to the tab should show now, not in a second and a bit. */
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && (location.hash.replace(/^#\//, "").split("/")[0] || "queue") === "queue") {
    route();
  }
});

function collectSettings() {
  const out = {};
  $$("[data-set]").forEach(el => {
    const k = el.dataset.set;
    // `data-multi` means several checkboxes share one key and collect into a list --
    // the notification event switches, where each is a member rather than a boolean.
    if (el.dataset.multi !== undefined) {
      out[k] = out[k] || [];
      if (el.checked) out[k].push(el.value);
    } else if (el.type === "checkbox") out[k] = el.checked;
    else if (el.dataset.list !== undefined)
      out[k] = el.value.split(",").map(s => s.trim()).filter(Boolean);
    else if (el.type === "number") out[k] = Number(el.value);
    // A <select> whose values are row ids. Without this the share id is saved as the
    // string "2", which never equals the integer 2 the database hands back, so the
    // destination silently fell through to the default share.
    else if (el.dataset.int !== undefined) out[k] = el.value === "" ? null : Number(el.value);
    else out[k] = el.value;
  });
  return out;
}

function wireContent(section, sub) {
  const autorip = $("#autorip");
  if (autorip) autorip.onchange = async () => {
    const want = autorip.checked;
    try {
      const r = await api.post("/api/autorip", { enabled: want });
      toast(r.enabled ? "Auto Rip is on" : "Auto Rip is off", r.enabled ? "ok" : "");
      route();
    } catch (e) {
      autorip.checked = !want;
      toast(e.message, "bad");
    }
  };

  /* The channel accordion on Connect. One open at a time: these panels are ten steps
     of somebody else's instructions each, and two of them open at once is the flat
     page this replaced. Nothing is destroyed by closing one -- the inputs stay in the
     DOM, so `collectSettings` still reads a closed panel and Save still saves it. */
  $$(".chan .chan-head").forEach(head => {
    head.onclick = () => {
      const row = head.closest(".chan");
      const body = row.querySelector(".chan-body");
      const opening = body.hidden;
      $$(".chan").forEach(other => {
        other.classList.remove("open");
        other.querySelector(".chan-body").hidden = true;
        other.querySelector(".chan-head").setAttribute("aria-expanded", "false");
      });
      if (opening) {
        row.classList.add("open");
        body.hidden = false;
        head.setAttribute("aria-expanded", "true");
      }
    };
  });

  // Check the URL that is on screen, not the one that is stored. The whole point is
  // to catch a paste that went wrong, and a check that reads the database would pass
  // on the old value and tell the user nothing.
  const dcCheck = $("#dc-check");
  if (dcCheck) dcCheck.onclick = async () => {
    const out = $("#dc-out");
    dcCheck.disabled = true;
    out.className = "test-out";
    out.textContent = "Asking Discord…";
    try {
      const r = await api.post("/api/notifications/discord/check",
                               { url: ($("#dc-url") || {}).value || "" });
      if (r.ok) {
        out.className = "test-out ok";
        out.textContent = `Real webhook — posts as “${r.name}”. Save, then send a test.`;
      } else {
        out.className = "test-out bad";
        out.textContent = r.error;
      }
    } catch (e) {
      out.className = "test-out bad";
      out.textContent = e.message;
    }
    dcCheck.disabled = false;
  };

  // Nobody inside the software can see the drive's light, so this button exists for a
  // person to watch. The result reports sectors actually read, which is the only proof
  // available that the reads reached the drive rather than the page cache.
  $$("[data-signal-test]").forEach(b => b.onclick = async () => {
    const out = $("#signal-out");
    const mode = b.dataset.signalTest;
    $$("[data-signal-test]").forEach(x => x.disabled = true);
    out.className = "test-out";
    out.textContent = mode === "tray" ? "Watch the tray…" : "Watch the drive…";
    try {
      const r = await api.post("/api/drive/signal-test", { mode });
      out.className = "test-out " + (r.ok ? "ok" : "warn");
      out.textContent = r.message;
    } catch (e) {
      out.className = "test-out bad";
      out.textContent = e.message;
    }
    $$("[data-signal-test]").forEach(x => x.disabled = false);
  });

  // Installing the DVD tools is a root oneshot that takes a few minutes, so the button
  // hands over to a poll that repaints the one line, bounded at ten minutes.
  $$("[data-backup-tools]").forEach(b => b.onclick = async () => {
    b.disabled = true;
    try {
      await api.post("/api/backup/tools", {});
    } catch (e) {
      toast(e.message, "bad");
      b.disabled = false;
      return;
    }
    for (let i = 0; i < 200; i++) {
      await new Promise(r => setTimeout(r, 3000));
      const box = $("#backup-tools");
      if (!box) return;                          // navigated away
      let t;
      try { t = await api.get("/api/backup/tools"); } catch (e) { continue; }
      box.innerHTML = backupToolsLine(t);
      if (t.ready) { toast("DVD backups are ready", "ok"); return; }
      if (!t.installing && t.phase === "error") return;
    }
  });

  // Changing the format redraws its quality choices and asks whether this format's
  // tools are here, before anything is saved: the answer is about the choice on screen.
  const mf = $("#music-format");
  if (mf) mf.onchange = async () => {
    const f = (state.musicFormats || []).find(x => x.id === mf.value);
    const row = $("#music-quality-row");
    if (f && row) {
      row.hidden = !(f.qualities || []).length;
      $("#music-quality").innerHTML = musicQualityOptions(f, f.default);
      $("#music-quality-help").textContent = musicQualityHelp(f);
    }
    try {
      const t = await api.get(`/api/music/tools?format=${encodeURIComponent(mf.value)}`);
      const box = $("#music-tools");
      if (box) { box.innerHTML = musicToolsLine(t); wireMusicTools(); }
    } catch (e) { /* the line just stays as it was */ }
  };
  wireMusicTools();

  $$("[data-test-notify]").forEach(b => b.onclick = async () => {
    const channel = b.dataset.testNotify;
    const out = $("#test-" + channel);
    b.disabled = true;
    out.className = "test-out";
    out.textContent = "Saving…";
    try {
      await api.put("/api/settings", collectSettings());
      out.textContent = b.dataset.testDoing;
      const r = await api.post(b.dataset.testUrl, { channel });
      out.className = "test-out ok";
      out.textContent = r.message;
    } catch (e) {
      out.className = "test-out bad";
      out.textContent = e.message;
    }
    b.disabled = false;
  });

  /* Repair is slow (systemd oneshot, then a poll until the files appear), so the
     button says what it is doing rather than just disabling. A 45-second silence on a
     button labelled "install" is indistinguishable from a hang. */
  const fix = $("#fix-components");
  if (fix) fix.onclick = async () => {
    const out = $("#fix-components-out");
    const say = (m, cls) => { out.className = "test-out " + (cls || ""); out.textContent = m; };
    fix.disabled = true;
    say("Installing\u2026 this takes a few seconds.");
    try {
      const r = await api.post("/api/system/components/repair", {});
      say(r.message, r.ok ? "ok" : "warn");
      if (r.ok) { toast("System components installed", "ok"); route(); return; }
    } catch (e) {
      // 503 is the honest case: no door, so no route from here. Show the whole
      // explanation rather than a toast that scrolls away — it names what to do next.
      say(e.message, "bad");
    }
    fix.disabled = false;
  };

  /* ── System: Tasks, Backup, Events, Log Files ── */
  $$("[data-task]").forEach(b => b.onclick = async () => {
    b.disabled = true;
    try {
      const r = await api.post(`/api/system/tasks/${b.dataset.task}`);
      toast(r.error ? `${r.label} failed: ${r.error}` : `${r.label} finished`,
            r.error ? "bad" : "ok");
    } catch (e) { toast(e.message, "bad"); }
    route();
  });

  const bkNow = $("#bk-now");
  if (bkNow) bkNow.onclick = async () => {
    bkNow.disabled = true;
    try {
      const r = await api.post("/api/system/backups");
      toast(`Backup written — ${filesize(r.size)}`, "ok");
    } catch (e) { toast(e.message, "bad"); }
    route();
  };

  const bkUpload = $("#bk-upload"), bkFile = $("#bk-file");
  if (bkUpload) {
    bkUpload.onclick = () => bkFile.click();
    bkFile.onchange = async () => {
      const f = bkFile.files[0];
      if (!f) return;
      if (!confirm(`Restore from ${f.name}?\n\nThis overwrites your current settings.`)) {
        bkFile.value = "";
        return;
      }
      const fd = new FormData();
      fd.append("file", f);
      try {
        // FormData, so no JSON Content-Type -- the browser has to set the boundary.
        const r = await fetch("/api/system/backups/upload", { method: "POST", body: fd });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || "Restore failed");
        toast(`Restored ${d.settings} setting(s). ${d.note}`, "ok");
      } catch (e) { toast(e.message, "bad"); }
      bkFile.value = "";
      route();
    };
  }

  $$("[data-restore]").forEach(b => b.onclick = async () => {
    const name = b.dataset.restore;
    if (!confirm(`Restore ${name}?\n\nThis overwrites your current settings. `
                 + `Share passwords and the MQTT password are not in a backup and will have to be re-entered.`)) return;
    try {
      const r = await api.post(`/api/system/backups/${encodeURIComponent(name)}/restore`);
      toast(`Restored ${r.settings} setting(s). ${r.note}`, "ok");
    } catch (e) { toast(e.message, "bad"); }
    route();
  });

  $$("[data-delbackup]").forEach(b => b.onclick = async () => {
    const name = b.dataset.delbackup;
    if (!confirm(`Delete ${name}?`)) return;
    try { await api.del(`/api/system/backups/${encodeURIComponent(name)}`); }
    catch (e) { toast(e.message, "bad"); }
    route();
  });

  const evRefresh = $("#ev-refresh");
  if (evRefresh) evRefresh.onclick = () => route();
  const evClear = $("#ev-clear");
  if (evClear) evClear.onclick = async () => {
    if (!confirm("Clear the event log?\n\nThe log files on disk are not touched.")) return;
    try { await api.del("/api/system/events"); toast("Event log cleared", "ok"); }
    catch (e) { toast(e.message, "bad"); }
    route();
  };

  const lgRefresh = $("#lg-refresh");
  if (lgRefresh) lgRefresh.onclick = () => route();
  const lgDelete = $("#lg-delete");
  if (lgDelete) lgDelete.onclick = async () => {
    if (!confirm("Delete the rotated log files?\n\nThe two files currently being "
                 + "written to are kept.")) return;
    try {
      const r = await api.del("/api/system/logs");
      toast(r.deleted ? `Deleted ${r.deleted} file(s)` : "Nothing to delete", "ok");
    } catch (e) { toast(e.message, "bad"); }
    route();
  };

  const refresh = $("#t-refresh");
  if (refresh) refresh.onclick = () => route();
  const eject = $("#t-eject");
  if (eject) eject.onclick = async () => {
    const r = await api.post("/api/drive/eject");
    toast(r.message, r.ok ? "ok" : "bad");
    route();                    // the same button now does the opposite; say so
  };

  // Offered when the diagnosis says the drive is probably in the socket that cannot
  // host. Reboots, so it borrows the same full-screen overlay as restart.
  if ($(".rips")) paintRipArt();

  // Bring the tile to the user rather than making them find it. `center` because a
  // tile scrolled to the very top of the viewport reads as "the first one", not as
  // "this one".
  const dupeTile = $("#dupe-tile");
  if (dupeTile) {
    dupeTile.scrollIntoView({ behavior: "smooth", block: "center" });
    // The blink is attention, not decoration, so it stops. A tile that pulses forever
    // becomes part of the furniture and stops meaning anything.
    setTimeout(() => dupeTile.classList.remove("dupe"), 9000);
  }
  const dupeX = $("#dupe-dismiss");
  if (dupeX) dupeX.onclick = () => { location.hash = "#/discs"; };

  const arRoute = $("#ar-route");
  if (arRoute) arRoute.onchange = async () => {
    try {
      const r = await api.put("/api/settings", { transfer_mode: arRoute.value });
      if (state.settings) state.settings.transfer_mode = arRoute.value;
      // Turning on direct can take deep verification with it -- see db.reconcile. Take
      // the correction from the response rather than assuming, and say so: a second
      // control changing on its own is alarming unless somebody explains it.
      const changed = applyAdjusted(r);
      toast(arRoute.value === "direct"
              ? (changed.verify_mode === "quick"
                   ? "Rips go straight to your library. Deep checking needs two copies, so it's a size check now."
                   : "Rips go straight to your library")
              : container ? "Rips are staged first" : "Rips are cached on the card first", "ok");
      route();
    } catch (e) { toast(e.message, "bad"); }
  };

  // Measured, not asserted. The recommendation is only worth showing because it comes
  // from this card rather than from an opinion about cards in general.
  const speed = $("#ar-speedtest");
  if (speed) speed.onclick = async () => {
    const out = $("#ar-speed-out");
    speed.disabled = true;
    out.className = "test-out";
    out.textContent = "Writing 64 MB…";
    try {
      const r = await api.post("/api/storage/speedtest", {});
      const c = r.card || {};
      out.className = "test-out " + (r.recommend === "direct" ? "warn" : "ok");
      out.textContent = `${c.write_mbs ?? "?"} MB/s write, ${c.read_mbs ?? "?"} read. ${r.why || ""}`;
      if (state.settings) state.settings.card_speed = c;
      if (r.recommend && r.recommend !== (state.settings || {}).transfer_mode) {
        if (confirm(`${r.why}\n\nSwitch to ${
            r.recommend === "direct" ? "writing straight to your library" : "caching on the card"}?`)) {
          const saved = await api.put("/api/settings", { transfer_mode: r.recommend });
          if (state.settings) state.settings.transfer_mode = r.recommend;
          applyAdjusted(saved);
          route();
          return;
        }
      }
    } catch (e) {
      out.className = "test-out bad";
      out.textContent = e.message;
    }
    speed.disabled = false;
  };

  const arVerify = $("#ar-verify");
  if (arVerify) arVerify.onchange = async () => {
    try {
      await api.put("/api/settings", { verify_mode: arVerify.value });
      if (state.settings) state.settings.verify_mode = arVerify.value;
      toast("Saved", "ok");
      route();
    } catch (e) { toast(e.message, "bad"); }
  };

  const usbFix = $("#usb-host-fix");
  if (usbFix) usbFix.onclick = async () => {
    if (!confirm("Make both USB-C sockets work?\n\nThe box will restart. "
                 + "Your drive can then be in either one.")) return;
    usbFix.disabled = true;
    showWaiting("Reconfiguring the USB-C sockets\u2026");
    try {
      await api.post("/api/system/usb-host", {});
    } catch (e) {
      showWaiting(e.message, { retry: true, spin: false });
      return;
    }
    showWaiting("Restarting. This page will come back on its own in a minute or two.",
                { spin: true });
    waitForBoxBack();
  };

  const ripNow = $("#rip-now");
  if (ripNow) ripNow.onclick = async () => {
    // Say something immediately. Starting a rip reads the disc before the job exists,
    // and on a real encrypted DVD that scan is *nine minutes*, not the few seconds
    // this comment used to claim -- so `POST /api/rip` is a nine-minute request. The
    // spinner is not what saves it; the queue's own poll is. The job row appears
    // within a second or two and replaces this whole panel, button and all.
    ripNow.disabled = true;
    const was = ripNow.innerHTML;
    ripNow.innerHTML = `<span class="spin"></span> Starting\u2026`;
    try {
      await api.post("/api/rip", {});
    } catch (e) {
      toast(e.message, "bad");
      ripNow.innerHTML = was;
      ripNow.disabled = false;
      return;
    }
    route();   // the job now exists, so the panel becomes the progress view
  };

  $$("[data-cancel]").forEach(b => b.onclick = async () => {
    if (!confirm("Cancel this rip?\n\nAnything done so far is discarded.")) return;
    try { await api.post(`/api/queue/${b.dataset.cancel}/cancel`, {}); }
    catch (e) { toast(e.message, "bad"); }
    route();
  });

  $$("[data-retry]").forEach(b => b.onclick = async () => {
    try {
      const r = await api.post(`/api/queue/${b.dataset.retry}/retry`, {});
      toast(r.message, "ok");
    } catch (e) { toast(e.message, "bad"); }
    route();
  });

  // The four retries on History. Each one is offered only when the box can actually
  // do it -- the server works that out, because whether the staged file is still on
  // the card is not something the browser can see.
  $$("[data-hretry]").forEach(b => b.onclick = async () => {
    const id = b.dataset.hretry, act = b.dataset.haction;
    const asks = {
      "rip": "Read this disc again from the start?\n\nLeave the disc on the tray — "
           + "Riparr will pull it in. This is the expensive one; the whole disc gets "
           + "read again.",
      "verify-deep": "Read the whole file back off your library and hash it?\n\n"
           + "This takes about as long as the upload did and needs as much free space "
           + "again as the film.",
    };
    if (asks[act] && !confirm(asks[act])) return;
    b.disabled = true;
    const wasLabel = b.innerHTML;
    if (act === "rip") b.innerHTML = `<span class="spin"></span> Starting…`;
    try {
      const r = act === "upload" ? await api.post(`/api/queue/${id}/retry`, {})
              : act === "rip"    ? await api.post(`/api/queue/${id}/rerip`, {})
              : await api.post(`/api/queue/${id}/verify`,
                               { mode: act === "verify-deep" ? "deep" : "quick" });
      toast(r.message || "Started", "ok");
      if (act === "rip" || act === "upload") location.hash = "#/queue";
      else route();
    } catch (e) {
      toast(e.message, "bad");
      b.innerHTML = wasLabel;
      b.disabled = false;
    }
  });

  /* Every waiting disc has its own form on the page, and the forms share their ids --
     three discs held for a name made three #ep-season boxes, and the first disc's
     button read the third disc's empty one. So each handler looks only inside the
     form its button sits in. */
  const inForm = el => {
    const form = el.closest(".job") || document;
    return [sel => form.querySelector(sel), sel => [...form.querySelectorAll(sel)]];
  };

  $$("[data-answer]").forEach(b => b.onclick = async () => {
    const [$, $$] = inForm(b);
    const picked = $('.ni-titles input[type="radio"]:checked');
    const body = { name: ($("#ni-name") || {}).value || "" };
    if (picked) body.title_index = Number(picked.value);
    if (!body.name.trim() && !picked) {
      toast("Give it a name, or pick which title is the film.", "bad");
      return;
    }
    b.disabled = true;
    try { await api.post(`/api/queue/${b.dataset.answer}/answer`, body); }
    catch (e) { toast(e.message, "bad"); b.disabled = false; return; }
    route();
  });

  /* The episode plan, sent as one answer. Everything the user can touch is read off
     the DOM at submit time rather than tracked in a model: the panel is redrawn from
     the server on every poll, so a model would have to be reconciled with it, and the
     reconciliation is more code than the read. */
  $$("[data-answer-season]").forEach(b => {
    const [$, $$] = inForm(b);
    b.onclick = async () => {
      const rows = $$("#ep-rows .ep-row");
      const include = [], titles = {}, order = [];
      rows.forEach(r => {
        const ti = Number(r.dataset.ti);
        order.push(ti);
        if (r.querySelector(".ep-keep").checked) include.push(ti);
        // Only names somebody edited. The rest follow the guide, which the box fills in
        // from the numbers it assigns.
        const t = r.querySelector(".ep-title");
        if (t.value !== t.dataset.orig) titles[String(ti)] = t.value || "";
      });
      if (!include.length) {
        toast("Tick at least one episode, or skip the disc.", "bad");
        return;
      }
      const season = ($("#ep-season") || {}).value;
      if (season === "") {
        toast("Give it a season number — the files need one.", "bad");
        return;
      }
      const picked = ($("#ep-series") || {}).value;
      const specials = {};
      rows.forEach(r => {
        if (r.dataset.special && r.querySelector(".ep-keep").checked) {
          specials[r.dataset.ti] = Number(r.dataset.special);
        }
      });
      const extras = {};
      $$("#ep-extras .ep-extra").forEach(r => {
        if (r.querySelector(".ep-keep").checked) {
          extras[r.dataset.xi] = r.querySelector(".ep-title").value.trim() || "Extra";
        }
      });
      const body = {
        season: Number(season),
        first_episode: Number(($("#ep-first") || {}).value || 1),
        include, order, episode_titles: titles, extras, specials,
        name: (($("#ep-name") || {}).value || "").trim(),
      };
      if (picked) body.series_id = Number(picked);
      b.disabled = true;
      try { await api.post(`/api/queue/${b.dataset.answerSeason}/answer`, body); }
      catch (e) { toast(e.message, "bad"); b.disabled = false; return; }
      route();
    };

    /* Reordering is done in the page and renumbered as it goes, so the numbers on screen
       always describe what would be written if the button were pressed now. Sending a
       move to the server and redrawing would work too and would cost a round trip per
       click on a box that is busy reading a disc. */
    const moveRow = (ti, delta) => {
      const box = $("#ep-rows");
      if (!box) return;
      const rows = $$("#ep-rows .ep-row");
      const i = rows.findIndex(r => Number(r.dataset.ti) === ti);
      const to = i + delta;
      if (i < 0 || to < 0 || to >= rows.length) return;
      // Keep what the user has typed or unticked: the nodes are moved, not re-rendered.
      if (delta < 0) box.insertBefore(rows[i], rows[to]);
      else box.insertBefore(rows[to], rows[i]);
      renumberRows();
    };
    const renumberRows = () => {
      const seasonRaw = ($("#ep-season") || {}).value;
      const season = seasonRaw === "" ? null : Number(seasonRaw);
      let n = Number(($("#ep-first") || {}).value || 1);
      // A show whose DVD order differs is named by the broadcast number each disc
      // position holds -- the same mapping the box applies (tv.number_rows).
      let dvd = {};
      try { dvd = JSON.parse(($("#ep-rows") || {}).dataset.dvd || "{}"); } catch (e) {}
      // The season's names by number, so a renumbered row is renamed too. A name you
      // edited stays (it no longer matches data-orig); the server keeps it the same way.
      let names = {};
      try { names = JSON.parse(($("#ep-rows") || {}).dataset.names || "{}"); } catch (e) {}
      const sameSeason = season === Number(($("#ep-rows") || {}).dataset.season ?? season);
      const all = $$("#ep-rows .ep-row");
      const covered = Object.keys(dvd).length && (() => {
        let p = n;
        return all.every(r => {
          if (!r.querySelector(".ep-keep").checked || r.dataset.special) return true;
          const sp = r.querySelector(".ep-title").placeholder.startsWith("Two") ? 2 : 1;
          const ok = [...Array(sp).keys()].every(k => dvd[p + k]);
          p += sp;
          return ok;
        });
      })();
      all.forEach((r, i) => {
        const keep = r.querySelector(".ep-keep").checked;
        const span = r.querySelector(".ep-title").placeholder.startsWith("Two") ? 2 : 1;
        const cell = r.querySelector(".ep-num");
        r.classList.toggle("dropped", !keep);
        if (!keep) { cell.textContent = "—"; }
        else if (r.dataset.special) {
          // Outside the numbering: the episodes after it keep their own numbers.
          cell.textContent = `S00E${String(r.dataset.special).padStart(2, "0")}`;
        }
        else {
          const a = covered && dvd[n], b = covered && dvd[n + span - 1];
          const input = r.querySelector(".ep-title");
          const fresh = a ? (a.name || "")
            : [...Array(span).keys()].map(k => names[n + k] || "").filter(x => x).join(" + ");
          if (sameSeason && Object.keys(names).length && input.value === input.dataset.orig) {
            input.value = fresh;
            input.dataset.orig = fresh;
          }
          cell.textContent = a
            ? episodeCode({ season: a.season, episode: a.number,
                            episode_last: b && b.number === a.number + span - 1
                              ? b.number : a.number })
            : episodeCode({ season, episode: n, episode_last: n + span - 1 });
          n += span;
        }
        r.querySelector("[data-up]").disabled = i === 0;
        r.querySelector("[data-down]").disabled = i === all.length - 1;
      });
    };
    /* A pilot or unaired episode on a season disc is a special. Counted as an episode it
       moves every number after it one along -- and the next disc with them. */
    $$("[data-special]").forEach(b => b.onclick = () => {
      const r = b.closest(".ep-row");
      const t = r.querySelector(".ep-title");
      if (r.dataset.special) {
        delete r.dataset.special;
        b.classList.remove("on");
        if (t.value === t.dataset.orig) { t.value = ""; t.dataset.orig = ""; }
      } else {
        const n = prompt("File this title as which special? (Season 00 episode number)", "1");
        if (n === null) return;
        if (!/^\d+$/.test(n.trim()) || Number(n) < 1) {
          toast("A special's number is a whole number from 1.", "bad");
          return;
        }
        r.dataset.special = String(Number(n));
        b.classList.add("on");
        // Untouched, the box names it from the guide's Season 00.
        if (t.value === t.dataset.orig) { t.value = ""; t.dataset.orig = ""; }
      }
      renumberRows();
    });
    $$("[data-up]").forEach(b => b.onclick = () => moveRow(Number(b.dataset.up), -1));
    $$("[data-down]").forEach(b => b.onclick = () => moveRow(Number(b.dataset.down), 1));
    $$("#ep-rows .ep-keep").forEach(c => c.onchange = renumberRows);
    // The button says what it will do, extras included, so ticking one is visibly taken.
    const ripLabel = () => {
      const n = $$("#ep-rows .ep-keep").filter(c => c.checked).length;
      const x = $$("#ep-extras .ep-keep").filter(c => c.checked).length;
      b.textContent = `${b.dataset.verb || "Rip"} ${n} episode${n === 1 ? "" : "s"}` +
        (x ? ` and ${x} extra${x === 1 ? "" : "s"}` : "");
    };
    $$("#ep-extras .ep-keep").forEach(c => c.onchange = () => {
      c.closest(".ep-row").classList.toggle("dropped", !c.checked);
      ripLabel();
    });
    $$("#ep-rows .ep-keep").forEach(c => c.addEventListener("change", ripLabel));
    ripLabel();
    /* A different series or season is a different list of names. Fetch it and rename
       every row nobody has typed into, so the page shows what accepting will file --
       before this, the box re-fetched them only on accept, and the page kept showing
       the old show's names. */
    let guideAsk = 0, guideTimer = null;
    const refreshGuide = async () => {
      const box = $("#ep-rows");
      const sid = ($("#ep-series") || {}).value || (box || { dataset: {} }).dataset.sid;
      const seasonRaw = ($("#ep-season") || {}).value;
      if (!box || !sid || seasonRaw === "") return;
      const ask = ++guideAsk;
      let g;
      try {
        g = await api.get(`/api/tv/guide?series_id=${encodeURIComponent(sid)}` +
                          `&season=${encodeURIComponent(seasonRaw)}`);
      } catch (e) { toast(e.message, "bad"); return; }
      if (ask !== guideAsk || !document.body.contains(box)) return;   // overtaken
      box.dataset.names = JSON.stringify(g.names || {});
      box.dataset.dvd = JSON.stringify(g.dvd_map || {});
      box.dataset.season = seasonRaw;
      // Untouched rows are blanked first, so a season the guide doesn't list shows no
      // names rather than the previous show's.
      $$("#ep-rows .ep-title").forEach(t => {
        if (t.value === t.dataset.orig) { t.value = ""; t.dataset.orig = ""; }
      });
      renumberRows();
    };
    const series = $("#ep-series");
    if (series) {
      let was = series.selectedOptions[0];
      series.onchange = () => {
        const opt = series.selectedOptions[0];
        const name = $("#ep-name");
        // The folder box follows the pick unless somebody typed their own name in it.
        if (name && opt && opt.dataset.name
            && (!was || name.value === (was.dataset.name || name.defaultValue))) {
          name.value = opt.dataset.name;
        }
        was = opt;
        refreshGuide();
      };
    }
    ["ep-season", "ep-first"].forEach(id => {
      const el = $("#" + id);
      if (el) el.oninput = renumberRows;
    });
    // A plan made before the page was given the names: fetch them on the first change,
    // or the numbers would move and the titles would not.
    const firstBox = $("#ep-first");
    if (firstBox) firstBox.addEventListener("input", () => {
      const box = $("#ep-rows");
      if (box && (box.dataset.names || "{}") === "{}") {
        clearTimeout(guideTimer);
        guideTimer = setTimeout(refreshGuide, 400);
      }
    });
    const seasonBox = $("#ep-season");
    if (seasonBox) seasonBox.addEventListener("input", () => {
      clearTimeout(guideTimer);
      guideTimer = setTimeout(refreshGuide, 400);
    });

    $$("[data-film]").forEach(b => b.onclick = async () => {
      const name = (($("#film-name") || {}).value || "").trim();
      if (!name) { toast("Give the film a name.", "bad"); return; }
      if (!confirm(`File this disc as the film “${name}”?\n\nOnly the chosen title is kept.`)) return;
      b.disabled = true;
      try {
        await api.post(`/api/queue/${b.dataset.film}/answer`, {
          as_film: true, name, title_index: Number(($("#film-title") || {}).value) });
      } catch (e) { toast(e.message, "bad"); b.disabled = false; return; }
      route();
    });
  });

  $$("[data-skip]").forEach(b => b.onclick = async () => {
    if (!confirm(b.dataset.held
        ? "Discard this disc?\n\nWhat was read from it is deleted and nothing is filed."
        : "Skip this disc?\n\nIt will be ejected without being ripped.")) return;
    try { await api.post(`/api/queue/${b.dataset.skip}/answer`, { skip: true }); }
    catch (e) { toast(e.message, "bad"); }
    route();
  });

  $$("[data-rerip]").forEach(b => b.onclick = async () => {
    if (!confirm("Re-rip this disc?\n\nLeave it on the tray — Riparr will pull the "
                 + "tray in. This reads the whole disc again and overwrites what's "
                 + "in your library.")) return;
    // Closing the tray and waiting for the drive to find the disc takes up to half a
    // minute, and a button that sits there looking clickable for half a minute is a
    // button somebody clicks twice.
    b.disabled = true;
    const was = b.innerHTML;
    b.innerHTML = `<span class="spin"></span> Starting…`;
    try {
      await api.post(`/api/discs/${encodeURIComponent(b.dataset.rerip)}/rerip`, {});
      toast("Started", "ok");
      location.hash = "#/queue";
    } catch (e) {
      toast(e.message, "bad");
      b.innerHTML = was;
      b.disabled = false;
    }
  });

  // Fetching is a network round trip to somebody else's forum, so it happens after
  // the page is on screen rather than blocking it.
  if ($("#mk-key-offer")) offerBetaKey("#mk-key-offer", "#mk-key-input");
  wireKeydb();

  /* The panel was drawn from whatever was already known, which on a first visit is
     nothing. Follow the probe that the page load kicked off. */
  if ($("#sites-inner")) followSites(state.mkKeyTopic);

  const recheck = $("#sites-recheck");
  if (recheck) recheck.onclick = async () => {
    const out = $("#sites-out");
    recheck.disabled = true;
    out.className = "test-out";
    out.textContent = "Checking…";
    try {
      // The one call that is allowed to wait: the user asked for it by pressing this.
      const r = await api.post("/api/makemkv/sites", {});
      paintSites(r, state.mkKeyTopic);
      out.textContent = "";
    } catch (e) {
      out.className = "test-out bad";
      out.textContent = e.message;
    }
    recheck.disabled = false;
  };

  const mkUp = $("#mk-upgrade");
  if (mkUp) mkUp.onclick = async () => {
    mkUp.disabled = true;
    const out = $("#mk-upgrade-progress");
    out.innerHTML = `<div class="result busy"><span class="spin"></span>Starting</div>`;
    try { await api.post("/api/makemkv/install", { accept_eula: true }); }
    catch (e) {
      out.innerHTML = `<div class="result bad">${esc(e.message)}</div>`;
      mkUp.disabled = false;
      return;
    }
    pollMakeMKV("#mk-upgrade-progress");
    watchMakeMKV();
  };

  const mkAccept = $("#mk-accept");
  if (mkAccept) {
    mkAccept.onchange = () => { $("#mk-install").disabled = !mkAccept.checked; };
    $("#mk-install").onclick = async () => {
      $("#mk-install").disabled = true;
      try { await api.post("/api/makemkv/install", { accept_eula: mkAccept.checked }); }
      catch (e) {
        $("#mk-progress").innerHTML = `<div class="result bad">${esc(e.message)}</div>`;
        return;
      }
      pollMakeMKV();
      watchMakeMKV();
    };
  }

  const save = $("#save-settings");
  if (save) save.onclick = async () => {
    try {
      const r = await api.put("/api/settings", collectSettings());
      // The page can be showing a combination the box will not keep -- direct rips and
      // deep verification, saved together. Re-render when that happened, so the
      // controls agree with what was actually stored instead of quietly disagreeing
      // until the next reload.
      const adj = applyAdjusted(r);
      if (adj.verify_mode) {
        toast("Saved. Deep checking needs two copies, so verification is a size check while rips go straight to your library.", "ok");
        route();
        return;
      }
      toast("Settings saved", "ok");
    } catch (e) { toast(e.message, "bad"); }
  };

  const themePick = $("#theme-pick");
  if (themePick) themePick.onchange = async () => {
    $("#theme").href = `/static/themes/${themePick.value}.css`;
    await api.put("/api/settings", { theme: themePick.value });
    toast(`Theme set to ${themePick.value}`, "ok");
  };

  $$("[data-forget]").forEach(b => b.onclick = async () => {
    await api.del(`/api/discs/${encodeURIComponent(b.dataset.forget)}`);
    toast("Disc forgotten"); route();
  });

  $$("[data-del-share]").forEach(b => b.onclick = async () => {
    await api.del(`/api/shares/${b.dataset.delShare}`);
    toast("Share removed"); route();
  });

  /* ── the saved network list ──
     Order is the whole feature: wpa_supplicant joins the best network it can see, and
     "best" is the number this list assigns. Reordering is local until Save, so moving
     three entries costs one rewrite of /etc/wpa_supplicant rather than three -- and
     each rewrite reloads the supplicant, which on a box you are talking to over Wi-Fi
     is not free. */
  const wifiList = $("#wifi-list");
  if (wifiList) {
    // Nothing saved at all is the state a freshly written card is in: one network on
    // it that Riparr has never been told about. Ask the root side to read it back.
    if (!(state.wifiSaved || []).length && $("#wifi-add")) {
      api.post("/api/wifi/import").then(() => followWifiApply(true)).catch(() => {});
    }

    const order = () => (state.wifiOrder || (state.wifiSaved || []).map(n => n.ssid));
    const bar = $("#wifi-order-bar");
    const repaint = (dirty) => {
      const saved = order().map(ssid =>
        (state.wifiSaved || []).find(n => n.ssid === ssid)).filter(Boolean);
      wifiList.innerHTML = wifiListHTML(saved, state.wifiHere);
      if (bar) bar.hidden = !dirty;
      wireWifiRows(repaint);
    };
    const move = (ssid, by) => {
      const o = order().slice();
      const i = o.indexOf(ssid);
      const j = i + by;
      if (i < 0 || j < 0 || j >= o.length) return;
      [o[i], o[j]] = [o[j], o[i]];
      state.wifiOrder = o;
      repaint(true);
    };
    const drop = (ssid) => {
      const o = order().filter(x => x !== ssid);
      if (!o.length) { toast("Riparr will not forget the last network.", "bad"); return; }
      state.wifiOrder = o;
      repaint(true);
    };
    window.__wifiMove = move;
    window.__wifiDrop = drop;
    wireWifiRows(repaint);

    const cancel = $("#wifi-cancel-order");
    if (cancel) cancel.onclick = () => { state.wifiOrder = null; repaint(false); };

    const save = $("#wifi-save-order");
    if (save) save.onclick = async () => {
      const out = $("#wifi-order-out");
      save.disabled = true;
      out.className = "test-out";
      out.textContent = "Applying…";
      try {
        const r = await api.put("/api/wifi/networks", { ssids: order() });
        state.wifiSaved = r.saved || [];
        state.wifiOrder = null;
        out.textContent = "";
        if (bar) bar.hidden = true;
        followWifiApply();
      } catch (e) {
        out.className = "test-out bad";
        out.textContent = e.message;
      }
      save.disabled = false;
    };
  }

  const wifiAdd = $("#wifi-add");
  if (wifiAdd) wifiAdd.onclick = () => showWifiForm();

  const scan = $("#wifi-scan");
  if (scan) scan.onclick = async () => {
    const box = $("#wifi-results");
    box.innerHTML = `<div class="result busy"><span class="spin"></span>Scanning…</div>`;
    let r;
    try { r = await api.post("/api/wifi/scan"); }
    catch (e) { box.innerHTML = `<div class="result bad">${esc(e.message)}</div>`; return; }
    const saved = new Set((state.wifiSaved || []).map(n => n.ssid));
    if (!r.networks.length) {
      box.innerHTML = `<div class="result bad"><b>Nothing came back.</b>
        <div class="why">Either nothing is in range, or the radio could not be asked.
        Riparr scans with <code>wpa_cli</code>, which needs the service account to be in
        the <code>netdev</code> group — re-running the installer adds it.</div></div>`;
      return;
    }
    box.innerHTML = `<p class="muted" style="margin-bottom:10px">${esc(r.note)}</p>
      <div class="shares">` +
      r.networks.map((n, i) => `
      <div class="rowitem" ${saved.has(n.ssid) ? "" : `data-join="${i}"`}>
        <span class="wifi-lock">${icon(n.secure ? "lock" : "wifi")}</span>
        <div class="grow">
          <div class="t">${esc(n.ssid)}</div>
          <div class="s">${signalBars(n.signal)} ${n.signal}%${
            n.band ? ` · ${n.band} GHz` : ""}${n.secure ? "" : " · open"}</div>
        </div>
        <span class="badge ${saved.has(n.ssid) ? "ok" : ""}">${
          saved.has(n.ssid) ? "saved" : "add"}</span></div>`).join("") + `</div>`;

    $$("#wifi-results [data-join]").forEach(node => node.onclick = () => {
      const n = r.networks[+node.dataset.join];
      showWifiForm(n.ssid, !n.secure);
    });
  };

  const pwGo = $("#pw-go");
  if (pwGo) pwGo.onclick = async () => {
    const res = $("#pw-res");
    if ($("#pw-new").value !== $("#pw-new2").value) {
      res.innerHTML = `<div class="result bad">The two passwords don't match.</div>`;
      return;
    }
    try {
      await api.post("/api/auth/password", {
        current_password: $("#pw-cur").value, new_password: $("#pw-new").value });
      res.innerHTML = `<div class="result ok">Password changed.</div>`;
    } catch (e) { res.innerHTML = `<div class="result bad">${esc(e.message)}</div>`; }
  };

  const check = $("#upd-check");
  if (check) check.onclick = () => route();
  const inst = $("#upd-install");
  if (inst) inst.onclick = async () => {
    inst.disabled = true;
    let r;
    try { r = await api.post("/api/update/install"); }
    catch (e) { r = { ok: false, message: e.message || "The update failed." }; }
    // Three outcomes, not two. A swap the box could not restart is not a failure --
    // the new version is on disk and one restart away -- but reporting it as a plain
    // success is the bug that had somebody watching "Riparr is restarting" forever.
    toast(r.message, r.ok && !r.needs_restart ? "ok" : r.ok ? "warn" : "bad");

    if (r.ok && r.needs_restart) {
      const out0 = $("#upd-result");
      if (out0) {
        out0.hidden = false;
        out0.className = "alert warn";
        out0.innerHTML = `<b>${esc(r.message)}</b>
          <div class="why" style="margin-top:8px">
            <button class="btn" id="upd-restart">Restart Riparr now</button>
          </div>`;
        const rb = $("#upd-restart");
        if (rb) rb.onclick = () => powerAction("reboot", "Restarting to finish the update",
          "Riparr is restarting. It comes back on the new version in about a minute. "
          + "This page reconnects on its own.");
      }
      inst.disabled = false;
      return;
    }

    // The box is about to go away on its own. Cover the page and wait for it, rather
    // than leaving somebody looking at the old version number wondering whether it
    // worked -- which is what a silent success looks like from the outside, and is
    // indistinguishable from the failure it replaced.
    //
    // A service restart is ~2s and a reboot ~60s, so the poll starts at very different
    // times; `restarted` says which happened.
    if (r.ok && r.restarted) {
      showWaiting(r.restarted === "reboot"
        ? "Updated. The box is restarting \u2014 about a minute."
        : "Updated. Riparr is restarting\u2026");
      waitForBoxBack({ startAfter: r.restarted === "reboot" ? 12000 : 2500 });
      return;
    }

    // A toast is the wrong place for the only copy of a diagnosis. It vanishes, it
    // cannot be selected, and `detail` — the one field that says *why* — was being
    // dropped on the floor entirely: an update that failed on a permission error read
    // as "The update failed. Nothing was changed." and nothing else, anywhere.
    const out = $("#upd-result");
    if (out) {
      out.hidden = false;
      out.className = `alert ${r.ok ? "ok" : "warn"}`;
      out.innerHTML = `<b>${esc(r.message || "")}</b>${
        r.detail ? `<div class="why" style="margin-top:6px;user-select:text">${esc(r.detail)}</div>` : ""}${
        r.ok ? "" : `<div class="why" style="margin-top:8px">There is a second way in, and
          it does not depend on anything here working: open <b>Riparr Preparer</b> on your
          computer and choose <b>Set up a box that's already running</b>. It installs over
          SSH and keeps your login, settings, rip history and the MakeMKV build.</div>`}`;
    }
    inst.disabled = false;
  };

  const imp = $("#import-btn");
  if (imp) {
    imp.onclick = () => $("#import-file").click();
    $("#import-file").onchange = async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      await api.post("/api/config/import", JSON.parse(await f.text()));
      toast("Settings imported", "ok"); route();
    };
  }

  /* The destination path preview. "Share" and "folder" only mean anything together,
     and seeing the whole thing is how somebody notices they have typed the share name
     into the folder box. */
  const dests = $$("[data-dest]");
  if (dests.length) {
    const shares = state.libShares || [];
    const paint = (kind) => {
      const el = $(`[data-dest-path="${kind}"]`);
      const sel = $(`[data-dest-share="${kind}"]`);
      const fld = $(`[data-dest-folder="${kind}"]`);
      if (!el || !sel) return;
      const sh = shares.find(x => String(x.id) === sel.value);
      el.textContent = sh ? destPath(sh, fld ? fld.value : "") : "no share configured";
    };
    dests.forEach(d => {
      const kind = d.dataset.dest;
      const sel = $(`[data-dest-share="${kind}"]`);
      const fld = $(`[data-dest-folder="${kind}"]`);
      if (sel) sel.onchange = () => paint(kind);
      if (fld) fld.oninput = () => paint(kind);
    });
  }

  const addFolder = $("#add-folder");
  if (addFolder) addFolder.onclick = () => {
    $("#share-add").innerHTML = `<div class="share-add"><h3>Add a folder</h3>
      ${folderForm("a")}</div>`;
    bindFolderForm("a", () => route());
  };

  const addShare = $("#add-share");
  if (addShare) addShare.onclick = () => {
    $("#share-add").innerHTML = `<div class="share-add"><h3>Add a share</h3>
      <p class="muted">Riparr writes a test file into the folder and reads it back
        before saving. A share it cannot write to is a share that fails at 3am on the
        first rip instead of now.</p>
      <div class="grid2">
        <label class="f"><span>Server</span>
          <input id="a-host" placeholder="tower.local">
          <span class="help">A name or an address. <code>.local</code> names work if
            your NAS advertises one.</span></label>
        <label class="f"><span>Share</span>
          <input id="a-share" placeholder="Media">
          <span class="help">Just the top-level name your server publishes — one word,
            no slashes. Anything deeper goes in the next box.</span></label>
        <label class="f"><span>Folder</span>
          <input id="a-path" placeholder="Movies/4K">
          <span class="help">Optional, and it may be several levels deep —
            <code>Movies/4K/Marvel</code>. Riparr creates it if it isn't there.
            Backslashes are fine; they get converted.</span></label>
        <label class="f"><span>Name</span>
          <input id="a-name" placeholder="optional — shown in the list">
          <span class="help">Only for your own benefit when you have more than
            one.</span></label>
        <label class="f"><span>Username</span>
          <input id="a-user" placeholder="leave empty for a guest share">
          <span class="help">A domain account goes in as <code>DOMAIN&#92;name</code>,
            <code>DOMAIN/name</code> or <code>name@domain</code>.</span></label>
        <label class="f"><span>Password</span>
          <input id="a-pass" type="password"></label>
      </div>
      <div class="dest-path" id="a-preview">//server/share</div>
      <div class="btn-row">
        <button class="btn primary" id="a-go">Test and save</button>
        <button class="btn" id="a-cancel">Cancel</button></div>
      <div id="a-res"></div></div>`;

    // Show what the three boxes add up to. The single most common way this goes wrong
    // is a whole path pasted into "Share", and the preview is where that becomes
    // obvious before the server answers with something about a logon failure.
    const preview = () => {
      const host = $("#a-host").value.trim() || "server";
      const parts = ($("#a-share").value + "/" + $("#a-path").value)
        .replace(/\\/g, "/").split("/").map(x => x.trim()).filter(Boolean);
      $("#a-preview").textContent = `//${host}/${parts.join("/") || "share"}`;
    };
    ["#a-host", "#a-share", "#a-path"].forEach(sel => { $(sel).oninput = preview; });
    preview();

    $("#a-cancel").onclick = () => { $("#share-add").innerHTML = ""; };
    $("#a-go").onclick = async () => {
      const body = {
        host: $("#a-host").value.trim(), share: $("#a-share").value.trim(),
        path: $("#a-path").value.trim(), username: $("#a-user").value.trim(),
        password: $("#a-pass").value, name: $("#a-name").value.trim(),
      };
      const res = $("#a-res");
      if (!body.host) {
        res.innerHTML = `<div class="result bad">Which server?</div>`;
        return;
      }
      $("#a-go").disabled = true;
      res.innerHTML = `<div class="result busy"><span class="spin"></span>
        Writing a test file and reading it back…</div>`;
      try {
        const r = await api.post("/api/shares", body);
        toast("Share added", "ok"); route();
      } catch (e) {
        // The server's message is several sentences and often has the SMB code on its
        // own line, so it is rendered as text rather than squeezed onto one line.
        const [first, ...rest] = e.message.split("\n\n");
        res.innerHTML = `<div class="result bad"><b>That didn't work</b>${esc(first)}
          ${rest.length ? `<div class="why">${esc(rest.join("\n\n"))}</div>` : ""}</div>`;
      }
      $("#a-go").disabled = false;
    };
    $("#a-host").focus();
  };

  $$("[data-test-share]").forEach(b => b.onclick = async () => {
    toast("Testing the share…");
  });
}

/* ════════════════════ chrome ════════════════════ */
function renderChrome() {
  const st = state.status;
  const pills = [];
  const m = st.makemkv;
  if (!m.installed) pills.push(`<span class="pill bad">MakeMKV missing</span>`);
  else if (m.days_left != null && m.days_left < 8)
    pills.push(`<span class="pill warn">Key expires in ${m.days_left}d</span>`);
  else if (m.key_stale)
    pills.push(`<span class="pill warn">Newer key published</span>`);
  if (!st.share) pills.push(`<span class="pill warn">No share</span>`);
  if (!st.wifi.connected) pills.push(`<span class="pill bad">Offline</span>`);
  $("#health-pills").innerHTML = pills.join("");
}

$("#hamburger").onclick = () => $("#sidebar").classList.toggle("open");
$("#user-btn").onclick = (e) => { e.stopPropagation(); $("#user-menu").classList.toggle("hidden"); };
document.addEventListener("click", () => $("#user-menu")?.classList.add("hidden"));
$("#logout").onclick = async (e) => {
  e.preventDefault();
  await api.post("/api/auth/logout");
  location.reload();
};

/* ── power ──
   Restarting and shutting down live in the account menu, not on a page: they are
   things you do to the appliance, not to the queue. Progress goes on the same
   full-screen overlay that covers a cold start, because the service is about to stop
   answering and any in-page element saying so is about to be unreachable anyway. */
/* Reconnecting a share used to mean rebooting the box, because mounting happens in
   riparr-library.service as root and the web service had no way to ask for it. It now
   has the same request-file bridge as Wi-Fi, so this is a one-second remount instead of
   a one-minute restart -- and, crucially, instead of what people were actually doing,
   which was deleting a perfectly good share and retyping its password to get the box to
   try again.

   The reboot is kept as the fallback for a box whose bridge predates this, rather than
   dropping a button that used to work. Delegated from the document because the
   destinations block is repainted on every settings change. */
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-remount]");
  if (!b) return;
  e.preventDefault();
  const out = b.parentElement.querySelector("[data-remount-out]");
  const say = (msg, cls) => { if (out) { out.className = "test-out " + (cls || ""); out.textContent = msg; } };
  b.disabled = true;
  say("Reconnecting\u2026");
  try {
    const r = await api.post("/api/shares/remount", {});
    say(r.message, r.ok ? "ok" : "warn");
    if (r.ok) { toast("Reconnected", "ok"); route(); return; }
    if (r.diagnostics && out && !out.querySelector("a")) {
      out.insertAdjacentHTML("beforeend", ` <a href="${r.diagnostics}" download>Download
        diagnostics</a> to send if you need help.`);
    }
  } catch (err) {
    // 503 means this box has no remount bridge yet -- offer the old lever rather than
    // leaving somebody with a button that only ever fails.
    if (/installer/i.test(err.message || "")) {
      say("");
      if (confirm(err.message + "\n\nRestart the box instead? That also mounts it.")) {
        powerAction("reboot", "Restarting to mount the share",
                    "Riparr is restarting. The share is mounted as it comes back — "
                    + "about a minute. This page reconnects on its own.");
        return;
      }
    } else {
      say(err.message, "bad");
    }
  }
  b.disabled = false;
});

async function powerAction(action, label, after) {
  showWaiting(`${label}\u2026`);
  try {
    await api.post("/api/system/power", { action });
  } catch (e) {
    showWaiting(e.message, { retry: true, spin: false });
    return;
  }
  showWaiting(after, { spin: action === "reboot" });
  if (action === "reboot") waitForBoxBack();
}

$("#sys-reboot").onclick = (e) => {
  e.preventDefault();
  if (!confirm("Restart Riparr?\n\nAny rip in progress will be lost.")) return;
  powerAction("reboot", "Restarting",
              "Restarting. This page will come back on its own in a minute or two.");
};
$("#sys-poweroff").onclick = (e) => {
  e.preventDefault();
  if (!confirm("Shut down Riparr?\n\nThere is no power button \u2014 you will have to "
               + "unplug the cable and plug it back in to start it again.")) return;
  powerAction("poweroff", "Shutting down",
              "Shutting down. Wait for the light to settle, then it is safe to unplug. "
              + "To start it again, plug the cable back in.");
};
window.addEventListener("hashchange", route);
$("#gate-retry").onclick = () => location.reload();

/* ════════════════════ boot ════════════════════ */
/* The service takes a moment to answer after the box powers on, and the page is very
   often loaded during exactly that window. Treating a failed fetch as "sign in" is
   the most misleading answer available: a login form asserts that an account exists,
   which sends people off to reset a password they never set — or to reflash a card
   that was working perfectly. Wait, say so, and only then give up. */
function showWaiting(msg, { retry = false, spin = true } = {}) {
  $("#shell").classList.add("hidden");
  $("#wizard").classList.add("hidden");
  $("#gate").classList.remove("hidden");
  $("#login-form").classList.add("hidden");
  $("#gate-waiting").classList.remove("hidden");
  $("#gate-wait-msg").textContent = msg;
  $("#gate-spin").classList.toggle("hidden", !spin);
  $("#gate-retry").classList.toggle("hidden", !retry);
}

function hideWaiting() {
  $("#gate-waiting").classList.add("hidden");
  $("#login-form").classList.remove("hidden");
}

const showStarting = (attempt) => showWaiting(
  attempt < 3 ? "Starting up…"
              : "Still starting — this can take a minute after power-on.");

const showUnreachable = () => showWaiting(
  "Can't reach the Riparr service on this box. It may still be starting; if this "
  + "keeps happening, check `systemctl status riparr` over SSH.",
  { retry: true, spin: false });

async function boot() {
  paintIcons();          // the static chrome in index.html
  let setup;
  for (let attempt = 0; ; attempt++) {
    try { setup = await api.get("/api/setup/state"); break; }
    catch (e) {
      // A real 401 already showed the gate and means something quite different.
      if (e.message === "Not signed in") return;
      if (attempt >= 8) { showUnreachable(); return; }
      showStarting(attempt);
      await new Promise(r => setTimeout(r, 1500));
    }
  }
  hideWaiting();
  container = setup.container || null;
  $("#power-menu").classList.toggle("hidden", !!container);

  if (!setup.has_users) { wizard.step = 0; wizard.render(); return; }

  let me;
  try { me = await api.get("/api/auth/me"); } catch (e) { showGate(); return; }
  if (!me.username) { showGate(); return; }
  $("#menu-who").textContent = me.username;

  if (!setup.complete) {
    wizard.step = 1;                       // account exists; resume at MakeMKV
    wizard.render();
    return;
  }

  try { state.status = await api.get("/api/status"); }
  catch (e) { showGate(); return; }
  state.settings = await api.get("/api/settings");
  $("#theme").href = `/static/themes/${state.settings.theme || "servarr"}.css`;

  $("#gate").classList.add("hidden");
  $("#wizard").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  renderChrome();
  // A build started during setup outlives the wizard, and the queue page is where people
  // land afterwards wondering why Auto Rip is still greyed out.
  if (state.status.makemkv && !state.status.makemkv.installed) watchMakeMKV();
  if (!location.hash) location.hash = "#/queue";
  route();
  showRenewalNotice();
}

boot();
