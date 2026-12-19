#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
bundle=dist/GAssetVault
version=$(cat "$bundle/VERSION")
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
chmod 755 "$stage"
mkdir -p "$stage"/{DEBIAN,opt/gasset-vault,usr/bin,usr/lib/systemd/user,usr/share/applications}
cp -a "$bundle"/{GAssetVault,gasset-vault-cli,_internal,VERSION} "$stage/opt/gasset-vault/"
ln -s /opt/gasset-vault/gasset-vault-cli "$stage/usr/bin/gasset-vault"
install -m644 "$bundle/gasset-vault.service" "$stage/usr/lib/systemd/user/"
install -m644 "$bundle/gasset-vault.desktop" "$stage/usr/share/applications/"
cat > "$stage/DEBIAN/control" <<META
Package: gasset-vault
Version: $version
Architecture: amd64
Maintainer: GAssetVault contributors <noreply@github.com>
Section: utils
Priority: optional
Depends: libc6 (>= 2.35), libgcc-s1, libstdc++6, zlib1g
Suggests: xdg-utils, rclone, blender
Description: Local game asset vault with Web UI and MCP server
META
dpkg-deb --root-owner-group -Zgzip -z3 --build "$stage" "dist/gasset-vault_${version}_amd64.deb"
