# LitePlayer 0.6.0 for Linux

LitePlayer 0.6.0 supports Linux on x86_64 only; Windows and macOS are not
supported. It indexes and plays MP3, FLAC and AAC (`.m4a`, `.aac`) files.
It needs FFmpeg 9.x, a PipeWire session and an X11 or Wayland desktop. The
prebuilt archive also needs a glibc at least as new as the one on the build
system. On Arch Linux you can instead build the package from
`packaging/arch/PKGBUILD`.

Build on a Linux system with Rust/Cargo, a C toolchain, pkg-config, libclang,
and FFmpeg and PipeWire development packages:

```sh
bash scripts/package_native_release.sh
```

The script uses Python 3 to collect dependency notices. It uses `native/Cargo.lock` and the Slint software renderer. It writes
the archive and its SHA-256 file to `dist/`. Set `SOURCE_DATE_EPOCH` to a fixed
value to choose the archive timestamp. Compiler and shared-library versions
are part of the build environment. The packaged `runtime-libraries.txt` lists
the linked libraries. The release needs a compatible Linux runtime, a running
PipeWire session, and an X11 or Wayland desktop. The graphical folder chooser
uses `zenity` when available. You can also enter the folder path directly.

### FFmpeg requirements

The build targets FFmpeg 9.1 (libavformat 63, libavcodec 63, libavutil 61,
libswresample 7). `native/.cargo/config.toml` sets
`BINDGEN_EXTRA_CLANG_ARGS=-DAVUTIL_HWCONTEXT_CUDA_H` for every Cargo command
in `native/`. ffmpeg-sys-next 9.0.1 cannot bind the CUDA types in the
FFmpeg 9.1 `hwcontext_cuda.h`, and LitePlayer uses no CUDA API. If you set
`BINDGEN_EXTRA_CLANG_ARGS` yourself, it replaces the configured value, so
include `-DAVUTIL_HWCONTEXT_CUDA_H` in it.

At runtime each linked FFmpeg library must have the same major version as
the headers LitePlayer was built with, and an equal or newer minor/micro
version. FFmpeg keeps the ABI backward compatible within a major version, so
ordinary FFmpeg updates need no rebuild. A different major version (for
example FFmpeg 10) or an older library makes playback refuse to open media
with an ABI compatibility error; rebuild LitePlayer against the installed
FFmpeg in that case.

Seeking in 44.1 kHz sources keeps an exact libswresample certification
(7.6.100 for FFmpeg 9.1, `CERTIFIED_SWRESAMPLE` in
`native/liteplayer-ffmpeg/src/preroll.rs`). With any other libswresample
build those files still play, but seeking in them stays disabled until that
build is certified. 48 kHz sources are not affected.

## Install or upgrade

Quit a running LitePlayer before replacing its binary. From the directory with
the archive and checksum file, run:

```sh
archive="liteplayer-native-0.6.0-$(uname -m).tar.gz"
sha256sum -c "$archive.sha256"
tar -xf "$archive"
cd "liteplayer-native-$(uname -m)"
./install.sh
```

Launch LitePlayer from the desktop menu if the session has `$HOME/.local/bin`
on PATH. You can also run `$HOME/.local/bin/liteplayer` directly. Add your
music using **Add folder**. Imports index files in place. The library is stored
in `$XDG_DATA_HOME/liteplayer-0.2/library.db` or `~/.local/share/liteplayer-0.2/library.db`.
The `liteplayer-0.2` directory name is historical: 0.6 keeps using it, so an
existing profile opens unchanged.

**Hide** leaves playback running. Launch LitePlayer again to show the existing
window. Use **Quit** or close the window to exit. The queue is saved shortly
after every change, so it is also restored after SIGTERM or a crash; changes
from the last ~0.75 s before a crash can be lost. On the next launch, the
queue starts stopped. Local files and stable online entries retain
their relative order and duplicates. Enable a restored online entry’s provider
and network access before playing it. Next and automatic advancement skip
online entries without permission and keep them in the queue. Expiring links, playback position, queue
navigation history and Undo are session-only. The queue holds up to 256 entries.

## Import a playlist

In **Playlists**, choose **Import playlist** and enter a local Exportify CSV,
M3U, or M3U8 path. Choose **Preview**, review the warnings, then **Import**.
For M3U entries, register and scan the music folder first so LitePlayer can
match local paths. To choose a different match, select the row and use
**Actions → Match review**.

Open **Match sources** in a playlist to preview exact matches for entries
without a source. **Find local matches** runs offline. **Find online matches**
checks enabled audio catalogs and verifies candidate audio before offering a
match. **Apply matches** saves the preview as one edit and preserves existing
source choices. Ambiguous records remain available for individual review.

**Queue available tracks** appends playable entries, in playlist order, and
reports how many it skipped. Saved online and local tracks share the same queue
and Undo. A selection that exceeds the available queue space leaves the queue
untouched. When several tracks are marked, **Add to queue** and **Play next**
can use their saved online sources too.

## Find and play a source

Open **Settings → Sources** for a title/artist search, or **Actions → Find Source**
for an imported playlist entry. Network access is off at startup. When enabled,
search sends the title and artist to the enabled providers. Use the provider
buttons to enable individual catalogs and **First** to choose which provider
appears first. Source preferences are stored in the local profile.

- **Internet Archive** shows openly licensed audio files with a link to the item
  page and its attribution. **Check audio** confirms the audio format and transport
  before enabling Play or Queue.
- **Own server** accepts a public HTTPS URL for a small JSON audio catalog. Set
  the URL in Sources and enable its provider. The catalog has a top-level
  `tracks` array. Each track has a stable `id`, `title`, `artists` array,
  optional `album`, `duration_ms`, `year` and `isrc`, an HTTPS `audio_url`, and
  `playback_allowed: true`. Keep the JSON under 1 MiB. Direct audio can be MP3,
  FLAC, or AAC/M4A.
- **Direct HTTPS** checks a specific permitted audio URL. Saving a source for an
  imported entry requires a stable reference. The browser opens YouTube and
  SoundCloud results and the results show any catalog playback or preview limits.
  YouTube search uses `LITEPLAYER_YOUTUBE_API_KEY`. SoundCloud search uses
  `LITEPLAYER_SOUNDCLOUD_ACCESS_TOKEN`.
- **yt-dlp** searches public YouTube by artist and title with no API key. It
  is the default online search provider in **Find Source** and **Find online
  matches** when network access is enabled. The preferred provider can be
  changed in Sources. Use the yt-dlp provider button
  to opt out. Install a current system `yt-dlp` and make it available on PATH.
  The adapter can use a locally installed Node.js or Deno runtime.
  **Check audio** verifies compatible streams before enabling Play or Queue.
  **Open on YouTube** opens the source page. Saved playlist matches store the
  video ID and resolve its audio again when needed. Temporary stream URLs
  are session-only. Playlist matching offers only verified exact matches.
  [yt-dlp usage and options](https://github.com/yt-dlp/yt-dlp#usage-and-options)

## Download a playlist for offline listening

Open a playlist, choose **Download playlist**, enable the network if asked,
and choose **Download missing tracks**. LitePlayer skips recordings already
available in the local library. It checks saved sources and searches the
enabled download catalogs for exact matches. Internet Archive files need
a recognized Creative Commons or public-domain license. On your own server,
a track needs both `playback_allowed: true` and `download_allowed: true`.

Completed files become local entries in the same playlist. LitePlayer keeps
the audio and attribution under `playlist-downloads` next to `library.db`,
and restores saved copies from this folder when the app starts or the
download dialog opens. The dialog shows already downloaded, other local,
and missing entries before starting any network work. Cancelling stops the
current transfer and keeps completed files.

The **Favorites**, **History**, and **Recommended** views use the local
collection. Queue Radio uses those listening preferences when the current queue
ends. Shuffle rearranges the waiting items and can be undone. Repeat cycles
through Off, All, and One. Appearance and playback settings stay with the
profile. The local queue is restored stopped on the next launch. Online source
choices remain associated with the individual imported playlist entries.

0.6 keeps the catalog directory and the local queue format of earlier
native versions. Its launcher is now `liteplayer` with the desktop entry
`io.github.yololinczer.LitePlayer`. If you installed 0.5 or earlier, remove the old
`liteplayer-app-0.2` launcher and `io.liteplayer.Native.v02` desktop entry and
icon as shown under Uninstall (with those old names). Check a copy of a newly
upgraded profile using
`liteplayer --check-profile /absolute/path/to/library.db`.

To migrate an existing 0.1 catalog, quit both versions, copy the catalog
and its queue file to a separate directory, and open the copy explicitly
with `--library PATH`. The 0.2 SQLite schema is versioned. Keep the original
0.1 profile for 0.1.

The archive includes dependency license expressions and accompanying notices
under `licenses/`. The About dialog includes Slint attribution. LitePlayer is
licensed under GPL-3.0-only (`LICENSE`); `THIRD-PARTY-LICENSES.md` describes
the bundled third-party material and `SOURCE.md` where to get the source.

## Uninstall

Quit LitePlayer and remove the installed files:

```sh
data_dir=$HOME/.local/share
case ${XDG_DATA_HOME:-} in /*) data_dir=$XDG_DATA_HOME ;; esac
rm -- "$HOME/.local/bin/liteplayer" \
  "$data_dir/applications/io.github.yololinczer.LitePlayer.desktop" \
  "$data_dir/icons/hicolor/scalable/apps/io.github.yololinczer.LitePlayer.svg"
```

The catalog, saved queue and original music stay on disk.
