from django.urls import path

from . import views

app_name = "parents"

urlpatterns = [
    # ------------------------------------------------------------
    # HOME / DASHBOARD
    # ------------------------------------------------------------
    path("", views.parent_dashboard, name="index"),
    path("dashboard/", views.parent_dashboard, name="dashboard"),

    # ------------------------------------------------------------
    # STUDENT AREA
    # ------------------------------------------------------------
    path("children/<int:student_id>/", views.parent_student_detail, name="student-detail"),
    path("children/<int:student_id>/history/", views.parent_student_history, name="student-history"),
    path(
        "children/<int:student_id>/results/<int:window_id>/",
        views.parent_result_detail,
        name="result-detail",
    ),

    # ------------------------------------------------------------
    # SIMPLE / LEGACY MESSAGES
    # ------------------------------------------------------------
    path("children/<int:student_id>/messages/", views.parent_messages, name="messages"),
    path(
        "children/<int:student_id>/messages/academic/send/",
        views.send_academic_message,
        name="send-academic-message",
    ),
    path(
        "children/<int:student_id>/messages/class-teacher/send/",
        views.send_class_teacher_message,
        name="send-class-teacher-message",
    ),

    # ------------------------------------------------------------
    # LIVE CHAT
    # ------------------------------------------------------------
    path("children/<int:student_id>/chat/", views.parent_chat_home, name="chat-home"),
    path(
        "children/<int:student_id>/chat/school/create/",
        views.parent_school_chat_create,
        name="school-chat-create",
    ),
    path(
        "children/<int:student_id>/chat/private/create/",
        views.parent_parent_chat_create,
        name="parent-chat-create",
    ),
    path(
        "chat/private/create/",
        views.parent_parent_chat_create,
        name="parent-chat-create-global",
    ),
    path(
        "children/<int:student_id>/chat/private/start/<int:target_parent_id>/",
        views.parent_parent_chat_start,
        name="parent-chat-start",
    ),
    path(
        "chat/private/start/<int:target_parent_id>/",
        views.parent_parent_chat_start,
        name="parent-chat-start-global",
    ),
    path("chat/<int:room_id>/", views.parent_chat_room_detail, name="chat-room-detail"),
    path("chat/<int:room_id>/send/", views.parent_chat_send_message, name="chat-send-message"),
    path("chat/<int:room_id>/mark-read/", views.parent_chat_mark_read, name="chat-mark-read"),

    # ------------------------------------------------------------
    # BACKWARD COMPATIBILITY FOR OLD "THREAD" ROUTES
    # ------------------------------------------------------------
    path("children/<int:student_id>/threads/", views.parent_chat_home, name="thread-home"),
    path(
        "children/<int:student_id>/threads/create/",
        views.parent_school_chat_create,
        name="thread-create",
    ),
    path("threads/<int:room_id>/", views.parent_chat_room_detail, name="thread-detail"),
    path("threads/<int:room_id>/reply/", views.parent_chat_send_message, name="thread-reply"),

    # ------------------------------------------------------------
    # CHALLENGE CASES
    # ------------------------------------------------------------
    path(
        "children/<int:student_id>/challenges/",
        views.parent_challenge_home,
        name="challenge-home",
    ),
    path(
        "children/<int:student_id>/challenges/create/",
        views.parent_challenge_create,
        name="challenge-create",
    ),
    path("challenges/<int:case_id>/", views.parent_challenge_detail, name="challenge-detail"),

    # ------------------------------------------------------------
    # CLASS FORUM
    # ------------------------------------------------------------
    path("forum/", views.parent_forum_index, name="forum-index"),
    path("forum/create/", views.parent_forum_topic_create, name="forum-topic-create"),
    path("forum/<int:topic_id>/", views.parent_forum_topic_detail, name="forum-topic-detail"),
    path("forum/<int:topic_id>/reply/", views.parent_forum_reply, name="forum-reply"),
    path("forum/<int:topic_id>/report/", views.parent_forum_report_topic, name="forum-report-topic"),
    path(
        "forum/replies/<int:reply_id>/report/",
        views.parent_forum_report_reply,
        name="forum-report-reply",
    ),

    # ------------------------------------------------------------
    # ANNOUNCEMENTS
    # ------------------------------------------------------------
    path("announcements/", views.parent_announcement_index, name="announcement-index"),
    path(
        "announcements/<int:recipient_id>/",
        views.parent_announcement_detail,
        name="announcement-detail",
    ),

    # ------------------------------------------------------------
    # NOTIFICATIONS
    # ------------------------------------------------------------
    path("notifications/", views.parent_notification_index, name="notification-index"),
    path(
        "notifications/<int:notification_id>/mark-read/",
        views.parent_notification_mark_read,
        name="notification-mark-read",
    ),
    path(
        "notifications/mark-all-read/",
        views.parent_notification_mark_all_read,
        name="notification-mark-all-read",
    ),
]