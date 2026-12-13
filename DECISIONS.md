# Decisions

The brief leaves real decisions open. Here is each call I made, what I rejected, and what it costs. All numbers live
in [`config/settings.py`](config/settings.py).

## At a glance

| # | Question | My call | Main trade-off |
|---|---|---|---|
| [1](#1-a-removed-comment-that-has-replies) | A comment with replies is removed | Keep a `[deleted]` placeholder, keep the replies, **keep the text hidden in the database** | Replies can read oddly; retained text has privacy implications |
| [2](#2-rate-limiting) | Posting too fast | Sliding window, 5/min per account and 15/min per IP; HTTP 429 with a countdown | Counted in the database; per-IP limits need the real client IP behind a proxy |
| [3](#3-live-updates) | How live updates work, and reconnects | Server-Sent Events over an append-only `Event` table, with `Last-Event-ID` replay | The stream polls the database once a second |
| [4](#4-the-ai-check) | When to flag, hide, and what if the check fails | Flag at confidence ≥ 0.7, **hide until a moderator acts**, fail open with a keyword safety net | A false positive delays a good comment; an outage can briefly show spam |
| [5](#5-accounts-roles-and-the-viewing-as-switch) | The "viewing as" switch | Real accounts and server-side roles instead | More to build than the brief asked; no email verification |
| [6](#6-admin-control) | Who controls the board | Django admin plus in-app moderation | Admins see retained data, so access must be limited |

---

## 1. A removed comment that has replies

```mermaid
flowchart LR
    subgraph BEFORE["Before"]
        direction TB
        A1["A: bad comment"] --> B1["B: reply"]
        A1 --> C1["C: reply"]
        B1 --> D1["D: reply to B"]
    end
    subgraph AFTER["After A is removed"]
        direction TB
        A2["[deleted]<br/>users see a placeholder"] --> B2["B: reply"]
        A2 --> C2["C: reply"]
        B2 --> D2["D: reply to B"]
    end
    BEFORE ==> AFTER
    style A2 fill:#fde6e1,stroke:#a12f1c,color:#a12f1c
```

**Chose:** the removed comment becomes a `[deleted]` placeholder and its replies stay visible and in place.
**Alternatives:** (a) delete the replies too, (b) leave replies orphaned with no parent.
**Why:** (a) punishes innocent people for one person's comment, and one bad top comment would wipe a whole conversation.
(b) leaves replies hanging, so the tree structure breaks. The placeholder keeps the thread's shape intact.
**Trade-off I accepted:** replies may read oddly without the original, and the placeholder shows that something was
removed. I think that is more honest than hiding it.

### Soft delete (I changed this after my first version)

At first I wiped the text from the database on removal. I changed it because a user could post something illegal (a scam
link, a threat), delete it, and destroy the evidence. Now removal by the author, a moderator or an admin only sets
`status = removed` and records who did it and when. **The text stays in the database.**

```mermaid
flowchart TD
    D["Comment removed<br/>(author, moderator or admin)"] --> DB[("Database row keeps:<br/>text · author · IP · removed_by · removed_at")]
    DB --> API{"Who is asking?"}
    API -- "regular user" --> U["sees [deleted]<br/>(text never sent)"]
    API -- "moderator" --> M["sees the original text<br/>+ 'removed by …'"]
    API -- "admin panel" --> A["sees everything,<br/>including the IP address"]
    DB -. "live stream" .-> S["carries only the comment id,<br/>never the text"]
```

- Every response goes through one `serialize()` function that masks the text, and the stream carries ids only, so
  removed text cannot leak through the API or live events.
- Rows are never hard-deleted, which is also why the `CASCADE` on `parent` can never fire.

**Cost and risk:** keeping text people asked to delete has privacy implications. I reduce it by telling users (the delete
dialog says so), limiting access to moderators and admins, and offering a manual "request permanent deletion" route
(section 5). A retention limit (purge after N days unless tied to a report) is **not built yet**. I'm not a lawyer; real
obligations depend on the country.

---

## 2. Rate limiting

```mermaid
flowchart TD
    P["POST a comment"] --> Q1{"Account posted 5+ times<br/>in the last 60 s?"}
    Q1 -- yes --> R["429 Too Many Requests<br/>Retry-After = seconds until the oldest one leaves the window"]
    Q1 -- no --> Q2{"This IP posted 15+ times<br/>in the last 60 s?"}
    Q2 -- yes --> R
    Q2 -- no --> S["Save the comment"]
    R --> UI["UI shows 'Slow down, try again in Ns'<br/>with a live countdown (nothing saved)"]
```

**Algorithm:** a sliding window computed from the comments table: **5 per 60 s per account**, **15 per 60 s per IP**.

**Why sliding and not a fixed window:** a fixed window lets someone post 5 at 0:59 and 5 more at 1:00.

| | Fixed window | Sliding window (mine) |
|---|---|---|
| 5 posts at 0:59, 5 more at 1:00 | allowed (10 in 2 seconds) | the second batch is blocked |
| "try again in…" | rough | exact: when the oldest blocking post leaves the window |

**Why two keys:** the account limit stops one person flooding; the IP limit stops someone who makes several accounts. It is
looser because many people share one IP (office, campus), and I didn't want to block them together.
**What happens to them:** a rejected request with `429`, a `Retry-After` header and `retry_after` in the body; the UI shows a
countdown and the comment is not saved.
**Why not a ban:** a short, self-clearing delay stops bursts and costs normal users almost nothing; a ban would punish shared
IPs and honest mistakes. Persistent abusers can be banned by an admin (section 6).
**Also limited:** sign-ups (5 per IP per hour) and logins (8 failures per IP and username, then a 15 minute lockout).
**Limits:** it is counted in the database, so it's correct but adds queries (indexed on user/IP and time). The sign-up and login
counters use Django's cache (per process); with several processes I'd use Redis. Behind a proxy, `REMOTE_ADDR` is the
proxy's address, so the real client IP header would have to be configured.

---

## 3. Live updates

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (EventSource)
    participant S as /stream/
    participant E as Event table
    participant A as JSON API

    B->>A: load thread
    A-->>B: comments + latest_event_id = 120
    B->>S: connect (last_id=120)
    loop every second
        S->>E: events with id > last sent
        E-->>S: new events (ids only)
        S-->>B: id: 121 · comment_added · {comment_id}
        B->>A: GET that comment with my own session
        A-->>B: text masked for my role
    end
    Note over B,S: Wi-Fi drops for 30 seconds. Events 122-130 happen meanwhile.
    B->>S: browser reconnects automatically<br/>Last-Event-ID: 121
    S->>E: events with id > 121
    E-->>S: 122 … 130
    S-->>B: replays 122 … 130 in order, nothing lost
    Note over S,B: the server closes every stream after 120 s,<br/>so reconnect and replay happen all the time
```

**Mechanism:** Server-Sent Events (`/stream/?thread=X`). Traffic is one-way (server to browser), SSE works over plain HTTP,
and browsers reconnect on their own. WebSockets would add ASGI and Redis for no gain here.
**How:** every change (comment added, updated by the AI, a moderator or the author, report filed) writes a row to the `Event`
table. Its auto-increment id is the ordering. The stream sends events newer than the last id it sent. Events contain only
`comment_id`; the browser then fetches that comment with *its own* session, so moderators see real text and regular users
see masked text from the same event.
**Disconnected for 30 seconds:** `EventSource` reconnects and sends `Last-Event-ID`; the server replays everything after
it. Nothing is lost or duplicated (the client also skips ids it already shows).
**First-load race:** the comments API returns `latest_event_id` and the stream starts from it, so events between "page
loaded" and "stream opened" are not missed.
**Not handled:** the event table is never pruned (a client gone longer than the retention would have to reload the thread),
and the stream polls the database every second: simple and correct, slightly wasteful. At scale: Redis pub/sub or Postgres
`LISTEN/NOTIFY`.

---

## 4. The AI check

```mermaid
flowchart TD
    N["Comment saved and shown"] --> BG["Check runs in a background thread<br/>(posting is never slowed down)"]
    BG --> P{"Groq key set?"}
    P -- yes --> G["Ask Groq (8 s timeout, 3 attempts, 1 s then 2 s backoff)<br/>JSON: category, confidence, reason"]
    P -- no --> K["Keyword filter"]
    G -- "ok" --> T
    G -- "fails or returns junk" --> ERR["print the error to the server log"] --> K
    K --> T{"not 'ok' and<br/>confidence ≥ 0.7?"}
    T -- yes --> H["HIDE until a moderator acts<br/>status = pending_review<br/>Report goes into the queue"]
    T -- no --> OK["stays visible"]
    K -. "AI down and nothing found" .-> UN["fail open: stays visible,<br/>ai_status = unchecked<br/>retried at server start<br/>and with recheck_unchecked"]
    H --> MOD{"Moderator"}
    MOD -- Approve --> VIS["visible again, not re-flagged"]
    MOD -- Remove --> REM["removed (decision 1)"]
```

**Provider:** Groq (OpenAI-compatible API, model set by `GROQ_MODEL`, default `openai/gpt-oss-20b`) via plain `urllib`. The
prompt asks for `{category: ok|spam|abuse, confidence: 0-1, reason}` as JSON at temperature 0. The comment is wrapped in
`<comment>` tags and the model is told it is untrusted data (a hedge against prompt injection). The category is validated;
anything unexpected counts as a failed check.

**What it must say before a comment is flagged:** category is not `ok` **and** confidence ≥ **0.7** (`AI_FLAG_THRESHOLD`). Too
low floods moderators with false positives and silences normal people; too high lets spam through. 0.7 is a starting
point I'd tune with real data.

**Flagged comment: hidden or visible?** **Hidden until a moderator acts.** Regular users see
`[hidden: awaiting moderator review]`; moderators see the text. Abuse and spam are costly to show even briefly, whereas a
wrongly hidden comment is cheap to restore with one Approve click. Cost: a false positive delays a legitimate comment.
User reports do **not** hide a comment (anyone could mass-report to silence someone); they just enter the queue.

**Slow or failing check:** the check runs *after* the comment is saved, so posting is never slowed. If the AI is down, a
**keyword filter** still runs as a safety net, so obvious abuse is hidden anyway (labelled "Keyword filter", never "AI
flag"). If that finds nothing, **the comment stays visible** (fail open) and is marked `unchecked`;
it is retried automatically a few seconds after the server next starts, and on demand with
`python manage.py recheck_unchecked`. Each check tries up to 3 times with a growing wait (1 s, then 2 s), and at most 3
checks talk to Groq at once so a burst of comments can't exhaust the free rate limit. Comments still `pending` after a
restart are picked up by the same startup re-check. I chose fail open because an AI outage shouldn't stop all discussion;
the risk is spam being briefly visible. A stricter product could hold new comments instead.
The error is printed to the server log (a retired model name once failed silently, which is why).

**Known weakness:** a small model can miss misspelled or disguised abuse, and the free tier is rate limited.

---

## 5. Accounts, roles and the "viewing as" switch

The brief says a role switch is enough and that auth is not being tested. I built real accounts anyway: with only a switch,
anyone could act as a moderator or impersonate anyone, because the server can't trust a header the browser sends.

```mermaid
flowchart LR
    subgraph Brief["Role switch (as in the brief)"]
        direction TB
        h["browser sends<br/>X-Role: moderator"] --> t["server trusts it"] --> bad["anyone can be a moderator"]
    end
    subgraph Mine["Accounts (what I built)"]
        direction TB
        s["session cookie"] --> chk["server looks up the account<br/>and its flags / groups"] --> good["role cannot be faked"]
    end
    Brief -. "replaced by" .-> Mine
```

**Chose:** Django's built-in auth with session cookies. Comments, votes and rate limits attach to the `User`; the username is
immutable, so one person is one identity on every device. Roles are computed on the server on every request (superuser, staff,
or member of the `Moderators` group) and managed in the admin panel.
**Why cookies, not JWT:** it is a same-origin app, so an HttpOnly session cookie plus CSRF is simpler and safer than a token in
JavaScript.
**CSRF:** `CsrfViewMiddleware` is on for every write. The CSRF cookie is readable by JS on purpose and echoed in
`X-CSRFToken`; a failure returns JSON 403.
**Everything needs login,** including reading and the stream, so a public URL doesn't expose the board.
**Quick review without sign-up:** `python manage.py seed_demo` (development only) creates `demo_user` and `demo_mod`.
**Deletion requests:** users can delete their own comments (soft delete, decision 1). To have text erased from the database,
they email the site owner; an admin reviews it and, if it isn't tied to a report or abuse case, erases it in the admin panel.
It is manual by design: automatic erasure would defeat the evidence rule.
**Trade-offs:** no email, so no password reset by email (admins reset passwords) and no email verification, so sign-up bots are
slowed (per-IP limit) but not stopped; a real launch needs a CAPTCHA or an email step. Comments keep a copy of the username in
`author`, so history survives account deletion (`user` becomes NULL).

## 6. Admin control

The Django admin (`/admin/`) is the control room: make or remove moderators, **ban and unban** (`is_active = False`; the user
is logged out on their next request), reset passwords, approve or remove comments, resolve reports, and read removed comments
with author and IP. Moderators get the same approve and remove actions inside the app.

---

## Other decisions

- **Data model:** an adjacency list (`parent` FK). Simple writes, any depth, and I only ever load one level at a time, so I
  don't need path or closure tables. A huge subtree operation is where it would hurt.
- **Pagination:** keyset (`id > after`), not `OFFSET`, so new comments arriving mid-browse can't cause skipped or repeated rows.
  A composite index (thread, parent, id) serves exactly this query. Roots load 20 at a time, replies 5, oldest first.
- **Live insert rule:** a new reply is appended live only if the viewer has already loaded all of that parent's replies;
  otherwise the parent's "Load N replies" count just goes up, so the cursor stays consistent.
- **XSS:** all user text is inserted with `textContent`, never `innerHTML`.
- **Stack:** Django + vanilla JS instead of React; see the [README](README.md#assumptions-and-honest-limits).
- **Upvotes (extra, not in the brief):** a `Vote` table with a unique (comment, user) constraint; clicking toggles. Only visible
  comments can be upvoted and you can't upvote your own. Scores are shown but **comments are not re-sorted by score**: keyset
  pagination relies on a stable `id` order, and a changing score would make comments skip or repeat. Votes aren't rate limited;
  they only change a number.
- **Online indicator (extra):** each open stream "touches" a (thread, username) entry every second, and a name counts as online
  if touched in the last 6 seconds, so a closed tab expires on its own. It lives in process memory, so it assumes one server
  process; with several I'd use Redis.
- **Avatars and sidebars (extra):** a coloured circle from a hash of the name; a thread list with counts; a "new thread" box.

### Try it
- Moderator demo: username `nidhi`, password `niddhi@abcd`
- Regular user: sign up on the site with any username
