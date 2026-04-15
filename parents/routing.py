from django.urls import re_path

from .consumers import ParentChatConsumer, ParentNotificationConsumer


websocket_urlpatterns = [
    re_path(r"^ws/parents/chat/(?P<room_id>\d+)/$", ParentChatConsumer.as_asgi()),
    re_path(r"^ws/parents/notifications/$", ParentNotificationConsumer.as_asgi()),
]
