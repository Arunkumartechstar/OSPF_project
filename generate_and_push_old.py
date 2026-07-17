#!/usr/bin/env python3
"""
generate_and_push.py
====================
Step 1 — Reads inventory/ospf_topology.yaml
Step 2 — Renders templates/frr_ospf.j2 for each router
Step 3 — Saves generated config to configs/<router>.cfg
Step 4 — Pushes config to live containers via docker exec

Usage:
    python3 generate_and_push.py                  # generate + push + validate
    python3 generate_and_push.py --generate-only  # only generate .cfg files
    python3 generate_and_push.py --push-only      # push existing .cfg files
    python3 generate_and_push.py --validate       # validate OSPF after push
"""

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import yaml
except ImportError:
    print("[ERROR] PyYAML not installed. Run: pip3 install pyyaml --break-system-packages")
    sys.exit(1)

try:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined
except ImportError:
    print("[ERROR] Jinja2 not installed. Run: pip3 install jinja2 --break-system-packages")
    sys.exit(1)

# ── Paths ─────────────────────────────────────────────────────────────────────
BASE_DIR      = Path(__file__).parent
INVENTORY     = BASE_DIR / "inventory" / "ospf_topology.yaml"
TEMPLATE_DIR  = BASE_DIR / "templates"
TEMPLATE_FILE = "frr_ospf.j2"
CONFIG_DIR    = BASE_DIR / "configs"

# ── Docker helpers ────────────────────────────────────────────────────────────
def dshell(cid, cmd, timeout=20):
    result = subprocess.run(
        ["docker", "exec", cid, "sh", "-c", cmd],
        capture_output=True, text=True, timeout=timeout
    )
    return result.stdout, result.stderr, result.returncode

def dvtysh(cid, cmd, timeout=20):
    result = subprocess.run(
        ["docker", "exec", cid, "vtysh", "-c", cmd],
        capture_output=True, text=True, timeout=timeout
    )
    return result.stdout, result.stderr, result.returncode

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

# ── Step 2: Render templates ──────────────────────────────────────────────────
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
        print(f"[ERROR] Cannot load template {TEMPLATE_FILE}: {e}")
        sys.exit(1)

    rendered = {}
    for router in data["routers"]:
        config = template.render(
            router=router,
            global_config=data.get("global", {}),
            generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        rendered[router["name"]] = {
            "config": config,
            "container_id": router["container_id"],
        }
        print(f"  {router['name']}: template rendered ✓")
    return rendered

# ── Step 3: Save .cfg files ───────────────────────────────────────────────────
def save_configs(rendered):
    print(f"\n[STEP 3] Saving config files to configs/ ...")
    CONFIG_DIR.mkdir(exist_ok=True)
    for name, data in rendered.items():
        cfg_path = CONFIG_DIR / f"{name}.cfg"
        with open(cfg_path, "w") as f:
            f.write(data["config"])
        print(f"  {cfg_path.name} saved ✓")

# ── Step 4: Push configs ──────────────────────────────────────────────────────
def enable_ospfd(cid, name):
    ps_out, _, _ = dshell(cid, "ps aux | grep ospfd | grep -v grep")
    if ps_out.strip():
        print(f"  {name}: ospfd already running ✓")
        return
    print(f"  {name}: starting ospfd ...")
    dshell(cid, "sed -i 's/ospfd=no/ospfd=yes/' /etc/frr/daemons")
    dshell(cid, "killall ospfd 2>/dev/null; true")
    time.sleep(0.5)
    dshell(cid, "/usr/lib/frr/ospfd -d -A 127.0.0.1")
    time.sleep(1)
    print(f"  {name}: ospfd started ✓")

def push_config(name, cid, config_text):
    print(f"  {name}: pushing config ...")
    lines = [l.strip() for l in config_text.splitlines()
             if l.strip() and not l.strip().startswith("!")
             and not l.strip().startswith("{")]
    for line in lines:
        dvtysh(cid, line, timeout=5)
    print(f"  {name}: config pushed ✓")

def push_all(rendered):
    print(f"\n[STEP 4] Pushing configs to containers ...")

    # Check all containers
    all_running = True
    for name, data in rendered.items():
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", data["container_id"]],
            capture_output=True, text=True
        )
        running = result.stdout.strip() == "true"
        print(f"  {name} ({data['container_id']}) : {'✓ running' if running else '✗ NOT running'}")
        if not running:
            all_running = False

    if not all_running:
        print("\n[ERROR] Some containers not running. Start nodes in GNS3 GUI first.")
        sys.exit(1)

    print("\n  Enabling ospfd on all routers ...")
    for name, data in rendered.items():
        enable_ospfd(data["container_id"], name)

    print("\n  Pushing OSPF configs ...")
    for name, data in rendered.items():
        push_config(name, data["container_id"], data["config"])

    print(f"\n[INFO] Waiting 35s for OSPF adjacencies to form ...")
    for i in range(35, 0, -5):
        print(f"  {i}s ...", end="\r", flush=True)
        time.sleep(5)
    print()

# ── Step 5: Validate ──────────────────────────────────────────────────────────
def validate(rendered):
    print("\n[STEP 5] Validating OSPF ...")
    all_pass = True

    with open(INVENTORY) as f:
        inv = yaml.safe_load(f)
    all_loopbacks = [r["router_id"] for r in inv["routers"]]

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
        print("  ❌  SOME CHECKS FAILED")
    print(f"{'='*62}\n")

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="GNS3 OSPF Config Generator & Pusher")
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--push-only", action="store_true")
    parser.add_argument("--validate", action="store_true")
    args = parser.parse_args()

    print("\n" + "=" * 62)
    print("  GNS3 OSPF Config Generator — Jinja2 + YAML")
    print("=" * 62)

    data = load_inventory()
    rendered = render_configs(data)
    save_configs(rendered)

    if args.generate_only:
        print("\n[INFO] --generate-only: config files saved. Done.")
        return

    push_all(rendered)

    if args.validate or not (args.generate_only or args.push_only):
        validate(rendered)

if __name__ == "__main__":
    main()