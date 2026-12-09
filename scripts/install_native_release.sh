#!/usr/bin/env bash
set -euo pipefail

package=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
bin_dir=${1:-"$HOME/.local/bin"}
default_data_dir=$HOME/.local/share
if [[ ${XDG_DATA_HOME:-} == /* ]]; then
    default_data_dir=$XDG_DATA_HOME
fi
data_dir=${2:-"$default_data_dir"}
if [[ $bin_dir != /* || $data_dir != /* || $# -gt 2 ]]; then
    printf '%s\n' 'Usage: install.sh [ABSOLUTE_BIN_DIRECTORY [ABSOLUTE_DATA_DIRECTORY]]' >&2
    exit 2
fi

(
    cd -- "$package"
    sha256sum --check --status binary.sha256
)
target=$bin_dir/liteplayer
# The legacy Python/PyQt package installs a `liteplayer` launcher script.
# Replace only an earlier native (ELF) LitePlayer binary, never that script.
if [[ -e $target || -L $target ]] && ! head -c 4 -- "$target" | cmp -s - <(printf '\177ELF'); then
    printf '%s\n' "$target exists and is not a native LitePlayer binary; not replacing it." \
        'Pass another ABSOLUTE_BIN_DIRECTORY or remove that file first.' >&2
    exit 1
fi
desktop=io.github.yololinczer.LitePlayer
install -Dm644 "$package/share/applications/$desktop.desktop" "$data_dir/applications/$desktop.desktop"
install -Dm644 "$package/share/icons/hicolor/scalable/apps/$desktop.svg" \
    "$data_dir/icons/hicolor/scalable/apps/$desktop.svg"
mkdir -p -- "$bin_dir"
temporary=$(mktemp "$bin_dir/.liteplayer-install.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
install -m755 "$package/bin/liteplayer" "$temporary"
mv -f -- "$temporary" "$target"
"$target" --version
