import uuid

from django.db import models


class Flag(models.Model):
    """
    Internal flag for toggling non-security application logic and experiments
    from the Django Admin without redeploying.

    Security controls must never be governed by flags.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.SlugField(
        max_length=100,
        unique=True,
        db_index=True,
        help_text='Unique slug identifier used in code (e.g. use-new-ranking).',
    )
    enabled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Flag'
        verbose_name_plural = 'Flags'

    def __str__(self):
        status = 'ON' if self.enabled else 'OFF'
        return f'{self.name} ({status})'
