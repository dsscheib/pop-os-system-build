# Keeping the workstation up to date

Updates come in two kinds:

- **Floating software** (Ubuntu and vendor APT repos, Flatpaks, Neovim and tmux plugins) always takes the newest release. `mise run update` handles it.
- **Pinned versions** stay exactly where they are until you bump them on purpose. That covers your dev tools in the dotfiles' Mise config, and the vendor downloads and other pins in this repo. The pins are what let a rebuild reproduce this machine exactly, and they are the only integrity check for downloads that don't come from a signed APT repo.

A good rhythm: run `mise run update` weekly, and bump pins about once a month.

## Everyday: `mise run update`

| Step | What it does |
| :--- | :--- |
| `apt` | `sudo apt-get update`, then `sudo apt-get full-upgrade`. It shows the plan and asks first; `--yes` skips the question. Unlike `apt upgrade`, it also installs updates that need new packages, which `apt upgrade` holds back. |
| `flatpak` | `flatpak update` for user and system installs |
| `firmware` | Lists available firmware updates. It never installs them; run `fwupdmgr update` yourself when you're ready to reboot. |
| `nvim` | `Lazy! sync`: updates Neovim plugins and `~/.config/nvim/lazy-lock.json` |
| `tmux` | Updates tmux plugins through TPM |
| `mise` | Lists dev tools with newer releases than your pinned versions (report only) |
| `dotfiles` | Copies AI memory files (Claude projects already in your dotfiles, Codex `memories*/`) and Mise lockfiles that this machine changed, created or deleted into your Chezmoi source, so `chezmoi apply` and `mise run apply` don't stop on them. Changes pulled from another machine are left for `chezmoi apply`. It prints the `chezmoi git` command that commits just those folders. |

For those files this machine wins: if two machines change the same memory file before syncing, the one that commits last wins. A Claude project's memories sync only once its folder is in your dotfiles; the step lists new projects that have memories, with the `chezmoi add` command for each. `mise run apply` does the same capture before it applies your dotfiles.

Options: `--yes`, `--skip STEP[,STEP]`, `--only STEP[,STEP]`, `--bump-mise`. For example, `mise run update --skip firmware,nvim`. Run `mise run update -- --help` for the full list (without the `--`, Mise shows its own task help instead).

APT upgrades are covered by Snapper: the APT hook takes a snapshot before and after every run (`snapper list` shows them, and `snapper-rollback` restores one).

**Rolling back across a kernel update:** on Pop!_OS, kernelstub keeps the kernel and initramfs on the EFI partition, which snapshots don't cover. After a rollback, the newest kernel would boot against a root that lacks its modules (no Wi-Fi or sound, for example). Hold Space at power-on and pick the `Pop_OS-oldkern` entry. Once booted, run `sudo update-initramfs -u -k all && sudo kernelstub` so the boot entries match the restored root.

To make your existing `update` alias use this, change it in your dotfiles' fish config:

```fish
alias update="mise -C ~/github/pop-os-system-build run update"
```

## Bumping your dev tools (Mise, in your dotfiles)

```bash
mise run update --only mise                # see what's behind
mise run update --only mise --bump-mise    # bump everything, then re-add the config to Chezmoi
chezmoi git -- status                      # review (new locks/ folders show as untracked, old ones as deleted)
chezmoi git -- add dot_config/mise && chezmoi git -- commit -m "Bump Mise tools" && chezmoi git -- push
```

`--bump-mise` moves every tool to its newest release, **including new major versions** (Node 24 → 26, for example). To bump only some tools, run it by hand from your home directory: `mise upgrade --bump uv rust`, then `chezmoi re-add ~/.config/mise/config.toml ~/.config/mise/mise.lock && mise run update --only dotfiles`. The `dotfiles` step picks up the lock folders: npm and pipx tools get a new `locks/<tool>/<version>/` folder that `re-add` skips (without it `mise install` fails on your other machines), and the old version's folder is deleted, which `chezmoi add` doesn't carry over. Don't `chezmoi add` all of `~/.config/mise`, and don't commit with `add -A`: either can commit a file holding tokens, unencrypted. If a bump breaks something, revert the dotfiles commit and run `chezmoi apply`; Mise reinstalls the previous versions.

## Bumping this repo's pins

```bash
mise run pins                    # report every pin: current, latest, and what to do
mise run pins --bump saleae uv   # update named pins in place
mise run pins --bump-all         # update every pin that can be bumped automatically
```

For each download, a bump fetches the new release, computes its SHA-256 (and cross-checks published upstream digests when available, such as GitHub SHA-256 or Antigravity SHA-512), and edits `downloads.yml`, `00-defaults.yml`, `bootstrap.sh` or `requirements.yml`.

When `mise run apply` later installs the new version of Arduino IDE, Saleae Logic, Hyper Backup Explorer, the JetBrainsMono Nerd Font or the Antigravity CLI, it removes the previous versions once the new one is linked (the `prune_versions` role). It never removes anything if the new version isn't there.

Some pins are report-only, because a safe bump needs a decision or a value the checker can't find:

| Pin | Why it's manual |
| :--- | :--- |
| `llvm` | apt.llvm.org also carries pre-release branches; confirm the version is released first |
| `kicad` | A new KiCad series uses a new PPA with its own signing key |
| STM32 installers | ST requires a sign-in to download them |

After bumping, do it like any other change:

1. Work on a branch.
2. Review `git diff`. For a cosmic-swipe bump, also compare the new release's `70-cosmic-swipe-touchpad.rules` with `resources/udev/`, and update the repo copy if it changed: `apply` installs the rule from the repo, never from the download.
3. Run `mise run check`.
4. CI's container test skips the desktop apps, so for pins in `downloads.yml` also run the full end-to-end test, which installs them in a fresh container. Run it on `ubuntu:24.04` and, with that image name changed, on `ubuntu:26.04`. Each takes about 30 minutes, and it needs a normal clone: it runs `git diff --check`, which fails in a git worktree.
   `podman run --rm -v "$PWD:/workspace:ro,Z" docker.io/library/ubuntu:24.04 bash /workspace/scripts/e2e_container_test.sh /workspace`
5. Open a PR so CI runs the container test.
6. Check with `mise run plan`, then `mise run apply`.

## Antigravity CLI (`agy`)

`agy` updates itself automatically in the background during normal runs (opt out with `export AGY_CLI_DISABLE_AUTO_UPDATE=true`). You can also trigger an update immediately anytime with `agy update` (and view release notes with `agy changelog` or `/changelog`). `mise run update` does not upgrade `agy`.

Self-updates replace the binary in place inside `~/.local/share/pop-workstation/.antigravity-cli.versions/<pinned-version>/`. Future `mise run apply` runs only check that the binary exists, so they won't revert an in-place self-update while the `antigravity_cli` pin in `ansible/group_vars/all/downloads.yml` stays the same.

To update the baseline version installed on fresh machines, run `mise run pins --bump antigravity_cli` (which reads Google's Linux x64 release manifest and cross-checks its SHA-512 digest), then apply normally—changing the pin switches the `antigravity-cli` symlink to the newly pinned version directory.
