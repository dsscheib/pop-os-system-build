#!/usr/bin/env bash
# Keep this workstation current between `mise run apply` runs.
# Upgrades APT and Flatpak packages and Neovim and tmux plugins; reports
# firmware and Mise tool updates without applying them, and copies files that
# AI agents and Mise rewrite back into the Chezmoi dotfiles.
set -euo pipefail

ALL_STEPS=(apt flatpak firmware nvim tmux ai mise dotfiles)
# AI coding CLIs pinned in the dotfiles' Mise config. They ship often and are meant
# to be kept current, so the `ai` step bumps them on every run instead of waiting
# for a monthly --bump-mise. Tools not in your Mise config are ignored.
AI_MISE_TOOLS=("npm:@openai/codex" "npm:@github/copilot")
# Plain bash, so this works without coreutils on PATH.
if [[ ${BASH_SOURCE[0]} == */* ]]; then SCRIPT_DIR=${BASH_SOURCE[0]%/*}; else SCRIPT_DIR=.; fi
SCRIPT_DIR=$(cd "$SCRIPT_DIR" && pwd)

log_info() { printf '[INFO] %s\n' "$*"; }
log_warn() { printf '[WARN] %s\n' "$*" >&2; }
log_error() { printf '[ERROR] %s\n' "$*" >&2; }
die() { log_error "$*"; exit 2; }

usage() {
  cat <<'EOF'
Usage: mise run update [options]   (or: bash scripts/update.sh [options])

Upgrades, in order:
  apt       sudo apt-get update && sudo apt-get full-upgrade (shows the plan and asks first)
  flatpak   flatpak update (user and system installations)
  firmware  fwupdmgr get-updates (report only; apply with: fwupdmgr update)
  nvim      Lazy.nvim plugin sync (updates lazy-lock.json in ~/.config/nvim)
  tmux      TPM plugin update
  ai        bump the AI CLIs pinned in your dotfiles' Mise config (Codex, Copilot) to their
            newest releases, after pulling newer dotfiles; then `agy update` (Antigravity).
            Claude Code updates with APT.
  mise      mise outdated (report only; see --bump-mise)
  dotfiles  copy AI memory files and Mise lockfiles changed on this machine into your
            Chezmoi dotfiles, so `chezmoi apply` doesn't stop on them. Then offers to pull
            newer dotfiles from GitHub, and to commit and push the copied files.

Options:
  -y, --yes            Don't ask before APT upgrades
  --skip STEP[,STEP]   Skip these steps
  --only STEP[,STEP]   Run only these steps
  --bump-mise          Also run `mise upgrade --bump` and re-add the Mise config to Chezmoi
                       (you review and commit the dotfiles change). First pulls your
                       dotfiles with `chezmoi update` if they're behind their remote.
  -h, --help           Show this help
EOF
}

ASSUME_YES=0
BUMP_MISE=0
requested=()
declare -A SELECTED=()
for step in "${ALL_STEPS[@]}"; do SELECTED[$step]=1; done

valid_steps() {
  local list=$1 step
  [[ -n $list ]] || die "Expected a comma-separated list of steps: ${ALL_STEPS[*]}"
  IFS=',' read -r -a requested <<<"$list"
  for step in "${requested[@]}"; do
    [[ -v SELECTED[$step] ]] || die "Unknown step: $step (expected: ${ALL_STEPS[*]})"
  done
}

parse_args() {
  local only="" skip="" step
  while (( $# > 0 )); do
    case $1 in
      -y|--yes) ASSUME_YES=1 ;;
      --bump-mise) BUMP_MISE=1 ;;
      # An empty list is refused, not read as "no filter": `--only "$UNSET"` must not run every step.
      --skip) [[ $# -ge 2 && -n $2 ]] || die "--skip needs a list of steps"; skip=$2; shift ;;
      --only) [[ $# -ge 2 && -n $2 ]] || die "--only needs a list of steps"; only=$2; shift ;;
      -h|--help) usage; exit 0 ;;
      *) usage >&2; die "Unknown argument: $1" ;;
    esac
    shift
  done
  if [[ -n $only ]]; then
    valid_steps "$only"
    for step in "${ALL_STEPS[@]}"; do SELECTED[$step]=0; done
    for step in "${requested[@]}"; do SELECTED[$step]=1; done
  fi
  if [[ -n $skip ]]; then
    valid_steps "$skip"
    for step in "${requested[@]}"; do SELECTED[$step]=0; done
  fi
}

# Each step returns 0 (done), 1 (failed) or 3 (skipped: tool or config absent).
# Steps chain commands with `|| return 1` because errexit is off inside `if`.

step_apt() {
  command -v apt-get >/dev/null || return 3
  local -a yes=()
  (( ASSUME_YES )) && yes=(-y)
  sudo apt-get update || return 1
  # full-upgrade also installs packages that plain `upgrade` holds back
  # (new dependencies, kernel and PPA package splits).
  sudo apt-get full-upgrade "${yes[@]}" || return 1
  if [[ -f /var/run/reboot-required ]]; then
    log_warn "A reboot is required to finish the APT upgrade."
  fi
}

step_flatpak() {
  command -v flatpak >/dev/null || return 3
  flatpak update -y || return 1
}

step_firmware() {
  command -v fwupdmgr >/dev/null || return 3
  local rc=0
  fwupdmgr refresh </dev/null >/dev/null 2>&1 || true
  fwupdmgr get-updates --no-unreported-check --no-metadata-check </dev/null || rc=$?
  # fwupdmgr exits 2 when there is nothing to update.
  case $rc in
    0) log_info "Firmware updates are listed above. Apply them with: fwupdmgr update" ;;
    2) log_info "No firmware updates." ;;
    *) return 1 ;;
  esac
}

step_nvim() {
  command -v nvim >/dev/null || return 3
  local config="$HOME/.config/nvim"
  [[ -f $config/lazy-lock.json || -d $HOME/.local/share/nvim/lazy/lazy.nvim ]] || return 3
  timeout --foreground 10m nvim --headless '+Lazy! sync' +qa || return 1
  if git -C "$config" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    if ! git -C "$config" diff --quiet -- lazy-lock.json; then
      log_info "Plugin versions changed in $config/lazy-lock.json; to roll back: git -C $config checkout lazy-lock.json && nvim --headless '+Lazy! restore' +qa"
    fi
  fi
}

step_tmux() {
  local tpm_dir="$HOME/.local/share/tmux/plugins"
  [[ -x $tpm_dir/tpm/bin/update_plugins ]] || return 3
  TMUX_PLUGIN_MANAGER_PATH="$tpm_dir" "$tpm_dir/tpm/bin/update_plugins" all || return 1
}

step_mise() {
  command -v mise >/dev/null || return 3
  local outdated rc=0
  if (( BUMP_MISE )); then sync_dotfiles_before_bump || return 1; fi
  # Plain `mise outdated` only looks inside each pinned version, so exact pins
  # never show. --bump lists every newer release. Run from $HOME so only the
  # global (dotfiles) config is considered, not a project's mise.toml.
  outdated=$(cd "$HOME" && mise outdated --bump 2>&1) || rc=$?
  if (( rc != 0 )); then
    [[ -z $outdated ]] || printf '%s\n' "$outdated" >&2
    return 1
  fi
  if [[ -z $outdated ]]; then
    log_info "All Mise tools are at their latest versions."
  else
    printf '%s\n' "$outdated"
    (( BUMP_MISE )) || log_info "Newer releases are available. Bump them with: mise run update --only mise --bump-mise (this can jump major versions; check the list first)"
  fi
  (( BUMP_MISE )) || return 0
  bump_mise_tools
}

# A bump from out-of-date dotfiles makes a commit that can't be pushed, for
# example when another machine already bumped the same tools. Pull and apply
# newer dotfiles first, so the bump starts from the latest Mise config.
sync_dotfiles_before_bump() {
  command -v chezmoi >/dev/null || return 0
  local source behind
  source=$(chezmoi source-path 2>/dev/null) && [[ -d $source/.git ]] || return 0
  if ! git -C "$source" rev-parse --verify --quiet '@{upstream}' >/dev/null; then
    log_warn "Your dotfiles branch has no remote to pull from; bumping without checking for newer dotfiles."
    return 0
  fi
  if ! git -C "$source" fetch --quiet; then
    log_error "Couldn't fetch your dotfiles to check for newer commits, so nothing was bumped. Try again when you're online."
    return 1
  fi
  behind=$(git -C "$source" rev-list --count 'HEAD..@{upstream}') || return 1
  (( behind > 0 )) || return 0
  log_info "Your dotfiles are $behind commit(s) behind their remote; pulling them first with: chezmoi update"
  if ! chezmoi update; then
    log_error "'chezmoi update' failed, so nothing was bumped. Fix what it reported, then run this again."
    return 1
  fi
}

# Copy a bumped Mise config into the dotfiles. Returns 0 (saved), 1 (failed)
# or 3 (nothing to save to: no Chezmoi, or it doesn't manage ~/.config/mise).
save_mise_to_dotfiles() {
  local file
  local -a files=()
  if ! command -v chezmoi >/dev/null; then
    log_warn "chezmoi not found; ~/.config/mise changes are not saved to your dotfiles."
    return 3
  fi
  for file in "$HOME/.config/mise/config.toml" "$HOME/.config/mise/mise.lock"; do
    [[ -f $file ]] && chezmoi source-path "$file" >/dev/null 2>&1 && files+=("$file")
  done
  if (( ${#files[@]} == 0 )); then
    log_warn "Chezmoi doesn't manage ~/.config/mise; nothing to re-add."
    return 3
  fi
  chezmoi re-add "${files[@]}" || return 1
  # mise.lock points npm and pipx tools to per-version lockfiles in locks/. A
  # bump creates new version folders there and deletes the old ones; `re-add`
  # sees neither, so capture them.
  capture_dotfiles "$@" || return 1
}

# Print the tool names under [tools] in a Mise config. Commented-out lines and
# other tables don't count; keys may be bare, "double" or 'single' quoted.
mise_config_tools() {
  local line section=""
  local re_table='^[[:space:]]*\[([^]]+)\][[:space:]]*(#.*)?$'
  local re_double='^[[:space:]]*"([^"]+)"[[:space:]]*='
  local re_single="^[[:space:]]*'([^']+)'[[:space:]]*="
  local re_bare='^[[:space:]]*([A-Za-z0-9_.-]+)[[:space:]]*='
  while IFS= read -r line || [[ -n $line ]]; do
    if [[ $line =~ $re_table ]]; then section=${BASH_REMATCH[1]}; continue; fi
    [[ $section == tools ]] || continue
    if [[ $line =~ $re_double || $line =~ $re_single || $line =~ $re_bare ]]; then
      printf '%s\n' "${BASH_REMATCH[1]}"
    fi
  done < "$1"
}

# Print the AI tools (AI_MISE_TOOLS) that this Mise config pins.
ai_tools_in() {
  local tool
  local -a configured=()
  mapfile -t configured < <(mise_config_tools "$1")
  for tool in "${AI_MISE_TOOLS[@]}"; do
    [[ " ${configured[*]} " == *" $tool "* ]] && printf '%s\n' "$tool"
  done
}

step_ai() {
  local config="$HOME/.config/mise/config.toml" rc=0 ran=0 failed=0
  local -a tools=()
  if command -v mise >/dev/null && [[ -f $config ]]; then
    mapfile -t tools < <(ai_tools_in "$config")
  fi
  if (( ${#tools[@]} > 0 )); then
    ran=1
    # Pull first, so two machines don't both commit the same bump; then read the
    # list again, because the pull can change it.
    if sync_dotfiles_before_bump; then
      mapfile -t tools < <(ai_tools_in "$config")
      if (( ${#tools[@]} > 0 )); then
        if (cd "$HOME" && mise upgrade --bump "${tools[@]}"); then
          # The dotfiles step offers to commit and push the result.
          save_mise_to_dotfiles --no-hint || rc=$?
          (( rc == 0 || rc == 3 )) || failed=1
        else
          failed=1
        fi
      fi
    else
      log_warn "Codex and Copilot weren't bumped, because your dotfiles couldn't be brought up to date first."
      failed=1
    fi
  fi
  # Antigravity updates itself; this makes it current now rather than on its next run.
  # It doesn't depend on the dotfiles, so a problem above doesn't stop it.
  if command -v agy >/dev/null; then
    ran=1
    agy update || failed=1
  fi
  (( ! failed )) || return 1
  (( ran )) || return 3
}

bump_mise_tools() {
  local rc=0
  (cd "$HOME" && mise upgrade --bump) || return 1
  # This prints its own commit hint below (for dot_config/mise), so skip capture's.
  save_mise_to_dotfiles --no-hint || rc=$?
  (( rc != 3 )) || return 0
  (( rc == 0 )) || return 1
  chezmoi git -- status --short || true
  # Stage only the Mise folder: `add -A` would also commit any stray unencrypted file in the
  # dotfiles source, such as a secret added without --encrypt.
  log_info "Review, then commit and push your dotfiles: chezmoi git -- add --all -- dot_config/mise && chezmoi git -- commit -m 'Bump Mise tools' -- dot_config/mise && chezmoi git -- push (this takes new and deleted locks/ folders too, and nothing outside dot_config/mise)"
}

capture_dotfiles() {
  python3 "$SCRIPT_DIR/chezmoi_capture.py" "$@"
}

step_dotfiles() {
  command -v chezmoi >/dev/null || return 3
  local source
  source=$(chezmoi source-path 2>/dev/null) && [[ -d $source/.git ]] || return 3
  capture_dotfiles --no-hint || return 1
  # Asks before pulling, committing or pushing; without a terminal it only prints the commands.
  python3 "$SCRIPT_DIR/sync_status.py" dotfiles --ask || return 1
}

main() {
  parse_args "$@"
  [[ $EUID -ne 0 ]] || die "Run as your desktop user, without sudo; steps that need root use sudo."
  export PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:$PATH"

  local step rc failed=0
  local -a summary=()
  for step in "${ALL_STEPS[@]}"; do
    if (( ! SELECTED[$step] )); then
      summary+=("$step: skipped (not selected)")
      continue
    fi
    printf '\n==> %s\n' "$step"
    rc=0
    "step_$step" || rc=$?
    case $rc in
      0) summary+=("$step: ok") ;;
      3) summary+=("$step: skipped (not installed or not configured)") ;;
      *) summary+=("$step: FAILED"); failed=1 ;;
    esac
  done

  printf '\n==> Summary\n'
  printf '  %s\n' "${summary[@]}"
  if (( failed )); then
    log_error "Some steps failed; see the output above."
    return 1
  fi
  log_info "Pinned downloads in this repo aren't covered here; check them with: mise run pins"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  main "$@"
fi
