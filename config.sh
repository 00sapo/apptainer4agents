# Trusted Bash file: executed by the CLI. Uncomment ONE choice per setting.
HERDR=herdr
# HERDR=herdr-app               # desktop alternative; does not install the TUI
ROOT=yes
# ROOT=no                      # equivalent to --no-root
STATE=${XDG_DATA_HOME:-$HOME/.local/share}/apptainer4agents
# STATE=/path/to/disk/agents
# GPU=none
GPU=nvidia
# GPU=amd
# GUI=auto
# GUI=none
# GUI=x11
# GUI=wayland
GUI=both
WRITABLE=yes
# WRITABLE=no
# Extra Apptainer arguments, before the image:
EXTRA=()
# EXTRA=(--bind /data:/data)
