# Source code for LitePlayer releases

LitePlayer is free software under the GNU General Public License,
version 3 only ([`LICENSE`](LICENSE)). The complete corresponding source for
each release is the repository at that release's tag:

- repository: <https://github.com/yololinczer/LitePlayer>
- release 0.6.0: tag `v0.6.0`, also downloadable as the tag's source
  archive from the release page.

The tag contains everything needed to rebuild the released binary:

- the application and its crates under `native/`;
- `native/Cargo.lock`, which pins the exact versions of the Rust crates;
- `native/.cargo/config.toml`, the build configuration;
- `scripts/package_native_release.sh`, which builds the release archive;
- `packaging/arch/PKGBUILD`, the Arch Linux package recipe.

Cargo downloads the pinned crate sources from crates.io during the build.

## Build

The build requires:

- Linux x86_64;
- a Rust toolchain that supports edition 2024;
- a C toolchain, `pkg-config` and libclang;
- FFmpeg 9.x development files (libavformat 63, libavcodec 63, libavutil 61,
  libswresample 7);
- PipeWire 1.x development files;
- fontconfig and SQLite development files.

```sh
SLINT_STYLE=fluent cargo build --manifest-path native/Cargo.toml \
    --release --locked -p liteplayer-app
```

The binary is `native/target/release/liteplayer-app`. To build the
distributable archive, including the license notices described in
[`THIRD-PARTY-LICENSES.md`](THIRD-PARTY-LICENSES.md), run:

```sh
bash scripts/package_native_release.sh
```

[`docs/release/native-install.md`](docs/release/native-install.md) covers
installation and FFmpeg compatibility.
