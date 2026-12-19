#!/usr/bin/env bash
set -euo pipefail
root="$HOME/.local/opt/gasset-vault"
[[ -f $root/.managed && ! -L $root ]] || { echo "No managed user installation"; exit 0; }
unit="$HOME/.config/systemd/user/gasset-vault.service"
if [[ $(readlink "$unit" || :) == "$root/current/gasset-vault.service" ]]; then
    systemctl --user disable --now gasset-vault.service 2>/dev/null || :
    unlink "$unit"
fi
for path in "$HOME/.local/bin/gasset-vault" "$HOME/.local/share/applications/gasset-vault.desktop"; do
    if [[ $(readlink "$path" || :) == "$root/current/"* ]]; then unlink "$path"; fi
done
if [[ -L $root/current ]]; then unlink "$root/current"; fi
for dir in "$root"/[0-9]*; do
    if [[ ! -L $dir && -f $dir/.installed ]]; then rm -rf -- "$dir"; fi
done
unlink "$root/.managed"
rmdir "$root" 2>/dev/null || :
systemctl --user daemon-reload 2>/dev/null || :
echo "Removed user installation. Vault data retained."
