#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
output=${1:-"$root/dist"}
mkdir -p -- "$output"
output=$(cd -- "$output" && pwd)
target_dir=${CARGO_TARGET_DIR:-"$root/native/target"}
if [[ $target_dir != /* ]]; then
    target_dir="$PWD/$target_dir"
fi

# Keep the builder's paths out of the published binary: panic and tracing
# metadata embed source paths of the crate registry, the checkout and the
# build directory. CARGO_ENCODED_RUSTFLAGS (0x1f-separated) keeps paths with
# spaces intact and extends flags already set in RUSTFLAGS. When several
# prefixes match, rustc applies the last one, so the target directory (often
# inside the checkout) comes after the checkout.
cargo_home=${CARGO_HOME:-"$HOME/.cargo"}
separator=$'\x1f'
rust_flags=${CARGO_ENCODED_RUSTFLAGS:-}
if [[ -z $rust_flags && -n ${RUSTFLAGS:-} ]]; then
    read -r -a rust_words <<<"$RUSTFLAGS"
    rust_flags=$(IFS=$separator; printf '%s' "${rust_words[*]}")
fi
for mapping in "$cargo_home=/cargo" "$root=/build" "$target_dir=/target"; do
    rust_flags+="${rust_flags:+$separator}--remap-path-prefix=$mapping"
done
export CARGO_ENCODED_RUSTFLAGS=$rust_flags

# ffmpeg-sys-next 9.0.1's CUDA stubs lack types required by FFmpeg 9.1.
# LitePlayer only needs the audio bindings, so skip the CUDA-specific header.
BINDGEN_EXTRA_CLANG_ARGS="${BINDGEN_EXTRA_CLANG_ARGS:+$BINDGEN_EXTRA_CLANG_ARGS }-DAVUTIL_HWCONTEXT_CUDA_H" \
    SLINT_STYLE=fluent cargo build --manifest-path "$root/native/Cargo.toml" \
    --target-dir "$target_dir" --release --locked -p liteplayer-app

stage=$(mktemp -d)
tmp_archive=
trap 'rm -rf -- "$stage"; if [[ -n $tmp_archive ]]; then rm -f -- "$tmp_archive"; fi' EXIT
package="liteplayer-native-$(uname -m)"
resources="$root/native/liteplayer-app/resources"
install -Dm755 "$target_dir/release/liteplayer-app" "$stage/$package/bin/liteplayer"
install -Dm644 "$resources/io.github.yololinczer.LitePlayer.desktop" \
    "$stage/$package/share/applications/io.github.yololinczer.LitePlayer.desktop"
install -Dm644 "$resources/icons/play.svg" \
    "$stage/$package/share/icons/hicolor/scalable/apps/io.github.yololinczer.LitePlayer.svg"
install -Dm644 "$root/docs/release/native-install.md" "$stage/$package/README.md"
for notice in LICENSE THIRD-PARTY-LICENSES.md SOURCE.md; do
    install -Dm644 "$root/$notice" "$stage/$package/$notice"
done
install -Dm755 "$root/scripts/install_native_release.sh" "$stage/$package/install.sh"
python3 "$root/scripts/collect_native_licenses.py" "$root/native/Cargo.toml" "$stage/$package/licenses"
# Fonts embedded in the binary (ui/theme.slint) ship their OFL 1.1 texts.
for font_license in OFL-SourceSerif4.txt OFL-NotoSans.txt README.md; do
    install -Dm644 "$resources/fonts/$font_license" "$stage/$package/licenses/fonts/$font_license"
done
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$stage/$package/share/applications/io.github.yololinczer.LitePlayer.desktop"
fi
env -u LD_LIBRARY_PATH -u LD_PRELOAD "$stage/$package/bin/liteplayer" --help >/dev/null
env -u LD_LIBRARY_PATH -u LD_PRELOAD ldd "$stage/$package/bin/liteplayer" \
    >"$stage/runtime-libraries.txt"
if grep -q 'not found' "$stage/runtime-libraries.txt"; then
    cat "$stage/runtime-libraries.txt" >&2
    exit 1
fi
# Keep dependency names and strip run-specific load addresses and host paths.
awk 'NF { print $1 }' "$stage/runtime-libraries.txt" | LC_ALL=C sort -u \
    >"$stage/$package/runtime-libraries.txt"
(
    cd -- "$stage/$package"
    sha256sum bin/liteplayer >binary.sha256
)
version=$(sed -n '/^\[workspace.package\]/,/^\[/s/^version = "\([^"]*\)"$/\1/p' "$root/native/Cargo.toml")
[[ -n $version ]]
archive="$output/liteplayer-native-$version-$(uname -m).tar.gz"
tmp_archive=$(mktemp "$output/.liteplayer-archive.XXXXXX")
LC_ALL=C tar --sort=name --mtime="@${SOURCE_DATE_EPOCH:-0}" \
    --owner=0 --group=0 --numeric-owner --mode='u+rw,go+r,go-w,a+X' \
    -cf - -C "$stage" "$package" | gzip -n >"$tmp_archive"
chmod 644 "$tmp_archive"
mv -f -- "$tmp_archive" "$archive"
tmp_archive=
(
    cd -- "$output"
    sha256sum "${archive##*/}" >"${archive##*/}.sha256"
)
printf '%s\n' "$archive"
