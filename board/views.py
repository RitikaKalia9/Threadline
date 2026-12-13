import json
import math
import threading
import time
from datetime import timedelta

import functools
import re

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from . import ai
from .models import Comment, Event, Report, Vote


# ---------- identity & roles (all decided on the server from the session, never from request headers) ----------
def is_moderator(user):
    """Moderator = active account that is superuser, staff, or in the Moderators group. Managed in /admin/."""
    if not user.is_authenticated or not user.is_active:
        return False
    return (user.is_superuser or user.is_staff
            or user.groups.filter(name=settings.MODERATOR_GROUP).exists())


def get_role(request):
    return "moderator" if is_moderator(request.user) else "user"


def get_user(request):
    return request.user.username


def api_login_required(view):
    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return err("Please log in.", 401)
        return view(request, *args, **kwargs)
    return wrapper


def csrf_failure(request, reason=""):
    return err("Security check failed (CSRF). Reload the page and try again.", 403)


def client_ip(request):
    """Real client IP. Behind N trusted proxies, take the Nth entry from the right of X-Forwarded-For
    (entries further left can be forged by the client). With NUM_PROXIES=0 use the socket address."""
    n = settings.NUM_PROXIES
    if n > 0:
        parts = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        if len(parts) >= n:
            return parts[-n]
    return request.META.get("REMOTE_ADDR", "")


def me_payload(user):
    return {"username": user.username, "is_moderator": is_moderator(user), "is_admin": user.is_staff}


def body_json(request):
    try:
        data = json.loads(request.body or b"{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def err(message, status=400, **extra):
    return JsonResponse({"error": message, **extra}, status=status)


def latest_event_id():
    return Event.objects.order_by("-id").values_list("id", flat=True).first() or 0


def emit(thread, type_, comment_id):
    Event.objects.create(thread=thread, type=type_, comment_id=comment_id)


def with_counts(qs):
    # distinct=True: two joined counts would otherwise multiply each other (replies x votes).
    return qs.annotate(n_replies=Count("replies", distinct=True), n_votes=Count("votes", distinct=True))


def serialize(c, role, voted=False):
    """The ONLY place comment text leaves the server. Masking happens here, server-side."""
    body = c.body
    if c.status == Comment.REMOVED:
        # Users see "[deleted]". Moderators still get the original text: it is kept in the database as evidence.
        body = c.body if role == "moderator" and c.body else "[deleted]"
    elif c.status == Comment.PENDING and role != "moderator":
        body = "[hidden: awaiting moderator review]"
    n, nv = getattr(c, "n_replies", None), getattr(c, "n_votes", None)
    return {"id": c.id, "parent_id": c.parent_id, "thread": c.thread, "author": c.author,
            "body": body, "status": c.status, "created_at": c.created_at.isoformat(),
            "reply_count": c.replies.count() if n is None else n,
            "score": c.votes.count() if nv is None else nv, "voted": voted,
            "removed_by": (("author" if c.removed_by_author else c.removed_by_name) or None)
                          if role == "moderator" and c.status == Comment.REMOVED else None}


def serialize_rows(rows, request):
    """Serialize for THIS viewer: masking by role, and `voted` by name (one query for the whole page)."""
    role = get_role(request)
    voted = set(Vote.objects.filter(user=request.user, comment_id__in=[c.id for c in rows])
                .values_list("comment_id", flat=True))
    return [serialize(c, role, c.id in voted) for c in rows]


@ensure_csrf_cookie
def index(request):
    return render(request, "index.html")


# ---------- accounts ----------
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
RESERVED = {"admin", "administrator", "moderator", "mod", "system", "anon", "anonymous", "deleted", "root", "staff"}


def _hit(key, limit, seconds):
    """Count an attempt; True when over the limit. (Per-process cache: fine for one server, use Redis for more.)"""
    cache.add(key, 0, seconds)
    try:
        return cache.incr(key) > limit
    except ValueError:
        cache.set(key, 1, seconds)
        return False


@ensure_csrf_cookie
def me(request):
    if not request.user.is_authenticated:
        return err("Not logged in.", 401)
    return JsonResponse({"user": me_payload(request.user)})


@require_http_methods(["POST"])
def signup(request):
    if _hit(f"signup:{client_ip(request)}", settings.SIGNUP_MAX_PER_IP_PER_HOUR, 3600):
        return err("Too many sign-ups from this network. Try again later.", 429)
    data = body_json(request)
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    if not USERNAME_RE.match(username):
        return err("Username must be 3-20 characters: letters, numbers or underscore.")
    if username.lower() in RESERVED or User.objects.filter(username__iexact=username).exists():
        return err("That username is taken.", 409)
    try:
        validate_password(password, User(username=username))
    except ValidationError as e:
        return err(" ".join(e.messages))
    user = User.objects.create_user(username=username, password=password)
    login(request, user)
    return JsonResponse({"user": me_payload(user)}, status=201)


@require_http_methods(["POST"])
def login_view(request):
    data = body_json(request)
    username = str(data.get("username", "")).strip()[:150]
    key = f"login:{client_ip(request)}:{username.lower()}"
    if (cache.get(key) or 0) >= settings.LOGIN_MAX_FAILURES:
        return err("Too many failed attempts. Try again in a few minutes.", 429)
    user = authenticate(request, username=username, password=str(data.get("password", "")))
    if user is None:
        _hit(key, 10**9, settings.LOGIN_LOCKOUT_SECONDS)
        return err("Wrong username or password.", 401)   # same message either way: no account enumeration
    cache.delete(key)
    login(request, user)
    return JsonResponse({"user": me_payload(user)})


@require_http_methods(["POST"])
def logout_view(request):
    logout(request)
    return JsonResponse({"ok": True})


# ---------- comments ----------
@api_login_required
@require_http_methods(["GET", "POST"])
def comments(request):
    return list_comments(request) if request.method == "GET" else create_comment(request)


def list_comments(request):
    role = get_role(request)
    thread = request.GET.get("thread", "general")
    parent = request.GET.get("parent")
    parent = int(parent) if parent and parent.isdigit() else None
    after = int(request.GET["after"]) if request.GET.get("after", "").isdigit() else 0
    limit = min(max(int(request.GET["limit"]), 1), 50) if request.GET.get("limit", "").isdigit() else 10

    # Cursor (keyset) pagination: stable even while new comments arrive, unlike OFFSET.
    rows = list(with_counts(Comment.objects.filter(thread=thread, parent_id=parent, id__gt=after))
                .order_by("id")[: limit + 1])
    has_more = len(rows) > limit
    rows = rows[:limit]
    return JsonResponse({"comments": serialize_rows(rows, request), "has_more": has_more,
                         "next_after": rows[-1].id if rows else after,
                         "latest_event_id": latest_event_id()})


def retry_after_seconds(qs, max_allowed):
    """Sliding window: if the user already has `max_allowed` comments in the window, return the
    number of seconds until the oldest one falls out of it. 0 means allowed."""
    window = settings.RATE_LIMIT_WINDOW
    since = timezone.now() - timedelta(seconds=window)
    times = list(qs.filter(created_at__gte=since).order_by("created_at").values_list("created_at", flat=True))
    if len(times) < max_allowed:
        return 0
    oldest_blocking = times[len(times) - max_allowed]
    return max(1, math.ceil(window - (timezone.now() - oldest_blocking).total_seconds()))


def create_comment(request):
    user, role = get_user(request), get_role(request)
    ip = client_ip(request)
    data = body_json(request)
    text = str(data.get("body", "")).strip()
    thread = str(data.get("thread") or "general")[:50]
    if not text:
        return err("Comment cannot be empty.")
    if len(text) > settings.MAX_COMMENT_LENGTH:
        return err(f"Comment is too long (max {settings.MAX_COMMENT_LENGTH} characters).")

    parent = None
    if data.get("parent_id"):
        parent = Comment.objects.filter(id=data["parent_id"], thread=thread).first()
        if not parent:
            return err("Parent comment not found.", 404)

    wait = max(retry_after_seconds(Comment.objects.filter(user=request.user), settings.RATE_LIMIT_USER_MAX),
               retry_after_seconds(Comment.objects.filter(ip=ip), settings.RATE_LIMIT_IP_MAX))
    if wait:
        resp = err(f"You're posting too fast. Try again in {wait}s.", 429, retry_after=wait)
        resp["Retry-After"] = str(wait)
        return resp

    c = Comment.objects.create(thread=thread, parent=parent, user=request.user, author=user, ip=ip, body=text)
    emit(thread, "comment_added", c.id)
    ai.schedule_check(c.id)  # never blocks the response
    return JsonResponse({"comment": serialize_rows([with_counts(Comment.objects.filter(id=c.id)).get()], request)[0]}, status=201)


@api_login_required
def comment_detail(request, comment_id):
    c = with_counts(Comment.objects.filter(id=comment_id)).first()
    if not c:
        return err("Not found.", 404)
    return JsonResponse({"comment": serialize_rows([c], request)[0]})


@api_login_required
@require_http_methods(["POST"])
def report_comment(request, comment_id):
    c = Comment.objects.filter(id=comment_id).first()
    if not c:
        return err("Not found.", 404)
    user = get_user(request)
    if not Report.objects.filter(comment=c, reporter=user, resolved=False, source="user").exists():
        Report.objects.create(comment=c, source="user", reporter=user,
                              reason=str(body_json(request).get("reason", ""))[:500])
        emit(c.thread, "reported", c.id)
    return JsonResponse({"ok": True})


@api_login_required
@require_http_methods(["POST"])
def vote(request, comment_id):
    """Toggle: first call adds your upvote, second call removes it."""
    c = Comment.objects.filter(id=comment_id).first()
    if not c:
        return err("Not found.", 404)
    user = get_user(request)
    if c.status != Comment.VISIBLE:
        return err("You can only upvote visible comments.")
    if c.user_id == request.user.id or (c.user_id is None and c.author == user):
        return err("You can't upvote your own comment.")
    v, created = Vote.objects.get_or_create(comment=c, user=request.user, defaults={"voter": user})
    if not created:
        v.delete()
    emit(c.thread, "comment_updated", c.id)   # other viewers see the new score live
    fresh = with_counts(Comment.objects.filter(id=c.id)).get()
    return JsonResponse({"comment": serialize_rows([fresh], request)[0]})


@api_login_required
def threads(request):
    rows = Comment.objects.values("thread").annotate(n=Count("id")).order_by("-n", "thread")
    data = [{"name": r["thread"], "count": r["n"]} for r in rows]
    if not any(t["name"] == "general" for t in data):
        data.insert(0, {"name": "general", "count": 0})
    return JsonResponse({"threads": data})


# ---------- moderation ----------
def moderator_only(request):
    return None if get_role(request) == "moderator" else err("Moderator access required.", 403)


@api_login_required
def queue(request):
    denied = moderator_only(request)
    if denied:
        return denied
    reports = Report.objects.filter(resolved=False).select_related("comment").order_by("id")
    items = []
    for r in reports:
        c = with_counts(Comment.objects.filter(id=r.comment_id)).get()
        items.append({"id": r.id, "source": r.source, "reporter": r.reporter, "reason": r.reason,
                      "category": r.category, "confidence": r.confidence,
                      "comment": serialize(c, "moderator")})
    return JsonResponse({"reports": items})


@api_login_required
@require_http_methods(["POST"])
def resolve_report(request, report_id):
    denied = moderator_only(request)
    if denied:
        return denied
    action = body_json(request).get("action")
    if action not in ("approve", "remove"):
        return err("action must be 'approve' or 'remove'.")
    report = Report.objects.filter(id=report_id).select_related("comment").first()
    if not report:
        return err("Not found.", 404)
    c = report.comment
    if action == "remove":
        c.soft_delete(request.user)   # text is kept in the database for evidence
    elif c.status != Comment.REMOVED:
        c.status = Comment.VISIBLE
        c.save(update_fields=["status"])
    Report.objects.filter(comment=c, resolved=False).update(resolved=True)  # one decision settles all reports
    emit(c.thread, "comment_updated", c.id)
    emit(c.thread, "reported", c.id)  # tells moderator queues to refresh
    return JsonResponse({"ok": True})


@api_login_required
@require_http_methods(["POST"])
def remove_comment(request, comment_id):
    """Authors can delete their own comment; moderators can remove any comment (no report needed).
    The text is KEPT in the database (evidence) but hidden from users; replies are untouched."""
    c = Comment.objects.filter(id=comment_id).first()
    if not c:
        return err("Not found.", 404)
    if not (c.user_id == request.user.id or is_moderator(request.user)):
        return err("You can only delete your own comments.", 403)
    if c.status != Comment.REMOVED:
        c.soft_delete(request.user)
        Report.objects.filter(comment=c, resolved=False).update(resolved=True)
        emit(c.thread, "comment_updated", c.id)
        emit(c.thread, "reported", c.id)
    return JsonResponse({"ok": True})


# ---------- live updates (Server-Sent Events) ----------
# Presence = who has a stream open right now. Each open stream "touches" its (thread, name) every second;
# a name counts as online if touched in the last PRESENCE_TTL seconds. A closed tab simply stops touching,
# so it expires by itself (no cleanup hook to get wrong). In memory => single process only (see DECISIONS.md).
PRESENCE_TTL = 6
_presence, _presence_lock = {}, threading.Lock()


def touch_presence(thread, name):
    now = time.time()
    with _presence_lock:
        _presence[(thread, name)] = now
        for key in [k for k, seen in _presence.items() if now - seen > 60]:
            del _presence[key]


def online_users(thread):
    now = time.time()
    with _presence_lock:
        return sorted(n for (t, n), seen in _presence.items() if t == thread and now - seen <= PRESENCE_TTL)


def stream(request):
    if not request.user.is_authenticated:
        return err("Please log in.", 401)
    thread = request.GET.get("thread", "general")
    name = request.user.username
    last = request.headers.get("Last-Event-ID") or request.GET.get("last_id") or ""
    last = int(last) if last.isdigit() else latest_event_id()

    def generate():
        nonlocal last
        yield "retry: 2000\n\n"
        started, idle, last_users = time.time(), 0, None
        while time.time() - started < settings.SSE_MAX_SECONDS:
            touch_presence(thread, name)
            users = online_users(thread)
            if users != last_users:      # no `id:` on this event, so it never disturbs Last-Event-ID replay
                last_users = users
                yield f"event: presence\ndata: {json.dumps({'users': users})}\n\n"
            events = list(Event.objects.filter(thread=thread, id__gt=last).order_by("id")[:100])
            for e in events:
                last = e.id
                yield f"id: {e.id}\nevent: {e.type}\ndata: {json.dumps({'comment_id': e.comment_id})}\n\n"
            idle = 0 if events else idle + 1
            if idle and idle % 3 == 0:   # frequent writes so a closed tab is noticed within seconds
                yield ": keepalive\n\n"
            time.sleep(1)

    resp = StreamingHttpResponse(generate(), content_type="text/event-stream")
    resp["Cache-Control"] = "no-cache"
    resp["X-Accel-Buffering"] = "no"
    return resp
