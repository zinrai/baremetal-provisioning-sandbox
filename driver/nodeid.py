import argparse
import re

MAC_PATTERN = re.compile(r"([0-9a-f]{2}:){5}[0-9a-f]{2}")


def mac_address(text):
    # Lowercased, not taken as given: iPXE asks for its boot script under
    # ${mac:hexhyp}, which is lowercase, and an inventory often writes a MAC
    # in uppercase. Registered as given, such a node finds no script.
    mac = text.lower()
    if MAC_PATTERN.fullmatch(mac) is None:
        raise argparse.ArgumentTypeError(
            "%r is not a MAC address like 52:54:00:12:34:56" % text
        )
    return mac


def node_id_from_mac(mac):
    # metal-install's node_id convention is the MAC in lowercase hyphen form
    # (${mac:hexhyp}), which is also what netboot-guest boots with.
    return mac.replace(":", "-")
