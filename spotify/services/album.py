import requests
from django.utils import timezone
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.db.models.deletion import ProtectedError
from datetime import timedelta
from ..exceptions import InvalidSpotifyToken, SpotifyResponseException
from . import get_spotify_token
from ..models import Album, Search, Track
from ..serializers import AlbumCompleteSerializer

MAX_ALBUM_STORAGE_TIME = timedelta(hours=12)
DEFAULT_OLD_ALBUMS_DAYS = 1
DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE = 100

def clean_album(album):
    return {
        'id': album['id'],
        'name': album['name'],
        'type': album['album_type'],
        'cover': album['images'][0]['url'],
        'artists': [artist['name'] for artist in album['artists']],
        'date': album['release_date'],
        'tracks_count': album['total_tracks'],
        'total_tracks': album['total_tracks'],
        'tracks': [{
            'id': track['id'],
            'name': track['name'],
            'artists': [artist['name'] for artist in track['artists']],
            'explicit': track['explicit'],
            'number': index+1,
        } for index, track in enumerate(album['tracks']['items'])],
    }

def save_album(album_data):
    album = clean_album(album_data)
    tracks = album.pop('tracks')
    
    explicit = any(track['explicit'] for track in tracks)
    album['explicit'] = explicit
    
    saved_album, _ = Album.objects.update_or_create(
        id=album['id'],
        defaults={
            'id': album['id'],
            'data': album,
        }
    )
    
    for track in tracks:
        Track.objects.update_or_create(
            id=track['id'],
            defaults={
                'id': track['id'],
                'album': saved_album,
                'data': track,
            }
        )
    
    return saved_album

def get_album(id):
    try:
        album = Album.objects.get(id=id)
        print('----last update:', album.updated_at)
        print('----time now:   ', timezone.now())
        if timezone.now() - album.updated_at < MAX_ALBUM_STORAGE_TIME:
            print(f'GOT STORED ALBUM {album}')
            album_serializer = AlbumCompleteSerializer(album)
            return album_serializer.data['data']
    except Album.DoesNotExist:
        print(f'NEW ALBUM {id}')
        pass

    try:
        access_token = get_spotify_token()
    except Exception as e:
        raise e

    headers = {
        'Authorization': f'Bearer {access_token}'
    }
    album_url = f'https://api.spotify.com/v1/albums/{id}'
    response = requests.get(album_url, headers=headers)
    
    if response.status_code == 200:
        album_result = response.json()
        saved_album = save_album(album_result)
        print('SAVED ALBUM')
        album_serializer = AlbumCompleteSerializer(saved_album)
        return album_serializer.data['data']
    elif response.status_code == 401:
        raise InvalidSpotifyToken
    else:
        raise SpotifyResponseException(response)

def get_albums(ids):
    try:
        access_token = get_spotify_token()
    except Exception as e:
        raise e

    headers = {
        'Authorization': f'Bearer {access_token}'
    }
    ids_str = ','.join(ids)
    albums_url = f'https://api.spotify.com/v1/albums?ids={ids_str}'
    response = requests.get(albums_url, headers=headers)
    
    if response.status_code == 200:
        return response.json()['albums']
    elif response.status_code == 401:
        raise InvalidSpotifyToken
    else:
        raise SpotifyResponseException(response)

def _get_old_albums_queryset(limit_date):
    from api.models import Review, TrackScore
    from .search import get_current_search_hours_interval

    current_search_interval = get_current_search_hours_interval()

    has_reviews = Review.objects.filter(album_id=OuterRef('pk'))
    has_track_scores = TrackScore.objects.filter(track__album_id=OuterRef('pk'))
    has_active_search = Search.objects.filter(
        albums=OuterRef('pk'),
        updated_at__gt=current_search_interval,
    )

    return (
        Album.objects.filter(updated_at__lte=limit_date)
        .exclude(Exists(has_reviews))
        .exclude(Exists(has_track_scores))
        .exclude(Exists(has_active_search))
    )


def old_albums(
    days=DEFAULT_OLD_ALBUMS_DAYS,
    detailed=False,
    clean=False,
    chunk_size=DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE,
    ignore_protected=True,
):
    now = timezone.now()
    limit_date = now - timezone.timedelta(days=days)
    albums_to_delete = _get_old_albums_queryset(limit_date)

    count = albums_to_delete.count()
    response_data = {
        'days': days,
        'now': now,
        'limit': limit_date,
        'count': count,
    }

    if detailed:
        response_data['albums'] = [
            data.get('name', '') if isinstance(data, dict) else ''
            for data in albums_to_delete.values_list('data', flat=True)
        ]

    if clean:
        effective_chunk_size = max(
            1, int(chunk_size if chunk_size is not None else DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE)
        )
        deleted_albums = 0
        deleted_cascade_total = 0
        skipped_count = 0
        last_pk = None

        while True:
            batch_qs = _get_old_albums_queryset(limit_date).order_by('pk')
            if last_pk is not None:
                batch_qs = batch_qs.filter(pk__gt=last_pk)
            batch_pks = list(batch_qs.values_list('pk', flat=True)[:effective_chunk_size])
            if not batch_pks:
                break
            last_pk = batch_pks[-1]

            try:
                with transaction.atomic():
                    deleted_total, deleted_by_model = Album.objects.filter(
                        pk__in=batch_pks
                    ).delete()
                    deleted_albums += deleted_by_model.get(Album._meta.label, 0)
                    deleted_cascade_total += deleted_total
            except ProtectedError:
                if not ignore_protected:
                    raise
                for album_pk in batch_pks:
                    try:
                        with transaction.atomic():
                            deleted_total, deleted_by_model = Album.objects.filter(
                                pk=album_pk
                            ).delete()
                            deleted_albums += deleted_by_model.get(Album._meta.label, 0)
                            deleted_cascade_total += deleted_total
                    except ProtectedError:
                        skipped_count += 1

        response_data['deleted_count'] = deleted_albums
        response_data['deleted_cascade_count'] = deleted_cascade_total
        response_data['skipped_count'] = skipped_count

    return response_data


def old_albums_safe(
    days=DEFAULT_OLD_ALBUMS_DAYS,
    detailed=False,
    clean=False,
    chunk_size=DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE,
):
    return old_albums(
        days=days,
        detailed=detailed,
        clean=clean,
        chunk_size=chunk_size,
        ignore_protected=True,
    )