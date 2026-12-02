"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const api = async (path, body) => {
  // Never wait forever: a hung request would freeze the sheet.
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 15000);
  try {
    const r = await fetch(path, body === undefined ? { signal: ctrl.signal } : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: ctrl.signal,
    });
    return await r.json();
  } finally {
    clearTimeout(timer);
  }
};

// Photos and videos load from a second address for the same server (127.0.0.1 vs localhost).
// Chrome allows only 6 connections per address, and playing videos hold theirs open;
// on a separate address they can never block saving a sheet.
const MEDIA = (() => {
  const { protocol, hostname, port } = location;
  const other = hostname === "127.0.0.1" ? "localhost" : "127.0.0.1";
  return `${protocol}//${other}${port ? ":" + port : ""}/media/`;
})();
const fmtSize = (b) => {
  b = b || 0;
  if (!b) return "0";
  if (b >= 1e9) return (b / 1e9).toFixed(b >= 1e10 ? 1 : 2) + " GB";
  if (b >= 1e6) return Math.round(b / 1e6) + " MB";
  return Math.max(1, Math.round(b / 1e3)) + " KB";
};
const fmtDate = (t) => t ? new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "";
const fmtDateTime = (t) => t ? new Date(t * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "";
const fmtDur = (s) => { s = Math.round(s || 0); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), 2200);
}

const S = {
  chats: [], summary: null, chatId: null,
  status: "pending", kind: "all", sort: "size", per: 12,
  queue: [], batch: [], marks: new Map(), focus: 0, busy: false,
  viewer: -1,
};
try { S.per = +localStorage.getItem("per") || 12; } catch (e) {}
const SMALL_CHATS = -1;   // the virtual "Small chats" entry (all chats under 500 items)
try { S.group = localStorage.getItem("group") === "1"; } catch (e) { S.group = false; }

/* ================================================================ setup */

let chosenBackup = null;

async function showSetup() {
  $("#app").hidden = true; $("#setup").hidden = false;
  await scanBackups();
}

async function scanBackups() {
  const r = await api("/api/backups");
  const list = $("#backup-list"), err = $("#backup-error");
  list.innerHTML = ""; err.hidden = true;
  if (r.error === "permission") {
    const term = { "iTerm.app": "iTerm", vscode: "Visual Studio Code", Apple_Terminal: "Terminal" }[r.terminal] || "Terminal";
    err.hidden = false;
    err.innerHTML = `<b>macOS is blocking access to the backup folder.</b> Give the app that runs this tool permission:
      <ol><li>Open System Settings → Privacy &amp; Security → <b>Full Disk Access</b>.</li>
      <li>Turn on <b>${esc(term)}</b> (add it with + if it isn't listed).</li>
      <li>Quit ${esc(term)} completely, open it again and run <code>./run.sh</code>.</li></ol>`;
    return;
  }
  if (!r.backups.length) {
    err.hidden = false;
    err.innerHTML = "No iPhone backup on this Mac yet. Finish step 1, then click <b>Look for backups again</b>.";
    return;
  }
  for (const b of r.backups) {
    const el = document.createElement("button");
    el.className = "backup";
    el.innerHTML = `<div><div class="dev">${esc(b.device)}</div>
      <div class="when">Backed up ${b.date ? fmtDateTime(Date.parse(b.date) / 1000) : "at an unknown time"}${b.ios ? ", iOS " + esc(b.ios) : ""}</div></div>
      <span class="lock">${b.encrypted ? "Encrypted" : "Not encrypted"}</span>`;
    el.onclick = () => {
      $$(".backup").forEach((x) => x.classList.remove("on"));
      el.classList.add("on"); chosenBackup = b;
      $("#pw-row").hidden = !b.encrypted;
      $("#import-btn").disabled = false;
    };
    list.appendChild(el);
    if (r.backups.length === 1) el.click();
  }
}

async function runImport() {
  if (!chosenBackup) return;
  $("#import-error").hidden = true;
  $("#import-btn").disabled = true;
  await api("/api/import", { path: chosenBackup.path, password: $("#pw").value });
  pollImport();
}

function pollImport() {
  $("#import-progress").hidden = false;
  const tick = async () => {
    const s = (await api("/api/state")).import;
    const pct = s.total ? Math.round((s.done / s.total) * 100) : 5;
    $("#import-progress .bar span").style.width = pct + "%";
    $(".progress-msg", $("#import-progress")).textContent = s.message + (s.total ? ` ${s.done.toLocaleString()} of ${s.total.toLocaleString()}` : "");
    if (s.state === "running") return setTimeout(tick, 500);
    if (s.state === "error") {
      $("#import-progress").hidden = true;
      $("#import-error").hidden = false; $("#import-error").textContent = s.error;
      $("#import-btn").disabled = false;
      return;
    }
    startApp();
  };
  tick();
}

$("#rescan").onclick = scanBackups;
$("#import-btn").onclick = runImport;
$("#reimport").onclick = showSetup;
$("#export-chats").onclick = async () => {
  const b = $("#export-chats");
  b.disabled = true; b.textContent = "Saving chats…";
  try {
    const r = await api("/api/export-chats", {});
    toast(r.error ? "Couldn't save chats: " + r.error
      : `Saved ${r.chats.toLocaleString()} chats (${r.messages.toLocaleString()} messages) to the chats folder.`);
  } catch (e) {
    toast("Couldn't save chats. Is the app still running?");
  } finally {
    b.disabled = false; b.textContent = "Save chats as text";
  }
};

/* ================================================================ app */

async function startApp() {
  $("#setup").hidden = true; $("#app").hidden = false;
  $("#per").value = String(S.per);
  $("#group-small").checked = S.group;
  await refreshChats();
  const first = [...S.chats].filter((c) => c.pending > 0).sort((a, b) => b.pending_size - a.pending_size)[0] || S.chats[0];
  if (first) openChat(first.id);
}

let refreshSeq = 0;
async function refreshChats() {
  const seq = ++refreshSeq;
  const r = await api("/api/chats" + (S.group ? "?group=1" : ""));
  if (seq !== refreshSeq) return;   // a newer refresh is on its way; don't show older numbers
  S.chats = r.chats; S.summary = r.summary;
  renderChats(); renderMeter();
}

function renderMeter() {
  const s = S.summary; if (!s) return;
  tally();
  const tot = s.total_size || 1;
  $(".m-keep").style.width = (s.kept_size / tot) * 100 + "%";
  $(".m-discard").style.width = (s.discarded_size / tot) * 100 + "%";
  $("#meter-legend").innerHTML = `
    <span><i style="background:var(--keep)"></i>Keeping</span><span class="n">${fmtSize(s.kept_size)}</span>
    <span><i style="background:var(--discard)"></i>Discarding</span><span class="n">${fmtSize(s.discarded_size)}</span>
    <span><i style="background:var(--sheet-2)"></i>Not reviewed</span><span class="n">${fmtSize(s.pending_size)}</span>`;
}

function renderChats() {
  const ul = $("#chat-list"); ul.innerHTML = "";
  for (const c of S.chats) {
    const li = document.createElement("li");
    const tot = c.total || 1;
    const done = c.pending === 0;
    li.innerHTML = `<button class="${c.id === S.chatId ? "on" : ""} ${done ? "done" : ""}">
      <span class="nm">${esc(c.name)}</span>
      <span class="sz">${done ? fmtSize(c.kept_size) + " kept" : fmtSize(c.pending_size)}</span>
      ${c.members ? `<span class="members">${c.members.toLocaleString()} chats with under 500 items</span>` : ""}
      <span class="track"><span style="width:${(c.kept / tot) * 100}%;background:var(--keep)"></span><span style="width:${(c.discarded / tot) * 100}%;background:var(--discard)"></span></span>
    </button>`;
    li.firstElementChild.onclick = () => { openChat(c.id); $("#app").classList.remove("menu"); };
    ul.appendChild(li);
  }
}

async function openChat(id) {
  S.chatId = id;
  renderChats();
  await loadItems();
}

async function loadItems() {
  const c = S.chats.find((x) => x.id === S.chatId);
  $("#chat-name").textContent = c ? c.name : "";
  const r = await api(`/api/chats/${S.chatId}/items?status=${S.status}&kind=${S.kind}&sort=${S.sort}`);
  S.queue = r.items;
  S.reviewTotal = r.items.length;
  nextBatch(true);
}

function updateSub() {
  const c = S.chats.find((x) => x.id === S.chatId); if (!c) return;
  const left = S.queue.length + S.batch.length;
  const label = { pending: "left to review", keep: "kept", discard: "discarded" }[S.status];
  const bytes = S.queue.reduce((a, b) => a + b.size, 0) + S.batch.reduce((a, b) => a + b.size, 0);
  $("#chat-sub").textContent = `${left.toLocaleString()} ${label} in this view (${fmtSize(bytes)}). ${c.kept} kept, ${c.discarded} discarded so far.`;
  resetDiscardRest();
  $("#discard-rest").hidden = !(S.status === "pending" && c.pending > 0);
}

/* "Discard the rest of this chat": first click asks, second click (within 5 s) does it. */
let discardRestTimer = null;
function resetDiscardRest() {
  clearTimeout(discardRestTimer);
  const b = $("#discard-rest");
  b.classList.remove("confirm");
  b.textContent = S.chatId === SMALL_CHATS ? "Discard the rest of the small chats" : "Discard the rest of this chat";
}
$("#discard-rest").onclick = async () => {
  const b = $("#discard-rest");
  const c = S.chats.find((x) => x.id === S.chatId); if (!c) return;
  if (!b.classList.contains("confirm")) {
    b.classList.add("confirm");
    b.textContent = `Discard ${c.pending.toLocaleString()} items (${fmtSize(c.pending_size)})? Click again`;
    discardRestTimer = setTimeout(resetDiscardRest, 5000);
    return;
  }
  resetDiscardRest();
  if (S.busy) return;
  S.busy = true;
  try {
    const r = await api(`/api/chats/${S.chatId}/discard-rest`, {});
    toast(`Discarded ${r.discarded.toLocaleString()} items. Press Z to undo.`);
    S.summary = r.summary;
    await refreshChats();
    await loadItems();
  } catch (e) {
    toast("Couldn't discard. Check that the app is still running.");
  } finally {
    S.busy = false;
  }
};
$("#discard-rest").addEventListener("mousedown", (e) => e.preventDefault());

$("#group-small").onchange = async (e) => {
  S.group = e.target.checked;
  try { localStorage.setItem("group", S.group ? "1" : "0"); } catch (err) {}
  const wasSmall = S.chatId === SMALL_CHATS;
  await refreshChats();
  // Stay in place if the current chat still exists in the list; otherwise move to the group or the top.
  if (S.chats.some((x) => x.id === S.chatId)) return renderChats();
  const next = !wasSmall && S.group ? SMALL_CHATS
    : ([...S.chats].filter((c) => c.pending > 0).sort((a, b) => b.pending_size - a.pending_size)[0] || S.chats[0])?.id;
  if (next !== undefined) openChat(next);
};

function layout() {
  const n = Math.max(S.batch.length, 1);
  const cols = n <= 4 ? n : n <= 8 ? 4 : n <= 12 ? 4 : 5;
  const rows = Math.ceil(n / cols);
  const g = $("#grid");
  g.style.setProperty("--cols", cols); g.style.setProperty("--rows", Math.max(rows, S.per <= 8 ? 2 : S.per <= 12 ? 3 : 4));
}

function nextBatch(fresh) {
  const review = S.status === "pending";
  S.batch = review ? S.queue.splice(0, S.per) : S.queue.splice(0, 400);
  S.marks = new Map(S.batch.map((it) => [it.id, review ? "discard" : it.decision]));
  S.focus = 0;
  render(fresh);
  preload();
}

function preload() {
  if (S.status !== "pending") return;
  for (const it of S.queue.slice(0, S.per)) if (it.kind === "image") new Image().src = MEDIA + it.id;
}

const X_SVG = `<svg class="marks x" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
  <path pathLength="1" d="M7 9 C 30 32, 62 64, 93 92"/><path pathLength="1" d="M92 8 C 66 36, 36 64, 8 93"/></svg>`;
// Grid videos play on their own (muted, looping) while on screen, and pause when scrolled away.
const videoObserver = new IntersectionObserver((entries) => {
  for (const e of entries) {
    const v = e.target;
    if (e.isIntersecting) {
      v.dataset.visible = "1";
      if (v.preload === "none") v.preload = "auto";
      if (S.viewer < 0) v.play().catch(() => {});
    } else {
      delete v.dataset.visible;
      v.pause();
    }
  }
}, { threshold: 0.25 });

const O_SVG = `<svg class="marks o" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
  <path pathLength="1" d="M52 2.5 C 84 2, 98.5 22, 98 50 C 97.5 80, 80 98, 49 97.5 C 18 97, 2 79, 2.5 49 C 3 21, 20 4, 60 5"/></svg>`;

function render(fresh) {
  const g = $("#grid"), empty = $("#empty");
  const review = S.status === "pending";
  $("#bar").style.visibility = review && S.batch.length ? "visible" : "hidden";
  $("#stage").classList.toggle("browse", !review);
  $("#hint").textContent = review
    ? "Click to keep. Double-click to view. Arrow keys and Space work too."
    : "Click a frame to change your decision. It's saved right away.";
  updateSub();
  if (!review && S.queue.length) toast(`Showing the first 400 of ${S.batch.length + S.queue.length}`);
  if (!S.batch.length) {
    g.hidden = true; empty.hidden = false;
    renderEmpty();
    return;
  }
  g.hidden = false; empty.hidden = true;
  layout();
  $$("video", g).forEach((v) => videoObserver.unobserve(v));
  g.innerHTML = "";
  S.batch.forEach((it, i) => {
    const f = document.createElement("div");
    f.className = "frame " + S.marks.get(it.id);
    f.tabIndex = -1;
    const src = MEDIA + it.id;
    const media = it.kind === "video"
      ? `<video src="${src}" muted playsinline loop preload="${review ? "auto" : "none"}"></video>`
      : `<img src="${src}" alt="" loading="${review ? "eager" : "lazy"}" decoding="async">`;
    f.innerHTML = `<div class="pic">${media}</div>${X_SVG}${O_SVG}
      ${S.chatId === SMALL_CHATS ? `<span class="from" title="${esc(it.chat_name)}">${esc(it.chat_name)}</span>` : ""}
      ${it.kind === "video" ? `<span class="vid">▶ ${fmtDur(it.duration)}</span>` : ""}
      ${it.chats > 1 ? `<span class="dup" title="The same file is in ${it.chats} chats. Your decision applies to all of them.">in ${it.chats} chats</span>` : ""}
      <button class="zoom" aria-label="View larger" tabindex="-1">⤢</button>
      <div class="meta"><span class="num">${i + 1}</span><span class="info">${fmtSize(it.size)} · ${fmtDate(it.date)}</span></div>`;
    f.onclick = (e) => {
      if (e.target.closest(".zoom")) return openViewer(i);
      S.focus = i; toggle(i);
    };
    f.ondblclick = () => openViewer(i);
    if (it.kind === "video") videoObserver.observe($("video", f));
    g.appendChild(f);
  });
  if (fresh !== false) {
    g.classList.add("entering");
    requestAnimationFrame(() => requestAnimationFrame(() => g.classList.remove("entering")));
  }
  paintFocus(); tally();
}

function renderEmpty() {
  const empty = $("#empty");
  if (S.status !== "pending") {
    empty.innerHTML = `<h2>Nothing here yet</h2><p>Nothing in this chat is marked ${S.status === "keep" ? "kept" : "discarded"} with these filters.</p>`;
    return;
  }
  const next = S.chats.filter((c) => c.id !== S.chatId && c.pending > 0).sort((a, b) => b.pending_size - a.pending_size)[0];
  const c = S.chats.find((x) => x.id === S.chatId);
  const filtered = S.kind !== "all";
  empty.innerHTML = `<h2>${filtered ? "No more " + (S.kind === "image" ? "photos" : "videos") + " to review here" : "This chat is done"}</h2>
    <p>${c ? `${esc(c.name)}: ${c.kept} kept, ${c.discarded} discarded.` : ""}
    ${next ? ` The next biggest chat is <b>${esc(next.name)}</b>, with ${fmtSize(next.pending_size)} to review.` : " Every chat is reviewed. Save your kept media next."}</p>
    <div class="empty-actions">${filtered ? `<button class="btn" id="show-all">Show everything in this chat</button>` : ""}
    ${next ? `<button class="btn primary" id="go-next">Open ${esc(next.name)}</button>` : `<button class="btn primary" id="go-export">Save kept media…</button>`}</div>`;
  const sa = $("#show-all"); if (sa) sa.onclick = () => setSeg("kind", "all");
  const gn = $("#go-next"); if (gn) gn.onclick = () => openChat(next.id);
  const ge = $("#go-export"); if (ge) ge.onclick = openExport;
}

function paintFocus() {
  $$(".frame").forEach((f, i) => f.classList.toggle("focus", i === S.focus && document.body.classList.contains("kbd")));
}

// Bottom-left: saved totals across all chats. The button: what this sheet will save.
function tally() {
  const s = S.summary;
  if (s) {
    $("#tally").innerHTML = `<span class="k">Kept ${s.kept.toLocaleString()}</span> <span class="sz">${s.kept_size ? fmtSize(s.kept_size) : ""}</span>
      <span class="d">Discarded ${s.discarded.toLocaleString()}</span> <span class="sz">${s.discarded_size ? fmtSize(s.discarded_size) : ""}</span>
      <span class="left">${s.pending.toLocaleString()} left</span>`;
  }
  let k = 0;
  for (const it of S.batch) if (S.marks.get(it.id) === "keep") k++;
  $("#commit").innerHTML = `Save: keep ${k}, discard ${S.batch.length - k} <kbd>↵</kbd>`;
}

async function setMark(i, val) {
  const it = S.batch[i]; if (!it) return;
  S.marks.set(it.id, val);
  const f = $$(".frame")[i];
  if (f) {
    f.classList.remove("keep", "discard", "drawn");
    void f.offsetWidth;
    f.classList.add(val, "drawn");
  }
  tally();
  if (S.status !== "pending") {   // review mode: save immediately
    const r = await api("/api/decide", { decisions: [{ id: it.id, decision: val }] });
    it.decision = val; S.summary = r.summary; renderMeter();
    refreshChats().then(updateSub);
  }
}
const toggle = (i) => setMark(i, S.marks.get(S.batch[i].id) === "keep" ? "discard" : "keep");

async function commit() {
  if (S.busy || S.status !== "pending" || !S.batch.length) return;
  // A sheet you haven't had time to see can't be saved: everything on it defaults to discard.
  if (performance.now() < S.readyAt) return;
  S.busy = true;
  const decisions = S.batch.map((it) => ({ id: it.id, decision: S.marks.get(it.id) }));
  const g = $("#grid");
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  g.classList.add("leaving");
  try {
    const [r] = await Promise.all([
      api("/api/decide", { decisions }),
      new Promise((res) => setTimeout(res, reduce ? 0 : 320)),
    ]);
    if (!r || !r.summary) throw new Error("not saved");
    S.summary = r.summary; renderMeter();
    if (!S.queue.length) await refreshChats();   // the "done" screen needs fresh counts
    nextBatch(true);
    S.readyAt = performance.now() + 400;
    if (S.batch.length) refreshChats().then(updateSub);
  } catch (e) {
    toast("Couldn't save this sheet. Check that the app is still running, then press Enter again.");
  } finally {
    g.classList.remove("leaving");
    S.busy = false;
  }
}

async function undo() {
  if (S.busy) return;
  const r = await api("/api/undo", {});
  if (!r.undone) return toast("Nothing to undo");
  toast(`Undid ${r.undone} decision${r.undone === 1 ? "" : "s"}`);
  await refreshChats();
  // If that chat is folded into "Small chats" right now, go to the group instead.
  const target = r.chat_id && !S.chats.some((x) => x.id === r.chat_id) && S.group ? SMALL_CHATS : r.chat_id;
  if (target && target !== S.chatId) return openChat(target);
  await loadItems();
}

function setAll(val) { S.batch.forEach((_, i) => setMark(i, val)); }

function setSeg(name, v) {
  S[name] = v;
  $$(`#${name}-seg button`).forEach((b) => b.classList.toggle("on", b.dataset.v === v));
  loadItems();
}
$$("#status-seg button").forEach((b) => (b.onclick = () => setSeg("status", b.dataset.v)));
$$("#kind-seg button").forEach((b) => (b.onclick = () => setSeg("kind", b.dataset.v)));
$("#sort").onchange = (e) => { S.sort = e.target.value; loadItems(); };
$("#per").onchange = (e) => {
  S.per = +e.target.value;
  try { localStorage.setItem("per", S.per); } catch (err) {}
  loadItems();
};
$("#commit").onclick = commit;
// Clicking a button shouldn't leave it focused, or the next Space/Enter would press it again.
$$("#bar button").forEach((b) => b.addEventListener("mousedown", (e) => e.preventDefault()));
$("#undo").onclick = undo;
$("#all-keep").onclick = () => setAll("keep");
$("#all-discard").onclick = () => setAll("discard");
$("#menu").onclick = () => $("#app").classList.toggle("menu");
$(".side").addEventListener("click", (e) => { if (e.target === $(".side")) $("#app").classList.remove("menu"); });

/* ================================================================ viewer */

function openViewer(i) {
  $$("#grid video").forEach((v) => v.pause());   // only the large video plays
  S.viewer = i; $("#viewer").hidden = false; paintViewer();
}
function closeViewer() {
  const v = $("#v-media video"); if (v) v.pause();
  S.viewer = -1; $("#viewer").hidden = true; $("#v-media").innerHTML = "";
  $$("#grid video").forEach((v) => { if (v.dataset.visible) v.play().catch(() => {}); });
}
function paintViewer() {
  const it = S.batch[S.viewer]; if (!it) return closeViewer();
  const m = $("#v-media"); const mark = S.marks.get(it.id);
  m.className = "v-media " + mark;
  m.innerHTML = it.kind === "video"
    ? `<video src="${MEDIA}${it.id}" controls autoplay playsinline></video>`
    : `<img src="${MEDIA}${it.id}" alt="">`;
  $("#v-meta").innerHTML = `<b>${esc(it.sender || "Unknown sender")}</b>${S.chatId === SMALL_CHATS ? ` in <b>${esc(it.chat_name)}</b>` : ""}, ${fmtDateTime(it.date)}<br>
    ${it.kind === "video" ? "Video, " + fmtDur(it.duration) : "Photo"}, ${fmtSize(it.size)}${it.chats > 1 ? `, in ${it.chats} chats` : ""}
    ${it.caption ? `<br>“${esc(it.caption)}”` : ""}<br>${S.viewer + 1} of ${S.batch.length}`;
  $("#v-keep").classList.toggle("on", mark === "keep");
  $("#v-discard").classList.toggle("on", mark === "discard");
}
function viewerMove(d) {
  const n = S.viewer + d;
  if (n >= 0 && n < S.batch.length) { S.viewer = n; S.focus = n; paintViewer(); paintFocus(); }
}
$(".v-close").onclick = closeViewer;
$(".v-prev").onclick = () => viewerMove(-1);
$(".v-next").onclick = () => viewerMove(1);
$("#v-keep").onclick = () => { setMark(S.viewer, "keep"); paintViewer(); };
$("#v-discard").onclick = () => { setMark(S.viewer, "discard"); paintViewer(); };
$("#viewer").addEventListener("click", (e) => { if (e.target.id === "viewer" || e.target.id === "v-media") closeViewer(); });

/* ================================================================ keyboard */

document.addEventListener("mousedown", () => { document.body.classList.remove("kbd"); paintFocus(); });
document.addEventListener("keydown", (e) => {
  if ($("#app").hidden || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.target.matches && e.target.matches("input, select, textarea")) return;
  if (!$("#export").hidden) { if (e.key === "Escape") closeExport(); return; }

  if (S.viewer >= 0) {
    const k = e.key.toLowerCase();
    if (k === "escape") closeViewer();
    else if (k === "arrowright") viewerMove(1);
    else if (k === "arrowleft") viewerMove(-1);
    else if (k === "k") { setMark(S.viewer, "keep"); paintViewer(); }
    else if (k === "x") { setMark(S.viewer, "discard"); paintViewer(); }
    else if (k === " " && S.batch[S.viewer].kind !== "video") { toggle(S.viewer); paintViewer(); }
    else return;
    e.preventDefault(); return;
  }

  const n = S.batch.length;
  const cols = +getComputedStyle($("#grid")).getPropertyValue("--cols") || 4;
  const move = (d) => { document.body.classList.add("kbd"); S.focus = Math.min(n - 1, Math.max(0, S.focus + d)); paintFocus(); };
  switch (e.key) {
    case "ArrowRight": move(1); break;
    case "ArrowLeft": move(-1); break;
    case "ArrowDown": move(cols); break;
    case "ArrowUp": move(-cols); break;
    case " ": document.body.classList.add("kbd"); if (n) toggle(S.focus); paintFocus(); break;
    case "Enter": commit(); break;
    case "v": case "V": if (n) openViewer(S.focus); break;
    case "z": case "Z": if (S.status === "pending") undo(); break;
    case "a": case "A": if (S.status === "pending") setAll("keep"); break;
    case "d": case "D": if (S.status === "pending") setAll("discard"); break;
    default:
      if (/^[1-9]$/.test(e.key) && +e.key <= n) { S.focus = +e.key - 1; toggle(S.focus); break; }
      return;
  }
  e.preventDefault();
});

/* ================================================================ export */

function openExport() {
  const s = S.summary || {};
  $("#export").hidden = false;
  $("#export-sum").innerHTML = `You're keeping <b>${(s.kept || 0).toLocaleString()} files (${fmtSize(s.kept_size)})</b>.` +
    (s.pending ? ` ${s.pending.toLocaleString()} files (${fmtSize(s.pending_size)}) aren't reviewed yet and won't be saved.` : "");
  $("#export-go").disabled = !s.kept;
}
function closeExport() { $("#export").hidden = true; }
$("#export-open").onclick = openExport;
$(".m-close").onclick = closeExport;
$("#export").addEventListener("click", (e) => { if (e.target.id === "export") closeExport(); });
$("#export-reveal").onclick = () => api("/api/open-export", {});
$("#export-go").onclick = async () => {
  $("#export-go").disabled = true;
  await api("/api/export", {});
  $("#export-progress").hidden = false;
  const tick = async () => {
    const s = await api("/api/export");
    const pct = s.total ? Math.round((s.done / s.total) * 100) : 0;
    $("#export-progress .bar span").style.width = pct + "%";
    $(".progress-msg", $("#export-progress")).textContent = `Saved ${s.done.toLocaleString()} of ${s.total.toLocaleString()}`;
    if (s.state === "running") return setTimeout(tick, 400);
    if (s.state === "error") { $(".progress-msg", $("#export-progress")).textContent = "Couldn't save: " + s.error; $("#export-go").disabled = false; return; }
    $(".progress-msg", $("#export-progress")).textContent = `Saved ${s.total.toLocaleString()} files to ${s.path}`;
    $("#export-done").hidden = false;
    $("#export-go").disabled = false;
  };
  tick();
};

/* ================================================================ boot */

(async () => {
  const s = await api("/api/state");
  if (s.import.state === "running") { await showSetup(); return pollImport(); }
  if (s.library) startApp(); else showSetup();
})();
