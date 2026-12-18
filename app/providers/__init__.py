from .base import MediaServerProvider
from .plex_provider import PlexProvider
from .jellyfin_provider import JellyfinProvider


def get_media_server_provider(name=None):
    """Factory returning the active MediaServerProvider (PlexProvider or JellyfinProvider)."""
    if not name:
        try:
            import features
            name = features.get_features().get("media_server", "jellyfin")
        except Exception:
            name = "plex"
    if str(name).strip().lower() == "jellyfin":
        return JellyfinProvider()
    return PlexProvider()


__all__ = [
    "MediaServerProvider",
    "PlexProvider",
    "JellyfinProvider",
    "get_media_server_provider",
]
