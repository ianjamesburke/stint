# Stint board for Plexi

An optional task board that runs inside Plexi. It is a separate package,
not part of the `stint` crate and not bundled with Plexi. It shows tasks as an
outline nested by dependency, filters them, shows the full task, and changes
priority. It runs only
the `stint` CLI, through operations Plexi asks you to approve. It never reads
`.stint` files itself.

The board version always matches the CLI version. Install both from the same
release. If they differ, the board shows an "Incompatible stint version"
screen with this guidance.

## Requirements

- Plexi <plexi_min> or newer with the `cli_operations` experiment enabled:
  `plexi experiments enable cli_operations`, then `plexi host restart`.
- The `stint` CLI at the matching version, installed where Plexi looks for
  programs (`~/.cargo/bin` is searched).

## Install

1. Install the matching CLI (the version printed here, <version>, is the one this board is built for):

   ```sh
   cargo install stint --version <version> --locked --force
   stint --version
   ```

2. Get the board package for the same release, `plexi-stint-<version>.plexipkg`
   (a release asset), or build it from a checkout of this repository:

   ```sh
   just plexi-package          # writes target/plexi/plexi-stint-<version>.plexipkg
   ```

3. Install it. Plexi refuses `.plexipkg` files until it opens third-party
   installs, so install the directory the package recipe stages, then review
   the trust sheet when Plexi first opens it:

   ```sh
   plexi plugin install target/plexi/stage/plexi-stint
   ```

4. Open a Plexi pane in a workspace that has a `.stint/` directory and run
   `plexi view open plexi-stint` (or open "Stint Board" from the palette).

   The first open does not show the board. Plexi refuses it with
   `was not loaded: ... has not been allowed` and files a request instead.
   Press Cmd+I in the Plexi window, allow the plugin, then open the board again.

## Approval

The first time the board needs something, Plexi asks you in the Attention
queue (Cmd+I; the bell at the top right of the window shows a count). The board
cannot see that a request is waiting, so it keeps saying "Connecting to stint..."
or "Loading tasks..." until you answer. Reading (version, list, show) and changing priority are approved
separately. Deny the change and the board stays a read-only browser. The
approval states that `stint` runs with your full account authority: Plexi
pins which program runs but does not confine it.

If the board says "Plexi CLI operations are turned off", the experiment in
Requirements is off for the Plexi you opened it in: enable it, restart Plexi and
press Try again.

## Keys

The list is an outline: running tasks first, then what is ready, then work
waiting on something outside the list; a task that waits on another sits under
it. Plexi owns movement and folding (arrows, `j k`, and `h l` or Left and Right
to fold). `0`-`4` set priority, `/` filters by id, title or area, `B` and `P`
show or hide Backlog and Proposed (they type inside the text filter), `R`
refreshes or retries a conflicted change, `E` asks for edit permission again.
The board also refreshes on its own while visible and when it regains focus. The
buttons on top show or hide Running, Ready, Blocked, Proposed and Backlog tasks;
Proposed and Backlog start hidden, each in its own group at the bottom, and
their rows are flat: they never nest, so a group header counts the same tasks as its
button (a row names its blockers as "waits on X"). When the filters hide everything, the list says which are on. The priority buttons beside the task change
it. A change applies only if the task still
has the priority the board showed. If someone else changed it first, the board
keeps their value and offers an explicit retry.

## Plexi too old

A Plexi without approved CLI operations (before the `plexi_min` release) refuses the package before anything runs. Observed on
a Plexi that predates them (0.4.2):

```
error: validation failed for <path>: unknown capability 'cli.operations' in <path>/manifest.toml
```

Update Plexi to the version in Requirements, enable the experiment, and install again. The
`plexi_min` floor produces its own version message once it names a release that has the feature.

## Upgrade

Install the new CLI first, then the new package. Changed operations or a new
`stint` binary ask for approval again.
