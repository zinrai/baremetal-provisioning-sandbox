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

Two bridges, created from [`network.yaml`](network.yaml) with netshed:

| Bridge | Subnet | NAT | Role |
|--------|--------|-----|------|
| `prov0` | 10.0.10.0/24 | yes | provisioning: fleet-dhcpd serves DHCP, the VM network-boots here |
| `svc0`  | 10.0.20.0/24 | no  | service: the installed VM is moved here |

The two-bridge split is the point of the lab. A node installs on the
provisioning network and is then moved to an isolated service network, the same
separation a datacenter draws between a provisioning segment and a production
segment.

## Nodes

Eleven LXC containers on `prov0`, declared with static IPs in
[`containers.yaml`](containers.yaml):

| Container | IP | Runs |
|-----------|-----|------|
| consul-server-0..2 | 10.0.10.11-.13 | Consul servers (`bootstrap_expect` 3) |
| fleet-dhcpd-0..2   | 10.0.10.21-.23 | Consul client + fleet-dhcpd |
| metal-install      | 10.0.10.31 | `metal-install server` |
| artifact           | 10.0.10.41 | nginx + metal-bootstrap |
| dagu               | 10.0.10.51 | dagu (web UI on :8080) + driver scripts |
| unbound-0..1       | 10.0.10.61-.62 | Unbound, the DNS resolvers DHCP hands out |

DHCP range on `prov0` is 10.0.10.100-.200, offered to the QEMU VM. The host
holds 10.0.10.1 and does outbound NAT.

The two QEMU VMs are not containers. Each is driven by
[netboot-guest](https://github.com/zinrai/netboot-guest), which attaches it to
`prov0` (for the install) or `svc0` (afterward) through a tap. netboot-guest is
generic and knows nothing about metal-install; registering the node with the
install server is a separate step (`driver/register.py`).

Each VM's BMC, an execbmc, runs on the host, since powering a VM means
creating a tap and running qemu as root. Both listen on the host's prov0
address, one port each (10.0.10.1:8443 and :8444), where the dagu container
reaches them as a provisioning system reaches BMCs on its management network.

## Flow

With the substrate up and the boot images fetched by metal-bootstrap into the
artifact docroot, a node goes from registration to running on the service
network like this:

```mermaid
sequenceDiagram
  participant W as dagu
  participant B as execbmc
  participant G as QEMU VM (netboot-guest)
  participant F as fleet-dhcpd
  participant C as consul KV
  participant A as artifact (nginx)
  participant M as metal-install

  Note over A,M: artifact (nginx) is the HTTP front and reverse-proxies /configs to metal-install
  W->>M: register.py POST /nodes
  M->>M: render per-node artifacts
  W->>B: Redfish PATCH Boot Pxe Once
  W->>B: Redfish Reset ForceOff, then On
  B->>G: guest-power.py on: netboot-guest install on prov0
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
  W->>B: Redfish PATCH Boot Hdd Continuous
  W->>B: Redfish Reset On
  B->>G: guest-power.py on: netboot-guest up on svc0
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
- **The boot device picks the bridge.** A PXE boot is an install on prov0;
  any other boot is the installed node coming up on svc0. That keeps the
  network move inside the BMC's boot device semantics, with no lab-only
  request in the provisioning sequence.
- **fleet-dhcpd nodes run a co-located Consul client.** fleet-dhcpd talks to
  Consul at `localhost:8500`, matching the standard Consul agent-per-node model,
  so the DHCP config and lease state live in the KV the servers hold. The config
  is written to KV once (`run_once`) and every instance reads it on start.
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
- **qemu_vm has no NICs or bonds.** A VM has no fixed PCI-to-NIC mapping, so the
  machine profile leaves them empty: the udev and network post scripts render to
  no-ops, and the installer uses DHCP on the provisioning bridge.

## Scope

- Not an HA or production deployment. Single host, two VMs, small container set.
- Post-install network config for the service segment is out of scope: qemu_vm
  renders no bonds, so the installed system carries no static service address.
  The move to `svc0` demonstrates the network change, not a configured service
  identity.
- Building iPXE is out of scope; the artifact node serves the `snponly.efi`
  of an iPXE release. Secure Boot is off in the VM's firmware, so that unsigned
  binary runs.
- The workflow asks the BMC for a `Pxe` boot, and the VM's firmware, with its
  PXE off, answers it with UEFI HTTP Boot. execbmc has no `UefiHttp` boot
  target; a server's BMC may need that one to select HTTP Boot.
- The Redfish client does not verify execbmc's certificate (`--insecure`):
  execbmc generates a new one on every start, and managing a certificate is
  unrelated to the workflow under test. The Redfish password is the lab's
  fixed `netboot`, in `bmc/guest-*.json` and `bmc/redfish-password`.
- dagu runs without authentication, as metal-install does; its UI is
  reachable only from the lab bridge.
- An install that stops on an error, such as an installer rejecting its
  config, waits at a prompt and never powers off. The DAG learns of it only
  when `wait_install_finished` reaches its limit, one hour.
- No lock per node: two runs for the same node at once race on its power. The
  caller starts one run per node at a time.
- One Redfish password for every BMC, read from one file. Per-BMC credentials
  are the caller's to add with a real inventory.
