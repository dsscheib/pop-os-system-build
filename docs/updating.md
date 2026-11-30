# Updating your computer

There are only two jobs:

| How often | Job | Command |
| :--- | :--- | :--- |
| Every week | Update apps and the system | `update` |
| About once a month | Move to newer versions of the tools you've locked to a version | see [Monthly](#monthly-newer-dev-tools) |

Everything else updates itself or is covered below under [When something goes wrong](#when-something-goes-wrong).

**Why are some things locked?** Most software (Ubuntu packages, Flatpaks, Neovim and tmux plugins) always gets the newest release. Your dev tools and the apps this repo downloads directly are locked to an exact version ("pinned"), so rebuilding a machine gives you exactly the same setup. Pinned items only change when you bump them yourself.

## Weekly: update everything

1. Open a terminal.
2. Type `update` and press Enter.
3. When asked, type your password.
4. APT shows what it's about to upgrade and asks `Do you want to continue? [Y/n]`. Press Enter.
5. Wait for it to finish. Each step starts with a `==>` line, and a `==> Summary` at the end shows which steps were ok, skipped or failed. A failed step doesn't stop the later ones.
6. Read the end of the output:
   - **Firmware updates listed?** Install them when you're ready to reboot: `fwupdmgr update`.
   - **Dev tools listed as outdated?** That's only a report. See [Monthly](#monthly-newer-dev-tools) when you want them.
   - **A `chezmoi git` command printed?** Do [Save the dotfiles changes](#save-the-dotfiles-changes) next.
7. If the kernel was updated, reboot when convenient.

That's it. A snapshot is taken before and after every APT upgrade, so a bad update can be undone (see [Undo a bad system update](#undo-a-bad-system-update)).

### What `update` does

It runs these steps in order:

| Step | What it does |
| :--- | :--- |
| `apt` | Upgrades Ubuntu and vendor packages (`apt-get full-upgrade`, which also takes updates that need new packages) |
| `flatpak` | Upgrades Flatpak apps |
| `firmware` | Lists firmware updates. It never installs them. |
| `nvim` | Updates Neovim plugins and `~/.config/nvim/lazy-lock.json` |
| `tmux` | Updates tmux plugins |
| `mise` | Lists dev tools that have newer versions. It changes nothing. |
| `dotfiles` | Copies files this machine changed (AI memory files, Mise lock files) into your dotfiles, so applying your dotfiles later doesn't stop on them |

Handy options:

```bash
update --yes                      # don't ask before the APT upgrade
update --skip firmware,nvim       # skip some steps
update --only apt,flatpak         # run only some steps
update --help                     # list every option
```

`update` works from any folder. It uses this repo at `~/github/pop-os-system-build`. If you keep it somewhere else, set `POP_WORKSTATION_REPO` to its path.

### Save the dotfiles changes

If the `dotfiles` step copied anything, it prints a `chezmoi git` command at the end. Run that exact command to commit those files, then send them to GitHub so your other machines get them:

```bash
chezmoi git -- push
```

If two machines change the same memory file before either one saves, the one that saves last wins.

New Claude projects aren't synced until you add them. The step lists any new projects that have memories, with the `chezmoi add` command for each. Run that command if you want the project synced.

## Monthly: newer dev tools

Your dev tools (uv, Node, Rust, Codex, Copilot and the rest) are pinned in your dotfiles' Mise config.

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
   chezmoi git -- add dot_config/mise
   chezmoi git -- commit -m "Bump Mise tools"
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

This repo pins the apps it downloads directly (Arduino IDE, Saleae Logic, the Nerd Font, the Antigravity CLI and others), plus a few tool versions. Bumping them is a code change to this repo, so it goes through a branch and a pull request.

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

`agy` updates itself in the background. You don't need to do anything.

- Update right now: `agy update`
- See what changed: `agy changelog` (or `/changelog` inside `agy`)
- Turn self-updates off: `export AGY_CLI_DISABLE_AUTO_UPDATE=true`

`update` doesn't touch `agy`, and `mise run apply` won't undo a self-update. The `antigravity_cli` pin only sets the version a freshly built machine starts with. To raise it, run `mise run pins --bump antigravity_cli` and follow [Monthly: newer pinned downloads](#monthly-newer-pinned-downloads).

## When something goes wrong

### "These files changed since Chezmoi last wrote them"

`mise run apply` stops with this message when a file it manages was edited outside your dotfiles (often by an app's installer). It names the files. For each one:

1. See what's different:

   ```bash
   chezmoi diff ~/.bashrc
   ```

   Lines starting with `-` are in the file now and would be removed. Lines starting with `+` would be added.

2. Pick one:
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

### Undo a bad system update

Every APT upgrade takes a Snapper snapshot before and after.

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
