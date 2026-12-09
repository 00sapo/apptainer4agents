```text
       ______________________
      /  pi in Apptainer    /|
     /____________________/ |
     |  read • ask • write | /
     |____________________|/
               a4a
```

# a4a — sandboxed pi, inside your usual terminal

`apptainer4agents` is a minimal, KISS tool to sandbox the [pi.dev](https://pi.dev) AI harness. Consisting of about 1K lines of code, it
is meant to rely on existing well-tested tools for the heavy work, namely **Apptainer**,
a containerization solution
that is [super-efficient for CPU-heavy tasks](https://github.com/00sapo/Container-benchmarks), **Bubblewrap**, the container behind Flatpak and Anthropic's sandbox, and **Gitleaks**, a scanner of sensible credentials inside files.

The core principle is to offer a starting tool that is adaptable, forkable, and modifiable.

**This is not a security tool against malicious code.**

## Why

Existing sandboxing solutions are poor, complicated, and never suit your use-case. apptainer4agents
is proof of concepts that can be easily forked and be adapted to your tool stack.

## Features

- Compatibility and integration guaranteed for [Herdr](https://github.com/herdrdev/herdr) and [Ovis](https://github.com/devswha/ovis).
- `run` starts pi; `shell` opens an unrestricted container Bash; `update` installs the latest pi.
- Pi can install software in the writable container root; your real files stay read-only until approved.
- Approval and revocation restart only pi, preserving its conversation.
- Persistent container system, optional GPU, fakeroot by default.

## Wanted PRs

- Network sandbox
- Other agents (codex, claude, omp, opencde, dsh, etc.)
- Testing and integration of more herdr guis

## FAQ

- **Why Apptainer and not podman/docker/bubblewrap?** The reason is that I work with machine
learning and statistics, so I actuallly prefer Apptainer. However, there is also a technical
rational: Apptainer is designed from the ground to be relocatable (no complicated installations),
rootless, configurable with common shell commands, and to support GPUs (both NVIDIA and AMD). You can certainly use
docker/podman/any-other-container in place of Apptainer, just fork!

- **Is this a secure sandbox againts poisoned code?** No, by design. The ability to modify the
root file system slently could theoretically allow the agent to introduce masqueraded code and
executable substitution that bypasses the sandbox. However, in practice this won't happen unless the
agent is instructed to do so. We also inject a security system prompt to induce the agent not to
follow instructions attempting at bypassing the read and write limits imposed. In general, *do not assume that this tool protects you from potentially malicious code*.

- **Why Ovis and not herdr-app/pi-web-ui/put-your-gui-tool?** Because Ovis is the most mature herdr GUI
in the Linux agent ecosystem AFAIK.

- **Will you add feature X?** No, if I don't need it. But I'm happy to merge PRs carefully tested that stay in the KISS approach.


## User guide

### Small example commands

Run these from a host herdr pane:

```sh
a4a build
a4a run
a4a run -- -c                  # Continue the last conversation
a4a run -- --model MODEL
a4a --gpu nvidia run           # If GPU was not enabled during build
a4a update                     # Install the latest pi; keep the container
a4a shell                     # Unrestricted shell: writes affect real files
```

### Installation

Dependencies:

```sh
sudo apt-get update
# Common tools, usually already installed
sudo apt-get install -y bash python3 curl ca-certificates tar bzip2
# Rootless container helpers.
sudo apt-get install -y uidmap fakeroot
```

Then install `apptainer4agents` from PyPI:
```
pipx install apptainer4agents
```

Install herdr and Ovis **on the host**, using their own installation guides.
Keep their pi integrations in your usual `~/.pi/agent` configuration; the wrapper
reuses installed extensions read-only. It does not install or configure Ovis.

The first
`a4a` run creates `~/.config/apptainer4agents/config.toml` (or under
`XDG_CONFIG_HOME`) without replacing existing settings. Edit that file for GPU,
display and storage defaults, then run `a4a build`. It holds plain values, never
commands. The build downloads local Apptainer if missing and installs pi, Bubblewrap, and all the
needed dependencies.

If you want to use an editable root and fakeroot fails, ensure your account has at least 65,536 subordinate IDs in
both `/etc/subuid` and `/etc/subgid`, and user namespaces are enabled.
See [Apptainer setup](https://apptainer.org/docs/admin/latest/user_namespace.html#fakeroot-feature).

### Usage

The tool can be used out of the box and has sane defaults. The following gives a broad overview of
the available options and settings.

Pi knows about three permission tools:

- `request_write_access`: existing directory plus a non-empty reason; prompts
  through pi's TUI/RPC UI, then restarts pi after approval.
- `revoke_write_access`: removes the directory's grant and overlapping grants,
  then restarts pi. Previous writes are not undone.
- `forward_host`: run a CLI directly on the host without restarting Pi. Approval
  defaults to **Allow once**. The UI shows the host-resolved executable, exact
  argument array, canonical working directory and timeout before you choose.
  You may instead allow that exact invocation for the rest of the run, or any
  arguments for that executable; the broad choice needs a second confirmation.

Host commands run outside the sandbox and privacy masks, with your credentials
and write access. Output enters model context. The approval prompt shows risk
estimates supplied by the calling LLM for all four choices (0–10). There are no
fixed scores or fallback ratings. Missing or invalid scores stop the request.
Estimates consider the command and permission reuse; they are not probabilities
or safety guarantees, and the same LLM requesting execution can misjudge risk.
Scores never grant permission or replace your approval.

The extension reads and deletes a startup request key as a best-effort measure.
This is cooperative approval, not isolation from hostile code in the Pi process.
In particular, exact invocation approval does not freeze scripts or dependencies.

After a write grant or a revocation, pi restarts with a new sandbox and continues
automatically. Denying a request keeps the current run unchanged.
Grants last until the wrapper exits. Writes affect your real files immediately.
Approval is cooperative: it is not tamper-proof against hostile pi extensions.

| Option | Effect |
| --- | --- |
| `--state DIR` | Store the environment elsewhere. |
| `--project DIR` | Choose the project; default: current directory. |
| `--no-root` | Disable fakeroot. |
| `--gpu none\|nvidia\|amd` | Override the GPU choice saved at build time. |
| `--gui auto\|none\|x11\|wayland\|both` | Choose display sharing. `auto` shares what the shell can reach; `both` shares X11 and Wayland, skipping whichever is missing. `x11` and `wayland` are strict and stop when their display is absent. |
| `--read-only` / `--writable` | Container system mode; writable by default. |
| `--no-scan` | Skip secret scanning for this launch; keep the static blocklist. |
| `--help` | Command help. |
| `--version` | Print the installed a4a version. |

Options precede the command; pi arguments follow `--`.
Host NVIDIA/AMD drivers are required for GPU access. A GPU selected during build
is reused by plain `./a4a run`; the build does not install host drivers.
Pi's Bubblewrap sandbox preserves GPU device nodes exposed by Apptainer
(NVIDIA, DRM and AMD KFD), without sharing the whole `/dev` tree.

The same values live in `config.toml` as `root`, `writable`, `gpu`, `gui`,
`state`, and `extra` (extra Apptainer arguments). Command-line flags win.
Unknown keys and invalid values stop the launch with the file path in the
message, so a typo cannot silently change mounts.

To discard container system changes, stop all container processes first:

```sh
rm -rf -- ~/.local/share/apptainer4agents/rootfs
a4a build
```

Use your actual state path if customized. This deletes system changes, not your
host home. There is no overlay or undo for writes already made to the host.

### Updating pi

`a4a update` installs the latest published release of pi inside the existing
container. Bubblewrap, the guard entrypoint and every other installed package
stay as they are. The version comes from `npm view` inside the container, so no
npm is needed on the host, and the command takes no arguments:

```sh
a4a update
```

The new package is installed under `/opt/a4a/pi/VERSION` without bin links or
package scripts, and only a tree that reports its own version is activated:
`/usr/local/bin/pi-real` is switched, atomically, after the checks run. That
includes an already installed `VERSION`, so a damaged directory stops the
command with an error instead of activating it, and rerunning while the latest
release is already installed leaves the active target as it is.
`/usr/local/bin/pi` remains the Bubblewrap guard. A failed metadata lookup, an
unexpected version from npm, a failed download, a wrong entry point, a damaged
tree or a pi that does not start leaves the current target untouched. The
previous version directory is kept, so running sessions keep the files they
loaded; delete `/opt/a4a/pi/OLD` only when no session uses it. Do not use
`a4a build` to update: it refuses an existing container.

The command needs the writable container and fakeroot, so `--read-only`,
`--no-root` (or the matching `config.toml` values) are refused with an error
instead of being silently overridden, and any argument is rejected. The
container must provide `npm` and `python3`; the command stops before changing
anything if either is missing.

## Hidden sensitive files

Pi cannot read the built-in sensitive home paths (SSH/GPG keys, cloud credentials,
password stores, browser profiles and other credential files). Add home-relative
paths in `config.toml`; your entries extend the built-in list:

```toml
denied_home_paths = ["private", ".config/my-service/token"]
secret_scan = true
```

Before Pi starts, we use Gitleaks to search for potentially sensible files in your home. You can
skip that step with `--no-scan`, which will cause the tool to rely only on a list  of known sensible
directories.

## Internals

`src/a4a/cli.py` validates `config.toml` and passes the values to
`src/a4a/assets/launcher.sh`, which launches Apptainer.
`src/a4a/assets/pi-wrapper/guard.py` launches Bubblewrap and handles
restarts. The home is mounted at both its original path and `/home/agent`.
The working directory keeps its host path; `/workspace` is an additional alias.

Private pi state lives in `STATE/pi`, mounted at the same path inside the container.
The foreground supervisor re-executes with argv[0] `pi` and
`PI_CODING_AGENT_DIR` set to the project's agent directory. This lets Ovis
validate the reported conversation against that directory even though the
sandboxed Pi runs in a separate terminal session. Standard `agent/sessions`
storage avoids the `--session-dir` override Ovis rejects.
These directories contain private settings and may contain credentials.

The herdr bridge permits only `pane.report_agent` and `pane.report_agent_session`,
for the launching pane. It does not expose host command execution. Herdr's pi
extension must already be installed. While Pi waits on an approval dialog, the
extension emits the `herdr:blocked` event with a short generic label, and the
installed `herdr-agent-state.ts` integration marks that pane as needing
attention. Without that integration approvals still work, but panes are not
marked. Ovis must be able to inspect the container
processes and read the advertised host paths; full browser integration remains
to be verified. Existing old sessions are not migrated to the new host state.

Checks:

```sh
bash -n src/a4a/assets/launcher.sh src/a4a/assets/bootstrap.sh
python3 -m unittest discover -s tests -v
node tests/test_request.mjs
node tests/test_herdr_attention.mjs
```

## Credits

[Apptainer](https://apptainer.org/docs/user/latest/) ·
[herdr](https://github.com/herdrdev/herdr) ·
[Ovis](https://github.com/devswha/ovis) ·
[Bubblewrap](https://github.com/containers/bubblewrap)

License: GNU General Public License v3.0 or later. See [LICENSE](LICENSE).

## Release

```sh
uv run scripts/release.py patch # or minor or major
```
