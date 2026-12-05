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
it. The mouse is optional: every operation has a key, and a footer lists the
keys that work right now.

| Key | Does |
|---|---|
| `j` `k`, arrows | Move (Plexi owns movement) |
| `h` `l`, Left Right | Fold and unfold (Plexi owns folding) |
| `0`-`4` | Set the selected task's priority |
| `f` | Enter the filter layer |
| `Cmd+F`, `/` | Search by id, title or area |
| `r` | Refresh, or retry a failed or conflicted change |
| `e` | Ask for edit permission again (shown only when edits were refused) |
| `Esc` | Clear the notice and a kept search |

The filter layer (`f`) is modal and shows a "filters" banner. In it, `r` `y`
`w` `p` `b` toggle Running, Ready, Blocked, Proposed and Backlog; `0`-`4`
toggle the priority filters (they filter here, they do not set priority); `c`
resets the filters to their defaults; `Esc`, `Enter` or `f` leave. Proposed and
Backlog start hidden. No priority selected shows every priority, unset
included; any selected shows only those. The chips on top (states, then p0-p4)
show the counts and can be clicked too.

Closed, the filters are one summary line (for example "Running, Ready, Blocked
\u00b7 p1 \u00b7 f filters"); click it or press `f` to open the layer, which shows
every chip with its count. The text query also matches priority, so `p1` finds
priority p1 tasks. The task detail's "Frees" section lists every task finishing
it frees (up to eight), each with its state and, when the task is not nested
under that row, why: "hidden by filters", "in backlog" or "under 0207".

Search exists only while you search: the field opens focused, `Enter` keeps the
query and closes the field, `Esc` clears and closes. A kept query shows as one
line above the list; `Cmd+F` edits it, `Esc` clears it. While the field is open
keys type, so `j` and `k` move again once it closes.

Proposed and Backlog rows are flat: they never nest, so a group header counts
the same tasks as its chip (a row names its blockers as "waits on X"). When the
filters hide everything, the list says which are on and which keys turn more
on. The board also refreshes on its own while visible and when it regains
focus. The priority buttons beside the task also change its priority. A change
applies only if the task still has the priority the board showed. If someone
else changed it first, the board keeps their value and offers an explicit retry.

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
