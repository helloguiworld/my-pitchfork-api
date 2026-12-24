import os

from django.core.cache import cache
from django.db.utils import OperationalError, ProgrammingError

from .models import Flag

_CACHE_KEY_PREFIX = 'infra:flag:'
_CACHE_MISS = object()
_FLAG_NOT_FOUND = '__flag_not_found__'
_DEFAULT_CACHE_TTL_SECONDS = 60


def _get_cache_ttl() -> int:
    raw = os.environ.get('FLAG_CACHE_TTL')
    if not raw:
        return _DEFAULT_CACHE_TTL_SECONDS
    try:
        ttl = int(raw)
        return ttl if ttl >= 0 else _DEFAULT_CACHE_TTL_SECONDS
    except ValueError:
        return _DEFAULT_CACHE_TTL_SECONDS


def get_flag_cache_key(name: str) -> str:
    return f'{_CACHE_KEY_PREFIX}{name}'


def invalidate_flag_cache(name: str) -> None:
    cache.delete(get_flag_cache_key(name))


def is_flag_enabled(name: str, default: bool = False) -> bool:
    """
    Return whether the given internal flag is enabled.

    Uses Django's cache with a short TTL (default 60s) and signal-based
    invalidation on save/delete. Falls back to `default` if the flag does not
    exist or if the database table is not yet migrated.

    Security controls must never be gated behind flags.
    """
    cache_key = get_flag_cache_key(name)
    cached = cache.get(cache_key, _CACHE_MISS)
    if cached is not _CACHE_MISS:
        return default if cached == _FLAG_NOT_FOUND else bool(cached)

    try:
        value = (
            Flag.objects.filter(name=name)
            .values_list('enabled', flat=True)
            .first()
        )
    except (OperationalError, ProgrammingError):
        return default

    ttl = _get_cache_ttl()
    if value is None:
        cache.set(cache_key, _FLAG_NOT_FOUND, timeout=ttl)
        return default

    cache.set(cache_key, bool(value), timeout=ttl)
    return bool(value)
