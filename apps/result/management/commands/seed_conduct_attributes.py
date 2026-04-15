# apps/result/management/commands/seed_conduct_attributes.py
from django.core.management.base import BaseCommand
from apps.result.models import ConductAttribute

DEFAULTS = [
    ("discipline",  "Nidhamu / Discipline"),
    ("cooperation", "Ushirikiano / Cooperation"),
    ("manual",      "Kazi za Mikono / Manual Work"),
    ("cleanliness", "Usafi / Cleanliness"),
    ("punctuality", "Utimilifu wa Wakati / Punctuality"),
    ("respect",     "Heshima / Respect"),
    ("honesty",     "Uaminifu / Honesty"),
    ("games",       "Michezo & Vilabu / Games & Clubs"),
]

class Command(BaseCommand):
    help = "Seed default Conduct Attributes for result cards"

    def handle(self, *args, **kwargs):
        created = 0
        for idx, (code, name) in enumerate(DEFAULTS):
            _, was_created = ConductAttribute.objects.get_or_create(
                code=code, defaults={"name": name, "order": idx, "active": True}
            )
            created += int(was_created)
        self.stdout.write(self.style.SUCCESS(f"Seeded attributes. New: {created}"))
