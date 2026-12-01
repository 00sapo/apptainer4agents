```text
       ______________________
      /  pi in Apptainer    /|
     /____________________/ |
     |  read • ask • write | /
     |____________________|/
               a4a
```

# a4a — sandboxed pi, inside your usual terminal

## Why

Keep herdr and Ovis on your PC. Run pi inside Apptainer, with a read-only view
of your files. Approve access only to directories pi needs to change.

## Features

- `run` starts pi; `shell` opens an unrestricted container Bash.
- Pi can install software in the writable container root; your real files stay read-only until approved.
- Approval and revocation restart only pi, preserving its conversation.
- Host-readable sessions for Ovis; filtered status reports for herdr.
- Persistent container system, optional GPU, fakeroot by default.

## User guide

### Small example commands

Run these from a host herdr pane:

```sh
./a4a build
./a4a run
./a4a run -- -c                  # Continue the last conversation
./a4a run -- --model MODEL
./a4a --gpu nvidia run           # If GPU was not enabled during build
./a4a shell                     # Unrestricted shell: writes affect real files
```

### Installation

Prepare a Debian/Ubuntu PC:

```sh
sudo apt-get update
# Common tools.
sudo apt-get install -y bash python3 curl ca-certificates tar bzip2
# Rootless container helpers.
sudo apt-get install -y uidmap fakeroot
```

Install herdr and Ovis **on the host**, using their own installation guides.
Keep their pi integrations in your usual `~/.pi/agent` configuration; the wrapper
reuses installed extensions read-only. It does not install or configure Ovis.

Distribute just the executable `a4a`: a self-extracting ZIP. Put it anywhere and
run `a4a --help` once. It creates `~/.config/apptainer4agents/config.sh`
(or under `XDG_CONFIG_HOME`) without replacing existing settings.
Edit that file for GPU, display and storage defaults, then run `a4a build`.
The executable can be moved independently; existing container state is not moved.
The build downloads local Apptainer if missing and installs pi, omp and Bubblewrap.
It does not install herdr or herdr-app in new containers.

If fakeroot fails, ensure your account has at least 65,536 subordinate IDs in
both `/etc/subuid` and `/etc/subgid`, and user namespaces are enabled.
See [Apptainer setup](https://apptainer.org/docs/admin/latest/user_namespace.html#fakeroot-feature).

### Usage

Pi knows about two permission tools:

- `request_write_access`: existing directory plus a non-empty reason; prompts
  through pi's TUI/RPC UI, then restarts pi after approval.
- `revoke_write_access`: removes the directory's grant and overlapping grants,
  then restarts pi. Previous writes are not undone.

After approval or denial, pi restarts and receives one automatic message describing
the updated permissions, so it can continue without user prompting.
Grants last until the wrapper exits. Writes affect your real files immediately.
Approval is cooperative: it is not tamper-proof against hostile pi extensions.

| Option | Effect |
| --- | --- |
| `--state DIR` | Store the environment elsewhere. |
| `--project DIR` | Choose the project; default: current directory. |
| `--no-root` | Disable fakeroot. |
| `--gpu none\|nvidia\|amd` | Override the GPU choice saved at build time. |
| `--gui auto\|none\|x11\|wayland\|both` | Choose display sharing. |
| `--read-only` / `--writable` | Container system mode; writable by default. |
| `--help` | Command help. |

Options precede the command; pi arguments follow `--`.
Host NVIDIA/AMD drivers are required for GPU access. A GPU selected during build
is reused by plain `./a4a run`; the build does not install host drivers.

To discard container system changes, stop all container processes first:

```sh
rm -rf -- ~/.local/share/apptainer4agents/rootfs
./a4a build
```

Use your actual state path if customized. This deletes system changes, not your
host home. There is no overlay or undo for writes already made to the host.

## Internals

`scripts/package.py` builds the single-file `a4a` from the repository sources.
Its Bash header uses Python's standard ZIP library to extract versioned assets
under `~/.config/apptainer4agents/bundles`. New bundles leave user settings intact.
No separate `unzip` package is needed.

`scripts/launcher.sh` launches Apptainer; `pi-wrapper/guard.py` launches Bubblewrap and handles
restarts. The home is mounted at both its original path and `/home/agent`.
The working directory keeps its host path; `/workspace` is an additional alias.

Private pi state lives in `STATE/pi`, mounted at the same path inside the container.
`PI_CODING_AGENT_DIR` advertises each project's agent directory. Standard
`agent/sessions` storage avoids the `--session-dir` override Ovis rejects.
These directories contain private settings and may contain credentials.

The herdr bridge permits only `pane.report_agent` and `pane.report_agent_session`,
for the launching pane. It does not expose host command execution. Herdr's pi
extension must already be installed. Ovis must be able to inspect the container
processes and read the advertised host paths; full browser integration remains
to be verified. Existing old sessions are not migrated to the new host state.

Checks:

```sh
python3 scripts/package.py
bash -n scripts/launcher.sh bootstrap.sh config.sh
python3 -m unittest discover -s tests -v
node tests/test_request.mjs
```

[Apptainer](https://apptainer.org/docs/user/latest/) ·
[herdr](https://github.com/herdrdev/herdr) ·
[Ovis](https://github.com/devswha/ovis) ·
[Bubblewrap](https://github.com/containers/bubblewrap)

Author: apptainer4agents project · Date: 2026-12-01 · Version: 0.5
Status: prototype · Readers: Linux users · Reading time: 3 minutes
