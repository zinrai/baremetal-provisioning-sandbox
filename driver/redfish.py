#!/usr/bin/env python3
import argparse
import base64
import json
import ssl
import sys

from httpcall import EXIT_PERMANENT, CallError, call

# A check exits 1 when the condition does not hold yet, like test(1).
EXIT_NOT_YET = 1


class Redfish:
    def __init__(self, args):
        self.server = args.server.rstrip("/")
        with open(args.password_file) as handle:
            password = handle.read().strip()
        token = base64.b64encode(
            ("%s:%s" % (args.username, password)).encode("utf-8")
        ).decode("ascii")
        self.headers = {"Authorization": "Basic " + token}
        self.context = None
        if args.insecure:
            self.context = ssl._create_unverified_context()

    def request(self, method, path, payload=None):
        body = call(
            method,
            self.server + path,
            payload=payload,
            headers=self.headers,
            context=self.context,
        )
        if body == "":
            return {}
        try:
            return json.loads(body)
        except ValueError:
            raise CallError(
                "%s %s: response is not JSON" % (method, path), EXIT_PERMANENT
            )

    def system_path(self):
        # Discovered, not fixed to Systems/1: BMCs name their system
        # differently (System.Embedded.1, 1, a UUID).
        members = self.request("GET", "/redfish/v1/Systems").get("Members", [])
        if len(members) != 1:
            raise CallError(
                "expected one system, the BMC lists %d" % len(members),
                EXIT_PERMANENT,
            )
        return members[0]["@odata.id"]


def cmd_boot(redfish, args):
    redfish.request(
        "PATCH",
        redfish.system_path(),
        {
            "Boot": {
                "BootSourceOverrideTarget": args.target,
                "BootSourceOverrideEnabled": args.enabled,
            }
        },
    )
    print("boot override: %s, %s" % (args.target, args.enabled))
    return 0


def cmd_reset(redfish, args):
    path = redfish.system_path() + "/Actions/ComputerSystem.Reset"
    redfish.request("POST", path, {"ResetType": args.type})
    print("reset: %s" % args.type)
    return 0


def cmd_power(redfish, args):
    state = redfish.request("GET", redfish.system_path()).get("PowerState")
    print("power: %s (expect %s)" % (state, args.expect))
    if state == args.expect:
        return 0
    return EXIT_NOT_YET


def build_parser():
    parser = argparse.ArgumentParser(
        prog="redfish",
        description="One Redfish operation on the BMC's only system.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    bmc = argparse.ArgumentParser(add_help=False)
    bmc.add_argument("--server", required=True, help="BMC base URL (https://host:port)")
    bmc.add_argument("--username", required=True)
    bmc.add_argument(
        "--password-file",
        required=True,
        metavar="PATH",
        help="file holding the password",
    )
    bmc.add_argument(
        "--insecure",
        action="store_true",
        help="skip TLS certificate verification (execbmc's generated certificate)",
    )

    boot = sub.add_parser("boot", parents=[bmc], help="set the boot source override")
    boot.add_argument("--target", required=True, choices=["Pxe", "Hdd"])
    boot.add_argument("--enabled", required=True, choices=["Once", "Continuous"])

    reset = sub.add_parser("reset", parents=[bmc], help="request a reset action")
    reset.add_argument("--type", required=True, choices=["On", "ForceOff"])

    power = sub.add_parser(
        "power", parents=[bmc], help="exit 0 if PowerState matches, 1 if it does not"
    )
    power.add_argument("--expect", required=True, choices=["On", "Off"])
    return parser


def main():
    args = build_parser().parse_args()
    commands = {"boot": cmd_boot, "reset": cmd_reset, "power": cmd_power}
    try:
        return commands[args.command](Redfish(args), args)
    except CallError as err:
        print("error: %s" % err, file=sys.stderr)
        return err.exit_code


if __name__ == "__main__":
    sys.exit(main())
