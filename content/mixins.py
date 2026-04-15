from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import redirect
from django.urls import NoReverseMatch, reverse


def is_content_staff(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


class StaffRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    permission_denied_message = "You don't have permission to access that page."

    def test_func(self):
        return is_content_staff(getattr(self.request, 'user', None))

    def handle_no_permission(self):
        messages.error(self.request, self.permission_denied_message)
        for name in ('index', 'home', 'dashboard'):
            try:
                return redirect(reverse(name))
            except NoReverseMatch:
                continue
        return redirect('/')
