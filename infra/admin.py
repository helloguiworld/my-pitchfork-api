from django.contrib import admin

from .models import Flag


@admin.register(Flag)
class FlagAdmin(admin.ModelAdmin):
    list_display = ('name', 'enabled', 'updated_at')
    list_editable = ('enabled',)
    list_filter = ('enabled',)
    search_fields = ('name',)
    readonly_fields = ('id', 'created_at', 'updated_at')
    fields = ('id', 'name', 'enabled', 'created_at', 'updated_at')
