# baremetal-provisioning-sandbox

A bare-metal provisioning system (metal-install, metal-bootstrap, fleet-dhcpd)
reproduced on LXC containers, driving two QEMU virtual machines through real
unattended installs of Debian, AlmaLinux, or Ubuntu. Each VM has its own
Redfish BMC (execbmc), its ports are on a switch (tapswitch), and a workflow
engine (dagu) sequences each install through both. See
[DESIGN.md](DESIGN.md) for the install sequence and the node/network detail.

```mermaid
flowchart TB
  guest["QEMU baremetal VMs x2<br/>(devices under test)"]

  subgraph host["one LXC host"]
    direction TB
    subgraph prov0["prov0 (10.0.10.0/24, NAT) - provisioning + DHCP"]
      fd["fleet-dhcpd x3<br/>HA DHCP + consul client"]
      cs["consul-server x3<br/>KV: leases + config"]
      mi["metal-install<br/>renders per-node artifacts"]
      art["artifact<br/>nginx + metal-bootstrap"]
      dagu["dagu<br/>provision workflow"]
      dns["unbound x2<br/>DNS resolvers"]
    end
    subgraph prov1["prov1 (10.0.11.0/24, NAT) - provisioning, no DHCP server"]
      relay["dhcp-relay<br/>dnsmasq"]
    end
    bmc["execbmc x2 on the host<br/>one Redfish BMC per VM"]
    sw["tapswitch on the host<br/>which network each VM port is on"]
    svc0["svc0 (10.0.20.0/24, isolated)<br/>service network, no DHCP"]
  end

  guest -->|"DHCP + boot_url"| fd
  guest -->|"DHCP on prov1"| relay
  relay -->|"relays to"| fd
  guest -->|"DNS"| dns
  fd <-->|"leases / config"| cs
  guest -->|"HTTP: iPXE + boot images + configs"| art
  art -->|"reverse-proxy /configs"| mi
  dagu -->|"register / deregister"| mi
  dagu -->|"Redfish: boot device, power"| bmc
  bmc -->|"starts and stops"| guest
  dagu -->|"ports to provisioning, then to service"| sw
  sw ==>|"moves the installed VM's ports"| svc0
```

## Prerequisites

On the LXC host:

```
sudo apt install lxc lxc-templates debootstrap nftables qemu-system-x86 qemu-utils ovmf
```

Tools on PATH:

- [netshed](https://github.com/zinrai/netshed)
- [declxc](https://github.com/zinrai/declxc)
- [deb-rootfs](https://github.com/zinrai/deb-rootfs)
- [netboot-guest](https://github.com/zinrai/netboot-guest), the QEMU guest under
  test. Registration with metal-install is separate (`driver/register.py` and
  `deregister.py`, in this repo, stdlib only).
- [execbmc](https://github.com/zinrai/execbmc) v0.4.0 or later, the guests'
  BMCs. It serves Redfish and runs `bmc/guest-power.py` (in this repo) to power
  the guest.
- [tapswitch](https://github.com/zinrai/tapswitch), the switch the guests'
  ports are on.

metal-install, metal-bootstrap, fleet-dhcpd, and dagu are installed into the
containers by Ansible from their pinned releases; they are not needed on the
host.

## Stand up the substrate

```
sudo netshed create -config network.yaml            # prov0, prov1, svc0 and lan0 bridges
sudo declxc create  -f containers.yaml              # 12 stopped containers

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
cd ansible/unbound       && ansible-playbook unbound.yml       && cd -
cd ansible/consul-server && ansible-playbook consul-server.yml && cd -
cd ansible/fleet-dhcpd   && ansible-playbook fleet-dhcpd.yml   && cd -
cd ansible/dhcp-relay    && ansible-playbook dhcp-relay.yml    && cd -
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
scripts its steps run, the Redfish password they read, and your SSH public
key (`~/.ssh/id_ed25519.pub`), which they authorize for root on the nodes,
are content, not dagu's configuration: they are copied into the dagu
container apart from Ansible (which owns the dagu binary, its config, and
its unit). dagu rereads its DAGs on every run, so re-run this to ship a
change, while no run is in flight.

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

## Start the switch and the guests' BMCs

Two guests stand in for two servers, each with its own BMC on the host's prov0
address, as BMCs on a management network each have their own address:

- `guest-0`: MAC `52:54:00:12:34:56`, 4096 MB, machine `qemu_vm`, BMC
  `https://10.0.10.1:8443`. One NIC port, on switch port `guest-0/0`.
- `guest-1`: MAC `52:54:00:12:34:57`, 10240 MB, machine `qemu_vm_6nic`, BMC
  `https://10.0.10.1:8444`. Six NIC ports: two on switch ports `guest-1/0`
  and `guest-1/1`, two on `guest-1/2` and `guest-1/3`, which stay on `lan0`,
  and two with no cable.

Memory and cabling are the machine's, set in its BMC config. Ubuntu's
installer loads its ISO into RAM, so only `guest-1` has enough to install
`ubuntu2404`.

The switch, a tapswitch with the ports of
[`switch/ports.json`](switch/ports.json), holds which network each of its
ports is on, as a switch holds a port's VLAN, and moves a port when asked to
over HTTP at `http://10.0.10.1:8450`. Run it and each execbmc from the
repository root, which the paths in [`bmc/`](bmc/) are relative to, as
transient units so they keep running like a switch and a BMC do:

```
sudo systemd-run --unit tapswitch --working-directory "$PWD" \
  --property RuntimeDirectory=tapswitch \
  tapswitch.py serve --config switch/ports.json
for g in guest-0 guest-1; do
  sudo systemd-run --unit execbmc-$g --working-directory "$PWD" \
    --property RuntimeDirectory=execbmc-$g execbmc -config bmc/$g.json
done
```

Power on starts netboot-guest in its own unit, named after the MAC
(`netboot-guest-525400123456` for `guest-0`), with each port on the network
the switch has it on. The boot device selects what it boots: a PXE boot
installs (`netboot-guest.py install`), any other boot brings the installed
disk up (`netboot-guest.py up`). The disks are
`./guest-0.qcow2` and `./guest-1.qcow2`. A guest's serial console is its
unit's journal:

```
sudo journalctl -fu netboot-guest-525400123456
```

## Provision the guests

The `provision` DAG ([`dags/provision.yaml`](dags/provision.yaml)) provisions
one node per run: it registers the node with metal-install for the OS given,
powers it off, puts its ports on the provisioning network and PXE-boots it,
waits for the install to power it off, deregisters it, puts its ports on the
service network, and boots it from disk. `PORTS` are the switch ports to
move, `PROVISIONING_NETWORK` and `SERVICE_NETWORK` the two networks they
move between. `MACHINE` is the
metal-install machine the node is (`qemu_vm`, `qemu_vm_6nic`), `OS` one of
metal-install's OS names (`debian13`, `almalinux100`, `ubuntu2404`).
`IPV4_ADDR`, `PREFIX_LENGTH`, `GATEWAY` and `DNS` are the node's address on
svc0, as an IPAM would hand it to the workflow: the install writes it into
the node. Runs for different nodes run side by side:

```
sudo lxc-attach -n dagu -- dagu start provision -- \
  MAC=52:54:00:12:34:56 MACHINE=qemu_vm OS=almalinux100 \
  BMC_URL=https://10.0.10.1:8443 \
  PORTS=guest-0/0 PROVISIONING_NETWORK=prov0 SERVICE_NETWORK=svc0 \
  IPV4_ADDR=10.0.20.10 PREFIX_LENGTH=24 GATEWAY=10.0.20.1 DNS=10.0.10.61 &
sudo lxc-attach -n dagu -- dagu start provision -- \
  MAC=52:54:00:12:34:57 MACHINE=qemu_vm_6nic OS=debian13 \
  BMC_URL=https://10.0.10.1:8444 \
  PORTS=guest-1/0,guest-1/1 PROVISIONING_NETWORK=prov1 SERVICE_NETWORK=svc0 \
  IPV4_ADDR=10.0.20.11 PREFIX_LENGTH=24 GATEWAY=10.0.20.1 DNS=10.0.10.61 &
wait
```

The same DAG reinstalls a running node: this replaces Debian on `guest-1`
with Ubuntu.

```
sudo lxc-attach -n dagu -- dagu start provision -- \
  MAC=52:54:00:12:34:57 MACHINE=qemu_vm_6nic OS=ubuntu2404 \
  BMC_URL=https://10.0.10.1:8444 \
  PORTS=guest-1/0,guest-1/1 PROVISIONING_NETWORK=prov1 SERVICE_NETWORK=svc0 \
  IPV4_ADDR=10.0.20.11 PREFIX_LENGTH=24 GATEWAY=10.0.20.1 DNS=10.0.10.61
```

Runs and their step logs are in the web UI at `http://10.0.10.51:8080`. A
run that fails, or that you stop, powers its node off and deregisters it;
its ports stay on the network they were on.
`dagu stop provision` stops every run of the DAG; `--run-id`, from the UI or
the run's output, stops one.

Each step is one `driver/` script run once; dagu only orders, waits and
retries. A step's `run:` line is also the command to run it by hand: on the
host, from the repository root, set the DAG's `env:` values with `driver` for
`/opt/driver`, `bmc/redfish-password` for the password file and your public
key for `/etc/driver/ssh-key.pub`. `deregister.py`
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

```
# which network each switch port is on
curl http://10.0.10.1:8450/ports

# the installed nodes, at their addresses on svc0. guest-1 has its six ports
# as net0 to net5: two bonds of two, the address on bond0, two ports unused
ssh root@10.0.20.10 ip -brief address
ssh root@10.0.20.11 ip -brief address
```

During the install, watch the serial console (`journalctl -fu
netboot-guest-525400123456`): the firmware's HTTP Boot, the iPXE chain, then the
installer, ending in power off. metal-install keeps listing the node
until it is deregistered (`GET /nodes`).

## Tear down

```
sudo systemctl stop 'netboot-guest-*' 'execbmc-guest-*' tapswitch
sudo netboot-guest.py delete --mac 52:54:00:12:34:56 --disk ./guest-0.qcow2
sudo netboot-guest.py delete --mac 52:54:00:12:34:57 --disk ./guest-1.qcow2
sudo declxc destroy -f containers.yaml
sudo netshed delete  -config network.yaml
```

## License

This project is licensed under the [MIT License](LICENSE).
