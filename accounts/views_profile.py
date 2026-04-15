# accounts/views_profile.py
from __future__ import annotations
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages
from django.utils import timezone

from .models import UserProfile
from .forms import UserProfileForm, StaffProfileForm

# import the staff model safely
try:
    from apps.staffs.models import Staff
except Exception:  # if app label differs
    Staff = None  # type: ignore

def _current_staff_for(user):
    """Return the related Staff instance for staff-like accounts, else None."""
    staff_rel = None
    # your role models all expose .staff when they're staff-like
    for attr in ["teacheruser", "bursoruser", "secretaryuser", "academicuser", "headteacheruser"]:
        if hasattr(user, attr):
            candidate = getattr(getattr(user, attr), "staff", None)
            if candidate:
                staff_rel = candidate
                break
    return staff_rel

def _base_template_for(user):
    # If the user is a Bursor, use the Bursor base so UI stays consistent
    return "bursor/bursor_base.html" if hasattr(user, "bursoruser") else "base.html"

@login_required
def profile_view(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    staff = _current_staff_for(request.user)
    context = {
        "profile": profile,
        "staff": staff,
        "now": timezone.now(),
        "base_template": _base_template_for(request.user),
    }
    return render(request, "accounts/profile_detail.html", context)

@login_required
def profile_edit(request):
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    staff = _current_staff_for(request.user)

    if request.method == "POST":
        p_form = UserProfileForm(request.POST, request.FILES, instance=profile)
        s_form = StaffProfileForm(request.POST, request.FILES, instance=staff) if staff else None

        valid = p_form.is_valid()
        if s_form is not None:
            valid = valid and s_form.is_valid()

        if valid:
            p_form.save()
            if s_form is not None:
                s_form.save()
            messages.success(request, "Profile updated.")
            return redirect("profile")
        messages.error(request, "Please fix the errors below.")
    else:
        p_form = UserProfileForm(instance=profile)
        s_form = StaffProfileForm(instance=staff) if staff else None

    context = {
        "p_form": p_form,
        "s_form": s_form,
        "staff": staff,
        "base_template": _base_template_for(request.user),
    }
    return render(request, "accounts/profile_edit.html", context)
