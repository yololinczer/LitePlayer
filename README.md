# LitePlayer

LitePlayer is a desktop music player for Linux. It plays your local
music library and can also use online sources that you enable explicitly.
It is written in Rust with a [Slint](https://slint.dev) interface, decodes
with the system FFmpeg and plays through PipeWire.

**Status:** 0.6.0 is the first public release. It is usable for daily
listening, but it is still a young project with the limitations listed below.

## Features

- **Library:** add music folders and scan them in place. Browse tracks,
  albums (a cover grid and album pages) and artists, and search. A file that
  disappears stays listed as unavailable; LitePlayer never deletes your music.
- **Playback:** play, pause, seek, previous/next and volume, with a Now
  Playing view.
- **Queue:** play now, play next or add to the queue. Reorder by drag or
  keyboard, remove with Undo, shuffle, and repeat off/all/one. The queue is
  saved shortly after every change and restored, stopped, on the next launch:
  after Quit, after the app is terminated with SIGTERM, and after a crash.
  Changes from the last ~0.75 s before a crash or SIGKILL can be lost. If
  saving fails, for example on a full disk, LitePlayer shows a message and
  the last successfully saved queue is kept.
- **Playlists:** create, edit and reorder playlists. Import Exportify CSV,
  M3U and M3U8, and match entries to local files.
- **Keyboard:** layout-independent shortcuts (for example `/` to search and
  `j`/`k` to move), so Latin and Cyrillic layouts behave the same.
- **Appearance:** light and dark themes, comfortable or compact rows.
- **Single instance:** launching again shows the running window. *Hide*
  keeps the music playing.
- **Online sources (experimental, off by default):** search with yt-dlp
  (YouTube), SoundCloud, Internet Archive, HTTPS links or your own catalog
  server. Network access stays off until you enable it in
  **Settings → Sources**. Expiring YouTube links are refreshed when you play
  them. Missing playlist tracks can be downloaded for offline listening.

## Supported platform

- Linux on x86_64, with an X11 or Wayland desktop and a running PipeWire
  session. Windows and macOS are not supported.
- FFmpeg 9.x (libavformat 63, libavcodec 63, libavutil 61, libswresample 7).
- Audio formats: MP3, FLAC and AAC (`.m4a`, `.aac`). Other formats, such as
  Ogg Vorbis, Opus and WAV, are not indexed.

Optional tools:

- `zenity` for the graphical folder chooser; you can also type a path.
- `yt-dlp` for YouTube search, playback and downloads.

## Install

- **Arch Linux and derivatives:** build the package from
  [`packaging/arch/PKGBUILD`](packaging/arch/PKGBUILD) with `makepkg -si`.
- **Prebuilt archive:** download it from the release page, verify its
  checksum and run `./install.sh`. The archive links to the system FFmpeg 9,
  PipeWire and glibc libraries, so it suits distributions as recent as the
  build system.

[docs/release/native-install.md](docs/release/native-install.md) covers
installation, upgrades, playlists, online sources and removal.

## Build from source

You need:

- a Rust toolchain with edition 2024 support;
- a C toolchain, `pkg-config` and libclang;
- development files for FFmpeg 9, PipeWire, fontconfig and SQLite.

```sh
SLINT_STYLE=fluent cargo build --manifest-path native/Cargo.toml \
    --release --locked -p liteplayer-app
native/target/release/liteplayer-app
```

Run the tests with `cargo test --workspace --manifest-path native/Cargo.toml`.
To build the release archive, run `bash scripts/package_native_release.sh`.
[SOURCE.md](SOURCE.md) has the details.

## Run

Start **LitePlayer** from the application menu, or run `liteplayer`. On
first launch, add a music folder with **Add folder**.

The library is stored in `$XDG_DATA_HOME/liteplayer-0.2/library.db`, or
`~/.local/share/liteplayer-0.2/library.db` when that variable is unset.
The directory name is historical. Run `liteplayer --help` for the
command-line options.

## Known limitations

- Only MP3, FLAC and AAC files are indexed.
- When a file goes missing, its entries are dropped from the saved queue on
  the next launch.
- Volume and the playback position are not saved between launches.
- The queue holds up to 256 entries.
- There is no MPRIS support, so desktop media keys and applets do not
  control LitePlayer.
- Seeking in 44.1 kHz files requires the certified libswresample build of
  FFmpeg 9.1. With another build, those files play but cannot be seeked.
- After a PipeWire or WirePlumber restart, press Play to continue. Playback
  does not resume by itself, and the current track starts from the
  beginning.
- A playing track is not moved to a new output device. A new default output
  is used from the next track, or when the current output disappears. There
  is no output selector.
- If a wireless headset is switched off with its button while its USB
  receiver stays plugged in, the system may still report the output as
  available. LitePlayer cannot detect this until the system reports that
  the device is gone.

## Repository layout

- `native/` contains the LitePlayer application (`liteplayer-app`) and its
  library, queue, playback, FFmpeg and PipeWire crates.
- `packaging/` and `scripts/` contain the release packaging.
- `docs/` contains the documentation. `docs/legacy/` describes the earlier
  Python/PyQt application, whose sources remain in the repository root
  (`main.py`, `core/`, `ui/`, …). It is not part of this release.

## License

LitePlayer is licensed under the GNU General Public License, version 3 only.
See [LICENSE](LICENSE). Third-party components and their licenses are listed
in [THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md).
