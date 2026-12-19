#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
version=$(cat "$src/VERSION")
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
root="$HOME/.local/opt/gasset-vault"
cli="$HOME/.local/bin/gasset-vault"
unit="$HOME/.config/systemd/user/gasset-vault.service"
desktop="$HOME/.local/share/applications/gasset-vault.desktop"
if [[ -e /usr/bin/gasset-vault || -L $root || ( -e $root && ! -f $root/.managed ) ]]; then
    echo "Conflicting installation. Remove it before installing." >&2
    exit 1
fi
paths=("$cli" "$unit" "$desktop")
targets=(gasset-vault-cli gasset-vault.service gasset-vault.desktop)
for i in "${!paths[@]}"; do
    path=${paths[i]}
    if [[ -e $path || -L $path ]] && [[ $(readlink "$path" || :) != "$root/current/${targets[i]}" ]]; then
        echo "Refusing to overwrite $path" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$path")"
done
mkdir -p "$root"
touch "$root/.managed"
previous=$(readlink "$root/current" || :)
active=false
changed=false
stage=$(mktemp -d "$root/.stage.XXXXXX")
dest="$root/$version"
rollback() {
    if $changed; then
        if [[ -n $previous ]]; then
            ln -s "$previous" "$stage/old"
            mv -Tf "$stage/old" "$root/current"
        else
            unlink "$root/current"
            for path in "${paths[@]}"; do unlink "$path" 2>/dev/null || :; done
        fi
        if [[ -d $stage/prior ]]; then
            mv "$dest" "$stage/failed"
            mv "$stage/prior" "$dest"
        fi
        systemctl --user daemon-reload 2>/dev/null || :
        if $active; then systemctl --user restart gasset-vault.service || :; fi
    fi
    rm -rf -- "$stage"
}
trap rollback EXIT
cp -a "$src" "$stage/new"
touch "$stage/new/.installed"
sed -i 's|/usr/bin/gasset-vault|"%h/.local/bin/gasset-vault"|' "$stage/new/gasset-vault.service"
# Desktop Entry quoting is independent of shell quoting. Use a literal
# executable path so launching never evaluates a shell command.
escaped=${cli//%/%%}
escaped=${escaped//\\/\\\\\\\\}
escaped=${escaped//\"/\\\\\"}
escaped=${escaped//\$/\\\\$}
escaped=${escaped//\`/\\\\\`}
sed -i '/^Exec=/d' "$stage/new/gasset-vault.desktop"
printf 'Exec="%s" desktop\n' "$escaped" >> "$stage/new/gasset-vault.desktop"
"$stage/new/gasset-vault-cli" --help >/dev/null
if systemctl --user is-active --quiet gasset-vault.service 2>/dev/null; then
    active=true
fi
if [[ -e $dest ]]; then
    [[ -f $dest/.installed && ! -L $dest ]] || exit 1
    mv "$dest" "$stage/prior"
fi
mv "$stage/new" "$dest" || { if [[ -d $stage/prior ]]; then mv "$stage/prior" "$dest"; fi; exit 1; }
changed=true
ln -s "$version" "$stage/current"
mv -Tf "$stage/current" "$root/current"
for i in "${!paths[@]}"; do
    ln -sfnT "$root/current/${targets[i]}" "${paths[i]}"
done
systemctl --user daemon-reload 2>/dev/null || :
if $active; then
    systemctl --user restart gasset-vault.service
    sleep 2
    systemctl --user is-active --quiet gasset-vault.service
fi
changed=false
echo "Installed GAssetVault $version. Run: \"$cli\" desktop"
echo "Uninstall: \"$root/current/uninstall.sh\""
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo 'Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"' ;;
esac
