# baremetal-provisioning-sandbox

A bare-metal provisioning system (metal-install, metal-bootstrap, fleet-dhcpd)
reproduced on LXC containers, driving a QEMU virtual machine through a real
unattended install. The VM has a Redfish BMC (execbmc), and a workflow engine
(dagu) sequences the install through it. See [DESIGN.md](DESIGN.md) for the
install sequence and the node/network detail.

```mermaid
flowchart TB
  guest["QEMU baremetal VM<br/>(device under test)"]

  subgraph host["one LXC host"]
    direction TB
    subgraph prov0["prov0 (10.0.10.0/24, NAT) - provisioning + DHCP"]
      fd["fleet-dhcpd x3<br/>HA DHCP + consul client"]
      cs["consul-server x3<br/>KV: leases + config"]
      mi["metal-install<br/>renders per-node artifacts"]
      art["artifact<br/>nginx + metal-bootstrap"]
      dagu["dagu<br/>provision workflow"]
    end
    bmc["execbmc on the host<br/>Redfish BMC of the VM"]
    svc0["svc0 (10.0.20.0/24, isolated)<br/>service network, no DHCP"]
  end

  guest -->|"DHCP + boot_url"| fd
  fd <-->|"leases / config"| cs
  guest -->|"HTTP: iPXE + boot images + configs"| art
  art -->|"reverse-proxy /configs, /nodes"| mi
  dagu -->|"register / deregister"| mi
  dagu -->|"Redfish: boot device, power"| bmc
  bmc -->|"starts and stops"| guest
  guest ==>|"installed, powered off, moved"| svc0
```

## Prerequisites

On the LXC host:

```
sudo apt install lxc lxc-templates debootstrap nftables qemu-system-x86 qemu-utils ipxe-qemu
```

Tools on PATH:

- [netshed](https://github.com/zinrai/netshed)
- [declxc](https://github.com/zinrai/declxc)
- [deb-rootfs](https://github.com/zinrai/deb-rootfs)
- [netboot-guest](https://github.com/zinrai/netboot-guest), the QEMU guest under
  test. Registration with metal-install is separate (`driver/register.py` and
  `deregister.py`, in this repo, stdlib only).
- [execbmc](https://github.com/zinrai/execbmc) v0.4.0 or later, the guest's
  BMC. It serves Redfish and runs `bmc/guest-power.py` (in this repo) to power
  the guest.

metal-install, metal-bootstrap, fleet-dhcpd, and dagu are installed into the
containers by Ansible from their pinned releases; they are not needed on the
host.

## Stand up the substrate

```
sudo netshed create -config network.yaml            # prov0 + svc0 bridges
sudo declxc create  -f containers.yaml              # 9 stopped containers

# seed each rootfs: your SSH key for root, sshd + python3 for Ansible, and reset
# networking to loopback only so the guest does not run a DHCP client on eth0
# (declxc assigns the static IP; the Debian template's eth0 dhcp default would
# otherwise also pull a pool lease)
for n in $(grep -oP '(?<=name: )\S+' containers.yaml); do
  sudo deb-rootfs.py packages        --dir /var/lib/lxc/$n/rootfs --name openssh-server python3
  sudo deb-rootfs.py authorized_keys --dir /var/lib/lxc/$n/rootfs --user root
  sudo deb-rootfs.py interfaces      --dir /var/lib/lxc/$n/rootfs
done

sudo declxc start -f containers.yaml
```

## Configure with Ansible

Each playbook is self-contained (its own `ansible.cfg`, `inventory`, and
`group_vars`). Run them in order:

```
cd ansible/consul-server && ansible-playbook consul-server.yml && cd -
cd ansible/fleet-dhcpd   && ansible-playbook fleet-dhcpd.yml   && cd -
cd ansible/metal-install && ansible-playbook metal-install.yml && cd -
cd ansible/artifact      && ansible-playbook artifact.yml      && cd -
cd ansible/dagu          && ansible-playbook dagu.yml          && cd -
```

Order matters: fleet-dhcpd writes its config into Consul KV, so the Consul
cluster comes first. Ansible installs and configures the software here (it
enables metal-install but does not start it: the data deploy below does that).
Deploying metal-install's data, placing boot artifacts, and running the VM are
separate steps, below.

## Deploy metal-install data

metal-install's os/machines/templates are application content, deployed as a
timestamped release with an atomic `current` symlink switch, separate from
Ansible (which owns the binary, the systemd unit, and shared/env.yml). This is
also metal-install's first start. Re-run it to ship a data change, or roll back
by pointing `current` at an older release.

```
sh deploy/deploy-metal-install-data.sh
```

## Deploy the workflow

The provisioning workflow ([`dags/`](dags/)), the [`driver/`](driver/)
scripts its steps run, and the Redfish password they read are content, not
dagu's configuration: they are copied into the dagu container apart from
Ansible (which owns the dagu binary, its config, and its unit). dagu rereads
its DAGs on every run, so re-run this to ship a change, while no run is in
flight.

```
sh deploy/deploy-dagu-workflow.sh
```

## Prepare boot artifacts

Fetch the kernels, initrds, and ISO that metal-install points at into the
artifact node's docroot. metal-bootstrap is idempotent (it skips files already
present and verifies sha256), so this is safe to re-run.

```
sudo lxc-attach -n artifact -- metal-bootstrap -config /etc/metal-bootstrap/config.yaml
```

## Start the guest's BMC

execbmc is the guest's BMC: it serves Redfish on `10.0.10.1:8443`, the host's
prov0 address, and runs `bmc/guest-power.py` for power operations. Run it from
the repository root, which the paths in [`bmc/guest.json`](bmc/guest.json) are
relative to, as a transient unit so it keeps running like a BMC does:

```
sudo systemd-run --unit execbmc-guest --working-directory "$PWD" \
  --property RuntimeDirectory=execbmc execbmc -config bmc/guest.json
```

Power on starts netboot-guest in its own unit, `netboot-guest-525400123456`,
as the boot device selects: a PXE boot installs on prov0 (`netboot-guest.py
install`), any other boot brings the installed disk up on svc0
(`netboot-guest.py up`). The disk is `./guest.qcow2`. The guest's serial
console is that unit's journal:

```
sudo journalctl -fu netboot-guest-525400123456
```

## Provision the guest

The `provision` DAG ([`dags/provision.yaml`](dags/provision.yaml)) registers
the node with metal-install, powers it off and PXE-boots it through Redfish,
waits for the install to power it off, deregisters it, and boots it from disk
on svc0:

```
sudo lxc-attach -n dagu -- dagu start provision -- MAC=52:54:00:12:34:56
```

Runs and their step logs are in the web UI at `http://10.0.10.51:8080`. A
run that fails, or that you stop (`sudo lxc-attach -n dagu -- dagu stop
provision`), powers the guest off and deregisters it.

Each step is one `driver/` script run once; dagu only orders, waits and
retries. A step's `run:` line is also the command to run it by hand: on the
host, from the repository root, set the DAG's `env:` values with `driver` for
`/opt/driver` and `bmc/redfish-password` for the password file. `deregister.py`
also cancels a pending install before it runs. See `--help` on each script for
the flags.

## Verify

```
# Consul: 3 servers + 3 clients, all alive
sudo lxc-attach -n consul-server-0 -- consul members

# fleet-dhcpd config landed in KV
sudo lxc-attach -n consul-server-0 -- consul kv get fleet-dhcpd/clusters/provisioning/config

# metal-install renders a per-node artifact (register first)
curl http://10.0.10.41/configs/52-54-00-12-34-56/boot.ipxe

# boot images are served
curl -I http://10.0.10.41/images/debian/13/install.amd/linux
```

```
# the guest's power state through its BMC
python3 driver/redfish.py power --server https://10.0.10.1:8443 --username admin \
  --password-file bmc/redfish-password --insecure --expect On
```

During the install, watch the serial console (`journalctl -fu
netboot-guest-525400123456`): DHCP from fleet-dhcpd, the iPXE chain, then the
Debian installer, ending in power off. metal-install keeps listing the node
until it is deregistered (`GET /nodes`).

## Tear down

```
sudo systemctl stop netboot-guest-525400123456 execbmc-guest
sudo netboot-guest.py delete --mac 52:54:00:12:34:56 --disk ./guest.qcow2
sudo declxc destroy -f containers.yaml
sudo netshed delete  -config network.yaml
```

## License

This project is licensed under the [MIT License](LICENSE).
