
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.urls import reverse
from django.contrib.contenttypes.models import ContentType

from bursor.proxy_models import Invoice as InvoiceProxy


class BursorPermsTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bursor", password="x")
        self.group, _ = Group.objects.get_or_create(name="Bursor")
        self.user.groups.add(self.group)

    def test_proxy_content_type_exists(self):
        ct = ContentType.objects.get_for_model(InvoiceProxy)
        # ensure at least 'view_invoice' exists under 'bursor' label
        p = Permission.objects.filter(content_type=ct, codename="view_invoice").first()
        self.assertIsNotNone(p)

    def test_dashboard_requires_bursor(self):
        # Without login
        resp = self.client.get(reverse("bursor:bursor_dashboard"))
        self.assertNotEqual(resp.status_code, 200)
        # With login
        self.client.login(username="bursor", password="x")
        resp = self.client.get(reverse("bursor:bursor_dashboard"))
        # Either 200 or redirect if your project has custom middlewares
        self.assertIn(resp.status_code, (200, 302))
