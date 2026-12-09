"""Deterministic, isolated local-library fixtures for performance experiments."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import random
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import wave

from mutagen.flac import FLAC
from mutagen.id3 import ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK
from mutagen.mp4 import MP4
from mutagen.wave import WAVE


def _tone(path: Path, seconds: float) -> None:
    rate = 8000
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        audio.writeframes(b''.join(struct.pack('<h', round(4000 * math.sin(2 * math.pi * 440 * i / rate)))
                                   for i in range(round(rate * seconds))))


def _convert(source: Path, dest: Path, codec: str) -> None:
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source),
                    '-map_metadata', '-1', '-fflags', '+bitexact', '-flags:a', '+bitexact',
                    '-c:a', codec, str(dest)], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE)


def _tag(path: Path, values: dict[str, str]) -> None:
    if path.suffix == '.wav':
        media = WAVE(path)
        if media.tags is None:
            media.add_tags()
        frames = {'title': TIT2, 'artist': TPE1, 'album': TALB, 'albumartist': TPE2,
                  'tracknumber': TRCK, 'discnumber': TPOS, 'date': TDRC, 'genre': TCON}
        for key, value in values.items():
            media.tags.add(frames[key](encoding=3, text=[value]))
    elif path.suffix == '.flac':
        media = FLAC(path)
        for key, value in values.items():
            media[key] = value
    else:
        media = MP4(path)
        keys = {'title': '\xa9nam', 'artist': '\xa9ART', 'album': '\xa9alb',
                'albumartist': 'aART', 'date': '\xa9day', 'genre': '\xa9gen'}
        for key, value in values.items():
            if key in ('tracknumber', 'discnumber'):
                media['trkn' if key == 'tracknumber' else 'disk'] = [(int(value), 0)]
            else:
                media[keys[key]] = [value]
    media.save()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _search_text(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _queries(records: list[dict]) -> list[dict]:
    # Match production's NFKC/casefold title + artist + album index, including
    # its fallback tags. Count distinct normalized queries only once.
    rows = []
    for row in records:
        tags = row['tags']
        title = tags.get('title', Path(row['path']).stem)
        artist = tags.get('artist', 'Unknown Artist')
        album = tags.get('album', 'Unknown Album')
        rows.append((title, artist, album, _search_text(' '.join((title, artist, album)))))
    tagged = [row for row in rows if '東京' in row[0]] or rows
    keys = Counter(row[3] for row in rows)
    queries = []
    for kind in ('exact_title', 'partial_title', 'artist', 'album', 'prefix',
                 'substring', 'unicode', 'cyrillic', 'absent', 'common', 'high_cardinality'):
        for i in range(50):
            title, artist, album, _ = rows[i * len(rows) // 50]
            utitle, uartist, _, _ = tagged[i * len(tagged) // 50]
            if kind == 'exact_title': query = title
            elif kind == 'partial_title': query = title[:max(1, len(title) // 2)]
            elif kind == 'artist': query = artist
            elif kind == 'album': query = album
            elif kind == 'prefix': query = title[:min(len(title), 7 + i % 5)]
            elif kind == 'substring':
                offset = i % max(1, len(title) - 3)
                query = title[offset:offset + 4]
            elif kind == 'unicode': query = ('café', '東京', '—', 'café & 東京')[i % 4] if '東京' in utitle else utitle
            elif kind == 'cyrillic': query = uartist if 'Исполнитель' in uartist else uartist
            elif kind == 'absent': query = f'no-match-perf0-absent-{i:03d}'
            elif kind == 'common': query = ('track', 'album', 'artist', '000', '0')[i % 5]
            else:
                # Broad, high-result-count predicates, not unique file names.
                query = ('track', 'a', '0', 'album', 't')[i % 5]
            query = ' '.join(query.split())
            # Tiny fixtures can lack a particular common tag; keep these queries
            # as real hits without assuming a minimum dataset size.
            if kind in ('common', 'high_cardinality') and not any(_search_text(query) in key for key in keys):
                query = rows[0][0]
            queries.append({'query': query, 'kind': kind})
    counts = {query: sum(n for key, n in keys.items() if query in key)
              for query in {_search_text(row['query']) for row in queries}}
    for row in queries:
        hits = counts[_search_text(row['query'])]
        row.update(expected_total=hits, expected_limit20=min(hits, 20))
    return queries


def _playback_tone(path: Path, seconds: float) -> None:
    rate = 48000
    block = b''.join(struct.pack('<hh', sample, sample) for sample in
                     (round(4000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(rate)))
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((2, 2, rate, 0, 'NONE', 'not compressed'))
        whole = int(seconds)
        for _ in range(whole):
            audio.writeframesraw(block)
        audio.writeframesraw(block[:round((seconds - whole) * rate) * 4])


def generate_dataset(output: Path, count: int, seed: int = 1701, *, playback_seconds: float = 120) -> dict:
    """Create a new dataset; never overwrite files in a nonempty destination.

    Requires ffmpeg with FLAC and AAC encoders. Library and playback directories
    are independent, so the latter never changes the requested library count.
    """
    output = Path(output)
    if count < 1:
        raise ValueError('count must be positive')
    if not math.isfinite(playback_seconds) or playback_seconds <= 0:
        raise ValueError('playback_seconds must be positive and finite')
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise FileExistsError(f'destination must be an empty directory: {output}')
    if shutil.which('ffmpeg') is None:
        raise RuntimeError('ffmpeg is required to generate FLAC and M4A fixtures')
    output.mkdir(parents=True, exist_ok=True)
    library = output / 'library'
    playback = output / 'playback'
    library.mkdir()
    playback.mkdir()
    rng = random.Random(seed)
    formats = ('.wav', '.flac', '.m4a')
    distribution = Counter()
    records = []
    with tempfile.TemporaryDirectory(prefix='liteplayer-perf-templates-') as tmp:
        tmp = Path(tmp)
        _tone(tmp / 'base.wav', .025)
        _convert(tmp / 'base.wav', tmp / 'base.flac', 'flac')
        _convert(tmp / 'base.wav', tmp / 'base.m4a', 'aac')
        for i in range(count):
            ext = formats[i % len(formats)]
            path = library / f'{i // 1000:03d}' / f'track-{i:06d}{ext}'
            path.parent.mkdir(exist_ok=True)
            shutil.copyfile(tmp / ('base' + ext), path)
            # Duplicate names coexist with varied artists, albums and album artists.
            title = f'Track {i % 257:04d} — café & 東京'
            if i % 31 == 0:
                title += ' long title ' * 12
            values = {'title': title, 'artist': f'Исполнитель {i % 37:02d}',
                      'album': f'Album {i % 113:03d}',
                      'albumartist': 'Various Artists' if i % 7 == 0 else f'Artist {i % 19:02d}',
                      'tracknumber': str(i % 24 + 1), 'discnumber': str(i % 3 + 1),
                      'date': str(1980 + rng.randrange(45)), 'genre': "Rock & O'Brien"}
            if i % 13 == 0:
                for key in ('title', 'artist', 'album'):
                    values.pop(key)
            _tag(path, values)
            distribution[ext[1:]] += 1
            records.append({'path': path.relative_to(output).as_posix(), 'sha256': _sha(path), 'tags': values})
        _playback_tone(playback / 'tone.wav', playback_seconds)
        _convert(playback / 'tone.wav', playback / 'tone.flac', 'flac')
        _convert(playback / 'tone.wav', playback / 'tone.m4a', 'aac')
    play_records = [{'path': p.relative_to(output).as_posix(), 'sha256': _sha(p)}
                    for p in sorted(playback.iterdir())]
    queries = _queries(records)
    manifest = {'version': 1, 'seed': seed, 'count': count, 'distribution': dict(sorted(distribution.items())),
                'files': records, 'playback': play_records, 'playback_seconds': playback_seconds,
                'artwork': 'none; cover-free corpus', 'queries': queries,
                'query_count': len(queries), 'unique_query_count': len({row['query'] for row in queries}),
                'query_category_counts': dict(sorted(Counter(row['kind'] for row in queries).items()))}
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return manifest


def load_manifest(root: Path) -> dict:
    return json.loads((Path(root) / 'manifest.json').read_text(encoding='utf-8'))
