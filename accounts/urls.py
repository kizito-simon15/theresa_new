# accounts/urls.py
from django.urls import path

from .views_profile import profile_view, profile_edit
from .views import (
    # public + auth
    index, PortalLoginView, departments, leadership, admissions, gallery,

    # dashboards
    superuser_dashboard, user_dashboard, accounts_dashboard,
    parent_dashboard, teacher_dashboard, bursor_dashboard,
    secretary_dashboard, academic_dashboard, headteacher_dashboard,

    # creation
    select_user_type, create_parent_user, create_teacher_user,
    create_bursor_user, create_secretary_user, create_academic_user,
    create_headteacher_user,

    # list / export
    list_users, export_users_csv,

    # updates
    update_parent_user, update_teacher_user, update_bursor_user,
    update_secretary_user, update_academic_user, update_headteacher_user,

    # deletes (POST in views)
    delete_parent_user, delete_teacher_user, delete_bursor_user,
    delete_secretary_user, delete_academic_user, delete_headteacher_user,

    # toggles (single)
    toggle_user_status, toggle_parent_status, toggle_teacher_status,
    toggle_bursor_status, toggle_secretary_status, toggle_academic_status,
    toggle_headteacher_status,

    # toggles (bulk)
    toggle_all_parents_status, toggle_all_teachers_status,
    toggle_all_bursors_status, toggle_all_secretaries_status,
    toggle_all_academics_status, toggle_all_headteachers_status,
)

urlpatterns = [
    # Public landing (must be visited before login)
    path("", index, name="index"),

    # Auth (custom login override)
    path("login/", PortalLoginView.as_view(), name="login"),

    # Dashboards
    path("superuser_dashboard/", superuser_dashboard, name="superuser_dashboard"),
    path("user_dashboard/", user_dashboard, name="user_dashboard"),
    path("accounts_dashboard/", accounts_dashboard, name="accounts_dashboard"),
    path("parent_dashboard/", parent_dashboard, name="parent_dashboard"),
    path("teacher_dashboard/", teacher_dashboard, name="teacher_dashboard"),
    path("bursor_dashboard/", bursor_dashboard, name="bursor_dashboard"),
    path("secretary_dashboard/", secretary_dashboard, name="secretary_dashboard"),
    path("academic_dashboard/", academic_dashboard, name="academic_dashboard"),
    path("headteacher_dashboard/", headteacher_dashboard, name="headteacher_dashboard"),

    # Create
    path("select_user_type/", select_user_type, name="select_user_type"),
    path("create_parent_user/", create_parent_user, name="create_parent_user"),
    path("create_teacher_user/", create_teacher_user, name="create_teacher_user"),
    path("create_bursor_user/", create_bursor_user, name="create_bursor_user"),
    path("create_secretary_user/", create_secretary_user, name="create_secretary_user"),
    path("create_academic_user/", create_academic_user, name="create_academic_user"),
    path("create_headteacher_user/", create_headteacher_user, name="create_headteacher_user"),

    # List / export
    path("list_users/", list_users, name="list_users"),
    path("list_users/<str:account_type>/", list_users, name="list_users_by_type"),
    path("export/<str:account_type>.csv", export_users_csv, name="export_users_csv"),

    # Update
    path("update_parent_user/<int:pk>/", update_parent_user, name="update_parent_user"),
    path("update_teacher_user/<int:pk>/", update_teacher_user, name="update_teacher_user"),
    path("update_bursor_user/<int:pk>/", update_bursor_user, name="update_bursor_user"),
    path("update_secretary_user/<int:pk>/", update_secretary_user, name="update_secretary_user"),
    path("update_academic_user/<int:pk>/", update_academic_user, name="update_academic_user"),
    path("update_headteacher_user/<int:pk>/", update_headteacher_user, name="update_headteacher_user"),

    # Delete (POST-only in views)
    path("delete_parent_user/<int:pk>/", delete_parent_user, name="delete_parent_user"),
    path("delete_teacher_user/<int:pk>/", delete_teacher_user, name="delete_teacher_user"),
    path("delete_bursor_user/<int:pk>/", delete_bursor_user, name="delete_bursor_user"),
    path("delete_secretary_user/<int:pk>/", delete_secretary_user, name="delete_secretary_user"),
    path("delete_academic_user/<int:pk>/", delete_academic_user, name="delete_academic_user"),
    path("delete_headteacher_user/<int:pk>/", delete_headteacher_user, name="delete_headteacher_user"),

    # Toggle (single)
    path("toggle_user_status/<int:user_id>/", toggle_user_status, name="toggle_user_status"),
    path("toggle_parent_status/<int:user_id>/", toggle_parent_status, name="toggle_parent_status"),
    path("toggle_teacher_status/<int:user_id>/", toggle_teacher_status, name="toggle_teacher_status"),
    path("toggle_bursor_status/<int:user_id>/", toggle_bursor_status, name="toggle_bursor_status"),
    path("toggle_secretary_status/<int:user_id>/", toggle_secretary_status, name="toggle_secretary_status"),
    path("toggle_academic_status/<int:user_id>/", toggle_academic_status, name="toggle_academic_status"),
    path("toggle_headteacher_status/<int:user_id>/", toggle_headteacher_status, name="toggle_headteacher_status"),

    # Toggle (bulk)
    path("toggle_all_parents_status/", toggle_all_parents_status, name="toggle_all_parents_status"),
    path("toggle_all_teachers_status/", toggle_all_teachers_status, name="toggle_all_teachers_status"),
    path("toggle_all_bursors_status/", toggle_all_bursors_status, name="toggle_all_bursors_status"),
    path("toggle_all_secretaries_status/", toggle_all_secretaries_status, name="toggle_all_secretaries_status"),
    path("toggle_all_academics_status/", toggle_all_academics_status, name="toggle_all_academics_status"),
    path("toggle_all_headteachers_status/", toggle_all_headteachers_status, name="toggle_all_headteachers_status"),

    # Profile
    path("profile/", profile_view, name="profile"),
    path("profile/edit/", profile_edit, name="profile_edit"),
      path('departments/', departments, name='departments'),
    path('leadership/', leadership, name='leadership'),
    path('admissions/', admissions, name='admissions'),
    path('gallery/', gallery, name='gallery'),
]

