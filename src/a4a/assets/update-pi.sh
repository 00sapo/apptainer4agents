#!/usr/bin/env bash
set -euo pipefail
# Replace only the npm-installed pi inside the existing writable sandbox.
# The launcher runs this as root (fakeroot) in the rootfs; it never runs at build.
# /usr/local/bin/pi stays the guard entrypoint; only /usr/local/bin/pi-real moves,
# and every other installed package keeps its files.
die() { printf 'a4a update: %s\n' "$*" >&2; exit 1; }

(($# == 0)) || die 'a4a update takes no arguments'
# A4A_UPDATE_ROOT exists for tests; the sandbox always uses the real paths.
root=${A4A_UPDATE_ROOT:-}
pi_root=$root/opt/a4a/pi
bin_dir=$root/usr/local/bin
package=@earendil-works/pi-coding-agent

# Sanity check: an a4a image keeps the guard at /usr/local/bin/pi. Refuse to
# touch a container whose entrypoint is something else.
[[ -L $bin_dir/pi ]] || die "not an a4a image, pi entrypoint missing: $bin_dir/pi"
# The build image provides both; fail before npm touches anything if one is lost.
command -v npm >/dev/null || die 'npm is missing from the container'
command -v python3 >/dev/null || die 'python3 is missing from the container'

# Resolve the latest release from npm metadata inside the container, so no host
# npm is needed. Only an exact version may reach the install step.
version=$(npm view "$package" version 2>/dev/null) ||
    die 'cannot read the latest pi version from npm; installed pi is unchanged'
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$ ]] ||
    die "npm returned an invalid pi version; installed pi is unchanged"
printf 'Latest %s release: %s\n' "$package" "$version" >&2

# Verify one installed tree, report why not, and print its package-relative pi
# entry point. Applied to the staged copy and to an already installed version.
verify() {
    local package_dir=$1/node_modules/$package manifest entry target output
    manifest=$package_dir/package.json
    [[ -f $manifest ]] || { printf 'missing package metadata: %s\n' "$manifest" >&2; return 1; }
    # Ask the package where its pi entry point is instead of assuming a path.
    entry=$(python3 - "$manifest" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding='utf-8'))
entry = data.get('bin')
if isinstance(entry, dict):
    entry = entry.get('pi') or (next(iter(entry.values())) if len(entry) == 1 else None)
if not isinstance(entry, str) or not entry:
    raise SystemExit('package.json has no pi bin')
print(entry.removeprefix('./'))
PY
) || { printf 'unreadable pi bin in %s\n' "$manifest" >&2; return 1; }
    target=$package_dir/$entry
    [[ -f $target ]] || { printf 'pi entry point missing: %s\n' "$target" >&2; return 1; }
    chmod +x -- "$target" || return 1
    output=$("$target" --version 2>&1) || { printf 'pi does not start: %s\n' "$target" >&2; return 1; }
    printf 'Verified: %s\n' "$output" >&2
    printf '%s\n' "$entry"
}

mkdir -p -- "$pi_root"
stage=$pi_root/.staging-$$
new=$bin_dir/pi-real.$$
trap 'rm -rf -- "$stage"; rm -f -- "$new"' EXIT
mkdir -- "$stage"

printf 'Installing %s@%s into %s...\n' "$package" "$version" "$pi_root" >&2
# --prefix keeps the install local; --no-bin-links means npm never writes
# /usr/local/bin, so the guard symlink and the live pi-real cannot be replaced.
npm install --prefix "$stage" --no-bin-links --ignore-scripts --no-save \
    --no-audit --no-fund "$package@$version" >&2 ||
    die 'npm install failed; installed pi is unchanged'

relative=$(verify "$stage") || die 'staged pi failed verification; installed pi is unchanged'

# Only now commit the staged tree; a previous version stays for rollback and
# for sessions that already loaded files from it.
final=$pi_root/$version
if [[ -e $final ]]; then
    # Never activate an existing tree without the same checks: a damaged copy
    # would leave pi-real dangling while the command reports success.
    relative=$(verify "$final") ||
        die "existing $final failed verification; remove it with no session running, then retry"
    rm -rf -- "$stage"
else
    mv -- "$stage" "$final"
fi

previous=
[[ ! -L $bin_dir/pi-real ]] || previous=$(readlink -- "$bin_dir/pi-real")
target=$final/node_modules/$package/$relative
# Replace the symlink atomically, so a launch never sees a dangling pi-real.
ln -sfn -- "$target" "$new"
mv -T -- "$new" "$bin_dir/pi-real"

printf 'pi %s is now active: %s -> %s\n' "$version" "$bin_dir/pi-real" "$target"
[[ -z $previous ]] || printf 'previous target kept: %s\n' "$previous"
printf 'Unchanged: %s/pi (guard), /usr/local/lib/node_modules and other packages.\n' "$bin_dir"
printf 'Stop running sessions before deleting old %s/* directories.\n' "$pi_root"
