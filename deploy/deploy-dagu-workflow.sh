#!/bin/sh
# Deploy the provisioning workflow (dags/, the driver/ scripts its steps run,
# the Redfish password they read, and the SSH public key they authorize on
# the nodes) into the dagu container.
#
# Lifecycle split: Ansible owns dagu itself (binary, config, systemd unit).
# This owns the workflow, which changes with what is under test. dagu rereads
# its DAG directory on every run, so no restart and no release switch: copy
# while no run is in flight. Run from the repo on the LXC host (uses the
# container's rootfs, the same host-to-container path as
# deploy-metal-install-data.sh). The dagu Ansible playbook must have run
# first (it places the DAG directory dagu reads).
set -eu

ROOTFS=/var/lib/lxc/dagu/rootfs
SRC="$(cd "$(dirname "$0")/.." && pwd)"

sudo test -d "$ROOTFS/etc/dagu/dags" || {
	echo "error: /etc/dagu/dags missing in dagu; run the dagu Ansible playbook first" >&2
	exit 1
}

# go-w, not the checkout's modes: a umask 002 checkout would make the DAG
# directory 0775, and the dagu playbook would report it changed on every run.
sudo mkdir -p "$ROOTFS/opt/driver" "$ROOTFS/etc/driver"
sudo rsync -a --chown=0:0 --chmod=go-w --delete --exclude __pycache__ "$SRC/driver/" "$ROOTFS/opt/driver/"
sudo rsync -a --chown=0:0 --chmod=go-w --delete "$SRC/dags/" "$ROOTFS/etc/dagu/dags/"
sudo install -m 0600 "$SRC/bmc/redfish-password" "$ROOTFS/etc/driver/redfish-password"
# Your key, not one made for the lab: it is you who logs in to the nodes.
sudo install -m 0644 "$HOME/.ssh/id_ed25519.pub" "$ROOTFS/etc/driver/ssh-key.pub"
echo "deployed dags/ and driver/ to dagu"
