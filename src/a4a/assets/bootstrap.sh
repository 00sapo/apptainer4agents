#!/usr/bin/env bash
# Called by build only when Apptainer is missing. No system-wide installation.
set -euo pipefail
PREFIX=$1
case $(uname -sm) in
    'Linux x86_64') PLATFORM=linux-64;;
    'Linux aarch64') PLATFORM=linux-aarch64;;
    *) echo 'Bootstrap supports Linux x86_64/aarch64' >&2; exit 1;;
esac
for tool in curl tar bzip2; do
    command -v "$tool" >/dev/null || { echo "Missing host prerequisite: $tool" >&2; exit 1; }
done
mkdir -p "$PREFIX/downloads"
if [[ ! -x $PREFIX/micro/bin/micromamba ]]; then
    curl --fail --location --retry 3 "https://micro.mamba.pm/api/micromamba/$PLATFORM/latest" -o "$PREFIX/downloads/micromamba.tar.bz2"
    mkdir -p "$PREFIX/micro"
    tar -xjf "$PREFIX/downloads/micromamba.tar.bz2" -C "$PREFIX/micro" bin/micromamba
fi
MAMBA_ROOT_PREFIX=$PREFIX/mamba "$PREFIX/micro/bin/micromamba" create -y -p "$PREFIX/runtime" -c conda-forge --strict-channel-priority apptainer
"$PREFIX/runtime/bin/apptainer" --version
