#!/usr/bin/env bash
set -euo pipefail
# Implementation files come from the installed Python package.
BASE=$A4A_ASSETS
# Settings arrive as validated values from the CLI (config.toml). Running this
# file directly falls back to the same defaults.
ROOT=${A4A_ROOT:-yes}
WRITABLE=${A4A_WRITABLE:-yes}
GPU=${A4A_GPU:-nvidia}
GUI=${A4A_GUI:-auto}
FORWARD_SSH=no
FORWARD_GPG=no
STATE=${A4A_STATE:-${XDG_DATA_HOME:-$HOME/.local/share}/apptainer4agents}
EXTRA=()
if [[ -n ${A4A_EXTRA:-} ]]; then
    mapfile -t EXTRA <<< "$A4A_EXTRA"
fi
die() { printf 'a4a: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
Usage: a4a [options] [build|run|shell] [-- program arguments]

Commands:
  build              Download dependencies and create the environment
  run                Start sandboxed pi (default command)
  shell              Open Bash

Options (before the command):
  --ssh-agent        Forward the host SSH agent (authentication authority)
  --gpg-agent        Forward the host GPG extra socket (sign/decrypt authority)
  --no-scan          Skip secret scanning for this launch; keep the blocklist
  --no-root          Disable fakeroot (enabled by default)
  --state DIR        Persistent environment location
  --project DIR      Project directory (default: current directory)
  --gpu MODE         none | nvidia | amd (default: saved build choice)
  --gui MODE         auto | none | x11 | wayland | both (default: auto)
                     auto and both skip displays this shell cannot reach
  --read-only        Read-only system filesystem; home/project stay writable
  --writable         Writable system filesystem (default)
  --help             Show this help
  --version          Show the a4a version

Examples:
  a4a build
  a4a run
  a4a --no-root shell
  a4a --gpu nvidia run    # If not enabled during build; overrides one launch
  a4a shell -- -c 'pi --version'

Run from host herdr; Ovis stays on the host. Do not use sudo.
HELP
}
GPU_OVERRIDE=
PROJECT=$PWD
while (($#)); do
    case $1 in
        --state|--project|--gpu|--gui)
            (($# >= 2)) || die "missing value for $1"
            case $1 in
                --state) STATE=$2;; --project) PROJECT=$2;;
                --gpu) GPU=$2; GPU_OVERRIDE=yes;; --gui) GUI=$2;;
            esac; shift 2;;
        --ssh-agent) FORWARD_SSH=yes; shift;;
        --gpg-agent) FORWARD_GPG=yes; shift;;
        --no-scan) A4A_SECRET_SCAN=no; shift;;
        --no-root) ROOT=no; shift;;
        --read-only) WRITABLE=no; shift;;
        --writable) WRITABLE=yes; shift;;
        --help|-h) usage; exit;;
        --*) die "unknown option: $1";;
        *) break;;
    esac
done
ACTION=${1:-run}; (($# == 0)) || shift
[[ ${1:-} != -- ]] || shift
case $GPU in none|nvidia|amd) ;; *) die 'invalid GPU mode';; esac
case $GUI in auto|none|x11|wayland|both) ;; *) die 'invalid display mode';; esac
case $ACTION in build|run|shell) ;; *) die "unknown command: $ACTION";; esac
[[ $ROOT == yes || $ROOT == no ]] || die 'ROOT must be yes or no'
[[ $WRITABLE == yes || $WRITABLE == no ]] || die 'WRITABLE must be yes or no'
[[ $EUID != 0 ]] || die 'run as a regular user, without sudo'
mkdir -p -- "$STATE"
STATE=$(cd -- "$STATE" && pwd)
IMAGE=$STATE/rootfs
# Prefer the local runtime; build installs it if no host runtime is available.
export PATH="$STATE/runtime/bin:$PATH"
if ! command -v apptainer >/dev/null; then
    [[ $ACTION == build ]] || die 'run a4a build first (also installs Apptainer)'
    bash "$BASE/bootstrap.sh" "$STATE"
fi
if [[ $ACTION == build ]]; then
    (($# == 0)) || die 'build takes no program arguments'
    [[ ! -e $IMAGE ]] || die "sandbox already exists: $IMAGE (will not overwrite)"
    cd -- "$BASE"
    # Save validated values as data, without executing them on later launches.
    printf '%s\n' pi "$GPU" > "$STATE/build-defaults"
    exec apptainer build --fakeroot --sandbox "$IMAGE" container.def
fi
[[ -d $IMAGE ]] || die 'run a4a build first'
if [[ -f $STATE/build-defaults ]]; then
    { read -r HERDR; read -r BUILD_GPU; } < "$STATE/build-defaults"
    case $BUILD_GPU in none|nvidia|amd) ;; *) die 'invalid saved GPU choice';; esac
    [[ $GPU_OVERRIDE == yes ]] || GPU=$BUILD_GPU
fi
[[ -n ${HOME:-} && -d $HOME ]] || die 'HOME must point to your host home directory'
HOST_HOME=$(cd -- "$HOME" && pwd -P)
# Preserve absolute host paths saved by herdr and pi. --writable needs a target.
[[ $HOST_HOME != / ]] || die 'HOME must not be the host root'
mkdir -p -- "$IMAGE$HOST_HOME"
# Mount targets must exist when using --writable.
mkdir -p "$STATE/tmp/.X11-unix" "$STATE/var-tmp"
chmod 1777 "$STATE/tmp" "$STATE/var-tmp"
touch "$STATE/tmp/a4a-wayland" "$STATE/tmp/a4a-xauthority"
args=(exec --cleanenv --contain --no-mount hostfs,cwd --home "$HOST_HOME:/home/agent"
    --bind "$STATE/tmp:/tmp" --bind "$STATE/var-tmp:/var/tmp"
    --bind /dev/full:/dev/full --bind "$HOST_HOME:$HOST_HOME"
    --bind "$BASE/pi-wrapper:/opt/a4a/pi-wrapper:ro")
[[ $WRITABLE == no ]] || args+=(--writable)
[[ $ROOT == no ]] || args+=(--fakeroot)
[[ -d $PROJECT ]] || die "project directory not found: $PROJECT"
PROJECT=$(cd -- "$PROJECT" && pwd)
# Do not expose container home and rootfs through the project mount.
[[ $PROJECT != / ]] || die 'do not share the host root as a project'
[[ $STATE != "$PROJECT" && $STATE != "$PROJECT/"* ]] || die 'state must be outside the project'
args+=(--bind "$PROJECT:/workspace" --pwd "$PROJECT")
# Same-path state is readable by host Ovis.
mkdir -p "$STATE/pi" "$IMAGE$STATE/pi"
args+=(--bind "$STATE/pi:$STATE/pi" --env "A4A_PI_STATE=$STATE/pi" --env "A4A_HOST_HOME=$HOST_HOME")
# Forward individual sockets, never the host runtime directory. Fixed targets
# survive Apptainer --writable; Bubblewrap rebinds them after hiding /tmp.
if [[ $FORWARD_SSH == yes ]]; then
    [[ -n ${SSH_AUTH_SOCK:-} && -S $SSH_AUTH_SOCK ]] || die '--ssh-agent requires a live SSH_AUTH_SOCK'
    touch "$STATE/tmp/a4a-ssh-agent"
    args+=(--bind "$SSH_AUTH_SOCK:/tmp/a4a-ssh-agent" --env A4A_SSH_AGENT_SOCKET=/tmp/a4a-ssh-agent)
fi
if [[ $FORWARD_GPG == yes ]]; then
    command -v gpgconf >/dev/null || die '--gpg-agent requires host gpgconf'
    gpg_home=$(gpgconf --list-dirs homedir)
    gpg_socket=$(gpgconf --list-dirs agent-extra-socket)
    [[ -S $gpg_socket ]] || die '--gpg-agent requires a running GPG extra socket (start it with gpgconf --launch gpg-agent)'
    [[ -d $gpg_home ]] || die 'GPG home directory not found'
    mkdir -p "$IMAGE$gpg_home"
    touch "$STATE/tmp/a4a-gpg-agent"
    args+=(--bind "$gpg_socket:/tmp/a4a-gpg-agent" --bind "$gpg_home:$gpg_home:ro"
        --env A4A_GPG_AGENT_SOCKET=/tmp/a4a-gpg-agent --env "A4A_GPG_HOME=$gpg_home")
fi
args+=(--env "A4A_DENIED_HOME_PATHS=${A4A_DENIED_HOME_PATHS:-[]}" --env "A4A_SECRET_SCAN=${A4A_SECRET_SCAN:-yes}")
for name in HERDR_ENV HERDR_PANE_ID HERDR_TAB_ID HERDR_WORKSPACE_ID HERDR_SOCKET_PATH TERM_PROGRAM; do
    [[ -z ${!name:-} ]] || args+=(--env "$name=${!name}")
done
case $GPU in nvidia) args+=(--nv);; amd) args+=(--rocm);; esac
# Resolve display sharing into two independent requests. "auto" takes what this
# shell can reach; "both" wants every backend but skips the absent ones.
share_x11=no
share_wayland=no
case $GUI in
    auto)
        [[ -z ${DISPLAY:-} ]] || share_x11=yes
        [[ -z ${WAYLAND_DISPLAY:-} ]] || share_wayland=yes;;
    both)
        share_x11=yes
        share_wayland=yes
        [[ -n ${DISPLAY:-} ]] || share_x11=no
        [[ -n ${WAYLAND_DISPLAY:-} ]] || share_wayland=no
        [[ $share_x11$share_wayland != nono ]] ||
            printf 'a4a: no display found; running without GUI sharing\n' >&2;;
    x11) share_x11=yes;;
    wayland) share_wayland=yes;;
esac
if [[ $share_x11 == yes ]]; then
    [[ -n ${DISPLAY:-} ]] || die 'DISPLAY is not set'
    [[ -d /tmp/.X11-unix ]] || die 'X11 socket directory not found'
    args+=(--bind /tmp/.X11-unix:/tmp/.X11-unix --env "DISPLAY=$DISPLAY")
    auth=${XAUTHORITY:-$HOME/.Xauthority}
    if [[ -f $auth ]]; then
        args+=(--bind "$auth:/tmp/a4a-xauthority:ro" --env XAUTHORITY=/tmp/a4a-xauthority)
    fi
fi
if [[ $share_wayland == yes ]]; then
    [[ -n ${XDG_RUNTIME_DIR:-} && -n ${WAYLAND_DISPLAY:-} ]] || die 'Wayland environment is not set'
    socket=$WAYLAND_DISPLAY
    [[ $socket == /* ]] || socket=$XDG_RUNTIME_DIR/$socket
    [[ -S $socket ]] || die "Wayland socket not found: $socket"
    args+=(--bind "$socket:/tmp/a4a-wayland" --env XDG_RUNTIME_DIR=/tmp --env WAYLAND_DISPLAY=a4a-wayland)
fi
if [[ $ACTION == shell ]]; then
    set -- bash "$@"
else
    # Package data may not retain executable permissions.
    set -- /usr/bin/python3 /opt/a4a/pi-wrapper/guard.py "$@"
fi
exec apptainer "${args[@]}" "${EXTRA[@]}" "$IMAGE" "$@"
