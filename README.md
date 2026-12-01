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
- Pi and omp included. Pi runs through a read-only Bubblewrap sandbox.
- Writable system and your host home mounted at `/home/agent`. Fakeroot enabled by default.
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

These paths assume the default location. If you use `--state` or XDG_DATA_HOME,
use that location instead. Deleted system files cannot be reloaded; keep a backup
if you may need them later.

#### Pi write permissions

Apptainer mounts your host home at `/home/agent`. Herdr and ordinary shells can
write to it. The `pi` command adds a separate Bubblewrap sandbox: files are
read-only except for temporary files, private pi state, and directories you approve.
The first wrapper launch for a project copies pi's settings, credentials, and trust files into its
private project state; installed extensions and other resources stay read-only.
Settings changed there do not update your host pi settings. Session directories
remain under `/var/tmp/a4a-pi-sessions` in the container and may contain credentials.

When pi needs to write, it calls `request_write_access` with a directory and a
non-empty reason. Pi shows a confirmation dialog through its TUI or RPC client.
After approval, the wrapper restarts pi with the saved conversation. Herdr stays
running. Call `revoke_write_access` to remove access and overlapping grants.
Revocation restarts pi; it does not undo existing changes.
Grants also end when the wrapper exits. Pi receives sandbox instructions automatically.
GUI clients must implement pi's RPC confirmation messages; Ovis compatibility has
not been verified. This is a cooperative approval UI, not an independent security
boundary: sandboxed code can forge its request file.
Resume the last conversation with `pi -c`, or choose one with `pi --session ID`.
Sessions and private settings persist per project; grants do not.

Approved writes change your real files immediately; there is no undo layer.

DeltaBox is no longer installed or managed by this project. If your shared pi
configuration still loads `pi-deltabox`, remove or disable it through pi's package
configuration before testing the wrapper. Your host extensions are not changed
by a container rebuild.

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
- `runtime`: local Apptainer, if downloaded by the build.
- `tmp`, `var-tmp`: temporary files; `build-defaults`: interface and GPU choices.

Your project appears at `/workspace`. Your host home is shared at `/home/agent`.
Any old `STATE/home` from previous versions is left untouched but is no longer used.
Pi and the selected herdr interface are available with or without fakeroot.

**This is not a virtual machine:** programs can change shared files, and display
sharing gives access to your desktop. Use one running environment per state directory.

Checks:

```sh
bash -n a4a bootstrap.sh config.sh
python3 -m unittest discover -s tests -v
node tests/test_request.mjs
```

Tests cover the extension, argument handling, and supervisor restart. Live tests
through `./a4a` also verified pi startup, read-only writes, approval/denial,
automatic restart, and `pi -c` conversation recovery. GPU/display integration and
full interactive TUI behavior are not covered by those checks.

[Apptainer](https://apptainer.org/docs/user/latest/) ·
[herdr](https://github.com/herdrdev/herdr) ·
[herdr-app](https://github.com/herdrdev/herdr-app) ·
[Bubblewrap](https://github.com/containers/bubblewrap)

Author: apptainer4agents project · Date: 2026-12-01 · Version: 0.4
Status: prototype · Readers: Linux users · Reading time: 3 minutes
