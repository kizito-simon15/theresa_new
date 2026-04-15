from django.core.management import BaseCommand
from django.db import transaction
from apps.result.models import ConductAttribute

ATTRS = [
    (1,  "Bidii katika masomo"),
    (2,  "Kushiriki katika michezo na shughuli zote za utamaduni"),
    (3,  "Kupenda, kuthamini na kuheshimu kazi"),
    (4,  "Uangalifu wa mali binafsi, za umma na mali za watu wengine"),
    (5,  "Uelewano na ushirikiano; heshima kwa wenzake, walimu, wafanyakazi na wananchi kwa ujumla"),
    (6,  "Ubora wa kazi; nia ya kufanya kazi kwa bidii, juhudi na maarifa"),
    (7,  "Utii wa sheria na kufuata maagizo yaliyotolewa hata kama yeye binafsi hayapendi"),
    (8,  "Usafi binafsi na wa mazingira"),
    (9,  "Ana sifa za uongozi; wenzake wanamtegemea kutafuta ushauri kutoka kwake na kuvutiwa kufuata uongozi wake; anajitolea kuongoza wenzake"),
    (10, "Kuongea lugha ya Kiingereza"),
]

def code_for(order: int) -> str:
    # short, human, unique
    return f"TB{order:02d}"

class Command(BaseCommand):
    help = "Backfill unique codes on ConductAttribute and seed default Tabia na Kazi items."

    @transaction.atomic
    def handle(self, *args, **opts):
        # 1) Backfill missing/blank codes on existing rows
        changed = 0
        taken = set(
            ConductAttribute.objects.exclude(code__isnull=True).exclude(code="").values_list("code", flat=True)
        )
        for a in ConductAttribute.objects.all():
            if not a.code:
                # try deterministic code by order; if taken, fall back to TBxx-<pk>
                base = code_for(a.order or 0) if a.order else f"TB{a.pk:02d}"
                code = base if base not in taken else f"{base}-{a.pk}"
                a.code = code
                a.save(update_fields=["code"])
                taken.add(code)
                changed += 1

        # 2) Seed defaults by *code* so it’s idempotent
        created = 0
        updated = 0
        for order, name in ATTRS:
            code = code_for(order)
            obj, was_created = ConductAttribute.objects.update_or_create(
                code=code,
                defaults={"name": name, "order": order, "active": True},
            )
            created += int(was_created)
            updated += int(not was_created)

        self.stdout.write(self.style.SUCCESS(
            f"Done. Backfilled codes: {changed}, created: {created}, updated: {updated}."
        ))
