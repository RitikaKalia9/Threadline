// Plain JS, no build step. All text is inserted with textContent (no XSS).
const $ = (s) => document.querySelector(s);
const params = new URLSearchParams(location.search);
const state = {
  user: "", role: "user",   // filled from the server after login: identity and role are never chosen in the browser
  thread: params.get("thread") || localStorage.getItem("thread") || "general",
  nodes: new Map(),      // comment id -> {li, c, loaded}   (loaded = number of children rendered)
  rootAfter: 0, rootHasMore: false, es: null, bannerTimer: null, threadsTimer: null,
};

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function btn(label, fn, cls) { const b = el("button", label); if (cls) b.className = cls; b.onclick = fn; return b; }

// Icons are fixed strings defined here (never user text), so innerHTML is safe for them.
const ICONS = {
  up: '<path d="M8 13V3M3.5 7.5 8 3l4.5 4.5"/>', reply: '<path d="M6 3 2 7l4 4M2 7h8a4 4 0 0 1 4 4v2"/>',
  flag: '<path d="M3 14V2.5M3 3h8.5L10 6l1.5 3H3"/>', check: '<path d="M3 8.5 6.5 12 13 4.5"/>',
  x: '<path d="M4 4l8 8M12 4l-8 8"/>', down: '<path d="M4 6l4 4 4-4"/>',
};
function icon(name) {
  const i = document.createElement("span");
  i.style.display = "inline-flex";
  i.innerHTML = `<svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return i;
}
function ibtn(name, label, fn, cls) {
  const b = document.createElement("button"); b.className = cls || "";
  b.append(icon(name), el("span", label)); b.onclick = fn; return b;
}

// Avatar = coloured circle with the first letter. Colour comes from a hash of the name, so it is stable.
// Solid avatar colours that keep white text readable on both the dark and the light theme.
const AVATAR_COLORS = ["#6d5be0", "#0f9b78", "#c2410c", "#be185d", "#2563eb", "#7c3aed", "#b45309", "#0e7490"];
function avatar(name) {
  let h = 0; for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const a = el("span", (name[0] || "?").toUpperCase(), "avatar");
  a.style.background = AVATAR_COLORS[h % AVATAR_COLORS.length];
  return a;
}

function cookie(name) { const m = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)")); return m ? decodeURIComponent(m[1]) : ""; }
async function api(url, opts = {}) {
  // Session cookie proves who we are; the CSRF header proves the request came from this page.
  const r = await fetch(url, { credentials: "same-origin", ...opts, headers: { "Content-Type": "application/json", "X-CSRFToken": cookie("csrftoken") } });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && !url.startsWith("/api/auth/")) { showAuth("Your session ended. Please log in again."); }
  if (!r.ok) { const e = new Error(data.error || r.statusText); e.status = r.status; e.data = data; throw e; }
  return data;
}

function banner(msg, seconds) {
  const b = $("#banner"); clearInterval(state.bannerTimer);
  if (!msg) { b.style.display = "none"; return; }
  b.style.display = "block";
  let left = seconds || 0;
  const draw = () => { b.textContent = seconds ? msg.replace("{s}", left) : msg; };
  draw();
  if (seconds) state.bannerTimer = setInterval(() => { left--; if (left <= 0) banner(null); else draw(); }, 1000);
  else setTimeout(() => banner(null), 4000);
}
const fail = (e) => e.status === 429 ? banner("Slow down! Try again in {s}s.", e.data.retry_after) : banner(e.message);

// ---------- rendering ----------
function makeNode(c) {
  const li = el("li", undefined, "comment");
  const head = el("div", undefined, "head"), body = el("div", undefined, "body"), actions = el("div", undefined, "actions");
  const form = el("div"), replies = el("ul", undefined, "replies"), more = el("div", undefined, "more");
  li.append(head, body, actions, form, replies, more);
  li._parts = { head, body, actions, form, replies, more };
  state.nodes.set(c.id, { li, c, loaded: 0 });
  paint(c.id);
  return li;
}

function paint(id) {
  const n = state.nodes.get(id), c = n.c, p = n.li._parts;
  n.li.classList.toggle("removed", c.status === "removed");
  n.li.classList.toggle("pending", c.status === "pending_review");
  p.head.replaceChildren(avatar(c.author), el("strong", c.author), el("span", new Date(c.created_at).toLocaleTimeString()));
  if (c.status === "pending_review") p.head.append(el("span", "under review", "badge review"));
  if (c.status === "removed") p.head.append(el("span", c.removed_by ? `removed by ${c.removed_by} (moderators only: original text shown)` : "removed", "badge deleted"));
  p.body.textContent = c.body;
  p.actions.replaceChildren();
  if (c.status !== "removed") {
    const v = ibtn("up", String(c.score), () => vote(id), "act vote" + (c.voted ? " voted" : ""));
    v.title = c.status === "visible" ? "Upvote" : "Can't upvote until approved";
    v.disabled = c.status !== "visible";
    p.actions.append(v, ibtn("reply", "Reply", () => toggleReplyForm(id), "act"), ibtn("flag", "Report", () => report(id), "act"));
    if (c.author === state.user) p.actions.append(ibtn("x", "Delete", () => removeComment(id, true), "act danger-act"));
    else if (state.role === "moderator") p.actions.append(ibtn("x", "Remove", () => removeComment(id, false), "act danger-act"));
  }
  const remaining = c.reply_count - n.loaded;
  p.more.replaceChildren();
  if (remaining > 0) {
    p.more.append(ibtn("down", n.loaded ? `Load ${remaining} more` : `Show ${remaining} ${remaining === 1 ? "reply" : "replies"}`,
      () => loadReplies(id), "act"));
  }
}

async function removeComment(id, own) {
  const msg = own
    ? "Delete your comment? Other users will no longer see it, and replies to it stay.\n\nA copy is kept for moderation and legal purposes. To ask for permanent deletion, email the site owner."
    : "Remove this comment? It is hidden from users and replies stay. The text is kept for moderators as evidence.";
  if (!confirm(msg)) return;
  try {
    await api(`/api/comments/${id}/remove/`, { method: "POST" });
    const d = await api(`/api/comments/${id}/`);          // repaint right away; other viewers get it via the live stream
    const n = state.nodes.get(id); if (n) { n.c = { ...d.comment }; paint(id); }
  } catch (e) { fail(e); }
}

async function vote(id) {
  try { const d = await api(`/api/comments/${id}/vote/`, { method: "POST" }); state.nodes.get(id).c = d.comment; paint(id); }
  catch (e) { fail(e); }
}

function toggleReplyForm(id) {
  const form = state.nodes.get(id).li._parts.form;
  if (form.children.length) { form.replaceChildren(); return; }
  const box = el("div", undefined, "reply-form");
  const ta = el("textarea"); ta.rows = 2; ta.placeholder = `Reply to ${state.nodes.get(id).c.author}…`; ta.maxLength = 2000;
  box.append(ta, btn("Send reply", async () => {
    try { const d = await send(ta.value, id); ta.value = ""; form.replaceChildren(); addComment(d.comment, true); } catch (e) { fail(e); }
  }, "btn primary small"));
  form.append(box);
  ta.focus();
}

function send(body, parentId) {
  return api("/api/comments/", { method: "POST", body: JSON.stringify({ body, thread: state.thread, parent_id: parentId }) });
}

async function report(id) {
  const reason = prompt("Why are you reporting this comment? (optional)");
  if (reason === null) return;
  try { await api(`/api/comments/${id}/report/`, { method: "POST", body: JSON.stringify({ reason }) }); banner("Thanks, a moderator will take a look."); }
  catch (e) { fail(e); }
}

// Insert a comment into the tree, skipping ones we already have (SSE echo of our own post).
function addComment(c, own) {
  if (state.nodes.has(c.id)) return;
  if (c.parent_id === null) {
    if (own || !state.rootHasMore) { const li = makeNode(c); $("#roots").append(li); if (!own) flash(li); }
    updateEmpty();
    return;
  }
  const p = state.nodes.get(c.parent_id);
  if (!p) return;                       // parent not on screen; user will see it when they load replies
  const allLoaded = p.loaded === p.c.reply_count;
  p.c.reply_count += 1;
  if (allLoaded || own) { const li = makeNode(c); p.li._parts.replies.append(li); p.loaded += 1; if (!own) flash(li); }
  paint(p.c.id);
}
// The one animation in the app: a comment that arrives live from someone else is briefly highlighted.
function flash(li) { li.classList.add("flash"); li.addEventListener("animationend", () => li.classList.remove("flash"), { once: true }); }
function updateEmpty() { $("#roots-empty").style.display = state.nodes.size ? "none" : ""; }

async function loadRoots(reset) {
  if (reset) { state.nodes.clear(); state.rootAfter = 0; $("#roots").replaceChildren(); }
  const d = await api(`/api/comments/?thread=${encodeURIComponent(state.thread)}&after=${state.rootAfter}&limit=20`);
  d.comments.forEach((c) => { if (!state.nodes.has(c.id)) $("#roots").append(makeNode(c)); });
  state.rootAfter = d.next_after; state.rootHasMore = d.has_more;
  const m = $("#roots-more"); m.replaceChildren();
  if (d.has_more) m.append(btn("Load more comments", () => loadRoots(false), "btn"));
  updateEmpty();
  return d.latest_event_id;
}

async function loadReplies(id) {
  const n = state.nodes.get(id);
  const after = n.after || 0;
  const d = await api(`/api/comments/?thread=${encodeURIComponent(state.thread)}&parent=${id}&after=${after}&limit=5`);
  d.comments.forEach((c) => {
    if (state.nodes.has(c.id)) return;
    n.li._parts.replies.append(makeNode(c)); n.loaded += 1;
  });
  n.after = d.next_after;
  paint(id);
}

// ---------- sidebars ----------
function renderThreadHead(count) {
  const t = $("#thread-title"); t.replaceChildren(el("span", "#", "hash"), document.createTextNode(state.thread));
  if (count !== undefined) $("#thread-meta").textContent = `${count} ${count === 1 ? "comment" : "comments"}`;
}
async function loadThreads() {
  try {
    const { threads } = await api("/api/threads/");
    if (!threads.find((t) => t.name === state.thread)) threads.push({ name: state.thread, count: 0 });
    const ul = $("#thread-list"); ul.replaceChildren();
    threads.forEach((t) => {
      const b = el("button", undefined, "thread" + (t.name === state.thread ? " active" : ""));
      b.append(el("span", "#", "hash"), el("span", t.name, "name"), el("span", String(t.count), "count"));
      b.onclick = () => setThread(t.name);
      const li = el("li"); li.append(b); ul.append(li);
    });
    renderThreadHead(threads.find((t) => t.name === state.thread).count);
  } catch (e) { /* sidebar is cosmetic */ }
}
function refreshThreadsSoon() { clearTimeout(state.threadsTimer); state.threadsTimer = setTimeout(loadThreads, 500); }

function renderPresence(users) {
  $("#live-text").textContent = "Live";
  $("#online-count").textContent = `${users.length} ${users.length === 1 ? "person" : "people"} here now`;
  const box = $("#online-list"); box.replaceChildren();
  users.forEach((u) => {
    const row = el("div", undefined, "person");
    row.append(avatar(u), el("span", u), ...(u === state.user ? [el("span", "you", "you")] : []));
    box.append(row);
  });
  const stack = $("#head-avatars"); stack.replaceChildren();
  users.slice(0, 5).forEach((u) => stack.append(avatar(u)));
  if (users.length > 5) stack.append(el("span", `+${users.length - 5}`, "avatar more"));
}

// ---------- live updates ----------
function connectStream(lastId) {
  if (state.es) state.es.close();
  // First connection starts from the event id we saw when loading; after that the browser
  // reconnects on its own and sends Last-Event-ID, so the server replays whatever we missed.
  const es = new EventSource(`/stream/?thread=${encodeURIComponent(state.thread)}&last_id=${lastId}`);
  state.es = es;
  es.onopen = () => { $("#live").classList.add("on"); $("#live-text").textContent = "Live"; };
  es.onerror = () => { $("#live-text").textContent = "Reconnecting…"; $("#live").classList.remove("on"); };
  es.addEventListener("presence", (e) => renderPresence(JSON.parse(e.data).users));
  es.addEventListener("comment_added", (e) => { refreshComment(JSON.parse(e.data).comment_id, true); refreshThreadsSoon(); });
  es.addEventListener("comment_updated", (e) => refreshComment(JSON.parse(e.data).comment_id, false));
  es.addEventListener("reported", () => { if (state.role === "moderator") loadQueue(); });
}

async function refreshComment(id, isNew) {
  try {
    const { comment } = await api(`/api/comments/${id}/`);   // fetched with MY role and name, so masking and "voted" are correct
    if (isNew) { addComment(comment, false); return; }
    const n = state.nodes.get(id);
    if (n) { n.c = { ...comment }; paint(id); }
  } catch (e) { /* comment may not be visible to us; ignore */ }
}

// ---------- moderation ----------
async function loadQueue() {
  const box = $("#queue");
  try {
    const { reports } = await api("/api/moderation/queue/");
    $("#tab-mod").textContent = reports.length ? `Moderation (${reports.length})` : "Moderation";
    const ai = reports.filter((r) => r.source !== "user").length;
    const stats = $("#stats"); stats.replaceChildren();
    [["Open reports", reports.length], ["Auto-flagged", ai], ["Reported by users", reports.length - ai]].forEach(([label, n]) => {
      const t = el("div", undefined, "stat"); t.append(el("b", String(n)), el("span", label)); stats.append(t);
    });
    box.replaceChildren();
    if (!reports.length) box.append(Object.assign(el("div", undefined, "empty"), {}));
    if (!reports.length) { const e = box.lastChild; e.append(el("strong", "All clear"), document.createTextNode("Nothing needs review right now. New flags and reports appear here instantly.")); }
    reports.forEach((r) => {
      const card = el("div", undefined, "report" + (r.source !== "user" ? "" : " from-user"));
      const head = el("div", undefined, "head");
      head.append(el("span", {ai: "AI flag", filter: "Keyword filter"}[r.source] || "User report", "badge " + (r.source === "user" ? "user" : "ai")),
        avatar(r.comment.author), el("strong", r.comment.author), el("span", `in #${r.comment.thread}`));
      if (r.source === "user") head.append(el("span", `reported by ${r.reporter}`));
      card.append(head, el("div", r.comment.body, "quote"));
      if (r.source !== "user") {
        const pct = Math.round(r.confidence * 100), m = el("div", undefined, "meter"), bar = el("div", undefined, "bar"), fill = el("i");
        fill.style.width = pct + "%"; bar.append(fill);
        m.append(bar, el("span", `${r.category}, ${pct}% confident`));
        card.append(m);
      }
      if (r.reason) card.append(el("div", "Reason: " + r.reason, "muted"));
      const acts = el("div", undefined, "report-actions");
      acts.append(ibtn("check", "Approve", () => resolve(r.id, "approve"), "btn ok"), ibtn("x", "Remove", () => resolve(r.id, "remove"), "btn danger"));
      card.append(acts);
      box.append(card);
    });
  } catch (e) { box.textContent = e.message; }
}
async function resolve(id, action) {
  try { await api(`/api/moderation/reports/${id}/resolve/`, { method: "POST", body: JSON.stringify({ action }) }); loadQueue(); }
  catch (e) { fail(e); }
}

// ---------- screens & controls ----------
function showTab(name) {
  $("#view-thread").style.display = name === "thread" ? "" : "none";
  $("#view-mod").style.display = name === "mod" ? "" : "none";
  $("#tab-thread").classList.toggle("active", name === "thread");
  $("#tab-mod").classList.toggle("active", name === "mod");
  if (name === "mod") loadQueue();
}
function applyRole() {
  $("#tab-mod").style.display = state.role === "moderator" ? "" : "none";
  $("#me-role").style.display = state.role === "moderator" ? "" : "none";
  if (state.role !== "moderator") showTab("thread");
}
function renderMe() {
  [$("#me-avatar"), $("#composer-avatar")].forEach((slot) => slot.replaceChildren(avatar(state.user)));
  $("#me-name").textContent = state.user;
}

// ---------- accounts ----------
let authMode = "login";
function setAuthMode(mode) {
  authMode = mode;
  $("#auth-tab-login").classList.toggle("active", mode === "login");
  $("#auth-tab-signup").classList.toggle("active", mode === "signup");
  $("#auth-submit").textContent = mode === "login" ? "Log in" : "Create account";
  $("#auth-sub").textContent = mode === "login" ? "Log in to join the conversation." : "Pick a username and password.";
  $("#auth-pass").autocomplete = mode === "login" ? "current-password" : "new-password";
  $("#auth-hint").textContent = mode === "signup" ? "Username: 3-20 letters, numbers or _. It can't be changed later. Password: at least 8 characters." : "";
  $("#auth-error").textContent = "";
}
function showAuth(msg) {
  if (state.es) { state.es.close(); state.es = null; }
  state.user = ""; state.role = "user"; state.nodes.clear();
  ["#app", "#me", "#logout", "#admin-link"].forEach((s) => ($(s).style.display = "none"));
  $("#auth").style.display = "";
  setAuthMode(authMode);
  if (msg) $("#auth-error").textContent = msg;
  $("#auth-user").focus();
}
function enterApp(user) {
  state.user = user.username; state.role = user.is_moderator ? "moderator" : "user";
  $("#auth").style.display = "none"; $("#app").style.display = "";
  $("#me").style.display = ""; $("#logout").style.display = "";
  $("#admin-link").style.display = user.is_admin ? "" : "none";
  $("#auth-pass").value = "";
  renderMe(); applyRole(); start();
}
$("#auth-tab-login").onclick = () => setAuthMode("login");
$("#auth-tab-signup").onclick = () => setAuthMode("signup");
$("#auth-form").onsubmit = async (e) => {
  e.preventDefault();
  $("#auth-error").textContent = "";
  try {
    const d = await api(`/api/auth/${authMode === "login" ? "login" : "signup"}/`, {
      method: "POST", body: JSON.stringify({ username: $("#auth-user").value, password: $("#auth-pass").value }) });
    enterApp(d.user);
  } catch (err) { $("#auth-error").textContent = err.message; }
};
$("#logout").onclick = async () => { try { await api("/api/auth/logout/", { method: "POST" }); } catch (e) {} showAuth(); };
async function boot() {
  try { const d = await api("/api/auth/me/"); enterApp(d.user); } catch (e) { showAuth(); }
}

async function start() {
  renderThreadHead();
  const lastId = await loadRoots(true);
  connectStream(lastId);
  loadThreads();
  if (state.role === "moderator") loadQueue();   // keeps the "Moderation (n)" badge fresh
}
function setThread(name) {
  state.thread = (name || "").trim().slice(0, 50) || "general";
  localStorage.setItem("thread", state.thread);
  showTab("thread");
  start();
}

$("#go-thread").onclick = () => { const v = $("#new-thread").value; $("#new-thread").value = ""; if (v.trim()) setThread(v); };
$("#new-thread").onkeydown = (e) => { if (e.key === "Enter") $("#go-thread").click(); };
$("#tab-thread").onclick = () => showTab("thread");
$("#tab-mod").onclick = () => showTab("mod");
$("#refresh-queue").onclick = loadQueue;
$("#new-body").oninput = (e) => { $("#char-count").textContent = `${e.target.value.length}/2000`; };
$("#post-root").onclick = async () => {
  try {
    const d = await send($("#new-body").value, null);
    $("#new-body").value = ""; $("#char-count").textContent = "0/2000"; addComment(d.comment, true);
  } catch (e) { fail(e); }
};
$("#theme-toggle").onclick = () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("theme", next); } catch (e) { /* private mode: theme just won't persist */ }
};
boot();
