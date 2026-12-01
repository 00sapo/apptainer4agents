```text
          __________________________
         /  herdr  |  pi  |  omp    /|
        /__________________________/ |
        |                          | |
        |   a p p t a i n e r      | /
        |__________________________|/
                    a4a
```

# a4a — a persistent workspace for coding agents

## Why

Build your workspace once. Open it with herdr, run pi or omp, and keep your
packages and settings between sessions. No sudo needed to build or run.

## Features

- Choose **herdr** (terminal) or **herdr-app** (desktop).
- Pi, omp, and DeltaBox Lite included. No pi-deltabox extension installed.
- Writable system and persistent home. Fakeroot enabled by default.
- Optional NVIDIA/AMD GPU access and X11/Wayland display sharing.

## User guide

### Small example commands

```sh
./a4a build                 # Prepare the workspace once
./a4a run                   # Open it; keep working where you left off
./a4a shell                 # Open Bash to install packages or run commands
./a4a --no-root run         # Run without simulated root
./a4a --gpu nvidia run      # If GPU access was not enabled during build
```

### Installation

On a Debian/Ubuntu PC:

```sh
sudo apt-get update
# Common download and archive tools.
sudo apt-get install -y bash curl ca-certificates tar bzip2
# Tools for running containers without host root privileges.
sudo apt-get install -y uidmap fakeroot
```

In `config.sh`, uncomment **one** interface and optionally enable your GPU:

```sh
HERDR=herdr
# HERDR=herdr-app

GPU=none
# GPU=nvidia
# GPU=amd
```

Then run `./a4a build`. It downloads Apptainer if missing and installs the
container software. Run it as your normal user, **not with sudo**.

If fakeroot fails, ensure your user has at least 65,536 IDs assigned in both
`/etc/subuid` and `/etc/subgid`, and user namespaces are enabled.
Follow [Apptainer's setup guide](https://apptainer.org/docs/admin/latest/user_namespace.html#fakeroot-feature).

**Desktop only:** herdr-app needs X11/Wayland and a working Vulkan driver.
Install the driver for your hardware on the host:

```sh
# Ubuntu + NVIDIA:
sudo apt-get install -y ubuntu-drivers-common libvulkan1 vulkan-tools
sudo ubuntu-drivers autoinstall
sudo reboot

# Debian + NVIDIA (enable contrib, non-free and non-free-firmware first):
sudo apt-get install -y linux-headers-$(uname -r) nvidia-driver nvidia-vulkan-icd libvulkan1 vulkan-tools
sudo reboot

# Intel/AMD on either distribution, instead of the NVIDIA commands:
sudo apt-get install -y libvulkan1 mesa-vulkan-drivers vulkan-tools
```

Check Vulkan with `vulkaninfo --summary`; for NVIDIA also run `nvidia-smi`.

### Usage

#### Work and continue later

```sh
./a4a run
# Inside a herdr terminal:
pi
# Or: omp
```

Close the interface when done. Next time, run `./a4a run` again.
System changes, home files, and project files stay on disk.

#### Discard system changes

**Stop all programs in the container first, including background herdr servers.**
These commands delete the installed container system and rebuild it. Your home
and project files are kept.

```sh
rm -rf -- ~/.local/share/apptainer4agents/rootfs
./a4a build
./a4a run
```

To also delete saved settings and credentials, remove the home before restarting:

```sh
rm -rf -- ~/.local/share/apptainer4agents/home
```

These paths assume the default location. If you use `--state` or XDG_DATA_HOME,
use that location instead. Deleted files cannot be reloaded; keep a backup if
you may need them later.

#### Try a project change and discard it

From the container shell:

```sh
cd /workspace
deltabox run --abort -- touch trial.txt    # Discard this command's changes
# Or keep them:
deltabox run --commit -- touch keep.txt
```

DeltaBox only tracks commands you run through it. It does not automatically
undo changes made by pi, omp, or herdr.

#### Options

```text
./a4a [options] [build|run|shell] [-- program arguments]
```

| Option | Use |
| --- | --- |
| `--state DIR` | Choose where the workspace is stored. |
| `--project DIR` | Open another project (default: current directory). |
| `--no-root` | Turn off fakeroot for this launch. |
| `--gpu none\|nvidia\|amd` | Override the GPU choice saved during build. |
| `--gui auto\|none\|x11\|wayland\|both` | Choose display sharing (default: auto). |
| `--read-only` | Prevent system changes; home and project remain writable. |
| `--writable` | Allow system changes (default). |
| `--help` | Show command help. |

Options go before the command. For example:

```sh
./a4a --gui none run
./a4a shell -- -c 'pi --version'
```

If GPU access was enabled during build, plain `./a4a run` keeps it enabled.
To change interfaces, select the other one in `config.sh` and rebuild the system.

## Internals

`a4a` is a Bash script. `config.sh` holds defaults; `container.def` defines the
container; `bootstrap.sh` installs local Apptainer when needed.

By default, `~/.local/share/apptainer4agents` contains:

- `rootfs`: the writable container system — **not an overlay**.
- `home`: persistent settings and credentials, mounted at `/home/agent`.
- `runtime`: local Apptainer, if downloaded by the build.
- `tmp`, `var-tmp`: temporary files; `build-defaults`: interface and GPU choices.

Your project appears at `/workspace`. Your host home is not shared automatically.
Pi and the selected herdr interface are available with or without fakeroot.

**This is not a virtual machine:** programs can change shared files, and display
sharing gives access to your desktop. Use one running environment per state directory.

Checks:

```sh
bash -n a4a bootstrap.sh config.sh
python3 -m unittest discover -s tests -v
```

The 14 command-generation tests pass. Local Apptainer installation was tested;
the container build was blocked by missing host account mappings. Full startup,
GPU, and display support still need testing.

[Apptainer](https://apptainer.org/docs/user/latest/) ·
[herdr](https://github.com/herdrdev/herdr) ·
[herdr-app](https://github.com/herdrdev/herdr-app) ·
[DeltaBox Lite](https://github.com/delta-box/deltabox-lite)

Author: apptainer4agents project · Date: 2026-12-01 · Version: 0.4
Status: prototype · Readers: Linux users · Reading time: 3 minutes
