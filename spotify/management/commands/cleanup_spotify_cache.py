from django.core.management.base import BaseCommand

from spotify.services.album import (
    DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE,
    DEFAULT_OLD_ALBUMS_DAYS,
    old_albums,
)
from spotify.services.search import (
    DEFAULT_OLD_SEARCHES_DAYS,
    DEFAULT_SEARCH_CLEANUP_CHUNK_SIZE,
    old_searches,
)


class Command(BaseCommand):
    help = "Clean up expired Spotify Search and unreviewed Album cache records."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=DEFAULT_OLD_SEARCHES_DAYS,
            help=(
                "Minimum age in days since last update for records to be eligible "
                f"(default: {DEFAULT_OLD_SEARCHES_DAYS})."
            ),
        )
        parser.add_argument(
            "--clean",
            action="store_true",
            default=False,
            help="Actually delete eligible records. Without this flag, runs in dry-run mode.",
        )
        parser.add_argument(
            "--detailed",
            action="store_true",
            default=False,
            help="Include lists of eligible search queries and album names in the output.",
        )
        parser.add_argument(
            "--search-chunk-size",
            type=int,
            default=DEFAULT_SEARCH_CLEANUP_CHUNK_SIZE,
            help=f"Batch size for Search deletion (default: {DEFAULT_SEARCH_CLEANUP_CHUNK_SIZE}).",
        )
        parser.add_argument(
            "--album-chunk-size",
            type=int,
            default=DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE,
            help=f"Batch size for Album deletion (default: {DEFAULT_ALBUM_CLEANUP_CHUNK_SIZE}).",
        )

    def handle(self, *args, **options):
        days = max(0, options["days"])
        clean = options["clean"]
        detailed = options["detailed"]
        search_chunk_size = max(1, options["search_chunk_size"])
        album_chunk_size = max(1, options["album_chunk_size"])
        mode = "CLEAN" if clean else "DRY-RUN"

        self.stdout.write(
            f"[cleanup_spotify_cache] mode={mode} days={days} "
            f"search_chunk_size={search_chunk_size} album_chunk_size={album_chunk_size}"
        )

        # Clean searches first so albums only referenced by expired searches become eligible.
        searches_result = old_searches(
            days=days,
            detailed=detailed,
            clean=clean,
            chunk_size=search_chunk_size,
        )
        self.stdout.write(
            f"[searches] eligible={searches_result['count']} "
            f"deleted={searches_result.get('deleted_count', 0)} "
            f"cascade_total={searches_result.get('deleted_cascade_count', 0)}"
        )

        albums_result = old_albums(
            days=days if days is not None else DEFAULT_OLD_ALBUMS_DAYS,
            detailed=detailed,
            clean=clean,
            chunk_size=album_chunk_size,
        )
        self.stdout.write(
            f"[albums] eligible={albums_result['count']} "
            f"deleted={albums_result.get('deleted_count', 0)} "
            f"cascade_total={albums_result.get('deleted_cascade_count', 0)} "
            f"skipped={albums_result.get('skipped_count', 0)}"
        )

        if detailed:
            if searches_result.get("searches"):
                self.stdout.write(f"[searches:list] {searches_result['searches']}")
            if albums_result.get("albums"):
                self.stdout.write(f"[albums:list] {albums_result['albums']}")

        self.stdout.write(self.style.SUCCESS("[cleanup_spotify_cache] done"))
