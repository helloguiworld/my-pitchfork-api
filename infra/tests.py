import uuid

from django.contrib import admin
from django.core.cache import cache
from django.test import TestCase

from .flags import is_flag_enabled
from .models import Flag


class FlagTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_uuid_primary_key(self):
        flag = Flag.objects.create(name='uuid-check', enabled=True)
        self.assertIsInstance(flag.id, uuid.UUID)

    def test_missing_flag_returns_default_and_caches_miss(self):
        with self.assertNumQueries(1):
            self.assertFalse(is_flag_enabled('non-existent'))

        with self.assertNumQueries(0):
            self.assertFalse(is_flag_enabled('non-existent', default=False))
            self.assertTrue(is_flag_enabled('non-existent', default=True))

    def test_enabled_flag_is_cached(self):
        Flag.objects.create(name='new-ranking', enabled=True)

        with self.assertNumQueries(1):
            self.assertTrue(is_flag_enabled('new-ranking'))

        with self.assertNumQueries(0):
            self.assertTrue(is_flag_enabled('new-ranking'))

    def test_disabled_flag_is_cached(self):
        Flag.objects.create(name='disabled-exp', enabled=False)

        with self.assertNumQueries(1):
            self.assertFalse(is_flag_enabled('disabled-exp', default=True))

        with self.assertNumQueries(0):
            self.assertFalse(is_flag_enabled('disabled-exp', default=True))

    def test_save_invalidates_cache(self):
        flag = Flag.objects.create(name='toggle-me', enabled=False)
        self.assertFalse(is_flag_enabled('toggle-me'))

        flag.enabled = True
        flag.save()

        self.assertTrue(is_flag_enabled('toggle-me'))

    def test_rename_invalidates_old_and_new_cache_keys(self):
        flag = Flag.objects.create(name='old-name', enabled=True)
        self.assertTrue(is_flag_enabled('old-name'))

        flag.name = 'new-name'
        flag.save()

        self.assertFalse(is_flag_enabled('old-name'))
        self.assertTrue(is_flag_enabled('new-name'))

    def test_delete_invalidates_cache(self):
        flag = Flag.objects.create(name='temp-flag', enabled=True)
        self.assertTrue(is_flag_enabled('temp-flag'))

        flag.delete()

        self.assertFalse(is_flag_enabled('temp-flag'))

    def test_registered_in_admin(self):
        self.assertIn(Flag, admin.site._registry)
