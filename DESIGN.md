# DESIGN

A bare-metal provisioning system reproduced on LXC containers, so the whole
DHCP to unattended-install path can be exercised on one host. It stands up the
three tools that make up the system and drives two QEMU virtual machines
through real installs as the stand-ins for physical servers.

- [metal-install](https://github.com/zinrai/metal-install): renders and serves
  per-node install artifacts (boot.ipxe, preseed, post scripts).
- [metal-bootstrap](https://github.com/zinrai/metal-bootstrap): fetches the
  kernel and initrd the installer needs.
- [fleet-dhcpd](https://github.com/zinrai/fleet-dhcpd): HA DHCP that answers the
  node and tells its firmware where to fetch iPXE over UEFI HTTP Boot, with
  lease and config state in Consul KV.

Two more stand in for what drives a physical server through that system:

- [execbmc](https://github.com/zinrai/execbmc): each VM's BMC. It serves
  Redfish and turns power and boot device requests into commands.
- [dagu](https://github.com/dagucloud/dagu): the workflow engine that
  sequences an install through metal-install and the BMC.

The substrate follows the netshed to declxc to deb-rootfs to Ansible pattern
used by [hashicorp-nomad-sandbox](https://github.com/zinrai/hashicorp-nomad-sandbox)
and [incus-sandbox](https://github.com/zinrai/incus-sandbox). The Consul roles
are taken from hashicorp-nomad-sandbox.

## Networks

Four bridges, created from [`network.yaml`](network.yaml) with netshed:

| Bridge | Subnet | NAT | Role |
|--------|--------|-----|------|
| `prov0` | 10.0.10.0/24 | yes | provisioning: fleet-dhcpd serves DHCP, `guest-0` network-boots here |
| `prov1` | 10.0.11.0/24 | yes | provisioning with no DHCP server: a relay forwards to fleet-dhcpd, `guest-1` network-boots here |
| `svc0`  | 10.0.20.0/24 | no  | service: the installed VM's ports are moved here |
| `lan0`  | 10.0.30.0/24 | no  | a second network `guest-1` is cabled to, for its other bond; nothing else is on it |

The split between provisioning and service is the point of the lab. A node
installs on a provisioning network and is then moved to an isolated service
network, the same separation a datacenter draws between a provisioning segment
and a production segment.

The second provisioning network is there for the one fleet-dhcpd cluster to
serve two: the host routes between `prov0` and `prov1`, so a node on `prov1`
reaches the artifact node, metal-install and the resolvers on `prov0`.

## Nodes

Twelve LXC containers, eleven on `prov0` and one on `prov1`, declared with
static IPs in [`containers.yaml`](containers.yaml):

| Container | IP | Runs |
|-----------|-----|------|
| consul-server-0..2 | 10.0.10.11-.13 | Consul servers (`bootstrap_expect` 3) |
| fleet-dhcpd-0..2   | 10.0.10.21-.23 | Consul client + fleet-dhcpd |
| metal-install      | 10.0.10.31 | `metal-install server` |
| artifact           | 10.0.10.41 | nginx + metal-bootstrap |
| dagu               | 10.0.10.51 | dagu (web UI on :8080) + driver scripts |
| unbound-0..1       | 10.0.10.61-.62 | Unbound, the DNS resolvers DHCP hands out |
| dhcp-relay         | 10.0.11.2 | dnsmasq as a DHCP relay to fleet-dhcpd |

The DHCP ranges are 10.0.10.100-.200 on `prov0` and 10.0.11.100-.200 on
`prov1`. The host holds 10.0.10.1 and 10.0.11.1, routes between the two and
does outbound NAT.

The two QEMU VMs are not containers. Each is driven by
[netboot-guest](https://github.com/zinrai/netboot-guest), which plugs each of
its NIC ports into a bridge through a tap, or leaves it without a cable.
netboot-guest is generic and knows nothing about metal-install or the
switch; registering the node with the install server is a separate step
(`driver/register.py`), and so is moving its ports (`driver/switch.py`).

Each VM's BMC, an execbmc, runs on the host, since powering a VM means
creating taps and running qemu as root. Both listen on the host's prov0
address, one port each (10.0.10.1:8443 and :8444), where the dagu container
reaches them as a provisioning system reaches BMCs on its management network.
The switch the VMs' ports are on, a
[tapswitch](https://github.com/zinrai/tapswitch), runs there too, at
10.0.10.1:8450, since moving a port means moving a tap.

## Flow

With the substrate up and the boot images fetched by metal-bootstrap into the
artifact docroot, a node goes from registration to running on the service
network like this:

```mermaid
sequenceDiagram
  participant W as dagu
  participant B as execbmc
  participant S as tapswitch
  participant G as QEMU VM (netboot-guest)
  participant F as fleet-dhcpd
  participant C as consul KV
  participant A as artifact (nginx)
  participant M as metal-install

  Note over A,M: artifact (nginx) is the HTTP front and reverse-proxies /configs to metal-install
  W->>M: register.py POST /nodes
  M->>M: render per-node artifacts
  W->>B: Redfish PATCH Boot Pxe Once
  W->>B: Redfish Reset ForceOff
  W->>S: switch.py PUT ports to the provisioning network
  W->>B: Redfish Reset On
  B->>S: guest-power.py on: GET each port's network
  B->>G: netboot-guest install, ports where the switch has them
  G->>F: DHCP discover
  F->>C: read DHCP config
  F->>G: DHCP offer + boot_url (snponly.efi)
  G->>A: UEFI HTTP Boot: GET snponly.efi
  G->>A: iPXE: GET autoexec.ipxe
  G->>A: chain to the per-node boot.ipxe (/configs)
  A->>M: reverse-proxy /configs
  M->>A: rendered boot.ipxe
  A->>G: boot.ipxe
  G->>A: kernel, initrd, ISO (/images) and preseed (/configs)
  G->>G: unattended install, post scripts, power off
  W->>B: Redfish GET PowerState until Off
  W->>M: deregister.py DELETE /nodes
  W->>S: switch.py PUT ports to the service network
  W->>B: Redfish PATCH Boot Hdd Continuous
  W->>B: Redfish Reset On
  B->>S: guest-power.py on: GET each port's network
  B->>G: netboot-guest up, ports where the switch has them
```

metal-install does not track completion: deregistering the node after the
install is the driver's job, not the installer's.

## Design decisions

- **A run takes the node's MAC, not a node_id.** The node_id is the
  workflow's own: `driver/nodeid.py` derives it from the MAC, in the form
  `autoexec.ipxe` asks metal-install for (`${mac:hexhyp}`). Whoever starts a
  run writes the MAC as their inventory has it, and nothing but the workflow
  registers a node with metal-install.
- **dagu sequences, the scripts act.** Each DAG step runs one `driver/` script
  once. The scripts own the protocols (metal-install's API, Redfish, TLS,
  auth) and classify the outcome into an exit code: 0 done, 1 a check whose
  condition does not hold yet, 75 a temporary failure (connection, timeout,
  5xx), 76 a permanent one (4xx). The DAG only orders the steps, repeats
  checks on 1, retries on 75, and cleans up on failure. No script loops or
  retries, and replacing dagu means rewriting the YAML only: each step's
  `run:` line is also the command to run that step by hand.
- **Power off, then on.** A node that is already running takes Reset On as a
  no-op and never PXE-boots, so provisioning sends ForceOff first; for a node
  that is off, ForceOff is a no-op. The same sequence then installs a new node
  and reinstalls a running one.
- **Wait for On before waiting for Off.** Right after Reset On a BMC can still
  report Off, and a workflow waiting for Off alone would take that for a
  finished install. The DAG waits for On first, as it would with a real BMC.
- **Each guest runs in its own transient unit.** An execbmc runs as
  `execbmc-guest-0`; a guest started from it with setsid would stay in its
  cgroup and die when execbmc stops. `bmc/guest-power.py` starts netboot-guest
  with `systemd-run` instead, stops it with SIGINT (netboot-guest's Ctrl-C,
  which removes the tap), and reports power from the unit's state.
- **A run takes the node, its OS and its BMC.** The DAG has no default for
  any of them: which OS goes on which server is the caller's decision, as it
  is a provisioning backend's. One run provisions one node, and runs for
  different nodes run side by side.
- **Memory is the machine's.** Each guest's memory is fixed in its BMC config,
  not chosen per run: a workflow cannot resize a physical server either.
  Ubuntu's installer holds its ISO in RAM, so only the larger guest takes
  `ubuntu2404`.
- **A switch moves the node, not its boot device.** Which network a port is
  on is the switch's state, as a port's VLAN is: it outlasts the node's
  power, and the workflow changes it with a request of its own, apart from
  the BMC. tapswitch holds it per port, a port being a guest's tap and a
  network a bridge, and moves the tap when asked. Cabling does not change:
  `bmc/guest-*.json` says which switch port each NIC port is on, or that it
  has no cable, and a guest is powered on with each port where the switch
  has it. The DAG moves a node's ports while it is off, to the provisioning
  network before the install and to the service network after it.
- **A failed run leaves the ports where they are.** A node whose install
  did not finish is not put on the service network; the next run puts its
  ports where it needs them.
- **fleet-dhcpd nodes run a co-located Consul client.** fleet-dhcpd talks to
  Consul at `localhost:8500`, matching the standard Consul agent-per-node model,
  so the DHCP config and lease state live in the KV the servers hold. The config
  is written to KV once (`run_once`) and every instance reads it on start.
- **One fleet-dhcpd cluster for both provisioning networks.** fleet-dhcpd
  leases on a list of subnets and answers a request from the one it came
  from: `prov0`'s arrive on the instances' own interface, `prov1`'s through
  the relay, whose address in `prov1` names the subnet. A network that needs
  provisioning gets a relay and an entry in that list, not a cluster.
- **Single HTTP front on the artifact node.** nginx serves `/images` from disk
  and reverse proxies `/configs` to metal-install, so one base URL
  (`http://10.0.10.41`) resolves both the boot images and the per-node
  artifacts. That is the single `http_base` the templates expect.
- **metal-bootstrap keeps explicit pinned sha256.** The checksums are declared
  in the config, which is the tool's verification contract; the lab does not
  fetch checksums at runtime. If Debian rotates the current netboot image,
  refresh the two sha256 values from the netboot `SHA256SUMS`.
- **Three OSes, one machine.** metal-install's data pairs `qemu_vm` with
  `debian13`, `almalinux100` and `ubuntu2404`; each installer ends in power
  off, which is how the DAG learns the install finished, whatever the OS.
- **The lab resolves through its own DNS.** fleet-dhcpd hands out the two
  Unbound containers, which recurse from the root, not public resolvers. A
  node's lookups then stay on prov0: glibc sends A and AAAA from one socket,
  and on a path that drops one of the two answers every lookup waits out a
  timeout, which turned each file the Debian installer fetches into five
  seconds. Two resolvers keep lookups working when one is down, not always
  fast: clients try the first in order. A stopped Unbound refuses the port and
  the client moves on at once; a resolver whose host is down does not answer,
  and every lookup waits out a five-second timeout first. DHCP cannot change
  the client's order or timeout.
- **The install leaves the node reachable at one address.** A run takes the
  node's address on svc0, as a workflow would take it from an IPAM, and
  registers it with the node. The post scripts name the NIC by its PCI
  address (`udev.sh`), bond it, and put the address on the bond whose role
  is `wan` (`network.sh`, one per OS family, each in what that OS configures
  its network with). The installer itself uses DHCP on the provisioning
  bridge.
- **Two machines, by their ports.** `guest-0` is `qemu_vm`, one port in one
  bond. `guest-1` is `qemu_vm_6nic`, a server's shape: two bonds of two
  ports, the address on one, and two ports unused. A run says which machine
  its node is, as an inventory would. The bonds are active-backup: LACP
  needs each port's speed and duplex, which a virtio NIC does not report.
- **`guest-1` is cabled as a server is.** The two ports of its first bond
  move between `prov1` and `svc0`; the two of its second stay on `lan0`,
  where nothing answers DHCP; the last two have no cable and no link. An
  installer there meets all three kinds of port.
- **The resolvers answer svc0 too.** An installed node is given one of the
  two Unbound containers, so they allow queries from the service network.
  svc0 has no NAT: the node resolves names and reaches the lab, not the
  internet.

## Scope

- Not an HA or production deployment. Single host, two VMs, small container set.
- No VLANs and no LACP. The PCI addresses are QEMU's, consecutive slots on
  one bus; a server's, and its ports' names, are for its own machine
  definition to state.
- Building iPXE is out of scope; the artifact node serves the `snponly.efi`
  of an iPXE release. Secure Boot is off in the VM's firmware, so that unsigned
  binary runs.
- The DHCP relay is dnsmasq in a container. In a datacenter it is a router or
  an L3 switch, and what those write into a relayed request (which address
  as the relay's, option 82) differs per device; none of that is reproduced.
- The workflow asks the BMC for a `Pxe` boot, and the VM's firmware, with its
  PXE off, answers it with UEFI HTTP Boot. execbmc has no `UefiHttp` boot
  target; a server's BMC may need that one to select HTTP Boot.
- The Redfish client does not verify execbmc's certificate (`--insecure`):
  execbmc generates a new one on every start, and managing a certificate is
  unrelated to the workflow under test. The Redfish password is the lab's
  fixed `netboot`, in `bmc/guest-*.json` and `bmc/redfish-password`.
- dagu runs without authentication, as metal-install does; its UI is
  reachable only from the lab bridge. So does tapswitch.
- tapswitch's API is its own. Switches share no API as BMCs share
  Redfish, so `driver/switch.py` is the one script a real switch replaces,
  with whatever that switch speaks.
- An install that stops on an error, such as an installer rejecting its
  config, waits at a prompt and never powers off. The DAG learns of it only
  when `wait_install_finished` reaches its limit, one hour.
- No lock per node: two runs for the same node at once race on its power. The
  caller starts one run per node at a time.
- One Redfish password for every BMC, read from one file. Per-BMC credentials
  are the caller's to add with a real inventory.
