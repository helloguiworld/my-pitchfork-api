from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .flags import invalidate_flag_cache
from .models import Flag


@receiver(pre_save, sender=Flag)
def invalidate_old_flag_name_on_rename(sender, instance, **kwargs):
    if not instance.pk:
        return
    previous_name = (
        Flag.objects.filter(pk=instance.pk)
        .values_list('name', flat=True)
        .first()
    )
    if previous_name and previous_name != instance.name:
        invalidate_flag_cache(previous_name)


@receiver(post_save, sender=Flag)
def invalidate_flag_on_save(sender, instance, **kwargs):
    invalidate_flag_cache(instance.name)


@receiver(post_delete, sender=Flag)
def invalidate_flag_on_delete(sender, instance, **kwargs):
    invalidate_flag_cache(instance.name)
