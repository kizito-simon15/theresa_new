import logging

from django.contrib.auth.backends import ModelBackend

from .models import ParentUser

logger = logging.getLogger(__name__)


class ParentUserBackend(ModelBackend):
    """
    Authenticate ParentUser only.
    Username is normalized to uppercase to match creation/login forms.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        username = (username or "").strip().upper()
        if not username or not password:
            return None

        user = ParentUser.objects.filter(username__iexact=username).first()
        if user is None:
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            logger.info("Parent login success for %s", username)
            return user

        logger.warning("Parent login failed for %s", username)
        return None

    def get_user(self, user_id):
        try:
            user = ParentUser.objects.get(pk=user_id)
        except ParentUser.DoesNotExist:
            return None
        return user if self.user_can_authenticate(user) else None