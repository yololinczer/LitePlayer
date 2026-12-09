"""Playback policy; importing this module never imports or creates native audio."""
import logging
import os
from pathlib import Path
import platform
import sys
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)
POLICIES = ('auto', 'legacy', 'native')
DEFAULT_POLICY = 'auto'


def policy(value=None):
    """Environment > stored preference > certified release default."""
    raw = os.environ.get('LITEPLAYER_AUDIO_BACKEND', value or DEFAULT_POLICY)
    if isinstance(raw, str) and raw.strip().lower() in POLICIES:
        return raw.strip().lower()
    logger.warning('Invalid audio backend policy %r; using Automatic', raw)
    return DEFAULT_POLICY


def local_path(value):
    value = os.fspath(value)
    if value.lower().startswith('file:'):
        try:
            parsed = urlsplit(value)
        except ValueError:
            return None
        if parsed.netloc not in ('', 'localhost') or parsed.query or parsed.fragment:
            return None
        return unquote(parsed.path)
    return None if '://' in value else value


def native_candidate(value):
    path = local_path(value)
    return path is not None and Path(path).suffix.lower() in ('.m4a', '.mp4')


def certified_platform():
    """Conservative rollout scope, not a claim of general Linux support."""
    try:
        release = platform.freedesktop_os_release()
        return (sys.platform == 'linux' and platform.machine() == 'x86_64'
                and sys.version_info[:2] == (3, 14)
                and release.get('ID') == 'fedora' and release.get('VERSION_ID') == '44')
    except OSError:
        return False


def runtime_compatibility(module):
    """Passive library/version inspection on the bounded preparation worker."""
    import ctypes
    if not certified_platform() or module.ENGINE_GENERATION != 'audio-engine-v2':
        raise RuntimeError('NativePlatformUncertified')
    if not module.headers_match_runtime():
        raise RuntimeError('NativeAbiMismatch')
    versions = {}
    for name, major in [('avformat', 62), ('avcodec', 62), ('avutil', 60), ('swresample', 6)]:
        library = ctypes.CDLL(f'lib{name}.so.{major}')
        function = getattr(library, name + '_version')
        function.restype = ctypes.c_uint
        version = function()
        if version >> 16 != major:
            raise RuntimeError('NativeAbiMismatch')
        versions[name] = version
        if name == 'avutil':
            library.av_version_info.restype = ctypes.c_char_p
            if library.av_version_info().decode() != '8.1.3':
                raise RuntimeError('NativeVersionUncertified')
    library = ctypes.CDLL('libpipewire-0.3.so.0')
    library.pw_get_library_version.restype = ctypes.c_char_p
    versions['pipewire'] = library.pw_get_library_version().decode()
    if versions['pipewire'] != '1.6.9':
        raise RuntimeError('NativeVersionUncertified')
    return versions


def remote_candidate(info):
    """Provider authority only. Actual media eligibility requires native probe."""
    from services.playback_source_refresh import LogicalPlaybackSource
    from core.canonical_tracks import Provider
    source = getattr(info, 'remote_source', None)
    return (isinstance(source, LogicalPlaybackSource)
            and source.identity.provider in (Provider.YOUTUBE, Provider.YTMUSIC)
            and getattr(info, 'url', '').startswith(('https://', 'http://')))


def remote_matches_probe(info, capability):
    """Known provider facts may reject a conflict; only native probe grants eligibility."""
    facts = dict(info.remote_source.characteristics)
    if facts.get('ext', 'm4a') not in ('m4a', 'mp4', 'mov'):
        return False
    if facts.get('acodec', 'mp4a.40.2') not in ('mp4a.40.2', 'aac'):
        return False
    try:
        return all(key not in facts or float(facts[key]) == actual for key, actual in
                   [('asr', capability.sample_rate), ('audio_channels', capability.channels)])
    except (TypeError, ValueError, OverflowError):
        return False
