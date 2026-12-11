#!/usr/bin/env python3
import argparse
import sys

from httpcall import CallError, call


def cmd_set(args):
    for port in args.ports.split(","):
        url = "%s/ports/%s" % (args.server, port)
        print("==> PUT %s network=%s" % (url, args.network))
        try:
            call("PUT", url, payload={"network": args.network})
        except CallError as err:
            print("error: %s" % err, file=sys.stderr)
            return err.exit_code
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="switch",
        description="Put switch ports on a network (tapswitch's API).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    set_ports = sub.add_parser("set", help="put ports on a network")
    set_ports.add_argument("--server", required=True, help="switch base URL")
    set_ports.add_argument(
        "--ports",
        required=True,
        help="the node's switch ports, comma-separated, e.g. guest-1/0,guest-1/1",
    )
    set_ports.add_argument("--network", required=True, help="e.g. prov1 or svc0")
    return parser


def main():
    args = build_parser().parse_args()
    if args.command == "set":
        return cmd_set(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
