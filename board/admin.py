from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User

from .models import Comment, Event, Report, Vote
from .views import emit


@admin.action(description="Remove selected comments (hidden from users, text kept as evidence)")
def remove_comments(modeladmin, request, queryset):
    n = 0
    for c in queryset.exclude(status=Comment.REMOVED):
        c.soft_delete(request.user)
        Report.objects.filter(comment=c, resolved=False).update(resolved=True)
        emit(c.thread, "comment_updated", c.id)
        n += 1
    messages.success(request, f"Removed {n} comment(s).")


@admin.action(description="Approve selected comments (make visible)")
def approve_comments(modeladmin, request, queryset):
    for c in queryset.exclude(status=Comment.REMOVED):
        c.status = Comment.VISIBLE
        c.save(update_fields=["status"])
        Report.objects.filter(comment=c, resolved=False).update(resolved=True)
        emit(c.thread, "comment_updated", c.id)


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ("id", "thread", "author", "status", "removed_by_name", "ai_status", "short_body", "ip", "created_at")
    list_filter = ("status", "ai_status", "thread")
    search_fields = ("author", "body", "thread")
    actions = [remove_comments, approve_comments]
    readonly_fields = ("user", "author", "ip", "parent", "created_at", "removed_by_name", "removed_by_author", "removed_at")

    @admin.display(description="Body")
    def short_body(self, c):
        return c.body[:70]


@admin.action(description="Mark selected reports as resolved")
def resolve_reports(modeladmin, request, queryset):
    queryset.update(resolved=True)


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("id", "comment", "source", "category", "confidence", "reporter", "resolved", "created_at")
    list_filter = ("source", "resolved", "category")
    actions = [resolve_reports]


admin.site.register(Vote)
admin.site.register(Event)

# User admin: the stock screen already has is_active (ban/unban), is_staff, groups and password reset.
# We only add a one-click way to make moderators.
admin.site.unregister(User)


@admin.action(description="Make moderator (add to Moderators group)")
def make_moderator(modeladmin, request, queryset):
    from django.conf import settings
    from django.contrib.auth.models import Group
    g, _ = Group.objects.get_or_create(name=settings.MODERATOR_GROUP)
    for u in queryset:
        u.groups.add(g)


@admin.action(description="Remove moderator role")
def remove_moderator(modeladmin, request, queryset):
    from django.conf import settings
    from django.contrib.auth.models import Group
    g = Group.objects.filter(name=settings.MODERATOR_GROUP).first()
    for u in queryset:
        if g:
            u.groups.remove(g)


@admin.action(description="Ban (deactivate; logs them out immediately)")
def ban_users(modeladmin, request, queryset):
    queryset.exclude(is_superuser=True).update(is_active=False)


@admin.action(description="Unban")
def unban_users(modeladmin, request, queryset):
    queryset.update(is_active=True)


@admin.register(User)
class BoardUserAdmin(UserAdmin):
    list_display = ("username", "is_moderator_col", "is_staff", "is_active", "date_joined", "last_login")
    list_filter = ("is_active", "is_staff", "groups")
    actions = [make_moderator, remove_moderator, ban_users, unban_users]

    @admin.display(boolean=True, description="Moderator")
    def is_moderator_col(self, u):
        from .views import is_moderator
        return is_moderator(u)
