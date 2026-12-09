"""CORR0: real containers, family-specific tags and production scanner regressions."""
import hashlib
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
import wave

import mutagen
from mutagen._vorbis import VCommentDict
from mutagen.asf import ASFTags
from mutagen.id3 import ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK
from mutagen.mp4 import MP4Tags
import pytest

from core.local_library import LibraryStore, SUPPORTED_EXTENSIONS
from services.library_service import LibraryScanner, read_metadata


ROOT = Path(__file__).resolve().parents[1]
RETAINED = ROOT / 'perf/results/audit/fixtures/missing-tags.flac'
RETAINED_SHA = '988229e4ce32dbf20289fbbecee9f46621d34df3d63834b06598231aa6a822c5'
TAGGED_EXTENSIONS = ('.flac', '.mp3', '.m4a', '.wav', '.ogg', '.opus', '.wma')
VALUES = dict(title=['Title'], artist=['Artist'], album=['Album'], albumartist=['Band'],
              tracknumber=['3/12'], discnumber=['2/4'], date=['2020'], genre=['Rock'])


@pytest.fixture(scope='module')
def audio_templates(tmp_path_factory):
    """Tiny test-only audio. Never changes a PERF0 dataset or the retained fixture."""
    directory = tmp_path_factory.mktemp('corr0-formats')
    base = directory / 'base.wav'
    with wave.open(str(base), 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0\0' * 8000)
    codecs = {'.flac': 'flac', '.mp3': 'libmp3lame', '.m4a': 'aac', '.aac': 'aac',
              '.ogg': 'libvorbis', '.opus': 'libopus', '.wma': 'wmav2'}
    assert set(codecs) | {'.wav'} == SUPPORTED_EXTENSIONS
    for ext, codec in codecs.items():
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(base),
                        '-map_metadata', '-1', '-fflags', '+bitexact', '-flags:a', '+bitexact',
                        '-c:a', codec, str(directory / ('base' + ext))],
                       check=True, capture_output=True, timeout=15)
    return directory


def write_tags(path, values):
    media = mutagen.File(path)
    if media.tags is None:
        media.add_tags()
    tags = media.tags
    if isinstance(tags, ID3):
        frames = dict(title=TIT2, artist=TPE1, album=TALB, albumartist=TPE2,
                      tracknumber=TRCK, discnumber=TPOS, date=TDRC, genre=TCON)
        for field, value in values.items():
            tags.add(frames[field](encoding=3, text=value))
    elif isinstance(tags, MP4Tags):
        keys = dict(title='\xa9nam', artist='\xa9ART', album='\xa9alb', albumartist='aART',
                    date='\xa9day', genre='\xa9gen')
        for field, value in values.items():
            if field in ('tracknumber', 'discnumber'):
                tags['trkn' if field == 'tracknumber' else 'disk'] = [tuple(map(int, value[0].split('/')))]
            else:
                tags[keys[field]] = value
    elif isinstance(tags, ASFTags):
        keys = dict(title='Title', artist='Author', album='WM/AlbumTitle',
                    albumartist='WM/AlbumArtist', tracknumber='WM/TrackNumber',
                    discnumber='WM/PartOfSet', date='WM/Year', genre='WM/Genre')
        for field, value in values.items():
            tags[keys[field]] = value
    else:
        assert isinstance(tags, VCommentDict)
        tags.update(values)
    media.save()


CASES = ('present', 'missing_title', 'missing_artist', 'missing_album', 'multiple_missing',
         'unicode', 'cyrillic', 'empty', 'duplicates')


@pytest.mark.parametrize('ext', TAGGED_EXTENSIONS)
@pytest.mark.parametrize('case', CASES)
def test_real_metadata_family_matrix(audio_templates, tmp_path, ext, case):
    path = tmp_path / ('Пустое имя' + ext)
    shutil.copyfile(audio_templates / ('base' + ext), path)
    values = dict(VALUES)
    expected = dict(title='Title', artist='Artist', album='Album', album_artist='Band',
                    track_no=3, disc_no=2, year='2020', genre='Rock', cover_url='')
    if case.startswith('missing_'):
        field = case.removeprefix('missing_')
        values.pop(field)
        expected[field] = {'title': path.stem, 'artist': 'Unknown Artist', 'album': 'Unknown Album'}[field]
    elif case == 'multiple_missing':
        values = {}
        expected.update(title=path.stem, artist='Unknown Artist', album='Unknown Album',
                        album_artist='', track_no=0, disc_no=0, year='', genre='')
    elif case in ('unicode', 'cyrillic'):
        title = 'café & 東京 — 🎵' if case == 'unicode' else 'Песня — Ёжик'
        values['title'] = [title]
        expected['title'] = title
    elif case == 'empty':
        for field in ('title', 'artist', 'album'):
            values[field] = ['']
        expected.update(title=path.stem, artist='Unknown Artist', album='Unknown Album')
    elif case == 'duplicates':
        values['title'] = ['First title', 'Second title']
        expected['title'] = 'First title'
    write_tags(path, values)
    assert mutagen.File(path).info.length > 0
    result = read_metadata(path, tmp_path / 'art')
    assert result.pop('duration') > 0
    assert result == expected


def test_retained_flac_reader(tmp_path):
    assert hashlib.sha256(RETAINED.read_bytes()).hexdigest() == RETAINED_SHA
    assert type(mutagen.File(RETAINED)).__name__ == 'FLAC'
    result = read_metadata(RETAINED, tmp_path / 'art')
    assert result == dict(title='missing-tags', artist='Unknown Artist', album='Unknown Album',
                          album_artist='Artist 13', track_no=14, disc_no=2, year='2018',
                          genre="Rock & O'Brien", duration=.025, cover_url='')


def test_retained_flac_scanner_identity_persistence_and_retry(tmp_path):
    folder = tmp_path / 'music'
    for name in ('one', 'two'):
        child = folder / name
        child.mkdir(parents=True)
        shutil.copyfile(RETAINED, child / 'missing-tags.flac')
    store = LibraryStore(tmp_path / 'library.sqlite')
    store.add_folder(folder)
    scanner = LibraryScanner(store, artwork_dir=tmp_path / 'art')
    result = scanner.scan(store.begin_scan())
    assert result['processed'] == 2 and result['errors'] == 0
    rows = LibraryStore(store.db_path).tracks('missing-tags')
    assert len(rows) == 2
    assert len({row['track_id'] for row in rows}) == 2
    assert all(row['availability'] == 'AVAILABLE' and row['error'] == '' and row['playable'] for row in rows)
    assert all(row['title'] == 'missing-tags' for row in rows)
    assert scanner.scan(store.begin_scan())['unchanged'] == 2


def test_raw_aac_without_tags(audio_templates, tmp_path):
    path = audio_templates / 'base.aac'
    assert mutagen.File(path).tags is None
    result = read_metadata(path, tmp_path / 'art')
    assert result['title'] == path.stem and result['duration'] > 0


@pytest.mark.parametrize('family', [ID3, VCommentDict, MP4Tags, ASFTags])
def test_empty_tag_mapping(family, tmp_path):
    media = SimpleNamespace(tags=family(), info=SimpleNamespace(length=1))
    with patch('mutagen.File', return_value=media):
        result = read_metadata(tmp_path / 'no-tags.audio', tmp_path / 'art')
    assert result['title'] == 'no-tags' and result['artist'] == 'Unknown Artist'
    assert result['album'] == 'Unknown Album'


@pytest.mark.parametrize('error', [PermissionError('denied'), OSError('read failed'),
                                   mutagen.MutagenError('container failure'), ValueError('malformed tags')])
def test_real_read_errors_propagate(error, tmp_path):
    with patch('mutagen.File', side_effect=error), pytest.raises(type(error), match=str(error)):
        read_metadata(tmp_path / 'broken.flac', tmp_path / 'art')


def test_tag_structure_error_is_not_swallowed(tmp_path):
    tags = VCommentDict()
    media = SimpleNamespace(tags=tags, info=SimpleNamespace(length=1))
    with patch('mutagen.File', return_value=media), patch.object(tags, 'get', side_effect=ValueError('invalid tag structure')):
        with pytest.raises(ValueError, match='invalid tag structure'):
            read_metadata(tmp_path / 'broken.flac', tmp_path / 'art')


def test_invalid_audio_remains_scanner_error(tmp_path):
    folder = tmp_path / 'music'
    folder.mkdir()
    broken = folder / 'broken.flac'
    broken.write_bytes(b'not audio')
    with pytest.raises((ValueError, mutagen.MutagenError)):
        read_metadata(broken, tmp_path / 'art')
    store = LibraryStore(tmp_path / 'library.sqlite')
    store.add_folder(folder)
    counts = LibraryScanner(store, artwork_dir=tmp_path / 'art').scan(store.begin_scan())
    assert counts['errors'] == 1
    row = store.tracks()[0]
    assert row['availability'] == 'ERROR' and row['error'] and not row['playable']
