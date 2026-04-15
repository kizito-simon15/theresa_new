from django.urls import path

from .views import (
    StaffListView,
    InactiveStaffListView,
    StaffDetailView,
    StaffCreateView,
    StaffUpdateView,
    StaffDeleteView,
    staff_attendance_report,
    ClassTeacherListView,
    ClassTeacherCreateView,
    ClassTeacherUpdateView,
    ClassTeacherDeleteView,
)

urlpatterns = [
    # ───────── Staff CRUD ─────────
    path("staff/", StaffListView.as_view(), name="staff-list"),
    path("staff/inactive/", InactiveStaffListView.as_view(), name="inactive-staff-list"),
    path("staff/create/", StaffCreateView.as_view(), name="staff-create"),
    path("staff/<int:pk>/", StaffDetailView.as_view(), name="staff-detail"),
    path("staff/<int:pk>/update/", StaffUpdateView.as_view(), name="staff-update"),
    path("staff/<int:pk>/delete/", StaffDeleteView.as_view(), name="staff-delete"),

    # ───────── Attendance ─────────
    path("staff/attendance-report/", staff_attendance_report, name="staff-attendance-report"),

    # ───────── Class Teacher Assignments ─────────
    path("class-teachers/", ClassTeacherListView.as_view(), name="class-teacher-list"),
    path("class-teachers/create/", ClassTeacherCreateView.as_view(), name="class-teacher-create"),
    path("class-teachers/<int:pk>/update/", ClassTeacherUpdateView.as_view(), name="class-teacher-update"),
    path("class-teachers/<int:pk>/delete/", ClassTeacherDeleteView.as_view(), name="class-teacher-delete"),
]