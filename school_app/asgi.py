import os

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from django.core.asgi import get_asgi_application
from django.urls import path

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "school_app.settings")

django_asgi_app = get_asgi_application()

from meetings.consumers import VideoCallConsumer
from parents.routing import websocket_urlpatterns as parents_websocket_urlpatterns

websocket_urlpatterns = [
    path("ws/video_call/<str:room_name>/", VideoCallConsumer.as_asgi()),
    *parents_websocket_urlpatterns,
]

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": AllowedHostsOriginValidator(
            AuthMiddlewareStack(
                URLRouter(websocket_urlpatterns)
            )
        ),
    }
)