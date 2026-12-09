# Changelog

## 0.6.0

The first public release of the native Rust/Slint LitePlayer. Versions 0.1
to 0.5 were internal. These notes summarize the 0.5 interface work and the
0.6 changes since the internal 0.4 build, and describe the release as it is.

### Added

- **Keyboard shortcuts** match the physical key, so Latin and Cyrillic
  layouts behave the same:
  - `/` and `Ctrl+K` focus search;
  - `j`/`k` and the arrow keys move through lists;
  - `h`/`l` move through the album grid;
  - `gg`/`Home` and `G`/`End` jump to the first and last item;
  - `n` and `Shift+N` play the next and previous track;
  - on the Queue screen, `Enter` plays the selected entry, and `Shift+J` and
    `Shift+K` move it down and up.
- **YouTube link refresh.** A YouTube entry whose link has expired gets a
  fresh link when you play it; *Getting link…* is shown meanwhile. The next
  entry's link is refreshed in advance, and opening a link that fails with
  HTTP 403 or 410 is retried once with a fresh link.

### Changed

- New editorial interface:
  - light (paper) and dark themes, comfortable or compact rows;
  - an adaptive album cover grid and album pages;
  - a Now Playing view with the next track;
  - a Queue screen grouped by origin, with durations.
- Fonts (Source Serif 4, Noto Sans) and icons are bundled.
- The launcher is now `liteplayer` and the desktop/app ID is
  `io.github.yololinczer.LitePlayer`, replacing `liteplayer-app-0.2` and
  `io.liteplayer.Native.v02`.
- FFmpeg compatibility is checked by ABI. LitePlayer accepts FFmpeg runtime
  libraries with the build's major version and an equal or newer
  minor/micro version, so ordinary FFmpeg updates no longer need a rebuild.

### Fixed

Playback and audio output:

- LitePlayer no longer shows *Playing* while nothing can be heard. When the
  default output cannot play stereo (for example a headset in its mono
  profile, pro-audio AUX ports, or no output at all), playback pauses after
  about two seconds, the status reads *No audio output* and a message asks
  you to select a stereo output and press Play.
- When the output in use disappears, playback pauses and LitePlayer connects
  to the new default output. Play continues the same track from where it
  paused.
- When you change the default output, the current track keeps playing on
  its output; the next track uses the new default.
- A restart of PipeWire or WirePlumber no longer requires restarting
  LitePlayer. Playback stops with a message; press Play to continue. The
  current track then starts from the beginning.

Queue:

- The queue is saved shortly (about 0.75 s) after every change, not only on
  Quit. Terminating LitePlayer with SIGTERM, SIGINT or SIGHUP saves the queue
  and exits cleanly. After a crash or SIGKILL, the last saved queue is
  restored.
- If the queue cannot be saved (for example, the disk is full), LitePlayer
  shows a message, keeps playing and retries. The previously saved queue
  stays intact, and the message disappears once a save succeeds.
- Next and automatic continuation skip local files that are missing or
  cannot be opened, instead of stopping. Choosing such a file explicitly
  shows a message.
- A local file that fails to decode during playback (for example, a
  truncated MP3) ends that track, and the queue continues with the next one.

Messages:

- Error messages are written for people instead of showing internal names
  such as `Rejected(Native(...))`. A message about a command disappears after
  the next successful command.

Interface:

- A button clicked with the mouse no longer reacts to a later Space or
  Enter.
- A pending `g` of the `gg` shortcut is cancelled by a click, by focus loss
  or by changing views.
- All untagged albums share a neutral cover instead of the same letter tile.
- The seek bar keeps a usable width next to a long artist name.

### Compatibility

- The library profile stays in `~/.local/share/liteplayer-0.2/`. Profiles
  from earlier native versions open unchanged and keep their saved queue.
- Remove the old `liteplayer-app-0.2` launcher and the
  `io.liteplayer.Native.v02` desktop entry and icon by hand (see
  `docs/release/native-install.md`).
- LitePlayer requires FFmpeg 9.x and runs on Linux x86_64 only.

### Online sources

Online sources are experimental and off by default. Network access stays off
until you enable it in **Settings → Sources**, together with the individual
providers:

- yt-dlp/YouTube (requires `yt-dlp`);
- SoundCloud;
- Internet Archive;
- HTTPS links;
- your own catalog server.

YouTube entries are not kept in the saved queue, because their links expire.

### Known limitations

- Only MP3, FLAC and AAC files are indexed. Ogg Vorbis, Opus and WAV are
  not.
- When a file goes missing, its entries are dropped from the saved queue on
  the next launch.
- Volume and the playback position are not saved between launches.
- The queue holds up to 256 entries.
- There is no MPRIS support (desktop media keys and applets).
- Seeking in 44.1 kHz files needs the certified libswresample build of
  FFmpeg 9.1 (7.6.100). With another build, those files play without seeking.
- Refreshing or prefetching a YouTube link resets Undo for the queue.
- After a PipeWire or WirePlumber restart, press Play: playback does not
  resume by itself, and the current track starts from the beginning.
- A track that is playing is not moved to a new output; the new default
  output is used from the next track, or when the current output
  disappears. There is no output selector in LitePlayer.
- If a wireless headset is switched off with its button while its USB
  receiver stays plugged in, the system may still report the output as
  available. LitePlayer cannot detect this until the system reports that
  the device is gone.
- Queue changes made in the last moment (about 0.75 s) before a crash or
  SIGKILL can be lost. Saving is not a guarantee against every data loss.
