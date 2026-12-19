#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo 'Linux x86_64 required' >&2; exit 1; }
venv=build/linux-venv
tools="$PWD/build/linux-tools"
mkdir -p "$tools"

compatible_python() {
    "$1" -c 'import sys; sys.exit(not (sys.version_info >= (3, 11) and sys.maxsize > 2**32))' 2>/dev/null
}

# Install only the verified uv executable. No sudo, shell profile or system links.
bootstrap_uv() (
    set -e
    local archive=uv-x86_64-unknown-linux-gnu
    local url="https://github.com/astral-sh/uv/releases/download/0.14.0/$archive.tar.gz"
    local sha=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9
    local tmp
    tmp=$(mktemp -d "$tools/download.XXXXXX")
    trap 'rm -rf -- "$tmp"' EXIT
    echo "Downloading uv 0.14.0 for Linux x86_64..."
    if command -v curl >/dev/null; then
        curl --retry 3 -fsSL "$url" -o "$tmp/uv.tar.gz"
    elif command -v wget >/dev/null; then
        wget -q "$url" -O "$tmp/uv.tar.gz"
    else
        echo 'Install curl or wget to download the Python build tools.' >&2
        exit 1
    fi
    echo "$sha  $tmp/uv.tar.gz" | sha256sum -c -
    tar -xzf "$tmp/uv.tar.gz" -C "$tmp" "$archive/uv"
    mv "$tmp/$archive/uv" "$tools/uv-0.14.0"
)

python=${PYTHON:-}
if [[ -n $python ]]; then
    compatible_python "$python" || { echo "PYTHON=$python must be 64-bit Python 3.11+" >&2; exit 1; }
else
    for candidate in python3.12 python3.11 python3 python3.13 python3.14; do
        if compatible_python "$candidate"; then
            python=$candidate
            break
        fi
    done
fi

uv=$(command -v uv || true)
if [[ -z $uv && -x $tools/uv-0.14.0 ]]; then uv="$tools/uv-0.14.0"; fi
if [[ -z $uv ]] && { [[ -z $python ]] || ! "$python" -c 'import venv, ensurepip' 2>/dev/null; }; then
    bootstrap_uv
    uv="$tools/uv-0.14.0"
fi

if [[ -z $python ]]; then
    echo "No compatible system Python. Preparing project-local 64-bit Python 3.12..."
    export UV_PYTHON_INSTALL_DIR="$tools/python"
    "$uv" python install --no-bin cpython-3.12-linux-x86_64-gnu
    python=$("$uv" python find --system --managed-python cpython-3.12-linux-x86_64-gnu)
fi
compatible_python "$python" || { echo 'Failed to prepare 64-bit Python 3.11+' >&2; exit 1; }
"$python" -c 'import sys; print("Building with", sys.executable, sys.version.split()[0], "(64-bit)")'
version=$("$python" scripts/get_version.py)

# Preserve an old environment if it refers to a different or expired interpreter.
if [[ -f $venv/pyvenv.cfg ]]; then
    base=$("$python" -c 'import sys; print(sys.base_prefix)')
    old=$("$venv/bin/python" -c 'import sys; print(sys.base_prefix)' 2>/dev/null || true)
    if [[ $base != "$old" || ( -z $uv && ! -x $venv/bin/pip ) ]]; then
        previous=$(mktemp -d build/previous-venv.XXXXXX)
        mv "$venv" "$previous/"
        echo "Previous build environment saved in $previous"
    fi
fi
if [[ -n $uv ]]; then
    "$uv" venv --allow-existing --python "$python" "$venv"
    "$uv" pip install --python "$venv/bin/python" -e '.[dev,build]'
else
    "$python" -m venv "$venv"
    "$venv/bin/python" -m pip install -e '.[dev,build]'
fi
source "$venv/bin/activate"
python -m pytest -q
python -m PyInstaller --clean --noconfirm GAssetVault.spec
bundle=dist/GAssetVault
test -x "$bundle/GAssetVault"
test -s "$bundle/_internal/gasset_vault/web/index.html"
test -s "$bundle/_internal/scripts/blender_convert.py"
python scripts/linux/smoke.py "$bundle/gasset-vault-cli" "$version"
cp scripts/linux/{install.sh,uninstall.sh,gasset-vault.desktop,gasset-vault.service} "$bundle/"
echo "$version" > "$bundle/VERSION"
tar -C dist -czf "dist/GAssetVault-$version-linux-x86_64.tar.gz" GAssetVault
if [[ ${1:-} == --deb ]]; then
    scripts/linux/build_deb.sh
fi
(
    cd dist
    files=("GAssetVault-$version-linux-x86_64.tar.gz")
    if [[ ${1:-} == --deb ]]; then files+=("gasset-vault_${version}_amd64.deb"); fi
    sha256sum "${files[@]}" > SHA256SUMS
)
