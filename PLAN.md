# Plan (written before coding)

> Update after building: two parts of this plan changed. I added real accounts and server-side roles instead of a
> role header, and removal became a soft delete (text kept as evidence). Why: see DECISIONS.md sections 1 and 5.
> The plan below is kept as originally written.

**What I'm building:** a thread page where people post and reply at any depth, a moderation queue, and live
updates, on Django + SQLite (PostgreSQL in production) with a plain JS frontend.

**Approach**
- Data model: one `Comment` table with a `parent` foreign key (adjacency list). Rows are never hard-deleted.
- Pagination: cursor-based (`id > after`), one level at a time. Each comment carries a `reply_count` so the UI
  can show "Load N replies" without fetching the subtree.
- Rate limit: sliding window counted from the comments table, per user and per IP, answering HTTP 429 + retry time.
- AI check: runs in a background thread after the comment is saved; a flag creates a `Report` in the same queue
  the user reports use.
- Live updates: Server-Sent Events backed by an append-only `Event` table, so reconnecting clients can replay.
- Moderation: queue endpoint + approve/remove, gated on a role header (the "viewing as" switch).

**Deliberately leaving out:** real auth, Redis/Celery/WebSockets, event-table cleanup, per-comment edit history,
visual polish, multi-process scaling.

**Order:** models + comment API + pagination + rate limiter -> moderation + AI + SSE -> tests + DECISIONS.md.
