# GNS3 OSPF Lab — Automated Configuration using Python + Jinja2 + YAML

A Python-based automation tool that generates and pushes OSPF configurations to FRRouting Docker containers running inside a GNS3 lab. No manual CLI typing — define your topology once in YAML and the script handles everything.

---

## What This Does

- Reads network topology from a single YAML inventory file
- Renders FRR-compatible configs using a Jinja2 template
- Pushes `frr.conf` directly into each GNS3 Docker container using `docker cp`
- Restarts FRR daemons with the correct config file
- Validates OSPF neighbors, learned routes, and loopback reachability

---

## Lab Topology

```
        FRR-1
       /     \
   eth0       eth1
     |           |
   FRR-2 --- FRR-3
   eth1       eth0
```

Three FRRouting routers in a triangle. All links are /30 point-to-point. All routers are in OSPF Area 0.

### IP Addressing

| Router | Interface | IP Address     |
|--------|-----------|----------------|
| FFR-1  | lo        | 1.1.1.1/32     |
| FFR-1  | eth0      | 10.1.12.1/30   |
| FFR-1  | eth1      | 10.1.13.1/30   |
| FFR-2  | lo        | 2.2.2.2/32     |
| FFR-2  | eth0      | 10.1.12.2/30   |
| FFR-2  | eth1      | 10.1.23.1/30   |
| FFR-3  | lo        | 3.3.3.3/32     |
| FFR-3  | eth0      | 10.1.23.2/30   |
| FFR-3  | eth1      | 10.1.13.2/30   |

---

## Requirements

### Software
- GNS3 2.2.x with a GNS3 VM (VMware or VirtualBox)
- FRRouting Docker image: `frrouting/frr:v8.4.0`
- Python 3.8+ on the GNS3 VM
- Docker (comes with GNS3 VM)

### Python packages (install on GNS3 VM)
```bash
pip3 install pyyaml jinja2 --break-system-packages
```

---

## Project Structure

```
ospf_project/
├── inventory/
│   └── ospf_topology.yaml       # Topology source of truth — edit this
├── templates/
│   └── frr_ospf.j2              # Jinja2 template for vtysh reference configs
├── configs/
│   ├── FFR-1.cfg                # Auto-generated — do not edit manually
│   ├── FFR-2.cfg
│   └── FFR-3.cfg
└── generate_and_push.py         # Main automation script
```

---

## How to Use

### 1. Set up GNS3 topology

- Open GNS3 and create a new project
- Add three FRRouting Docker containers (use image `frrouting/frr:v8.4.0`)
- Name them `FRR-1`, `FRR-2`, `FRR-3`
- Connect them in a triangle as shown in the topology diagram above
- Start all three nodes

### 2. Clone this repo on the GNS3 VM

SSH into your GNS3 VM first:
```bash
ssh gns3@<your-gns3-vm-ip>
```

Then clone:
```bash
cd /home/gns3/GNS3/
git clone https://github.com/Arunkumartechstar/OSPF_project.git ospf_project
cd ospf_project
```

### 3. Update the inventory file

Open `inventory/ospf_topology.yaml` and update the `container_id` values to match your running containers.

To find your container IDs:
```bash
docker ps --format "table {{.ID}}\t{{.Names}}" | grep GNS3
```

You will see output like:
```
8b3af83282d3   GNS3.FRR-1.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
955340a2ac3c   GNS3.FRR-2.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
0ba4d089509f   GNS3.FRR-3.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
```

Update the YAML accordingly:
```yaml
- name: FFR-1
  container_id: 8b3af83282d3   # <-- replace with your actual ID
```

> Note: Container IDs change every time you stop and start nodes in GNS3. The script tries to resolve them automatically at runtime using the GNS3 node name, so you may not need to update this every time.

### 4. Run the script

```bash
python3 generate_and_push.py
```

This will generate configs, push them to containers, restart FRR daemons, and validate OSPF.

Other modes:
```bash
python3 generate_and_push.py --generate-only   # only render .cfg files, no push
python3 generate_and_push.py --validate        # only run OSPF validation checks
```

---

## What to Expect in Output

A successful run looks like this:

```
[STEP 4] Pushing configs to containers ...
  FFR-1: resolved live container → 8b3af83282d3
  [FFR-1] Configuring ...
    ospfd=yes ✓
    vtysh.conf created ✓
    frr.conf written ✓
    frr.conf content verify: ✓ ospf found
    ospfd ✓ running
    interfaces in config : ✓
    OSPF in config       : ✓

[STEP 5] Validating OSPF ...
  FFR-1  [PASS]
    OSPF neighbors : 2  (need ≥ 2)
    Learned routes : 2  (need ≥ 1)
    Ping 1.1.1.1         ✓
    Ping 2.2.2.2         ✓
    Ping 3.3.3.3         ✓

  ✅  ALL CHECKS PASSED — OSPF lab fully operational!
```

---

## Adapting This for Your Own Topology

All topology changes go in `inventory/ospf_topology.yaml` only. You do not need to touch the script or template.

To change IP addresses — edit the `ip` and `prefix` fields under each router's `interfaces` and `loopback` sections, and update the `ospf_networks` list to match.

To add a fourth router — copy one of the router blocks in the YAML, give it a new name and container ID, add its interfaces and OSPF networks, then add the corresponding links in GNS3.

To change OSPF area — update the `area` field in `ospf_networks`. All routers must share at least one common area to form adjacencies.

---

## Troubleshooting

**Container ID not found / container not running**
Start the nodes in GNS3 GUI first, then re-run the script.

**frr.conf content verify shows EMPTY OR MISSING**
The docker cp failed. Check that the container is running and that `/etc/frr/` exists inside it:
```bash
docker exec <container_id> ls /etc/frr/
```

**ospfd NOT running after restart**
Run the daemon manually to see the error:
```bash
docker exec <container_id> /usr/lib/frr/ospfd -d -f /etc/frr/frr.conf -A 127.0.0.1
```

**OSPF neighbors = 0 after config loads**
Verify interfaces have IPs:
```bash
docker exec <container_id> vtysh -c "show interface brief"
```
If IPs are missing, restart zebra:
```bash
docker exec <container_id> killall zebra
docker exec <container_id> /usr/lib/frr/zebra -d -f /etc/frr/frr.conf -A 127.0.0.1
```
Then wait 15-20 seconds and recheck neighbors:
```bash
docker exec <container_id> vtysh -c "show ip ospf neighbor"
```

---

## Key Lessons from Building This

- Telnet console to FRR containers in GNS3 returns nothing — always use `docker exec`
- Writing files via heredoc through subprocess is unreliable — use `docker cp` from a temp file
- FRR daemons must be started with `-f /etc/frr/frr.conf` explicitly — otherwise they start with defaults and ignore your config
- Zebra must be running before ospfd, as zebra manages the interface IPs that ospfd needs
- Container IDs change on every GNS3 node restart — use `docker ps` to resolve them dynamically

---

## Author

Arunkumar — Network Engineer, NEC Technologies India / TechStar Consulting Inc
