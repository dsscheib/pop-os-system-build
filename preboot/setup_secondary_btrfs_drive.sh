#!/usr/bin/env bash
# Configure the secondary Samsung SSD 970 EVO NVMe drive: install PCIe/APST
# power-management udev rules and mount or format its @data/@snapshots Btrfs pool.
set -euo pipefail

PREBOOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT_DIR=$(cd "$PREBOOT_DIR/.." && pwd)
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

DEFAULT_DISK_BY_ID="/dev/disk/by-id/nvme-Samsung_SSD_970_EVO_500GB_S5H7NS0NB35276F"
UDEV_RULE_NAME="99-samsung-970-evo-nvme.rules"
MOUNT_DATA="/mnt/data"
MOUNT_SNAPSHOTS="/mnt/data/.snapshots"
BTRFS_OPTS_BASE="defaults,noatime,compress=zstd:1,ssd,discard=async,space_cache=v2,nofail"
SECONDARY_TOP_MNT=""
PCI_DEVICES_DIR="/sys/bus/pci/devices"

usage() {
  die "Usage: sudo $0 [--format] [DISK]"
}

install_nvme_udev_rules() {
  local rule_src="$SCRIPT_DIR/resources/udev/$UDEV_RULE_NAME"
  local rule_dst="/etc/udev/rules.d/$UDEV_RULE_NAME"
  [[ -f "$rule_src" ]] || die "Missing udev rule resource: $rule_src"
  install -D -o root -g root -m 0644 "$rule_src" "$rule_dst"
  udevadm control --reload-rules
  udevadm trigger --subsystem-match=nvme --subsystem-match=pci
  udevadm settle
  log_info "Installed and triggered $rule_dst."
}

verify_nvme_power_settings() {
  local pci_dir nvme_dir port_dir val
  local found=0
  for pci_dir in "$PCI_DEVICES_DIR"/*; do
    [[ -f "$pci_dir/vendor" && -f "$pci_dir/device" ]] || continue
    if [[ $(<"$pci_dir/vendor") == "0x144d" && $(<"$pci_dir/device") == "0xa808" ]]; then
      found=1
      for attr in "link/l1_2_aspm:0" "link/l1_2_pcipm:0" "d3cold_allowed:0" "power/control:on"; do
        local name=${attr%%:*} expected=${attr##*:}
        if [[ -f "$pci_dir/$name" ]]; then
          val=$(<"$pci_dir/$name")
          [[ "$val" == "$expected" ]] || die "Expected $pci_dir/$name=$expected, got $val"
        fi
      done
      # The rule also keeps the PCIe port directly above the drive powered on.
      port_dir=$(readlink -f -- "$pci_dir/..")
      if [[ -f "$port_dir/vendor" && -f "$port_dir/power/control" ]]; then
        val=$(<"$port_dir/power/control")
        [[ "$val" == "on" ]] || die "Expected $port_dir/power/control=on, got $val"
      fi
      for nvme_dir in "$pci_dir"/nvme/nvme*; do
        [[ -d "$nvme_dir" ]] || continue
        if [[ -f "$nvme_dir/power/pm_qos_latency_tolerance_us" ]]; then
          val=$(<"$nvme_dir/power/pm_qos_latency_tolerance_us")
          [[ "$val" == "5500" ]] || die "Expected $nvme_dir/power/pm_qos_latency_tolerance_us=5500, got $val"
        fi
      done
    fi
  done
  (( found )) || log_warn "Samsung 970 EVO PCI controller (144d:a808) not currently detected on PCIe bus."
}

resolve_target_disk() {
  local explicit=${1:-} candidate
  if [[ -n "$explicit" ]]; then
    [[ -b "$explicit" ]] || die "Target block device does not exist: $explicit"
    readlink -f -- "$explicit"
    return
  fi
  if [[ -b "$DEFAULT_DISK_BY_ID" ]]; then
    readlink -f -- "$DEFAULT_DISK_BY_ID"
    return
  fi
  local -a matches=()
  for candidate in /sys/class/nvme/nvme*; do
    [[ -f "$candidate/device/vendor" && -f "$candidate/device/device" ]] || continue
    if [[ $(<"$candidate/device/vendor") == "0x144d" && $(<"$candidate/device/device") == "0xa808" ]]; then
      local blk
      for blk in "$candidate"/nvme*n1; do
        [[ -d "$blk" && -b "/dev/${blk##*/}" ]] && matches+=("/dev/${blk##*/}")
      done
    fi
  done
  (( ${#matches[@]} == 1 )) || die "Could not uniquely auto-detect Samsung 970 EVO disk; pass DISK explicitly."
  readlink -f -- "${matches[0]}"
}

# Print the whole disks a block device sits on, following LUKS, LVM and RAID layers
# all the way down (`lsblk -s` walks the inverse tree). One level of PKNAME stops at
# a mapper device, which would let an encrypted system disk pass as "secondary".
backing_disks() {
  local tree
  tree=$(lsblk -snro PATH,TYPE "$1" 2>/dev/null) || return 1
  awk '$2 == "disk" { print $1 }' <<<"$tree"
}

# Whether block device $1 sits on whole disk $2: 0 yes, 1 no, 2 can't tell. The
# inventory is read once, so a failed lookup can never look like "a different disk".
is_backed_by() {
  local src=$1 disk=$2 inventory backing
  inventory=$(backing_disks "$src") || return 2
  [[ -n $inventory ]] || return 2
  while IFS= read -r backing; do
    [[ $(readlink -f -- "$backing") == "$(readlink -f -- "$disk")" ]] && return 0
  done <<<"$inventory"
  return 1
}

verify_disk_is_secondary() {
  local disk=$1 mp src
  [[ $(lsblk -dnro TYPE "$disk" 2>/dev/null || true) == "disk" ]] || die "Target must be a whole disk block device: $disk"

  local -a sources
  local fstype
  for mp in / /boot /boot/efi /recovery /home /.snapshots /swap; do
    src=$(findmnt -n -o SOURCE --mountpoint "$mp" 2>/dev/null || true)
    # Other mount points may simply not exist, but the root must be identifiable.
    [[ -n "$src" || $mp != / ]] || die "Can't tell which disk backs /, so refusing to risk formatting it."
    [[ -n "$src" ]] || continue
    src=${src%%\[*}
    if [[ $src != /dev/* ]]; then
      # Fine for an automount like /boot/efi ("systemd-1"), but not for the root.
      [[ $mp != / ]] || die "Can't tell which disk backs / ($src), so refusing to risk formatting it."
      continue
    fi
    fstype=$(findmnt -n -o FSTYPE --mountpoint "$mp" 2>/dev/null) \
      || die "Can't tell what filesystem is mounted at $mp, so refusing to risk formatting it."
    sources=("$src")
    # findmnt names one device of a multi-device Btrfs filesystem; check them all, and
    # refuse if they can't be listed.
    if [[ $fstype == btrfs ]]; then
      local members
      members=$(btrfs filesystem show "$mp" 2>/dev/null | awk '$1 == "devid" { print $NF }') \
        || die "Can't list the devices of the Btrfs filesystem at $mp, so refusing to risk formatting."
      [[ -n $members ]] || die "Can't list the devices of the Btrfs filesystem at $mp, so refusing to risk formatting."
      mapfile -t -O 1 sources <<<"$members"
    fi
    for src in "${sources[@]}"; do
      local backed=0
      is_backed_by "$src" "$disk" || backed=$?
      case $backed in
        0) die "Refusing to operate on system disk $disk (backing $mp)." ;;
        1) ;;
        *) die "Can't tell which disk backs $mp ($src), so refusing to risk formatting it." ;;
      esac
    done
  done
}

unmount_existing_target_mounts() {
  local disk=$1 mp src
  for mp in "$MOUNT_SNAPSHOTS" "$MOUNT_DATA"; do
    if findmnt -n --mountpoint "$mp" >/dev/null 2>&1; then
      src=$(findmnt -n -o SOURCE --mountpoint "$mp")
      src=${src%%\[*}
      if is_backed_by "$src" "$disk"; then
        umount "$mp"
      else
        die "Mountpoint $mp is already mounted from another device ($src)."
      fi
    fi
  done

  local mounted
  mounted=$(lsblk -lnro MOUNTPOINT "$disk" | awk 'NF {print; exit}')
  [[ -z "$mounted" ]] || die "Disk $disk has active mounts ($mounted); unmount them first."
}

# Prints only the new partition's path on stdout (the caller captures it); all
# progress output goes to stderr.
partition_and_format_disk() {
  local disk=$1 part
  # Every step is checked: this runs inside $(...), where set -e doesn't apply.
  log_info "Partitioning $disk with GPT and formatting Btrfs label 'data'..." >&2
  parted -s -a optimal "$disk" mklabel gpt mkpart data btrfs 1MiB 100% >&2 || die "Partitioning $disk failed."
  partprobe "$disk" >&2 || die "partprobe $disk failed."
  udevadm settle >&2 || die "udevadm settle failed."

  part=$(lsblk -lnro PATH,TYPE "$disk" | awk '$2 == "part" {print $1; exit}')
  [[ -n "$part" && -b "$part" ]] || die "Failed to locate newly created partition on $disk."
  mkfs.btrfs -f -L data "$part" >&2 || die "Formatting $part failed."
  udevadm trigger --name-match="${part##*/}" >&2 || die "udevadm trigger failed."
  udevadm settle >&2 || die "udevadm settle failed."
  printf '%s\n' "$part"
}

locate_existing_btrfs_partition() {
  local disk=$1 parts fstype
  parts=$(lsblk -lnro PATH,TYPE "$disk" | awk '$2 == "part" {print $1}')
  [[ -n "$parts" && "$parts" != *$'\n'* ]] || die "Expected a single partition on $disk; pass --format to repartition and format."
  fstype=$(blkid -s TYPE -o value "$parts" 2>/dev/null || true)
  [[ "$fstype" == "btrfs" ]] || die "Partition $parts is not Btrfs (detected '${fstype:-none}'); pass --format to initialize it."
  printf '%s\n' "$parts"
}

cleanup_secondary_workspace() {
  local status=$?
  trap - EXIT
  if [[ -n ${SECONDARY_TOP_MNT:-} ]]; then
    if findmnt -n --mountpoint "$SECONDARY_TOP_MNT" >/dev/null 2>&1; then
      if umount "$SECONDARY_TOP_MNT"; then
        if [[ -d "$SECONDARY_TOP_MNT" ]]; then
          rmdir -- "$SECONDARY_TOP_MNT" || true
        fi
      else
        log_warn "Unmount failed for $SECONDARY_TOP_MNT; leaving mountpoint intact."
        status=1
      fi
    elif [[ -d "$SECONDARY_TOP_MNT" ]]; then
      rmdir -- "$SECONDARY_TOP_MNT" || true
    fi
    SECONDARY_TOP_MNT=""
  fi
  if [[ -n ${WORK_DIR:-} ]]; then
    rm -rf -- "$WORK_DIR" || status=1
  fi
  exit "$status"
}

ensure_subvolumes() {
  local part=$1 mount_root="/run" resolved_root resolved_work=""
  # Keep mounted subvolid=5 outside WORK_DIR so rm -rf in workspace cleanup can never touch pool data.
  if [[ $EUID -ne 0 && -n ${SECONDARY_MOUNT_ROOT:-} ]]; then
    mount_root=$SECONDARY_MOUNT_ROOT
  fi
  [[ -d "$mount_root" && ! -L "$mount_root" ]] || die "Invalid secondary mount root: $mount_root"
  resolved_root=$(readlink -f -- "$mount_root")
  if [[ -n ${WORK_DIR:-} ]]; then
    resolved_work=$(readlink -f -- "$WORK_DIR")
    if [[ "$resolved_root" == "$resolved_work" || "$resolved_root" == "$resolved_work/"* ]]; then
      die "Secondary mount root must stay outside WORK_DIR: $mount_root"
    fi
  fi
  SECONDARY_TOP_MNT=$(mktemp -d "$resolved_root/pop-secondary-btrfs.XXXXXX")
  chmod 0700 "$SECONDARY_TOP_MNT"
  mount -t btrfs -o subvolid=5 "$part" "$SECONDARY_TOP_MNT"
  if ! btrfs subvolume show "$SECONDARY_TOP_MNT/@data" >/dev/null 2>&1; then
    btrfs subvolume create "$SECONDARY_TOP_MNT/@data" >/dev/null
    log_info "Created Btrfs subvolume @data."
  fi
  if ! btrfs subvolume show "$SECONDARY_TOP_MNT/@snapshots" >/dev/null 2>&1; then
    btrfs subvolume create "$SECONDARY_TOP_MNT/@snapshots" >/dev/null
    log_info "Created Btrfs subvolume @snapshots."
  fi
  umount "$SECONDARY_TOP_MNT"
  rmdir -- "$SECONDARY_TOP_MNT"
  SECONDARY_TOP_MNT=""
}

render_secondary_fstab() {
  local fstab=$1 uuid=$2
  awk -v uuid="$uuid" -v mnt_data="$MOUNT_DATA" -v mnt_snap="$MOUNT_SNAPSHOTS" -v base_opts="$BTRFS_OPTS_BASE" '
    BEGIN { OFS = "\t" }
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { print; next }
    $2 == mnt_data || $2 == mnt_snap { next }
    { print }
    END {
      print "UUID=" uuid, mnt_data, "btrfs", base_opts ",subvol=@data", 0, 0
      print "UUID=" uuid, mnt_snap, "btrfs", base_opts ",subvol=@snapshots", 0, 0
    }
  ' "$fstab"
}

configure_user_links() {
  local user_home=$1 uid=$2 gid=$3
  [[ -n "$user_home" && -d "$user_home" ]] || return 0

  if [[ -L "$user_home/data" || ! -e "$user_home/data" ]]; then
    ln -sfn "$MOUNT_DATA" "$user_home/data"
    chown -h "$uid:$gid" "$user_home/data"
  else
    log_warn "Skipping symlink $user_home/data because a non-symlink path already exists."
  fi

  local data_downloads="$MOUNT_DATA/Downloads"
  local user_downloads="$user_home/Downloads"
  # A reused pool may already hold Downloads: it must be a real folder inside the pool,
  # never a symlink that would send root's copy (and chown) somewhere else.
  if [[ -L $data_downloads || ( -e $data_downloads && ! -d $data_downloads ) ]]; then
    die "$data_downloads is a symlink or not a folder; move it aside and run this again."
  fi
  mkdir -p "$data_downloads"
  [[ $(realpath -- "$data_downloads") == "$(realpath -- "$MOUNT_DATA")"/* ]] \
    || die "$data_downloads resolves outside $MOUNT_DATA; refusing to migrate Downloads."
  chown "$uid:$gid" "$data_downloads"
  chmod 0755 "$data_downloads"

  if [[ -d "$user_downloads" && ! -L "$user_downloads" ]]; then
    local real_downloads mount_targets mount_target
    real_downloads=$(readlink -f -- "$user_downloads")
    mount_targets=$(findmnt -rn -o TARGET) || die "Failed to inspect mount points before migrating $user_downloads."
    while IFS= read -r mount_target; do
      [[ -n "$mount_target" ]] || continue
      if [[ "$mount_target" == "$real_downloads" || "$mount_target" == "$real_downloads/"* ]]; then
        die "Refusing to migrate $user_downloads across mounted filesystem $mount_target."
      fi
    done <<< "$mount_targets"
    cp -a --one-file-system --backup=numbered -- "$user_downloads/." "$data_downloads/"
    chown "$uid:$gid" "$data_downloads"
    chmod 0755 "$data_downloads"
    rm -rf --one-file-system -- "$user_downloads"
  fi
  if [[ -L "$user_downloads" || ! -e "$user_downloads" ]]; then
    ln -sfn "$data_downloads" "$user_downloads"
    chown -h "$uid:$gid" "$user_downloads"
  else
    log_warn "Skipping symlink $user_downloads because a non-directory path already exists."
  fi
}

# findmnt --verify on the rendered fstab. Our own mount points may not exist yet
# (.snapshots appears only once @data is mounted), so "target doesn't exist" is
# allowed for those two; every other error, and any parse error, fails.
verify_rendered_fstab() {
  local report
  # LC_ALL=C: the messages matched below are util-linux's untranslated ones.
  report=$(LC_ALL=C findmnt --verify --tab-file "$1" 2>&1) && return 0
  awk -v a="$MOUNT_DATA" -v b="$MOUNT_SNAPSHOTS" '
    /parse error/ && $1 + 0 > 0 { bad = 1 }
    /^[^ ]/ { target = $0; next }
    /\[E\]/ {
      if ((target == a || target == b) && /unreachable on boot required target/) { allowed++; next }
      bad = 1
    }
    # findmnt failed: accept only if every error it gave was an allowed one.
    END { exit (bad || !allowed) }
  ' <<<"$report" || { printf '%s\n' "$report" >&2; return 1; }
}

update_fstab_and_mount() {
  local part=$1 target_user=$2 uuid rendered backup
  uuid=$(blkid -s UUID -o value "$part")
  [[ -n "$uuid" ]] || die "Could not determine Btrfs UUID for $part."

  rendered="$WORK_DIR/fstab"
  render_secondary_fstab /etc/fstab "$uuid" > "$rendered"

  if ! cmp -s "$rendered" /etc/fstab; then
    # A broken fstab can stop the next boot: check it before it replaces the real one.
    verify_rendered_fstab "$rendered" \
      || die "The new /etc/fstab failed 'findmnt --verify --tab-file $rendered'; /etc/fstab is unchanged."
    local replaced
    replaced=$(awk -v a="$MOUNT_DATA" -v b="$MOUNT_SNAPSHOTS" '!/^[[:space:]]*#/ && ($2 == a || $2 == b)' /etc/fstab)
    [[ -z "$replaced" ]] || log_warn "Replacing these /etc/fstab lines for $MOUNT_DATA:"$'\n'"$replaced"
    if ! compgen -G "/etc/fstab.pre-secondary-btrfs.*" >/dev/null; then
      backup=$(mktemp /etc/fstab.pre-secondary-btrfs.XXXXXX)
      cp -a /etc/fstab "$backup"
      log_info "Backed up /etc/fstab to $backup."
    fi
    install -o root -g root -m 0644 "$rendered" /etc/fstab
  fi

  mkdir -p "$MOUNT_DATA"
  systemctl daemon-reload
  if ! findmnt -n --mountpoint "$MOUNT_DATA" >/dev/null 2>&1; then
    mount "$MOUNT_DATA"
  fi
  mkdir -p "$MOUNT_SNAPSHOTS"
  if ! findmnt -n --mountpoint "$MOUNT_SNAPSHOTS" >/dev/null 2>&1; then
    mount "$MOUNT_SNAPSHOTS"
  fi

  [[ $(findmnt -n -o FSTYPE --mountpoint "$MOUNT_DATA") == btrfs &&
     $(findmnt -n -o FSROOT --mountpoint "$MOUNT_DATA") == /@data &&
     $(findmnt -n -o UUID --mountpoint "$MOUNT_DATA") == "$uuid" ]] || die "Failed to verify $MOUNT_DATA mount."
  [[ $(findmnt -n -o FSTYPE --mountpoint "$MOUNT_SNAPSHOTS") == btrfs &&
     $(findmnt -n -o FSROOT --mountpoint "$MOUNT_SNAPSHOTS") == /@snapshots &&
     $(findmnt -n -o UUID --mountpoint "$MOUNT_SNAPSHOTS") == "$uuid" ]] || die "Failed to verify $MOUNT_SNAPSHOTS mount."

  if [[ -n "$target_user" ]] && id -u "$target_user" >/dev/null 2>&1; then
    local uid gid user_home
    uid=$(id -u "$target_user")
    gid=$(id -g "$target_user")
    chown "$uid:$gid" "$MOUNT_DATA" "$MOUNT_SNAPSHOTS"
    chmod 0755 "$MOUNT_DATA" "$MOUNT_SNAPSHOTS"
    user_home=$(getent passwd "$target_user" | cut -d: -f6)
    configure_user_links "$user_home" "$uid" "$gid"
  fi
}

main() {
  local do_format=0 explicit_disk=""
  while (( $# > 0 )); do
    case "$1" in
      --format) do_format=1; shift ;;
      -h|--help) usage ;;
      -*) usage ;;
      *)
        [[ -z "$explicit_disk" ]] || usage
        explicit_disk=$1
        shift
        ;;
    esac
  done

  if [[ $EUID -ne 0 ]]; then
    local -a args=()
    (( do_format )) && args+=(--format)
    [[ -n "$explicit_disk" ]] && args+=("$explicit_disk")
    exec sudo -- "$PREBOOT_DIR/${BASH_SOURCE[0]##*/}" "${args[@]}"
  fi

  require_commands awk blkid btrfs cmp findmnt getent id install ln lsblk mkfs.btrfs mount parted partprobe readlink systemctl udevadm umount
  SECONDARY_MOUNT_ROOT="/run"
  start_workspace secondary-btrfs
  trap cleanup_secondary_workspace EXIT

  install_nvme_udev_rules
  verify_nvme_power_settings

  local disk part target_user=${SUDO_USER:-}
  disk=$(resolve_target_disk "$explicit_disk")
  verify_disk_is_secondary "$disk"
  unmount_existing_target_mounts "$disk"

  if (( do_format )); then
    part=$(partition_and_format_disk "$disk") || die "Preparing $disk failed; see the messages above."
  else
    part=$(locate_existing_btrfs_partition "$disk")
  fi

  ensure_subvolumes "$part"
  update_fstab_and_mount "$part" "$target_user"
  log_info "Secondary Btrfs drive ($part) is configured and mounted at $MOUNT_DATA."
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
