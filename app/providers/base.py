from abc import ABC, abstractmethod


class MediaServerProvider(ABC):
    """Unified interface for media server backends (Plex & Jellyfin)."""

    name = "base"
    display_name = "Media Server"
    port = 8096
    container_name = "media_center_jellyfin"
    service_dir_name = "jellyfin"
    compose_service_name = "jellyfin"

    @abstractmethod
    def is_configured(self):
        pass

    @abstractmethod
    def is_online(self):
        pass

    @abstractmethod
    def get_integration_info(self, running=False):
        pass

    @abstractmethod
    def get_player_url(self, host="localhost"):
        pass

    @abstractmethod
    def refresh_library(self, category=None):
        pass

    @abstractmethod
    def empty_trash(self, category=None):
        pass

    @abstractmethod
    def get_active_session_ids(self):
        pass

    @abstractmethod
    def get_watched_movies(self):
        """Returns list of normalized watched/rated movie dicts:
        {item_id, title, year, tmdb_id, imdb_id, external_guid, view_count, last_viewed_ts, last_rated_ts, rating, added_at}."""
        pass

    @abstractmethod
    def configure_network(self, advertise_url, hostname=None):
        pass
