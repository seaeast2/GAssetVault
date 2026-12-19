#!/usr/bin/env bash
# Test the tarball without touching a real home directory or user service.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
export HOME="$work/게임 개발" XDG_RUNTIME_DIR="$work/runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$work/bus"
unset GASSET_VAULT_DATA_DIR
mkdir -p "$HOME/.gasset_vault"
echo '{}' > "$HOME/.gasset_vault/settings.json"
tar -xzf "$1" -C "$work"
src=$work/GAssetVault
version=$(cat "$src/VERSION")
root="$HOME/.local/opt/gasset-vault"
cli="$HOME/.local/bin/gasset-vault"
echo 0.0.0 > "$src/VERSION"
"$src/install.sh"
echo "$version" > "$src/VERSION"
"$src/install.sh"
"$src/install.sh"
test "$(readlink "$root/current")" = "$version"
grep -F "Exec=\"$cli\" desktop" "$HOME/.local/share/applications/gasset-vault.desktop"
python3 scripts/linux/smoke.py "$cli" "$version"
# Simulate a running user service that fails after the symlink switch.
mkdir "$work/mock"
cat > "$work/mock/systemctl" <<'MOCK'
#!/bin/sh
if [ "$2" = restart ]; then
    current=$(readlink "$HOME/.local/opt/gasset-vault/current")
    echo "$current" >> "$HOME/restarts"
    test "$current" != "0.0.1"
fi
MOCK
chmod +x "$work/mock/systemctl"
echo 0.0.1 > "$src/VERSION"
if PATH="$work/mock:$PATH" "$src/install.sh"; then exit 1; fi
test "$(readlink "$root/current")" = "$version"
test "$(cat "$HOME/restarts")" = "$(printf '0.0.1\n%s' "$version")"
printf '#!/bin/sh\nexit 1\n' > "$src/gasset-vault-cli"
if "$src/install.sh"; then exit 1; fi
test "$(readlink "$root/current")" = "$version"
"$root/current/uninstall.sh"
test ! -L "$cli"
test ! -e "$root"
test -s "$HOME/.gasset_vault/settings.json"
