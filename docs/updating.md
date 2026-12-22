# Updating your computer

There are only two jobs:

| How often | Job | Command |
| :--- | :--- | :--- |
| Every week (or every day, if you like) | Update apps, the system and your AI tools | `update` |
| About once a month | Move to newer versions of the tools you've locked to a version | see [Monthly](#monthly-newer-dev-tools) |
| Whenever something seems off | Find out what's out of date or out of step, and how to fix it | `mise run doctor` |

Everything else updates itself or is covered below under [When something goes wrong](#when-something-goes-wrong).

**Why are some things locked?** Most software (Ubuntu packages, Flatpaks, Neovim and tmux plugins) always gets the newest release. Your dev tools and the apps this repo downloads directly are locked to an exact version ("pinned"), so rebuilding a machine gives you exactly the same setup. Pinned items only change when you bump them yourself.

## Weekly: update everything

1. Open a terminal.
2. Type `update` and press Enter.
3. When asked, type your password.
4. APT shows what it's about to upgrade and asks `Do you want to continue? [Y/n]`. Press Enter.
5. Wait for it to finish. Each step starts with a `==>` line, and a `==> Summary` at the end shows which steps were ok, skipped or failed. A failed step doesn't stop the later ones.
6. Near the end, the `dotfiles` step may ask up to three questions. Answering `y` to each is the normal choice:
   - `Pull them now with chezmoi update?`: another machine pushed dotfiles changes. Pulling gets them.
   - `Commit them?`: lists every file `update` saved to your dotfiles (Mise lock files). Saying yes commits exactly those files. See [Save the dotfiles changes](#save-the-dotfiles-changes).
   - `Push these commits?`: lists every dotfiles commit that isn't on GitHub yet, including older ones, and the branch they go to. Saying yes sends them to your other machines.
7. Read the end of the output:
   - **Firmware updates listed?** Install them when you're ready to reboot: `fwupdmgr update`.
   - **Dev tools listed as outdated?** That's only a report. See [Monthly](#monthly-newer-dev-tools) when you want them.
8. If the kernel was updated, reboot when convenient.

That's it. If you set up Snapper (step 1 of the README's fresh install), a snapshot is taken before and after every APT upgrade, so a bad update can be undone (see [Undo a bad system update](#undo-a-bad-system-update)).

### What `update` does

It runs these steps in order:

| Step | What it does |
| :--- | :--- |
| `apt` | Upgrades Ubuntu and vendor packages (`apt-get full-upgrade`, which also takes updates that need new packages) |
| `flatpak` | Upgrades Flatpak apps |
| `firmware` | Lists firmware updates. It never installs them. |
| `nvim` | Updates Neovim plugins and `~/.config/nvim/lazy-lock.json` |
| `tmux` | Updates tmux plugins |
| `ai` | Keeps your rolling AI CLIs current. Updates Codex and Copilot in `~/.local/share/pop-workstation/ai-npm` to `@latest` (without touching Mise or your dotfiles), then runs `agy update`. Claude Code is updated by the `apt` step. |
| `mise` | Lists other dev tools that have newer versions. It changes nothing. |
| `dotfiles` | Copies files this machine changed (AI memory files, Mise lock files) into your dotfiles, so applying your dotfiles later doesn't stop on them. Then it offers to pull, commit and push. |

Handy options:

```bash
update --yes                      # don't ask before the APT upgrade
update --skip firmware,nvim       # skip some steps
update --only apt,flatpak         # run only some steps
update --help                     # list every option
```

`update` is a shortcut your dotfiles define for `mise run update` in this repo, so it works from any folder once your dotfiles are applied. On a machine without them, run `mise run update` from `~/github/pop-os-system-build` instead (options go after `--`, for example `mise run update -- --only apt`). If you keep the repo somewhere else, set `POP_WORKSTATION_REPO` to its path.

### Save the dotfiles changes

The `dotfiles` step lists the files `update` saved to your dotfiles and asks `Commit them?`, then lists every commit not on GitHub yet and asks `Push these commits?`. Answer `y` to both, and your other machines get them on their next `update` or `chezmoi update`.

It only commits files `update` itself manages: AI memory files, Mise lock folders, and your Mise `config.toml` and `mise.lock`. Anything else you changed in your dotfiles is listed as "left for you", and never committed for you. Review those with `chezmoi git -- status`.

If you answer `n`, or `update` runs without a terminal, it prints the commands to run instead. Running `update --only dotfiles` later asks again.

If two machines change the same memory file before either one saves, the one that saves last wins.

New Claude projects aren't synced until you add them. The step lists any new projects that have memories, with the `chezmoi add` command for each. Run that command if you want the project synced.

## Monthly: newer dev tools

Your dev tools (uv, Node, Rust and the rest) are pinned in your dotfiles' Mise config. AI coding CLIs roll separately via `update` (`ai` and `apt` steps), so they don't churn your dotfiles.

### Bump all of them

1. See what's behind:

   ```bash
   update --only mise
   ```

2. Bump everything:

   ```bash
   update --only mise --bump-mise
   ```

   If another machine pushed dotfiles changes since this one last synced, it pulls them first with `chezmoi update`. Then it takes **every** tool to its newest release, including big jumps (Node 24 to 26, for example). To bump only some tools, see [Bump only some tools](#bump-only-some-tools).

3. Look at what changed:

   ```bash
   chezmoi git -- status
   ```

   New `locks/` folders show as untracked and old ones as deleted. That's expected.

4. Save it and send it to GitHub:

   ```bash
   chezmoi git -- add --all -- dot_config/mise
   chezmoi git -- commit -m "Bump Mise tools" -- dot_config/mise
   chezmoi git -- push
   ```

5. On your other machines, run `chezmoi update`. Mise installs the new versions.

### Bump only some tools

Run these from your home folder. Replace `uv rust` with the tools you want. The first command gets any dotfiles changes your other machines pushed:

```bash
cd ~
chezmoi update
mise upgrade --bump uv rust
chezmoi re-add ~/.config/mise/config.toml ~/.config/mise/mise.lock
update --only dotfiles
```

Then do steps 3 to 5 above.

The last command matters. npm and pipx tools keep a lock folder per version (`locks/<tool>/<version>/`), and `re-add` doesn't pick up the new one or delete the old one. Without it, `mise install` fails on your other machines.

**Two things never to do.** Don't `chezmoi add` the whole `~/.config/mise` folder, and don't commit with `add -A`. Either one can commit a file that holds tokens, unencrypted.

### If a bump breaks a tool

Undo the dotfiles commit, then reapply:

```bash
chezmoi git -- revert HEAD
chezmoi apply
```

Mise reinstalls the previous versions. Push the revert (`chezmoi git -- push`) so your other machines go back too.

## Monthly: newer pinned downloads

This repo pins the apps it downloads directly (Arduino IDE, Saleae Logic, the Nerd Font and others), plus a few tool versions. Bumping them is a code change to this repo, so it goes through a branch and a pull request.

1. Start from an up-to-date `main` on a new branch:

   ```bash
   cd ~/github/pop-os-system-build
   git switch main && git pull
   git switch -c chore/pin-bumps
   ```

2. See what's out of date:

   ```bash
   mise run pins
   ```

   Every pin is listed with its current version, the latest version, and what to do.

3. Bump them:

   ```bash
   mise run pins --bump-all          # every pin that can be bumped automatically
   mise run pins --bump saleae uv    # or only the ones you name
   ```

   Each bump downloads the new release, records its SHA-256 checksum (and checks it against the vendor's published checksum when there is one), and edits the right file for you.

4. Look over the changes with `git diff`.
   - **cosmic-swipe bumped?** Compare the new release's `70-cosmic-swipe-touchpad.rules` with the copy in `resources/udev/`. If they differ, update the repo copy, because `apply` installs the rule from the repo, never from the download.

5. Run the checks:

   ```bash
   mise run check
   ```

6. **Only if `ansible/group_vars/all/downloads.yml` changed:** run the full install test in a fresh container. CI skips the desktop apps, so this is the only test that installs them. It takes about 30 minutes per run. Run it twice, once with `ubuntu:24.04` and once with `ubuntu:26.04`:

   ```bash
   podman run --rm -v "$PWD:/workspace:ro,Z" docker.io/library/ubuntu:24.04 bash /workspace/scripts/e2e_container_test.sh /workspace
   ```

   Run it from a normal clone, not a git worktree (it runs `git diff --check`, which fails in a worktree).

7. Commit, push and open a pull request so CI runs:

   ```bash
   git add -A && git commit -m "chore(pins): bump pins"
   git push -u origin HEAD
   gh pr create --fill
   ```

8. When CI passes, merge the pull request. Then install the new versions on this machine:

   ```bash
   git switch main && git pull
   mise run plan     # shows what would change, changes nothing
   mise run apply    # makes the changes
   ```

   After a new version of a downloaded app is installed and linked, `apply` removes the old versions. If the new version isn't there, it removes nothing.

### Pins you have to bump by hand

`mise run pins` reports these but won't bump them:

| Pin | Why |
| :--- | :--- |
| `llvm` | apt.llvm.org also carries pre-release versions. Check the version is actually released first. |
| `kicad` | A new KiCad series (10 to 11, for example) uses a new PPA with its own signing key |
| STM32 installers | ST requires you to sign in to download them |

## Antigravity CLI (`agy`)

`agy` updates itself in the background, and `update` runs `agy update` too. You don't need to do anything.

- Update right now: `agy update`
- See what changed: `agy changelog` (or `/changelog` inside `agy`)
- Turn self-updates off: `export AGY_CLI_DISABLE_AUTO_UPDATE=true`

`agy` is unpinned: on a fresh machine (or if the active binary is missing or broken), `mise run apply` fetches the latest release from Google's updater manifest and verifies its SHA-512. Once a working `agy` is installed, `apply` leaves it alone so `agy update` and its background auto-updater keep it current without ever rolling back.

The standalone **Antigravity IDE** (installed alongside `agy` when `install_antigravity` is enabled) is pinned in `ansible/group_vars/all/downloads.yml` because Google does not auto-update the Linux IDE tarball. Update it with `mise run pins --bump antigravity_ide`.

## When something goes wrong

Start with:

```bash
mise run doctor
```

It checks this repo and your dotfiles against GitHub, files that would stop `apply`, a pending restart, firmware, dev tools and this repo's pins. It only looks: the one thing it updates is git's copy of what's on GitHub (`git fetch`), which never touches your files. A check that can't run is reported, never shown as fine. Each problem is marked `FIX` (needs doing) or `tip` (when you have time), followed by the command that fixes it.

### "'chezmoi apply' would stop to ask about these files"

`mise run apply` stops with a message like this when a file it manages was edited outside your dotfiles (often by an app's installer). The message names each file and shows what changed in it: lines starting with `-` are in the file now and would be removed, and lines starting with `+` would be added. (Files that are encrypted in your dotfiles aren't shown. See them with `chezmoi diff ~/<file>`.)

1. Read what changed for each file.

2. Pick one, using the commands the message prints for that file:
   - **Throw away the local change** (the usual choice when an installer added something you don't need):

     ```bash
     chezmoi apply --force ~/.bashrc
     ```

   - **Keep the local change** by copying it into your dotfiles, then commit and push it:

     ```bash
     chezmoi re-add ~/.bashrc
     chezmoi git -- add "$(chezmoi source-path ~/.bashrc)"
     chezmoi git -- commit -m "Update .bashrc"
     chezmoi git -- push
     ```

3. Run `mise run apply` again.

### "This repo is out of step"

Before `mise run apply` or `mise run role` changes anything, it checks this repo. It warns when the repo is behind GitHub, has uncommitted changes, or isn't on `main`, prints the fix for each, and asks `Go on anyway?`.

- **Not sure?** Answer `n`, run the fixes it printed (usually `git -C ~/github/pop-os-system-build pull --rebase --autostash`), then run `apply` again.
- **Testing a branch or your own edits on purpose?** Answer `y`.

`mise run plan` shows the same warning but never asks, because it doesn't change your system (the check runs `git fetch`, which only refreshes git's copy of GitHub). To skip the check, for example in a script, set `POP_SKIP_REPO_CHECK=1`.

### Undo a bad system update

This needs Snapper (step 1 of the README's fresh install). With it, every APT upgrade takes a snapshot before and after. If taking a snapshot fails, the upgrade still runs, so check `sudo snapper list` for the pair before relying on it.

1. List the snapshots and note the number in the `#` column of the "pre" snapshot from before the bad upgrade:

   ```bash
   sudo snapper list
   ```

2. Restore it (replace `123` with that number), then reboot:

   ```bash
   sudo snapper-rollback 123
   ```

   Add `--dry-run` first if you want to see what it would do.

**If the update included a new kernel:** the kernel lives on the EFI partition, which snapshots don't cover. After a rollback the newest kernel won't find its modules (no Wi-Fi or sound, for example). To fix it:

1. Hold Space while the computer powers on and pick `Pop_OS-oldkern`.
2. Once it has booted, run:

   ```bash
   sudo update-initramfs -u -k all && sudo kernelstub
   ```
