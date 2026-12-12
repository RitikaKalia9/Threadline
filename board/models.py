from django.conf import settings
from django.db import models


class Comment(models.Model):
    VISIBLE, PENDING, REMOVED = "visible", "pending_review", "removed"
    STATUSES = [(VISIBLE, "visible"), (PENDING, "pending_review"), (REMOVED, "removed")]

    thread = models.CharField(max_length=50, default="general")
    # Adjacency list: each comment points at its parent. Depth is unlimited.
    # Rows are never hard-deleted, so replies can never be orphaned or cascaded away.
    parent = models.ForeignKey("self", null=True, blank=True, related_name="replies",
                               on_delete=models.CASCADE)
    # The account that wrote it. SET_NULL so deleting a user in the admin never deletes other people's replies.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, related_name="comments",
                             on_delete=models.SET_NULL)
    author = models.CharField(max_length=30)   # username copy, kept for display even if the account is deleted
    ip = models.CharField(max_length=64, blank=True)
    body = models.TextField()
    status = models.CharField(max_length=20, choices=STATUSES, default=VISIBLE)
    # checked = AI looked at it, unchecked = AI failed/timed out (retry later), pending = not yet run
    ai_status = models.CharField(max_length=10, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    # Soft delete: removing a comment hides it from users but KEEPS the text here as evidence for moderators/admins.
    removed_by_name = models.CharField(max_length=30, blank=True)   # who deleted/removed it (survives account deletion)
    removed_by_author = models.BooleanField(default=False)         # True = the author deleted their own comment
    removed_at = models.DateTimeField(null=True, blank=True)

    def soft_delete(self, by_user):
        from django.utils import timezone
        self.status = self.REMOVED
        self.removed_by_name = by_user.username
        self.removed_by_author = self.user_id is not None and self.user_id == by_user.id
        self.removed_at = timezone.now()
        self.save(update_fields=["status", "removed_by_name", "removed_by_author", "removed_at"])

    class Meta:
        # Serves the pagination query: "children of X in thread T, after id N, in order".
        indexes = [models.Index(fields=["thread", "parent", "id"]),
                   models.Index(fields=["author", "created_at"]),
                   models.Index(fields=["ip", "created_at"])]


class Report(models.Model):
    comment = models.ForeignKey(Comment, related_name="reports", on_delete=models.CASCADE)
    source = models.CharField(max_length=10)  # "user" or "ai"
    reporter = models.CharField(max_length=30, blank=True)
    # source: "user" = a person reported it, "ai" = the Groq model flagged it, "filter" = keyword fallback flagged it
    reason = models.TextField(blank=True)
    category = models.CharField(max_length=20, blank=True)
    confidence = models.FloatField(null=True, blank=True)
    resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)


class Event(models.Model):
    """Append-only log. The auto-increment id is the ordering that makes SSE replay possible.
    Events carry only ids, never comment text, so nothing sensitive can leak through the stream."""
    thread = models.CharField(max_length=50, db_index=True)
    type = models.CharField(max_length=20)  # comment_added | comment_updated | reported
    comment_id = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class Vote(models.Model):
    """One upvote per (comment, account)."""
    comment = models.ForeignKey(Comment, related_name="votes", on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, related_name="votes", on_delete=models.CASCADE)
    voter = models.CharField(max_length=30)   # username copy (legacy rows from the no-accounts version)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["comment", "voter"], name="one_vote_per_voter"),
                       models.UniqueConstraint(fields=["comment", "user"], name="one_vote_per_user")]
