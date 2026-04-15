from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.decorators import login_required
from django.urls import include, path

import debug_toolbar

from accounts.views import PortalLoginView, index
from apps.corecode.views import IndexView

urlpatterns = [
    path("", index, name="root"),  # Hii sasa ndiyo public index ya kwanza
    path("welcome/", index, name="public-index"),
    path("login/", PortalLoginView.as_view(), name="portal-login"),
    path("home/", login_required(IndexView.as_view()), name="home-index"),

    path("admin/", admin.site.urls),
    path("__debug__/", include(debug_toolbar.urls)),

    path("accounts/", include("accounts.urls")),
    path("accounts/", include("django.contrib.auth.urls")),

    path("student/", include("apps.students.urls")),
    path("staff/", include("apps.staffs.urls")),
    path("finance/", include("apps.finance.urls")),
    path("event/", include("event.urls")),
    path("result/", include("apps.result.urls")),
    path("school_properties/", include("school_properties.urls")),
    path("library/", include("library.urls")),
    path("dashboard/", include("dashboard.urls")),
    path("expenditures/", include("expenditures.urls")),
    path("location/", include("location.urls")),
    path("duty/", include("duty.urls")),
    path("meetings/", include("meetings.urls")),
    path("sms/", include("sms.urls")),

    path("bursor/", include(("bursor.urls", "bursor"), namespace="bursor")),
    path("teachers/", include(("teachers.urls", "teachers"), namespace="teachers")),
    path("academic/", include(("academic.urls", "academic"), namespace="academic")),
    path("secretary/", include(("secretary.urls", "secretary"), namespace="secretary")),
    path("headteacher/", include(("headteacher.urls", "headteacher"), namespace="headteacher")),
    path("parents/", include(("parents.urls", "parents"), namespace="parents")),

    path("content/", include(("content.urls", "content"), namespace="content")),
    path("core/", include("apps.corecode.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)