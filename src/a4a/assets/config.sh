# Trusted Bash file: executed by the CLI. Uncomment ONE choice per setting.
ROOT=yes
# ROOT=no                      # equivalent to --no-root
STATE=${XDG_DATA_HOME:-$HOME/.local/share}/apptainer4agents
# STATE=/path/to/disk/agents
# GPU=none
GPU=nvidia
# GPU=amd
GUI=auto                     # share whatever display this shell can reach
# GUI=none
# GUI=x11
# GUI=wayland
# GUI=both                   # x11 and wayland, skipping the absent one
WRITABLE=yes
# WRITABLE=no
# Extra Apptainer arguments, before the image:
EXTRA=()
# EXTRA=(--bind /data:/data)
