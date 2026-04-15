from django.db import models


class SentSMS(models.Model):
    RECIPIENT_CHOICES = [
        ("guardian", "Guardian"),
        ("staff", "Staff"),
        ("other", "Other"),
    ]

    STATUS_CHOICES = [
        ("Sent", "Sent"),
        ("Failed", "Failed"),
    ]

    dest_addr = models.CharField("Destination (+255...)", max_length=16, db_index=True)
    first_name = models.CharField(max_length=50, blank=True, default="")
    last_name = models.CharField(max_length=50, blank=True, default="")
    message = models.TextField()

    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default="Sent",
        db_index=True,
    )
    sent_date = models.DateTimeField(auto_now_add=True, db_index=True)

    recipient_type = models.CharField(
        max_length=10,
        choices=RECIPIENT_CHOICES,
        default="guardian",
    )

    network = models.CharField(max_length=50, blank=True, default="")
    source_addr = models.CharField(max_length=50, default="ST.TH-AVILA")
    length = models.PositiveIntegerField(default=0)
    sms_count = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-sent_date"]
        indexes = [
            models.Index(fields=["dest_addr"]),
            models.Index(fields=["sent_date"]),
            models.Index(fields=["status"]),
        ]
        permissions = [
            ("send_sms", "Can send SMS"),
            ("check_sms_balance", "Can check SMS balance"),
        ]

    def save(self, *args, **kwargs):
        self.length = len(self.message or "")
        self.sms_count = ((self.length - 1) // 160) + 1 if self.length else 0
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        name = f"{self.first_name} {self.last_name}".strip() or "N/A"
        return f"{name} - {self.dest_addr} ({self.status})"