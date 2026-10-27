"""
Parishad — 1-Click Zero-Friction Demo Launcher
Run: python launch_demo.py
"""
import sys
import time
import socket
import webbrowser
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(('127.0.0.1', port)) == 0

def check_health(port: int = 3000) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as res:
            return res.status == 200
    except Exception:
        return False

def main():
    print("=" * 65)
    print("  PARISHAD — AUTONOMOUS COMPANY BRAIN & DECISION LEDGER")
    print("  Live System Demonstration Launcher")
    print("=" * 65)

    target_port = 3000
    if is_port_in_use(3000):
        print("[+] Detected active Parishad server on http://localhost:3000")
        target_port = 3000
    elif is_port_in_use(8000):
        print("[+] Detected active Parishad server on http://localhost:8000")
        target_port = 8000
    else:
        print("[*] Starting Parishad server on port 3000...")
        subprocess.Popen(
            [sys.executable, str(BASE_DIR / "run.py"), "3000"],
            cwd=str(BASE_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        print("[*] Waiting for server initialization...")
        for _ in range(15):
            time.sleep(1)
            if check_health(3000):
                print("[+] Server started successfully on port 3000!")
                target_port = 3000
                break
        else:
            print("[!] Note: Server is starting up. Launching browser...")

    demo_url = f"http://localhost:{target_port}"
    print(f"[+] Opening {demo_url} in your default browser...")
    webbrowser.open(demo_url)

    print("-" * 65)
    print("  LIVE DEMO CHEATSHEET & WORKFLOW:")
    print("  1. Review Changes (Tab 1) -> Test drift (e.g. 48V Battery drift)")
    print("  2. Approvals (Tab 2)      -> Inspect side-by-side diff & sign off")
    print("  3. Knowledge Base (Tab 3) -> Query verified memory or drag spec sheet")
    print("  4. Decision History (Tab 4) -> View SHA-256 cryptographic chain")
    print("  5. System Health (Tab 5)  -> Run 12-point automated verification")
    print("  - Hotkey 'D': Toggle automated guided interactive walkthrough")
    print("  - Sun/Moon icon in header: Switch Light / Dark mode")
    print("=" * 65)
    print("Press Ctrl+C to close this launcher console.")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nExiting.")
