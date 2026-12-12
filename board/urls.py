from django.urls import path

from . import views

urlpatterns = [
    path("", views.index),
    path("api/auth/me/", views.me),
    path("api/auth/signup/", views.signup),
    path("api/auth/login/", views.login_view),
    path("api/auth/logout/", views.logout_view),
    path("api/comments/", views.comments),
    path("api/comments/<int:comment_id>/remove/", views.remove_comment),
    path("api/comments/<int:comment_id>/", views.comment_detail),
    path("api/comments/<int:comment_id>/report/", views.report_comment),
    path("api/comments/<int:comment_id>/vote/", views.vote),
    path("api/threads/", views.threads),
    path("api/moderation/queue/", views.queue),
    path("api/moderation/reports/<int:report_id>/resolve/", views.resolve_report),
    path("stream/", views.stream),
]
