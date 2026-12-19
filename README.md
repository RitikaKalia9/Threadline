<p align="center">
  <img src="docs/banner.svg" alt="Threadline: nested discussion threads, live updates and AI-assisted moderation" width="100%">
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="Django" src="https://img.shields.io/badge/Django-4.2%2B-0C4B33?logo=django&logoColor=white">
  <img alt="Live updates" src="https://img.shields.io/badge/live%20updates-SSE-8b7bff">
  <img alt="AI check" src="https://img.shields.io/badge/AI%20check-Groq-f55036">
  <a href="https://github.com/RitikaKalia9/Threadline/actions/workflows/tests.yml"><img alt="tests" src="https://github.com/RitikaKalia9/Threadline/actions/workflows/tests.yml/badge.svg"></a>
</p>

**Live demo:** <https://threadline-ynzl.onrender.com>
*(Free hosting: the first load after it has been idle can take about a minute.)*

**Tech stack:** Python · Django · PostgreSQL (Neon) · Vanilla JS · Server-Sent Events · Groq LLM API · Gunicorn · WhiteNoise · Render

**Threadline** is a small discussion board: people post and reply at any depth, a moderator reviews flagged and
reported comments, and everything shows up live for other viewers without a refresh. A Groq-hosted LLM checks every
new comment for spam and abuse.

<p align="center">
  <img src="docs/demo.gif" alt="Demo: a comment and reply appear live, abuse is flagged and queued, a moderator removes it, a user deletes their own comment" width="100%">
  <br><sub>Recorded from the running app: two browsers, two accounts, no refreshes.</sub>
</p>

## Contents
[Quick start](#quick-start) · [How it works](#how-it-works) · [Features](#features) · [Roles and admin](#roles-and-admin) · [AI check](#ai-check-with-groq) · [Deleting and evidence](#deleting-and-evidence) · [Configuration](#configuration) · [Tests](#tests) · [Project layout](#project-layout) · [Assumptions and limits](#assumptions-and-honest-limits) · [Deploying](#deploying)

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # Windows: copy .env.example .env
python manage.py migrate
python manage.py seed_demo                             # demo accounts (development only)
python manage.py runserver
```

Open <http://127.0.0.1:8000> and log in:

| Account | Password | Role |
|---|---|---|
| `demo_user` | `demo-pass-123` | regular user |
| `demo_mod` | `demo-pass-123` | moderator |

**On the live site** (<https://threadline-ynzl.onrender.com>) there are no preset demo accounts, so:

- Moderator demo: username `nidhi`, password `niddhi@abcd`
- Regular user: sign up with any username

Open a second browser (or a private window) with the other account to watch live updates. This replaces the brief's
"viewing as" switch: roles come from the server, see [DECISIONS.md](DECISIONS.md#5-accounts-roles-and-the-viewing-as-switch).

Make your own admin with `python manage.py createsuperuser`, then use <http://127.0.0.1:8000/admin/>.

<details>
<summary><b>Try it: a 3-minute tour</b></summary>

1. Post in one window; it appears in the other without a refresh. Reply to a reply, as deep as you like.
2. Post `you are a stupid idiot`. It is flagged, hidden from regular users (`[hidden: awaiting moderator review]`)
   and lands in the moderator's **Moderation** tab. **Approve** or **Remove** it.
3. Click **Report** on any comment to add a user report to the same queue.
4. Click **Delete** on your own comment. Everyone else sees `[deleted]` and the replies stay. The moderator still
   sees the original text, and `/admin/` > Comments shows the text, author and IP.
5. Post 6 comments in a minute to hit the rate limit and see the countdown.
6. Upvote someone else's comment (you can't upvote your own).
</details>

---

## How it works

```mermaid
flowchart LR
    UI["Browser<br/>thread + moderation views"] -- "fetch + CSRF token" --> API["JSON API<br/>sessions + CSRF"]
    API <--> DB[("Database<br/>Comment · Report · Event<br/>Vote · User")]
    API -- "after saving a comment" --> AI["AI check<br/>(background thread)"]
    AI -- "classify" --> GROQ["Groq LLM"]
    AI -- "if flagged: Report + Event" --> DB
    ADMIN["/admin/ panel<br/>users, bans, comments"] <--> DB
    DB -- "Event table, read every second" --> SSE["/stream/<br/>Server-Sent Events"]
    SSE -- "comment ids only" --> ES["Browser EventSource<br/>(then refetches the comment<br/>through the API, masked for its role)"]

    classDef store fill:#e3f4e8,stroke:#176b36,color:#176b36
    classDef ext fill:#fde6e1,stroke:#a12f1c,color:#a12f1c
    class DB store
    class GROQ ext
```

### Life of a comment

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant API as Django API
    participant DB as Database
    participant AI as AI check (thread)
    participant G as Groq
    participant V as Other viewers (SSE)
    actor M as Moderator

    U->>API: POST /api/comments/ (session + CSRF)
    API->>API: sliding-window rate limit (per account, per IP)
    alt too fast
        API-->>U: 429 + Retry-After
    else allowed
        API->>DB: save comment (visible) + Event
        API-->>U: 201 Created
        API-)AI: schedule check (does not block)
        DB-->>V: Event streamed (ids only)
        V->>API: GET the comment (masked for them)
        AI->>G: classify {ok, spam, abuse}
        G-->>AI: category + confidence
        opt flagged (not ok and confidence ≥ 0.7)
            AI->>DB: Report + status = pending_review + Events
            DB-->>V: comment now shows [hidden: awaiting moderator review]
            M->>API: Approve or Remove
            API->>DB: update status + Events
        end
    end
```

### Comment states

```mermaid
stateDiagram-v2
    [*] --> visible: posted
    visible --> pending_review: AI flags it (confidence ≥ 0.7)
    pending_review --> visible: moderator approves
    pending_review --> removed: moderator removes
    visible --> removed: author deletes, or moderator / admin removes
    removed --> removed: text kept in the database for moderators (evidence)
    note right of removed
        Users see [deleted].
        Replies stay in place.
    end note
```

---

## Features

| | |
|---|---|
| **Nested replies** | any depth, loaded one level at a time (roots 20, replies 5) with keyset pagination |
| **Rate limiting** | sliding window: 5 comments / 60 s per account and 15 per IP, with an exact "try again in Ns" |
| **AI check** | every new comment is classified by Groq; confident flags are hidden and queued |
| **Moderation queue** | AI flags and user reports in one list, with Approve and Remove |
| **Removed comments** | `[deleted]` placeholder with replies kept; text retained for moderators |
| **Live updates** | Server-Sent Events with replay, so a reconnecting viewer catches up on what they missed |
| **Accounts** | sign up, log in, log out; roles enforced on the server; CSRF on every write |
| **Admin panel** | make moderators, ban users, approve or remove comments, resolve reports |
| Extras | upvotes, "who is online" presence, dark and light themes |

## Roles and admin

```mermaid
flowchart TD
    R["Request with session cookie"] --> A{"Logged in and active?"}
    A -- no --> X1["401 Please log in"]
    A -- yes --> S{"Superuser, staff, or in the<br/>Moderators group?"}
    S -- yes --> MOD["Moderator: sees hidden and removed text,<br/>can approve or remove"]
    S -- no --> USR["Regular user: masked text,<br/>can delete only their own comments"]
    MOD -. "moderator endpoints" .-> OK["200"]
    USR -. "moderator endpoints" .-> X2["403"]
```

- Roles are decided **on the server** from the account. A header or a switch in the browser can't grant anything.
- In `/admin/`: select users and run **Make moderator** / **Remove moderator** / **Ban** / **Unban**. A ban takes effect
  on the user's next request. You can also approve or remove comments in bulk, and resolve reports.
- Sign-ups are limited to 5 per IP per hour, and logins lock out after 8 failures (15 minutes).

## AI check with Groq

Get a free key at <https://console.groq.com/keys> and put it in `.env`:

```
GROQ_API_KEY=gsk_your_key_here
GROQ_MODEL=openai/gpt-oss-20b
```

Restart the server after editing `.env`. Groq retires models over time; this lists the ones your key can use:

```bash
python manage.py shell -c "import json,urllib.request; from django.conf import settings; r=urllib.request.Request('https://api.groq.com/openai/v1/models', headers={'Authorization':'Bearer '+settings.GROQ_API_KEY,'User-Agent':'threadline/1.0'}); print([m['id'] for m in json.load(urllib.request.urlopen(r))['data']])"
```

```mermaid
flowchart TD
    N["New comment saved<br/>(visible)"] --> K{"GROQ_API_KEY set?"}
    K -- no --> F["Keyword filter"]
    K -- yes --> L["Ask Groq<br/>8 s timeout, 3 attempts<br/>(1 s, 2 s backoff)"]
    L -- ok --> T{"not ok and<br/>confidence ≥ 0.7?"}
    L -- "error or bad output" --> LOG["print error to server log"] --> F
    F --> T
    T -- yes --> H["Hide (pending_review)<br/>+ Report in moderator queue"]
    T -- no --> V["Stays visible"]
    F -. "nothing found while AI is down" .-> U["ai_status = unchecked<br/>retry: at server start, or<br/>manage.py recheck_unchecked"]
```

Flags are labelled **AI flag** (Groq) or **Keyword filter** (fallback), never mixed up. Retry failed checks with
`python manage.py recheck_unchecked`.

## Deleting and evidence

Removing a comment (by its author, a moderator or an admin) is a **soft delete**: hidden from users, but the text,
who removed it and when stay in the database, so action can be taken if it was illegal (a scam link, a threat). Admins
see the text, author and IP in `/admin/` > Comments.

To ask for permanent erasure, a user emails the site owner; an admin reviews the request and, if the comment isn't part
of a report or abuse case, erases it from the admin panel. State this in a privacy policy before launching publicly.
See [DECISIONS.md](DECISIONS.md#1-a-removed-comment-that-has-replies) for the reasoning and the privacy trade-off.

## Configuration

All tunable numbers are in `config/settings.py`; secrets come from `.env` (never committed).

| Setting | Default | Meaning |
|---|---|---|
| `RATE_LIMIT_USER_MAX` / `RATE_LIMIT_IP_MAX` | 5 / 15 | comments per window per account / per IP |
| `RATE_LIMIT_WINDOW` | 60 s | length of the sliding window |
| `AI_FLAG_THRESHOLD` | 0.7 | confidence needed before a comment is flagged |
| `AI_TIMEOUT` | 8 s | give up on one AI attempt after this long |
| `AI_MAX_ATTEMPTS` | 3 | tries per comment before it is marked `unchecked` |
| `AI_BACKOFF_SECONDS` | 1 | wait before the 2nd try; doubles each time (1 s, 2 s) |
| `AI_MAX_CONCURRENCY` | 3 | AI checks talking to the API at the same time |
| `MAX_COMMENT_LENGTH` | 2000 | characters per comment |
| `SSE_MAX_SECONDS` | 120 | server closes each stream; browsers reconnect and replay |
| `GROQ_API_KEY`, `GROQ_MODEL` | empty, `openai/gpt-oss-20b` | AI provider (in `.env`) |

## Tests

```bash
python manage.py test        # 27 tests
```

Covers nesting and pagination, rate limiting, AI flagging (keyword and mocked Groq), AI failure, retries with backoff, the concurrency cap, startup re-check and fallback, removal
and soft delete, login and sign-up rules, CSRF, forged role headers, roles and bans, votes and presence.

## Project layout

```text
discussion_board/
├── board/
│   ├── models.py        Comment (parent FK, soft delete), Report, Event, Vote
│   ├── views.py         JSON API, rate limiter, accounts, moderation, SSE stream
│   ├── ai.py            Groq check, keyword fallback, how a flag feeds the queue
│   ├── admin.py         admin panel: moderators, bans, comment and report actions
│   ├── management/commands/   recheck_unchecked, seed_demo
│   ├── static/app.js    plain-JS frontend (no build step)
│   ├── templates/       index.html (login, thread and moderation screens)
│   └── tests.py
├── config/settings.py   every tunable number and the security settings
├── config/wsgi.py       entry point used by gunicorn
├── render.yaml          Render deployment blueprint
├── docs/                banner and demo GIF used by this README
├── PLAN.md              the plan written before coding
└── DECISIONS.md         the calls I made and why
```

## Assumptions and honest limits

- **Stack:** Django + vanilla JS rather than React. Django provides sessions, password hashing, CSRF protection and an
  admin panel, which is what accounts, roles and bans needed, and a no-build-step frontend keeps setup to a few commands.
- **Accounts instead of the brief's role switch:** a switch can't stop anyone acting as a moderator, so roles come from the
  server. `seed_demo` gives reviewers instant accounts.
- **Single process:** presence is kept in memory, and the login and sign-up counters use Django's cache. With several
  processes use Redis. Run the default threaded `runserver`; each open viewer holds one thread for the stream.
- **Behind a proxy**, set `NUM_PROXIES` to the number of proxies in front of the app. The client IP is then taken from the right of `X-Forwarded-For` (the left side can be forged). With `NUM_PROXIES=0` the socket address is used.
- **Not built:** password reset by email, email verification or a CAPTCHA, purging old deleted comments after N days,
  pruning the `Event` table.
- **Database:** SQLite locally; the deployed site uses PostgreSQL (Neon) through `DATABASE_URL`.

## Deploying

Deployed on Render (free web service) with a Neon PostgreSQL database; `render.yaml` defines the service.
Set these environment variables in Render:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Neon connection string |
| `GROQ_API_KEY` | your Groq key (optional; without it the keyword filter is used) |
| `CSRF_TRUSTED_ORIGINS` | `https://your-app.onrender.com` |
| `DEBUG`, `SECRET_KEY`, `ALLOWED_HOSTS`, `NUM_PROXIES` | set by `render.yaml` |

- Run **one** gunicorn worker (`--workers 1`): presence and the login counters live in process memory.
- `NUM_PROXIES` is how many reverse proxies sit in front of the app, used to find the real client IP for rate limits.
- Create an admin with `python manage.py createsuperuser` using the same `DATABASE_URL`.
- `seed_demo` refuses to run when `DEBUG=0`.
- The free Render instance sleeps after about 15 minutes idle, so the first request afterwards is slow.

## Future Improvements

- **Authentication:** Implement email verification, password reset and CAPTCHA for stronger account security.
- **Scalability:** Integrate Redis for shared caching, rate limiting and presence tracking across multiple server processes.
- **Database Optimization:** Automatically prune old events and introduce configurable retention policies for deleted comments.
- **AI Moderation:** Improve classification accuracy and reduce false positives and false negatives through continuous evaluation.
- **Background Processing:** Introduce Celery with Redis for more reliable asynchronous AI moderation.
- **Real-time Updates:** Explore Django Channels or a dedicated event service for scalable real-time communication.
- **User Experience:** Add notifications for replies, mentions and moderation decisions.
- **Analytics:** Introduce dashboards for comment activity, moderation trends and user engagement.
- **Privacy:** Automate permanent deletion requests and implement configurable data-retention policies.
- **Monitoring:** Add load testing, performance monitoring and centralized error logging.
