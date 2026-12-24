import requests
from django.db import transaction
from django.utils import timezone
from ..exceptions import InvalidSpotifyToken, SpotifyResponseException
from ..services import get_spotify_token
from ..serializers import SearchSummarySerializer
from ..models import Album, Search
from .album import get_albums, save_album

# MAX_SEARCH_STORAGE_TIME = timedelta(minutes=5)
SEARCH_HOURS_INTERVAL = 8
DEFAULT_OLD_SEARCHES_DAYS = 1
DEFAULT_SEARCH_CLEANUP_CHUNK_SIZE = 500

def get_current_search_hours_interval():
    now = timezone.now()
    # print('----now        :     ', now)
    hour = (now.hour // SEARCH_HOURS_INTERVAL) * SEARCH_HOURS_INTERVAL
    current_interval = now.replace(hour=hour, minute=1, second=0, microsecond=0)
    return current_interval

# def get_current_search_hour_interval():
#     now = timezone.now()
#     # print('----now        :     ', now)
#     if now.minute <= 1 and now.second < 30:
#         current_interval = (now - timezone.timedelta(hours=1)).replace(minute=1, second=30, microsecond=0)
#     else:
#         current_interval = now.replace(minute=1, second=30, microsecond=0)
#     return current_interval

def is_in_valid_search_interval(last_update):
    current_interval = get_current_search_hours_interval()
    print('----last update:     ', last_update)
    print('----current interval:', current_interval)
    return current_interval < last_update

def save_search(q, albums):
    search, _ = Search.objects.update_or_create(q=q)
    search.albums.set(albums)
    search.save()
    return search

def search_albums(q):
    try:
        search = Search.objects.get(q=q)
        if is_in_valid_search_interval(search.updated_at):
            print(f'GOT STORED SEARCH {q}')
            s_s = SearchSummarySerializer(search)
            return s_s.data['albums']
    except Search.DoesNotExist:
        print(f'NEW SEARCH {q}')
        pass

    try:
        access_token = get_spotify_token()
    except Exception as e:
        raise e
    
    headers = {
        'Authorization': f'Bearer {access_token}'
    }
    search_url = f'https://api.spotify.com/v1/search?q={q}&type=album&limit=20'
    response = requests.get(search_url, headers=headers)
    
    if response.status_code == 200:
        search_results = response.json()
        
        album_ids = [album['id'] for album in search_results['albums']['items']]
        album_ids.reverse()
        albums_datas = get_albums(album_ids)
        
        saved_albums = []
        for album in albums_datas:
            saved_album = save_album(album)
            saved_albums.append(saved_album)

        saved_search = save_search(q, saved_albums)
        print(f'SAVED SEARCH {q}')
        
        s_s = SearchSummarySerializer(saved_search)
        return s_s.data['albums']
    elif response.status_code == 401:
        raise InvalidSpotifyToken
    else:
        raise SpotifyResponseException(response)

def old_searches(
    days=DEFAULT_OLD_SEARCHES_DAYS,
    detailed=False,
    clean=False,
    chunk_size=DEFAULT_SEARCH_CLEANUP_CHUNK_SIZE,
):
    now = timezone.now()
    limit_date = now - timezone.timedelta(days=days)
    searches_to_delete = Search.objects.filter(updated_at__lte=limit_date)

    count = searches_to_delete.count()
    response_data = {
        'days': days,
        'now': now,
        'limit': limit_date,
        'count': count,
    }

    if detailed:
        response_data['searches'] = list(
            searches_to_delete.values_list('q', flat=True)
        )

    if clean:
        effective_chunk_size = max(
            1, int(chunk_size if chunk_size is not None else DEFAULT_SEARCH_CLEANUP_CHUNK_SIZE)
        )
        deleted_searches = 0
        deleted_cascade_total = 0
        last_pk = None

        while True:
            batch_qs = Search.objects.filter(updated_at__lte=limit_date).order_by('pk')
            if last_pk is not None:
                batch_qs = batch_qs.filter(pk__gt=last_pk)
            batch_pks = list(batch_qs.values_list('pk', flat=True)[:effective_chunk_size])
            if not batch_pks:
                break
            last_pk = batch_pks[-1]

            with transaction.atomic():
                deleted_total, deleted_by_model = Search.objects.filter(
                    pk__in=batch_pks
                ).delete()
                deleted_searches += deleted_by_model.get(Search._meta.label, 0)
                deleted_cascade_total += deleted_total

        response_data['deleted_count'] = deleted_searches
        response_data['deleted_cascade_count'] = deleted_cascade_total

    return response_data
