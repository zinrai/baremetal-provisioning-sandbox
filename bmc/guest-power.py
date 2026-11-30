#!/usr/bin/env python3
import argparse
import json
import os
import subprocess
import sys
import tempfile

# The boot device targets execbmc writes to its bootdev file.
TARGET_NONE = "none"
TARGET_PXE = "pxe"
TARGET_DISK = "disk"


def unit_name(mac):
    return "netboot-guest-" + mac.replace(":", "").lower()


def read_bootdev(path):
    # No file: no override has been set since execbmc started, so the
    # persistent boot order of an installed node applies.
    if not os.path.exists(path):
        return TARGET_NONE, False
    with open(path) as handle:
        doc = json.load(handle)
    return doc["target"], doc["persistent"]


def clear_bootdev(path):
    # Atomic, as execbmc writes it: a reader never sees a partial file.
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".bootdev-")
    with os.fdopen(fd, "w") as handle:
        json.dump({"target": TARGET_NONE, "persistent": False}, handle)
        handle.write("\n")
    os.replace(tmp, path)


def guest_command(args, target):
    # The bridge follows the boot target, not a flag per run: a PXE boot is
    # an install on the provisioning network, any other boot brings the
    # installed node up on the service network.
    if target == TARGET_PXE:
        subcommand, bridge = "install", args.pxe_bridge
    elif target in (TARGET_DISK, TARGET_NONE):
        subcommand, bridge = "up", args.disk_bridge
    else:
        return None
    return [
        "netboot-guest.py",
        subcommand,
        "--mac",
        args.mac,
        "--disk",
        os.path.abspath(args.disk),
        "--bridge",
        bridge,
        "--memory",
        str(args.memory),
    ]


def start_unit(unit, command):
    # A transient unit, not setsid: under execbmc's own unit a detached
    # process would stay in its cgroup and die when execbmc stops.
    # KillSignal=SIGINT is netboot-guest's Ctrl-C, which removes the tap.
    return subprocess.run(
        [
            "systemd-run",
            "--unit",
            unit,
            "--collect",
            "--property",
            "KillSignal=SIGINT",
            "--",
        ]
        + command
    ).returncode


def cmd_on(args):
    target, persistent = read_bootdev(args.bootdev)
    command = guest_command(args, target)
    if command is None:
        print("error: boot target %r is not supported" % target, file=sys.stderr)
        return 1
    code = start_unit(unit_name(args.mac), command)
    if code != 0:
        return code
    # After the start, not before: a start that failed keeps the override
    # for the next power on.
    if target != TARGET_NONE and not persistent:
        clear_bootdev(args.bootdev)
    return 0


def cmd_off(args):
    return subprocess.run(["systemctl", "stop", unit_name(args.mac)]).returncode


def cmd_status(args):
    # Exit 1 for every inactive state, not systemctl's 3 or 4: execbmc reads
    # 0 as on, 1 as off, and anything else as an error.
    code = subprocess.run(
        ["systemctl", "is-active", "--quiet", unit_name(args.mac)]
    ).returncode
    if code == 0:
        return 0
    return 1


def build_parser():
    parser = argparse.ArgumentParser(
        prog="guest-power",
        description="execbmc power commands for a netboot-guest QEMU guest.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ident = argparse.ArgumentParser(add_help=False)
    ident.add_argument("--mac", required=True, help="guest MAC address")

    on = sub.add_parser(
        "on", parents=[ident], help="boot the guest as the bootdev file selects"
    )
    on.add_argument("--disk", required=True, metavar="PATH", help="qcow2 disk path")
    # Required, not netboot-guest's default: memory is the machine's, and an
    # installer that loads its image into RAM (Ubuntu's ISO) needs more.
    on.add_argument("--memory", type=int, required=True, metavar="MB")
    on.add_argument(
        "--bootdev", required=True, metavar="PATH", help="execbmc bootdev_path"
    )
    on.add_argument(
        "--pxe-bridge", required=True, help="bridge for a PXE boot (install)"
    )
    on.add_argument(
        "--disk-bridge", required=True, help="bridge for a disk boot (installed node)"
    )

    sub.add_parser("off", parents=[ident], help="stop the guest")
    sub.add_parser(
        "status", parents=[ident], help="exit 0 if the guest runs, 1 if it does not"
    )
    return parser


def main():
    args = build_parser().parse_args()
    if args.command == "on":
        return cmd_on(args)
    if args.command == "off":
        return cmd_off(args)
    if args.command == "status":
        return cmd_status(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
