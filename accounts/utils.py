from __future__ import annotations

from typing import Optional
from .models import (
    TeacherUser, BursorUser, SecretaryUser, AcademicUser, HeadTeacherUser
)
from apps.staffs.models import Staff
from django.contrib.auth import get_user_model

User = get_user_model()

def user_for_staff(staff: Staff) -> Optional[User]:
    """
    Return the login account (CustomUser subclass instance) linked to this Staff,
    or None if the staff has no system account. Your forms enforce “one role per staff”,
    so at most one of these will match.
    """
    if staff is None:
        return None

    # Prefer headteacher if present, then bursor/secretary/academic/teacher.
    # Order can be tweaked; only one should ever exist per staff.
    for Model in (HeadTeacherUser, BursorUser, SecretaryUser, AcademicUser, TeacherUser):
        try:
            return Model.objects.get(staff=staff)
        except Model.DoesNotExist:
            continue
    return None