"""Stable source identity, independent of display metadata."""
from pathlib import Path
import os
from urllib.parse import urlsplit, urlunsplit, parse_qs, unquote

PREFIXES = ('youtube:', 'local:', 'url:', 'query:', 'legacy:', 'unresolved:')

def track_id(data) -> str:
    if isinstance(data, str):
        if data.startswith(PREFIXES):
            return data
        data = {'video_id': data}
    explicit = data.get('track_id')
    if explicit and str(explicit).startswith(PREFIXES):
        return str(explicit)
    video = str(data.get('video_id') or data.get('videoId') or '').strip()
    if video and (video.startswith(('http://','https://','file://')) or Path(video).is_absolute()):
        return track_id({'stream_url':video})
    if video:
        return video if video.startswith(PREFIXES) else 'youtube:' + video
    source = str(data.get('file_path') or data.get('stream_url') or data.get('url') or data.get('webpage_url') or '').strip()
    query = str(data.get('query') or '').strip()
    for value in (source, query):
        if not value:
            continue
        parts = urlsplit(value)
        if parts.scheme == 'file' or Path(value).is_absolute() or (not parts.scheme and Path(value).suffix.lower() in {'.mp3','.flac','.m4a','.wav','.ogg','.opus','.webm','.aac'}):
            raw = unquote(parts.path) if parts.scheme == 'file' else value
            return 'local:' + os.path.normcase(str(Path(raw).expanduser().resolve()))
        if parts.scheme.lower() in ('http', 'https'):
            host = (parts.hostname or '').lower()
            vid = parse_qs(parts.query).get('v', [''])[0]
            if host in ('youtube.com','www.youtube.com','music.youtube.com','m.youtube.com') and vid:
                return 'youtube:' + vid
            if host == 'youtu.be' and parts.path.strip('/'):
                return 'youtube:' + parts.path.strip('/')
            netloc = host
            if parts.port and not (parts.scheme.lower() == 'https' and parts.port == 443 or parts.scheme.lower() == 'http' and parts.port == 80):
                netloc += ':' + str(parts.port)
            return 'url:' + urlunsplit((parts.scheme.lower(), netloc, parts.path or '/', parts.query, ''))
    query = query or source
    if query:
        return 'query:' + ' '.join(query.split()).casefold()
    raise ValueError('Нельзя определить источник трека без ID, пути, URL или запроса')

def compatible_id(value):
    return track_id(value)


def playable_source(data):
    """Recover a source without sending a namespaced ID as a search query."""
    identity = data.get('track_id') or ''
    if identity.startswith('local:'):
        return identity[len('local:'):]
    if identity.startswith('url:'):
        return identity[len('url:'):]
    video = data.get('video_id') or ''
    if video and not str(video).startswith(PREFIXES):
        return 'https://www.youtube.com/watch?v=' + video
    if identity.startswith('youtube:'):
        return 'https://www.youtube.com/watch?v=' + identity[len('youtube:'):]
    return data.get('stream_url') or data.get('query') or ''
