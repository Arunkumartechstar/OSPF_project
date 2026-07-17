#!/usr/bin/env python3
"""
generate_and_push.py v2
=======================
Fixes config push by writing directly to /etc/frr/frr.conf
and restarting FRR services — the correct way for FRR Docker containers.

Usage:
    python3 generate_and_push.py                  # generate + push + validate
    python3 generate_and_push.py --generate-only  # only generate .cfg files
    python3 generate_and_push.py --validate       # validate only
"""

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
import tempfile, os

try:
    import yaml
except ImportError:
    print("[ERROR] Run: pip3 install pyyaml --break-system-packages")
    sys.exit(1)

try:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined
except ImportError:
    print("[ERROR] Run: pip3 install jinja2 --break-system-packages")
    sys.exit(1)

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR      = Path(__file__).parent
INVENTORY     = BASE_DIR / "inventory" / "ospf_topology.yaml"
TEMPLATE_DIR  = BASE_DIR / "templates"
TEMPLATE_FILE = "frr_ospf.j2"
CONFIG_DIR    = BASE_DIR / "configs"

# ── Docker helpers ────────────────────────────────────────────────────────────
def drun(cid, cmd_list, timeout=20):
    result = subprocess.run(
        ["docker", "exec", cid] + cmd_list,
        capture_output=True, text=True, timeout=timeout
    )
    return result.stdout, result.stderr, result.returncode

def dshell(cid, cmd, timeout=20):
    return drun(cid, ["sh", "-c", cmd], timeout=timeout)

def dvtysh(cid, cmd, timeout=20):
    return drun(cid, ["vtysh", "-c", cmd], timeout=timeout)

# ── Step 1: Load inventory ────────────────────────────────────────────────────
def load_inventory():
    print(f"\n[STEP 1] Loading inventory from {INVENTORY.name} ...")
    if not INVENTORY.exists():
        print(f"[ERROR] File not found: {INVENTORY}")
        sys.exit(1)
    with open(INVENTORY) as f:
        data = yaml.safe_load(f)
    routers = data.get("routers", [])
    print(f"[OK] Loaded {len(routers)} router(s): {[r['name'] for r in routers]}")
    return data

# ── Step 2: Render Jinja2 templates ──────────────────────────────────────────
def render_configs(data):
    print(f"\n[STEP 2] Rendering Jinja2 templates ...")
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    try:
        template = env.get_template(TEMPLATE_FILE)
    except Exception as e:
        print(f"[ERROR] Cannot load template: {e}")
        sys.exit(1)

    rendered = {}
    for router in data["routers"]:
        config = template.render(
            router=router,
            global_config=data.get("global", {}),
            generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        rendered[router["name"]] = {
            "config":       config,
            "container_id": router["container_id"],
            "router_id":    router["router_id"],
        }
        print(f"  {router['name']}: rendered ✓")
    return rendered

# ── Step 3: Save .cfg files ───────────────────────────────────────────────────
def save_configs(rendered):
    print(f"\n[STEP 3] Saving .cfg files ...")
    CONFIG_DIR.mkdir(exist_ok=True)
    for name, data in rendered.items():
        path = CONFIG_DIR / f"{name}.cfg"
        path.write_text(data["config"])
        print(f"  {name}.cfg saved ✓")

# ── Step 4: Push config by writing frr.conf directly ─────────────────────────
def build_frr_conf(router):
    """
    Build /etc/frr/frr.conf content — FRR's native config file format.
    This is more reliable than pushing vtysh commands line by line.
    """
    lo   = router["loopback"]
    lines = [
        "frr version 8.4",
        "frr defaults traditional",
        f"hostname {router['name']}",
        "no ipv6 forwarding",
        "!",
    ]

    # Loopback
    lines += [
        f"interface {lo['interface']}",
        f" ip address {lo['ip']}/{lo['prefix']}",
        "!",
    ]

    # Physical interfaces
    for iface in router["interfaces"]:
        lines += [
            f"interface {iface['name']}",
            f" ip address {iface['ip']}/{iface['prefix']}",
            f" description {iface['description']}",
            "!",
        ]

    # OSPF
    lines += [
        "router ospf",
        f" ospf router-id {router['router_id']}",
    ]
    for net in router["ospf_networks"]:
        lines.append(f" network {net['network']} area {net['area']}")
    lines += ["!", "end"]

    return "\n".join(lines) + "\n"

def push_frr_conf(cid, name, frr_conf_content):
    """Write frr.conf via temp file + docker cp — avoids heredoc shell escaping issues."""
    tmp_path = f"/tmp/frr_{name}.conf"
    with open(tmp_path, "w") as f:
        f.write(frr_conf_content)
    result = subprocess.run(
        ["docker", "cp", tmp_path, f"{cid}:/etc/frr/frr.conf"],
        capture_output=True, text=True
    )
    os.remove(tmp_path)
    if result.returncode != 0:
        print(f"    [ERROR] docker cp failed: {result.stderr}")
        return False
    return True
def get_container_id(gns3_name):
    # GNS3 uses the node name as shown in GUI — check both FFR and FRR variants
    result = subprocess.run(
        ["docker", "ps", "--format", "{{.ID}}\t{{.Names}}"],
        capture_output=True, text=True
    )
    for line in result.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2:
            cid, cname = parts
            # Match either the exact name or the GUI name (FRR vs FFR)
            if f"GNS3.{gns3_name}." in cname or f"GNS3.{gns3_name.replace('FF','FR')}." in cname:
                return cid
    return None
def push_all(rendered, inventory_data):
    print(f"\n[STEP 4] Pushing configs to containers ...")

    # Check containers
    all_running = True
    for name, data in rendered.items():
        cid = data["container_id"]
        out, _, _ = drun(cid, [])
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", cid],
            capture_output=True, text=True
        )
        running = result.stdout.strip() == "true"
        print(f"  {name} ({cid}) : {'✓ running' if running else '✗ NOT running'}")
        if not running:
            all_running = False

    if not all_running:
        print("\n[ERROR] Start all nodes in GNS3 GUI first.")
        sys.exit(1)

    # Find router data from inventory for frr.conf building
    routers_by_name = {r["name"]: r for r in inventory_data["routers"]}

    for name, data in rendered.items():
        live_cid = get_container_id(name)
        cid = live_cid if live_cid else data["container_id"]
        if live_cid:
            print(f"  {name}: resolved live container → {cid}")
        else:
            print(f"  {name}: using YAML container ID → {cid} (live lookup failed)")
        router  = routers_by_name[name] 

        print(f"\n  [{name}] Configuring ...")

        # 1 — Enable all needed daemons
        dshell(cid, "sed -i 's/ospfd=no/ospfd=yes/' /etc/frr/daemons")
        print(f"    ospfd=yes ✓")

        # 2 — Create vtysh.conf (fixes the missing file warning)
        dshell(cid, "echo 'service integrated-vtysh-config' > /etc/frr/vtysh.conf")
        print(f"    vtysh.conf created ✓")

        # 3 — Write frr.conf via docker cp (reliable, no shell escaping)
        frr_conf = build_frr_conf(router)
        ok = push_frr_conf(cid, name, frr_conf)
        print(f"    frr.conf written {'✓' if ok else '✗'}")

        # 3b — Verify the file landed correctly
        cat_out, _, _ = dshell(cid, "cat /etc/frr/frr.conf")
        has_ospf_in_file = "router ospf" in cat_out
        print(f"    frr.conf content verify: {'✓ ospf found' if has_ospf_in_file else '✗ EMPTY OR MISSING'}")

        # 4 — Set correct ownership
        dshell(cid, "chown frr:frr /etc/frr/frr.conf /etc/frr/vtysh.conf 2>/dev/null; true")

        # 5 — Restart daemons pointing explicitly to frr.conf
        # Kill ospfd only (zebra manages interfaces — leave it or restart carefully)
        dshell(cid, "killall ospfd 2>/dev/null; true")
        time.sleep(1)
        # Restart zebra with config (handles interface IPs)
        dshell(cid, "killall zebra 2>/dev/null; true")
        time.sleep(1)
        dshell(cid, "/usr/lib/frr/zebra -d -f /etc/frr/frr.conf -A 127.0.0.1 2>/dev/null; true")
        time.sleep(2)
        # Start ospfd with config
        dshell(cid, "/usr/lib/frr/ospfd -d -f /etc/frr/frr.conf -A 127.0.0.1 2>/dev/null; true")
        time.sleep(2)

        # 6 — Verify ospfd running
        ps, _, _ = dshell(cid, "ps aux | grep ospfd | grep -v grep")
        print(f"    ospfd {'✓ running' if ps.strip() else '✗ NOT running'}")

        # 7 — Verify config loaded
        rc_out, _, _ = dvtysh(cid, "show running-config")
        has_ospf  = "router ospf" in rc_out
        has_iface = "interface eth0" in rc_out
        print(f"    interfaces in config : {'✓' if has_iface else '✗'}")
        print(f"    OSPF in config       : {'✓' if has_ospf else '✗'}")

    print(f"\n[INFO] Waiting 40s for OSPF adjacencies to form ...")
    for i in range(40, 0, -5):
        print(f"  {i}s ...", end="\r", flush=True)
        time.sleep(5)
    print()

# ── Step 5: Validate ──────────────────────────────────────────────────────────
def validate(rendered, inventory_data):
    print("\n[STEP 5] Validating OSPF ...")
    all_loopbacks = [r["router_id"] for r in inventory_data["routers"]]
    all_pass = True

    print(f"\n{'='*62}")
    print("  OSPF Validation Report")
    print(f"{'='*62}")

    for name, data in rendered.items():
        cid = data["container_id"]

        nbr_out, _, _ = dvtysh(cid, "show ip ospf neighbor")
        neighbors = sum(1 for l in nbr_out.splitlines()
                        if "Full/" in l or "2-Way/" in l)

        rt_out, _, _ = dvtysh(cid, "show ip route ospf")
        routes = sum(1 for l in rt_out.splitlines()
                     if l.startswith("O>") or l.startswith("O>*"))

        ping_results = {}
        for lo in all_loopbacks:
            _, _, rc = dshell(cid, f"ping -c 3 -W 2 {lo}", timeout=15)
            ping_results[lo] = rc == 0

        ok = neighbors >= 2 and routes >= 1 and all(ping_results.values())
        if not ok:
            all_pass = False

        print(f"\n  {name}  [{'PASS' if ok else 'FAIL'}]")
        print(f"    OSPF neighbors : {neighbors}  (need ≥ 2)")
        print(f"    Learned routes : {routes}  (need ≥ 1)")
        for ip, success in ping_results.items():
            print(f"    Ping {ip:<15} {'✓' if success else '✗'}")

    print(f"\n{'='*62}")
    if all_pass:
        print("  ✅  ALL CHECKS PASSED — OSPF lab fully operational!")
    else:
        print("  ❌  SOME CHECKS FAILED — rerun --validate in 15s")
    print(f"{'='*62}\n")

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="GNS3 OSPF Config Generator v2")
    parser.add_argument("--generate-only", action="store_true",
                        help="Only render templates and save .cfg files")
    parser.add_argument("--validate",      action="store_true",
                        help="Only validate OSPF state")
    args = parser.parse_args()

    print("\n" + "=" * 62)
    print("  GNS3 OSPF Config Generator v2 — Jinja2 + YAML")
    print("=" * 62)

    data     = load_inventory()
    rendered = render_configs(data)
    save_configs(rendered)

    if args.generate_only:
        print("\n[INFO] --generate-only: Done. Check configs/ folder.")
        return

    if args.validate:
        validate(rendered, data)
        return

    push_all(rendered, data)
    validate(rendered, data)

if __name__ == "__main__":
    main()
