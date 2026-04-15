from __future__ import annotations

import csv
import logging
from itertools import chain
from typing import Optional

from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.contrib.auth.views import LoginView as DefaultLoginView
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

try:
    from geopy.distance import geodesic
except Exception:
    geodesic = None

try:
    from location.models import SchoolLocation
except Exception:
    SchoolLocation = None

try:
    from sms.beem_service import send_sms
except Exception:
    def send_sms(*args, **kwargs):
        return None

from .forms import (
    AcademicUserCreationForm,
    AcademicUserUpdateForm,
    BursorUserCreationForm,
    BursorUserUpdateForm,
    HeadTeacherUserCreationForm,
    HeadTeacherUserUpdateForm,
    LoginUsernameNormalizeForm,
    ParentUserCreationForm,
    ParentUserUpdateForm,
    SecretaryUserCreationForm,
    SecretaryUserUpdateForm,
    TeacherUserCreationForm,
    TeacherUserUpdateForm,
)
from .models import (
    AcademicUser,
    BursorUser,
    CustomUser,
    HeadTeacherUser,
    ParentUser,
    SecretaryUser,
    TeacherUser,
)

try:
    from content.models import Album, Photo, Post
except Exception:
    Album = None
    Photo = None
    Post = None

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# PUBLIC LANDING PAGE
# ------------------------------------------------------------
def index(request):
    """Render the school's public landing page (index.html)."""
    return render(request, "index1.html")

def departments(request):
    return render(request, 'departments.html')

def leadership(request):
    return render(request, 'leadership.html')

def admissions(request):
    return render(request, 'admissions.html')

def gallery(request):
    return render(request, 'gallery.html')

# ------------------------------------------------------------
# HELPERS
# ------------------------------------------------------------
def _safe_float(val, default=0.0):
    try:
        return float(val)
    except Exception:
        return default


def _in_group(user, name: str) -> bool:
    return user.groups.filter(name__iexact=name).exists()


def _has_role(user: CustomUser, model_class) -> bool:
    try:
        return model_class.objects.filter(pk=user.pk).exists()
    except Exception:
        return False


def _resolve_first(*names_or_paths: str) -> Optional[str]:
    for entry in names_or_paths:
        if not entry:
            continue
        if entry.startswith("/"):
            return entry
        try:
            return reverse(entry)
        except NoReverseMatch:
            continue
    return None


def _safe_url(*preferred_names_or_paths: str) -> str:
    url = _resolve_first(*preferred_names_or_paths)
    if url:
        return url

    for name in ("user_dashboard", "accounts_dashboard", "home-index", "portal-login"):
        try:
            return reverse(name)
        except NoReverseMatch:
            continue
    return "/"


def _is_staff_like(user: CustomUser) -> bool:
    return any(
        [
            _has_role(user, TeacherUser),
            _has_role(user, BursorUser),
            _has_role(user, SecretaryUser),
            _has_role(user, AcademicUser),
            _has_role(user, HeadTeacherUser),
        ]
    )


def _teacher_is_head_like(user: CustomUser) -> bool:
    teacher = TeacherUser.objects.filter(pk=user.pk).select_related("staff").first()
    staff = getattr(teacher, "staff", None)
    if not staff:
        return False

    title = str(getattr(staff, "title", "") or "").lower()
    return bool(
        getattr(staff, "is_headteacher", False)
        or ("head" in title and "teacher" in title)
    )


def _role_redirect_url(user: CustomUser) -> str:
    if getattr(user, "is_superuser", False):
        return _safe_url("home-index", "/home/")

    if _has_role(user, HeadTeacherUser) or _in_group(user, "Head-Teacher"):
        return _safe_url(
            "headteacher:headteacher_dashboard",
            "headteacher:dashboard",
            "/headteacher/",
        )

    if _has_role(user, AcademicUser) or _in_group(user, "Academic"):
        return _safe_url(
            "academic:dashboard",
            "/academic/",
        )

    if _has_role(user, SecretaryUser) or _in_group(user, "Secretary"):
        return _safe_url(
            "secretary:dashboard",
            "/secretary/",
        )

    if _has_role(user, BursorUser) or _in_group(user, "Bursor"):
        return _safe_url(
            "bursor:bursor_dashboard",
            "bursor:dashboard",
            "/bursor/",
        )

    if _has_role(user, TeacherUser) or _in_group(user, "Teacher"):
        if _teacher_is_head_like(user):
            return _safe_url(
                "headteacher:headteacher_dashboard",
                "headteacher:dashboard",
                "/headteacher/",
            )
        return _safe_url(
            "teachers:teacher_dashboard",
            "/teachers/",
        )

    if _has_role(user, ParentUser) or _in_group(user, "Parent"):
        return _safe_url(
            "parents:parent_dashboard",
            "parent_dashboard",
            "/parents/dashboard/",
        )

    return _safe_url("home-index", "/home/")


def _school_access_allowed(request, user: CustomUser):
    if not _is_staff_like(user):
        return True, None

    if SchoolLocation is None:
        return True, None

    school_location = SchoolLocation.objects.filter(is_active=True).first()
    if not school_location:
        return True, None

    if geodesic is None:
        return True, None

    lat = _safe_float(request.POST.get("latitude"))
    lng = _safe_float(request.POST.get("longitude"))

    if lat == 0.0 and lng == 0.0:
        return False, "Please enable location on this device to sign in."

    try:
        user_distance = geodesic(
            (school_location.latitude, school_location.longitude),
            (lat, lng),
        ).meters
    except Exception:
        return True, None

    required_radius = float(getattr(school_location, "distance", 0) or 0)
    if required_radius and user_distance > required_radius:
        diff = user_distance - required_radius
        return False, f"You are {diff:.0f}m outside the school radius of {required_radius:.0f}m."

    start_day = getattr(school_location, "start_day", None)
    end_day = getattr(school_location, "end_day", None)
    start_time = getattr(school_location, "start_time", None)
    end_time = getattr(school_location, "end_time", None)

    if start_day and end_day and start_time and end_time:
        now = timezone.localtime()
        current_day = now.strftime("%A")
        current_time = now.time()

        days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        if start_day in days and end_day in days and current_day in days:
            s_idx = days.index(start_day)
            e_idx = days.index(end_day)
            c_idx = days.index(current_day)

            in_day = (
                (s_idx <= e_idx and s_idx <= c_idx <= e_idx)
                or (s_idx > e_idx and (c_idx >= s_idx or c_idx <= e_idx))
            )
            in_time = start_time <= current_time <= end_time

            if not (in_day and in_time):
                return False, "Access is not allowed at this time."

    return True, None


def _staff_sms_recipient(staff):
    number = getattr(staff, "mobile_number", "") or getattr(staff, "phone", "")
    if not number:
        return []

    return [
        {
            "dest_addr": number,
            "first_name": getattr(staff, "firstname", "") or getattr(staff, "first_name", ""),
            "last_name": getattr(staff, "surname", "") or getattr(staff, "last_name", ""),
        }
    ]


# ------------------------------------------------------------
# LOGIN VIEW
# ------------------------------------------------------------
class PortalLoginView(DefaultLoginView):
    form_class = LoginUsernameNormalizeForm
    template_name = "registration/login.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(_role_redirect_url(request.user))
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self):
        return _role_redirect_url(self.request.user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["title"] = "Sign in"
        return ctx

    def form_valid(self, form):
        user = form.get_user()

        allowed, error_message = _school_access_allowed(self.request, user)
        if not allowed:
            messages.error(self.request, error_message or "Login not allowed.")
            return redirect(_safe_url("portal-login", "/login/"))

        auth_login(self.request, user)

        if self.request.POST.get("remember") != "1":
            self.request.session.set_expiry(0)

        return redirect(_role_redirect_url(user))

    def form_invalid(self, form):
        messages.error(self.request, "Invalid login details.")
        return super().form_invalid(form)


# ------------------------------------------------------------
# DASHBOARDS
# ------------------------------------------------------------
@login_required
def superuser_dashboard(request):
    return render(request, "index.html")


@login_required
def user_dashboard(request):
    roles = {
        "is_parent": _has_role(request.user, ParentUser),
        "is_teacher": _has_role(request.user, TeacherUser),
        "is_bursor": _has_role(request.user, BursorUser),
        "is_secretary": _has_role(request.user, SecretaryUser),
        "is_academic": _has_role(request.user, AcademicUser),
        "is_headteacher": _has_role(request.user, HeadTeacherUser),
    }
    return render(request, "accounts/user_dashboard.html", {"roles": roles})


@login_required
def accounts_dashboard(request):
    stats = {
        "Parents": ParentUser.objects.aggregate(total=Count("id"), active=Count("id", filter=Q(is_active=True))),
        "Teachers": TeacherUser.objects.aggregate(total=Count("id"), active=Count("id", filter=Q(is_active=True))),
        "Bursors": BursorUser.objects.aggregate(total=Count("id"), active=Count("id", filter=Q(is_active=True))),
        "Secretaries": SecretaryUser.objects.aggregate(total=Count("id"), active=Count("id", filter=Q(is_active=True))),
        "Academics": AcademicUser.objects.aggregate(total=Count("id"), active=Count("id", filter=Q(is_active=True))),
        "HeadTeachers": HeadTeacherUser.objects.aggregate(total=Count("id"), active=Count("id", filter=Q(is_active=True))),
    }

    rows = [{"label": label, "total": data["total"], "active": data["active"]} for label, data in stats.items()]

    context = {
        "stats": stats,
        "labels": list(stats.keys()),
        "total_series": [data["total"] for data in stats.values()],
        "active_series": [data["active"] for data in stats.values()],
        "inactive_series": [data["total"] - data["active"] for data in stats.values()],
        "total_users": sum(data["total"] for data in stats.values()),
        "rows": rows,
    }
    return render(request, "accounts/user_dashboard.html", context)


@login_required
def parent_dashboard(request):
    return redirect("parents:dashboard")

@login_required
def teacher_dashboard(request):
    return redirect(_safe_url("teachers:teacher_dashboard", "/teachers/"))


@login_required
def bursor_dashboard(request):
    return redirect(_safe_url("bursor:bursor_dashboard", "bursor:dashboard", "/bursor/"))


@login_required
def secretary_dashboard(request):
    return redirect(_safe_url("secretary:dashboard", "/secretary/"))


@login_required
def academic_dashboard(request):
    return redirect(_safe_url("academic:dashboard", "/academic/"))


@login_required
def headteacher_dashboard(request):
    return redirect(_safe_url("headteacher:headteacher_dashboard", "headteacher:dashboard", "/headteacher/"))


# ------------------------------------------------------------
# ACCOUNT CREATION
# ------------------------------------------------------------
@login_required
def select_user_type(request):
    return render(request, "accounts/select_user_type.html")


@login_required
def create_parent_user(request):
    if request.method == "POST":
        form = ParentUserCreationForm(request.POST)
        if form.is_valid():
            parent_user = form.save()
            student = parent_user.student
            pw = request.POST.get("password1") or ""

            recipients = []
            g1 = getattr(student, "guardian1_mobile_number", "")
            g2 = getattr(student, "guardian2_mobile_number", "")

            if g1:
                recipients.append(
                    {
                        "dest_addr": g1,
                        "first_name": getattr(parent_user, "parent_first_name", "") or "",
                        "last_name": getattr(parent_user, "parent_last_name", "") or "",
                    }
                )
            if g2:
                recipients.append(
                    {
                        "dest_addr": g2,
                        "first_name": getattr(parent_user, "parent_first_name", "") or "",
                        "last_name": getattr(parent_user, "parent_last_name", "") or "",
                    }
                )

            if pw and recipients:
                try:
                    message = (
                        f"Habari mzazi wa {getattr(student, 'firstname', '')} "
                        f"{getattr(student, 'surname', '')}, username: {parent_user.username}, "
                        f"password: {pw}."
                    )
                    send_sms(message, recipients)
                except Exception as exc:
                    messages.warning(request, f"Parent account created, but SMS failed: {exc}")

            messages.success(request, "Parent user created successfully.")
            return redirect("list_users")
    else:
        form = ParentUserCreationForm()

    return render(request, "accounts/create_parent_user.html", {"form": form})


@login_required
def create_teacher_user(request):
    if request.method == "POST":
        form = TeacherUserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            messages.success(request, "Teacher user created successfully.")
            return redirect("select_user_type")
    else:
        form = TeacherUserCreationForm()
    return render(request, "accounts/create_user.html", {"form": form, "user_type": "Teacher"})


@login_required
def create_bursor_user(request):
    if request.method == "POST":
        form = BursorUserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            try:
                grp = Group.objects.filter(name="Bursor").first()
                if grp:
                    grp.user_set.add(user)
            except Exception:
                pass
            messages.success(request, "Bursor user created successfully.")
            return redirect("select_user_type")
    else:
        form = BursorUserCreationForm()
    return render(request, "accounts/create_user.html", {"form": form, "user_type": "Bursor"})


@login_required
def create_secretary_user(request):
    if request.method == "POST":
        form = SecretaryUserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Secretary user created successfully.")
            return redirect("select_user_type")
    else:
        form = SecretaryUserCreationForm()
    return render(request, "accounts/create_user.html", {"form": form, "user_type": "Secretary"})


@login_required
def create_academic_user(request):
    if request.method == "POST":
        form = AcademicUserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Academic user created successfully.")
            return redirect("select_user_type")
    else:
        form = AcademicUserCreationForm()
    return render(request, "accounts/create_user.html", {"form": form, "user_type": "Academic"})


@login_required
def create_headteacher_user(request):
    if request.method == "POST":
        form = HeadTeacherUserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Head-Teacher user created successfully.")
            return redirect("select_user_type")
    else:
        form = HeadTeacherUserCreationForm()
    return render(request, "accounts/create_user.html", {"form": form, "user_type": "HeadTeacher"})


# ------------------------------------------------------------
# LIST / EXPORT
# ------------------------------------------------------------
@login_required
def list_users(request, account_type: str = "all"):
    account_type = account_type or request.GET.get("account_type", "all")

    parent_users = ParentUser.objects.all()
    teacher_users = TeacherUser.objects.all()
    bursor_users = BursorUser.objects.all()
    secretary_users = SecretaryUser.objects.all()
    academic_users = AcademicUser.objects.all()
    headteacher_users = HeadTeacherUser.objects.all()

    if account_type == "parent":
        users = parent_users
    elif account_type == "teacher":
        users = teacher_users
    elif account_type == "bursor":
        users = bursor_users
    elif account_type == "secretary":
        users = secretary_users
    elif account_type == "academic":
        users = academic_users
    elif account_type == "headteacher":
        users = headteacher_users
    else:
        users = list(chain(
            parent_users,
            teacher_users,
            bursor_users,
            secretary_users,
            academic_users,
            headteacher_users,
        ))

    context = {
        "parent_users": parent_users,
        "teacher_users": teacher_users,
        "bursor_users": bursor_users,
        "secretary_users": secretary_users,
        "academic_users": academic_users,
        "headteacher_users": headteacher_users,
        "users": users,
        "account_type": account_type,
    }
    return render(request, "accounts/list_users.html", context)


@login_required
def export_users_csv(request, account_type: str = "all"):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{account_type}_users.csv"'
    writer = csv.writer(response)
    writer.writerow(["username", "first_name", "last_name", "mobile", "active", "role"])

    def rows(qs, role):
        for user in qs:
            obj = getattr(user, "staff", None) or getattr(user, "student", None)
            phone = getattr(obj, "mobile_number", "") or getattr(obj, "guardian1_mobile_number", "")
            first_name = getattr(obj, "firstname", "") or getattr(obj, "first_name", "")
            last_name = getattr(obj, "surname", "") or getattr(obj, "last_name", "")
            yield [user.username, first_name, last_name, phone, user.is_active, role]

    mapping = {
        "parent": (ParentUser.objects.all(), "parent"),
        "teacher": (TeacherUser.objects.all(), "teacher"),
        "bursor": (BursorUser.objects.all(), "bursor"),
        "secretary": (SecretaryUser.objects.all(), "secretary"),
        "academic": (AcademicUser.objects.all(), "academic"),
        "headteacher": (HeadTeacherUser.objects.all(), "headteacher"),
    }

    if account_type in mapping:
        qs, role = mapping[account_type]
        for row in rows(qs, role):
            writer.writerow(row)
    else:
        for qs, role in mapping.values():
            for row in rows(qs, role):
                writer.writerow(row)

    return response


# ------------------------------------------------------------
# UPDATE
# ------------------------------------------------------------
@login_required
def update_parent_user(request, pk):
    user = get_object_or_404(ParentUser, pk=pk)

    if request.method == "POST":
        form = ParentUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, "Parent user updated successfully.")
            return redirect("list_users")
    else:
        form = ParentUserUpdateForm(instance=user)

    return render(request, "accounts/update_user.html", {"form": form, "user_type": "Parent"})


@login_required
def update_teacher_user(request, pk):
    user = get_object_or_404(TeacherUser, pk=pk)
    if request.method == "POST":
        form = TeacherUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, "Teacher user updated successfully.")
            return redirect("list_users")
    else:
        form = TeacherUserUpdateForm(instance=user)
    return render(request, "accounts/update_user.html", {"form": form, "user_type": "Teacher"})


@login_required
def update_bursor_user(request, pk):
    user = get_object_or_404(BursorUser, pk=pk)
    if request.method == "POST":
        form = BursorUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, "Bursor user updated successfully.")
            return redirect("list_users")
    else:
        form = BursorUserUpdateForm(instance=user)
    return render(request, "accounts/update_user.html", {"form": form, "user_type": "Bursor"})


@login_required
def update_secretary_user(request, pk):
    user = get_object_or_404(SecretaryUser, pk=pk)
    if request.method == "POST":
        form = SecretaryUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, "Secretary user updated successfully.")
            return redirect("list_users")
    else:
        form = SecretaryUserUpdateForm(instance=user)
    return render(request, "accounts/update_user.html", {"form": form, "user_type": "Secretary"})


@login_required
def update_academic_user(request, pk):
    user = get_object_or_404(AcademicUser, pk=pk)
    if request.method == "POST":
        form = AcademicUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, "Academic user updated successfully.")
            return redirect("list_users")
    else:
        form = AcademicUserUpdateForm(instance=user)
    return render(request, "accounts/update_user.html", {"form": form, "user_type": "Academic"})


@login_required
def update_headteacher_user(request, pk):
    user = get_object_or_404(HeadTeacherUser, pk=pk)
    if request.method == "POST":
        form = HeadTeacherUserUpdateForm(request.POST, instance=user)
        if form.is_valid():
            form.save()
            messages.success(request, "Head-Teacher user updated successfully.")
            return redirect("list_users")
    else:
        form = HeadTeacherUserUpdateForm(instance=user)
    return render(request, "accounts/update_user.html", {"form": form, "user_type": "HeadTeacher"})


# ------------------------------------------------------------
# DELETE
# ------------------------------------------------------------
@login_required
@require_POST
def delete_parent_user(request, pk):
    get_object_or_404(ParentUser, pk=pk).delete()
    messages.success(request, "Parent user deleted successfully.")
    return redirect("list_users")


@login_required
@require_POST
def delete_teacher_user(request, pk):
    get_object_or_404(TeacherUser, pk=pk).delete()
    messages.success(request, "Teacher user deleted successfully.")
    return redirect("list_users")


@login_required
@require_POST
def delete_bursor_user(request, pk):
    get_object_or_404(BursorUser, pk=pk).delete()
    messages.success(request, "Bursor user deleted successfully.")
    return redirect("list_users")


@login_required
@require_POST
def delete_secretary_user(request, pk):
    get_object_or_404(SecretaryUser, pk=pk).delete()
    messages.success(request, "Secretary user deleted successfully.")
    return redirect("list_users")


@login_required
@require_POST
def delete_academic_user(request, pk):
    get_object_or_404(AcademicUser, pk=pk).delete()
    messages.success(request, "Academic user deleted successfully.")
    return redirect("list_users")


@login_required
@require_POST
def delete_headteacher_user(request, pk):
    get_object_or_404(HeadTeacherUser, pk=pk).delete()
    messages.success(request, "Head-Teacher user deleted successfully.")
    return redirect("list_users")


# ------------------------------------------------------------
# SINGLE TOGGLES
# ------------------------------------------------------------
@login_required
@require_POST
def toggle_user_status(request, user_id):
    user = get_object_or_404(CustomUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


@login_required
@require_POST
def toggle_parent_status(request, user_id):
    user = get_object_or_404(ParentUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


@login_required
@require_POST
def toggle_teacher_status(request, user_id):
    user = get_object_or_404(TeacherUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


@login_required
@require_POST
def toggle_bursor_status(request, user_id):
    user = get_object_or_404(BursorUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


@login_required
@require_POST
def toggle_secretary_status(request, user_id):
    user = get_object_or_404(SecretaryUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


@login_required
@require_POST
def toggle_academic_status(request, user_id):
    user = get_object_or_404(AcademicUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


@login_required
@require_POST
def toggle_headteacher_status(request, user_id):
    user = get_object_or_404(HeadTeacherUser, id=user_id)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    return redirect("list_users")


# ------------------------------------------------------------
# BULK TOGGLES
# ------------------------------------------------------------
@login_required
@require_POST
@transaction.atomic
def toggle_all_parents_status(request):
    qs = ParentUser.objects.all()
    all_active = qs.filter(is_active=False).count() == 0
    qs.update(is_active=not all_active)
    return redirect("list_users")


@login_required
@require_POST
@transaction.atomic
def toggle_all_teachers_status(request):
    qs = TeacherUser.objects.all()
    all_active = qs.filter(is_active=False).count() == 0
    qs.update(is_active=not all_active)
    return redirect("list_users")


@login_required
@require_POST
@transaction.atomic
def toggle_all_bursors_status(request):
    qs = BursorUser.objects.all()
    all_active = qs.filter(is_active=False).count() == 0
    qs.update(is_active=not all_active)
    return redirect("list_users")


@login_required
@require_POST
@transaction.atomic
def toggle_all_secretaries_status(request):
    qs = SecretaryUser.objects.all()
    all_active = qs.filter(is_active=False).count() == 0
    qs.update(is_active=not all_active)
    return redirect("list_users")


@login_required
@require_POST
@transaction.atomic
def toggle_all_academics_status(request):
    qs = AcademicUser.objects.all()
    all_active = qs.filter(is_active=False).count() == 0
    qs.update(is_active=not all_active)
    return redirect("list_users")


@login_required
@require_POST
@transaction.atomic
def toggle_all_headteachers_status(request):
    qs = HeadTeacherUser.objects.all()
    all_active = qs.filter(is_active=False).count() == 0
    qs.update(is_active=not all_active)
    return redirect("list_users")