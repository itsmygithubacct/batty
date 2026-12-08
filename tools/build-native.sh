#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
project=$PWD
mkdir -p build .cache
revision=$(python3 -c 'import json; print(json.load(open("deps.lock.json"))["ghostty"]["revision"])')
prefix=$project/build/ghostty
patch_digest=$(python3 - <<'PY'
import hashlib, pathlib
digest = hashlib.sha256()
for path in sorted(pathlib.Path('patches').glob('*.patch')):
    digest.update(path.name.encode() + b'\0' + path.read_bytes() + b'\0')
print(digest.hexdigest())
PY
)

if [[ ! -f $prefix/revision || $(<"$prefix/revision") != "$revision" || ! -f $prefix/patches.sha256 || $(<"$prefix/patches.sha256") != "$patch_digest" || ! -f $prefix/include/ghostty/vt.h || ! -f $prefix/lib/libghostty-vt.so ]]; then
    zig=${ZIG:-zig}
    if ! command -v "$zig" >/dev/null; then
        zig=$(python3 tools/zig.py)
    fi
    [[ $("$zig" version) == 0.16.0 ]] || { printf '%s\n' 'Batty requires Zig 0.16.0 for the pinned Ghostty API.' >&2; exit 1; }
    source_dir=${GHOSTTY_SOURCE:-$project/.cache/ghostty}
    if [[ -n ${GHOSTTY_SOURCE:-} ]]; then
        [[ -e $source_dir/.git ]] || { printf '%s\n' 'GHOSTTY_SOURCE must be an existing Ghostty checkout containing the pinned revision.' >&2; exit 1; }
    else
        if [[ ! -e $source_dir/.git ]]; then
            git init -q "$source_dir"
            git -C "$source_dir" remote add origin https://github.com/ghostty-org/ghostty.git
        fi
        if ! git -C "$source_dir" cat-file -e "$revision^{commit}" 2>/dev/null; then
            git -C "$source_dir" fetch --depth 1 origin "$revision"
        fi
    fi
    git -C "$source_dir" cat-file -e "$revision^{commit}"
    build_source=$project/.cache/ghostty-$revision
    mkdir -p "$build_source"
    git -C "$source_dir" archive "$revision" | tar -x -C "$build_source"
    for patch_file in "$project"/patches/*.patch; do
        [[ -f $patch_file ]] || continue
        git -C "$build_source" apply -- "$patch_file"
    done
    ghostty_staging=$(mktemp -d "$project/build/.ghostty.XXXXXX")
    trap 'rm -rf -- "$ghostty_staging"' EXIT
    (cd "$build_source"
     "$zig" build -Demit-lib-vt -Doptimize=ReleaseFast -j"${BUILD_JOBS:-4}" \
        --cache-dir "$project/.cache/zig-local" --global-cache-dir "$project/.cache/zig-global" -p "$ghostty_staging")
    cp "$build_source/LICENSE" "$ghostty_staging/LICENSE"
    printf '%s\n' "$revision" >"$ghostty_staging/revision"
    printf '%s\n' "$patch_digest" >"$ghostty_staging/patches.sha256"
    # Replace complete files so a live terminal can keep its mapped library.
    python3 - "$ghostty_staging" "$prefix" <<'PY'
import os, pathlib, sys
source, target = map(pathlib.Path, sys.argv[1:])
files = [p for p in source.rglob('*') if not p.is_dir()]
for path in sorted(files, key=lambda p: (p.name == 'patches.sha256', p.is_symlink(), str(p))):
    destination = target / path.relative_to(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == '.pc' and path.parent.name == 'pkgconfig':
        path.write_text(path.read_text().replace(f'prefix={source}\n', f'prefix={target}\n', 1))
    os.replace(path, destination)
PY
    rm -rf -- "$ghostty_staging"
    trap - EXIT
fi

bash_source=${BASH_SOURCE_DIR:?Run ./build.sh to prepare the bash-os runtime and matching headers.}
[[ -f $bash_source/config.h && -f $bash_source/builtins.h ]] || {
    printf '%s\n' 'The managed bash-os build is missing its configured GNU Bash 5.3 headers.' >&2
    exit 1
}
python3 - "$bash_source/version.h" <<'PY'
import pathlib, re, sys
if not re.search(r'#define\s+DISTVERSION\s+"5\.3"', pathlib.Path(sys.argv[1]).read_text()):
    raise SystemExit('The loadable requires GNU Bash 5.3 headers.')
PY
cc=${CC:-cc}
packages=(sdl2 freetype2 harfbuzz fribidi libpcre2-8 fontconfig glesv2 libpng)
cflags=$(pkg-config --cflags "${packages[@]}")
libs=$(pkg-config --libs "${packages[@]}")
owner_libs=$(pkg-config --libs libpng fribidi)
read -ra package_cflags <<<"$cflags"
read -ra package_libs <<<"$libs"
read -ra session_libs <<<"$owner_libs"
session_sources=(shell_regions bidi recorder session recovery graphics sixel remote remote_wire presentation)
window_sources=(search window surface render image_renderer layout workspace control)
common=(-std=c11 -O2 -g -Wall -Wextra -Werror -fPIC -I"$prefix/include" -Isrc)
# The ELF loader expands ORIGIN at runtime.
# shellcheck disable=SC2016
link=(-L"$prefix/lib" '-Wl,-rpath,$ORIGIN/ghostty/lib' -lghostty-vt -lutil -lm)
staging=$(mktemp -d "$project/build/.compile.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
session_objects=()
window_objects=()
for name in "${session_sources[@]}"; do session_objects+=("$staging/$name.o"); done
for name in "${window_sources[@]}"; do window_objects+=("$staging/$name.o"); done
for name in "${session_sources[@]}" "${window_sources[@]}" transcript_filter; do
    "$cc" "${common[@]}" "${package_cflags[@]}" -c "src/$name.c" -o "$staging/$name.o"
done
"$cc" "${common[@]}" src/session_helper.c -o "$staging/batty-session"
"$cc" "${common[@]}" "${package_cflags[@]}" src/state_service.c "${session_objects[@]}" \
    "${session_libs[@]}" "${link[@]}" -o "$staging/batty-state"
"$cc" "${common[@]}" "${package_cflags[@]}" -DHAVE_CONFIG_H -I"$bash_source" -I"$bash_source/include" \
    -I"$bash_source/builtins" -I"$bash_source/examples/loadables" -shared src/builtin.c \
    "${session_objects[@]}" "${window_objects[@]}" "${package_libs[@]}" "${link[@]}" -ldl -o "$staging/batty.so"
"$cc" "${common[@]}" "${package_cflags[@]}" tests/session_test.c "${session_objects[@]}" \
    "${session_libs[@]}" "${link[@]}" -o "$staging/session-test"
for name in window cursor keyboard views workspace persistence graphics; do
    test_flags=()
    if [[ $name == persistence ]]; then test_flags+=(-Wl,--wrap=bt_wire_send); fi
    "$cc" "${common[@]}" "${package_cflags[@]}" "tests/${name}_test.c" "${session_objects[@]}" \
        "${window_objects[@]}" "${package_libs[@]}" "${link[@]}" "${test_flags[@]}" -o "$staging/$name-test"
done
"$cc" "${common[@]}" "${package_cflags[@]}" tests/bidi_test.c "$staging/bidi.o" \
    "${session_libs[@]}" "${link[@]}" -o "$staging/bidi-test"
"$cc" "${common[@]}" tests/sixel_test.c "$staging/sixel.o" -o "$staging/sixel-test"
"$cc" "${common[@]}" tests/layout_test.c "$staging/layout.o" -o "$staging/layout-test"
"$cc" "${common[@]}" src/transcript_worker.c "$staging/transcript_filter.o" -o "$staging/batty-transcript"
"$cc" "${common[@]}" tests/transcript_filter_test.c "$staging/transcript_filter.o" -o "$staging/transcript-filter-test"
"$cc" "${common[@]}" "${package_cflags[@]}" tests/search_test.c "$staging/search.o" "${session_objects[@]}" \
    "${package_libs[@]}" "${link[@]}" -o "$staging/search-test"
"$cc" "${common[@]}" -D_DEFAULT_SOURCE -shared -Ithird_party/kilix-state/include \
    third_party/kilix-state/src/kilix_state.c third_party/kilix-state/src/kilix_state_codec.c \
    -o "$staging/libkilix-state.so"
# Publish only after compilation and linking of all artifacts succeeded.
for artifact in libkilix-state.so search-test bidi-test batty-session batty-state batty.so session-test window-test cursor-test keyboard-test views-test workspace-test persistence-test graphics-test sixel-test layout-test transcript-filter-test batty-transcript; do
    mv -f -- "$staging/$artifact" "build/$artifact"
done
printf '%s\n' 'Built build/batty.so, build/batty-state and build/batty-session. Run ./batty.'
