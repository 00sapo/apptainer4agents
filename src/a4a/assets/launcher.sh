#!/usr/bin/env bash
set -euo pipefail
# Implementation files come from the installed Python package.
BASE=$A4A_ASSETS
# Settings arrive as validated values from the CLI (config.toml).
ROOT=$A4A_ROOT
WRITABLE=$A4A_WRITABLE
GPU=$A4A_GPU
GUI=$A4A_GUI
STATE=$A4A_STATE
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
STATE=$(cd -- "$STATE" && pwd -P)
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
    # Save the validated value as data, without executing it on later launches.
    printf '%s\n' "$GPU" > "$STATE/build-defaults"
    exec apptainer build --fakeroot --sandbox "$IMAGE" container.def
fi
[[ -d $IMAGE ]] || die 'run a4a build first'
if [[ -f $STATE/build-defaults ]]; then
    # Older runs saved "pi" and the GPU on two lines; the last non-empty line wins.
    BUILD_GPU=
    while IFS= read -r saved || [[ -n $saved ]]; do
        [[ -z $saved ]] || BUILD_GPU=$saved
    done < "$STATE/build-defaults"
    case $BUILD_GPU in none|nvidia|amd) ;; *) die 'invalid saved GPU choice';; esac
    [[ $GPU_OVERRIDE == yes ]] || GPU=$BUILD_GPU
fi
[[ -n ${HOME:-} && -d $HOME ]] || die 'HOME must point to your host home directory'
HOST_HOME=$(cd -- "$HOME" && pwd -P)
# Preserve absolute host paths saved by herdr and pi. --writable needs a target.
[[ $HOST_HOME != / ]] || die 'HOME must not be the host root'
mkdir -p -- "$IMAGE$HOST_HOME"
# Mount targets must exist when using --writable.
mkdir -p "$STATE/tmp/.X11-unix" "$STATE/tmp/a4a-host-broker" "$STATE/var-tmp"
chmod 1777 "$STATE/tmp" "$STATE/var-tmp"
touch "$STATE/tmp/a4a-wayland" "$STATE/tmp/a4a-xauthority"
args=(exec --cleanenv --contain --no-mount hostfs,cwd --home "$HOST_HOME:/home/agent"
    --bind "$STATE/tmp:/tmp" --bind "$STATE/var-tmp:/var/tmp"
    --bind /dev/full:/dev/full --bind "$HOST_HOME:$HOST_HOME"
    --bind "$BASE/pi-wrapper:/opt/a4a/pi-wrapper:ro")
[[ $WRITABLE == no ]] || args+=(--writable)
[[ $ROOT == no ]] || args+=(--fakeroot)
[[ -d $PROJECT ]] || die "project directory not found: $PROJECT"
PROJECT=$(cd -- "$PROJECT" && pwd -P)
[[ $PROJECT != / ]] || die 'do not share the host root as a project'
[[ $PROJECT != "$STATE" && $PROJECT != "$STATE/"* ]] || die 'project must be outside the state directory'
args+=(--bind "$PROJECT:/workspace" --pwd "$PROJECT")
if [[ $ACTION == run || $ACTION == shell ]]; then
    # Re-use the host's pi. Node comes from the image; the package tree (if any)
    # must be readable at the same path inside the container.
    pi_bin=$(command -v pi 2>/dev/null || true)
    if [[ -z $pi_bin ]]; then
        [[ $ACTION == shell ]] || die 'pi not found in PATH; install pi on the host'
    else
        PI_REAL=$(readlink -f -- "$pi_bin") || die "cannot resolve pi: $pi_bin"
        [[ -f $PI_REAL && -x $PI_REAL ]] || die "pi is not executable: $pi_bin"
        PI_MOUNT=$PI_REAL
        probe=$(dirname -- "$PI_REAL")
        while [[ $probe != / ]]; do
            if [[ -f $probe/package.json ]]; then PI_MOUNT=$probe; break; fi
            probe=$(dirname -- "$probe")
        done
        if [[ $PI_MOUNT != "$HOST_HOME" && $PI_MOUNT != "$HOST_HOME/"* && \
              $PI_MOUNT != "$PROJECT" && $PI_MOUNT != "$PROJECT/"* ]]; then
            if [[ -d $PI_MOUNT ]]; then
                mkdir -p -- "$IMAGE$PI_MOUNT"
            else
                mkdir -p -- "$(dirname -- "$IMAGE$PI_MOUNT")"
                touch -- "$IMAGE$PI_MOUNT"
            fi
            args+=(--bind "$PI_MOUNT:$PI_MOUNT:ro")
        fi
        args+=(--env "A4A_PI_REAL=$PI_REAL")
    fi
fi
# Same-path state is readable by host Ovis.
mkdir -p "$STATE/pi" "$IMAGE$STATE/pi"
args+=(--bind "$STATE/pi:$STATE/pi" --env "A4A_PI_STATE=$STATE/pi" --env "A4A_STATE=$STATE" --env "A4A_HOST_HOME=$HOST_HOME")
args+=(--env "A4A_DENIED_HOME_PATHS=$A4A_DENIED_HOME_PATHS" --env "A4A_SECRET_SCAN=$A4A_SECRET_SCAN" --env "A4A_SECRET_SCAN_DEPTH=$A4A_SECRET_SCAN_DEPTH" --env "A4A_BILLION_CONTEXT=$A4A_BILLION_CONTEXT")
# --cleanenv drops the host environment; forward the user's editor choice to Pi.
for name in HERDR_ENV HERDR_PANE_ID HERDR_TAB_ID HERDR_WORKSPACE_ID HERDR_SOCKET_PATH TERM_PROGRAM; do
    [[ -z ${!name:-} ]] || args+=(--env "$name=${!name}")
done
if [[ $ACTION == run && ( -n ${EDITOR:-} || -n ${VISUAL:-} ) ]]; then
    # Pi opens the host broker's frozen, approved editor instead of a sandbox binary.
    host_editor='/usr/bin/python3 /opt/a4a/pi-wrapper/host_editor.py'
    args+=(--env "EDITOR=$host_editor" --env "VISUAL=$host_editor")
else
    for name in EDITOR VISUAL; do
        [[ -z ${!name:-} ]] || args+=(--env "$name=${!name}")
    done
fi
case $GPU in nvidia) args+=(--nv);; amd) args+=(--rocm);; esac
# Resolve display sharing into two independent requests. "auto" and "both"
# share what they can reach; "both" also reports a shell with no display at all.
share_x11=no
share_wayland=no
case $GUI in
    auto|both)
        [[ -z ${DISPLAY:-} ]] || share_x11=yes
        [[ -z ${WAYLAND_DISPLAY:-} ]] || share_wayland=yes
        if [[ $GUI == both && $share_x11$share_wayland == nono ]]; then
            printf 'a4a: no display found; running without GUI sharing\n' >&2
        fi;;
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
if [[ $ACTION == run ]]; then
    export A4A_PROJECT=$PROJECT A4A_GITLEAKS=$IMAGE/usr/bin/gitleaks
    exec "${A4A_HOST_PYTHON:-python3}" "$BASE/pi-wrapper/host.py" \
        apptainer "${args[@]}" "${EXTRA[@]}" "$IMAGE" "$@"
fi
exec apptainer "${args[@]}" "${EXTRA[@]}" "$IMAGE" "$@"
