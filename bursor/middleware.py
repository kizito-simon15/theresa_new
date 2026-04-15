# bursor/middleware.py
from django.http import HttpResponse
from django.utils.deprecation import MiddlewareMixin

FINANCE_PREFIX = "/finance/"
BURSOR_PREFIX = "/bursor"

def _is_bursor(user) -> bool:
    return (
        getattr(user, "bursoruser", None) is not None
        or user.groups.filter(name__in=["Bursor", "Bursar"]).exists()
    )  # Removed 'or user.is_superuser' to exclude superusers

class BursorFinanceRedirectMiddleware(MiddlewareMixin):
    def process_request(self, request):
        user = getattr(request, "user", None)
        if not (user and user.is_authenticated):
            return None
        path = request.get_full_path()
        if path.startswith(BURSOR_PREFIX + FINANCE_PREFIX):
            return None
        if path.startswith(FINANCE_PREFIX) and _is_bursor(user):
            target = BURSOR_PREFIX + path
            res = HttpResponse(status=307)
            res["Location"] = target
            return res
        return None