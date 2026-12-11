#!/usr/bin/env python3
import argparse
import sys

from httpcall import CallError, call
from nodeid import mac_address, node_id_from_mac


def read_pubkey(path):
    handle = open(path)
    try:
        text = handle.read()
    finally:
        handle.close()
    keys = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped != "":
            keys.append(stripped)
    return keys


def build_parser():
    parser = argparse.ArgumentParser(
        prog="register",
        description="Register the guest with metal-install (POST /nodes).",
    )
    parser.add_argument(
        "--mac",
        required=True,
        type=mac_address,
        help="guest MAC (node_id is the MAC in lowercase with '-' for ':')",
    )
    parser.add_argument(
        "--server", default="http://10.0.10.31:8080", help="metal-install base URL"
    )
    # Required, as the OS is: which machine a node is comes from the caller's
    # inventory, and a default would render another machine's NICs and disk.
    parser.add_argument(
        "--machine", required=True, help="metal-install machine name, e.g. qemu_vm"
    )
    # Required, not a default OS: which OS a node gets is the caller's
    # decision, and a default would install it silently when one is omitted.
    parser.add_argument(
        "--os", required=True, help="metal-install OS name, e.g. debian13"
    )
    # The node's address on the service network, as an IPAM would hand it
    # out. network.sh puts it on the bond whose role is wan.
    parser.add_argument("--ipv4-addr", required=True, help="e.g. 10.0.20.10")
    parser.add_argument("--prefix-length", required=True, type=int, help="e.g. 24")
    parser.add_argument("--gateway", required=True, help="e.g. 10.0.20.1")
    parser.add_argument("--dns", required=True, help="one resolver address")
    parser.add_argument(
        "--pubkey",
        required=True,
        help="file of SSH public keys authorized for root on the node",
    )
    # Precomputed SHA512-crypt of the lab password "netboot" (fixed salt, so it
    # is deterministic and needs no openssl at runtime). A known password is
    # fine for a throwaway non-production guest and lets you log in at the
    # console; override for a different one, or pass a locked marker like '*'.
    parser.add_argument(
        "--password-hash",
        default="$6$netbootlab$bpdA/In3AlNgtpUAgu/7P8uqu70FmVyrBZ14DFZE86DwESNujhYQc1vUw8kEuXCcL0OFBQm82pn39Oux1PztB.",
        help="root password crypt hash (default: SHA512-crypt of 'netboot')",
    )
    return parser


def main():
    args = build_parser().parse_args()
    node_id = node_id_from_mac(args.mac)
    # A missing key file stops the run, not an empty list: the node would
    # install and nobody could log in to it.
    try:
        ssh_keys = read_pubkey(args.pubkey)
    except OSError as err:
        print("error: %s" % err, file=sys.stderr)
        return 76
    spec = {
        "machine": args.machine,
        "os": args.os,
        "node_id": node_id,
        "ipv4_addr": args.ipv4_addr,
        "prefix_length": args.prefix_length,
        "gateway": args.gateway,
        "dns": args.dns,
        "root_password_hash": args.password_hash,
        "ssh_keys": ssh_keys,
    }
    url = args.server + "/nodes"
    print("==> POST %s (node_id=%s)" % (url, node_id))
    try:
        print(call("POST", url, payload=spec))
    except CallError as err:
        print("error: %s" % err, file=sys.stderr)
        return err.exit_code
    return 0


if __name__ == "__main__":
    sys.exit(main())
