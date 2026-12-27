#!/usr/bin/env bash
# From WSL, keep every book byte on the Windows filesystem.
set -eu
if (( $# < 1 )); then echo "Usage: bash make-book-local.sh BOOK_DIR [OUTPUT_DIR] [--pdf] [--cover-mode auto|fast|deep] [--refresh-cover | --find-cover | --offline-cover | --no-cover]" >&2; exit 2; fi
root=$(cd "$(dirname "$0")/../.." && pwd -P)
cd_book=$(cd "$1" && pwd -P)
if [[ ! -f "$cd_book/chapters.sqlite" ]]; then echo "Missing chapters.sqlite in book directory" >&2; exit 2; fi
winpath() {
    local path
    path=$(wslpath -w "$1")
    case "$path" in
        [a-zA-Z]:*) printf '%s' "$path";;
        *) echo "Expected a local Windows drive: $1" >&2; exit 2;;
    esac
}
py=${WEREAD_WINDOWS_PYTHON:-}
if [[ -z "$py" ]]; then
    localapp=$(cd "$root" && /mnt/c/Windows/System32/cmd.exe /d /c 'echo %LOCALAPPDATA%' | tr -d '\r')
    for exe in "$(wslpath -u "$localapp")"/Programs/Python/Python3*/python.exe; do
        if [[ -x "$exe" && -d "$(dirname "$exe")/Lib/site-packages/PIL" ]]; then py=$exe; break; fi
    done
fi
if [[ ! -x "$py" ]]; then echo 'Set WEREAD_WINDOWS_PYTHON to the WSL path of python.exe' >&2; exit 2; fi
script=$(winpath "$root/wereadlab.py")
book=$(winpath "$cd_book")
args=()
shift
if (( $# )) && [[ $1 != --* ]]; then
    output=$(winpath "$(realpath -m "$1")")
    shift
    args=(--output-dir "$output")
fi
while (( $# )); do
    flag=$1
    shift
    case "$flag" in
        --cover-mode) args+=("$flag" "${1:?missing cover mode}"); shift;;
        --cover-mode=*) args+=("$flag");;
        --pdf|--refresh-cover|--find-cover|--offline-cover|--no-cover) args+=("$flag");;
        *) echo "Unsupported option: $flag" >&2; exit 2;;
    esac
done
cd "$root"
exec "$py" -X utf8 "$script" make-book "$book" "${args[@]}" --json
