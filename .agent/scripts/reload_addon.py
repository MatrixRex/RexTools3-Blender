import subprocess
import json
import socket
import urllib.request
import re
import sys

def get_blender_pids():
    pids = []
    try:
        # Run tasklist to get PIDs of blender.exe on Windows
        output = subprocess.check_output(
            'tasklist /FI "IMAGENAME eq blender.exe" /FO CSV /NH',
            shell=True,
            stderr=subprocess.DEVNULL
        ).decode('utf-8', errors='ignore')
        
        for line in output.strip().split('\n'):
            parts = line.split(',')
            if len(parts) >= 2:
                pid_str = parts[1].strip('"')
                if pid_str.isdigit():
                    pids.append(int(pid_str))
    except Exception as e:
        print(f"Error getting Blender PIDs: {e}")
    return pids

def get_listening_ports(pids):
    ports = []
    if not pids:
        return ports
    try:
        # Run netstat to get listening ports of these PIDs
        output = subprocess.check_output('netstat -ano', shell=True).decode('utf-8', errors='ignore')
        # Format: TCP    127.0.0.1:50475        0.0.0.0:0              LISTENING       26420
        pattern = re.compile(r'TCP\s+(?:\[::1\]|127\.0\.0\.1|0\.0\.0\.0):(\d+)\s+.*\s+LISTENING\s+(\d+)')
        for line in output.splitlines():
            match = pattern.search(line)
            if match:
                port = int(match.group(1))
                pid = int(match.group(2))
                if pid in pids and port not in ports:
                    ports.append(port)
    except Exception as e:
        print(f"Error getting ports: {e}")
    return ports

def reload_via_socket_bridge(host="127.0.0.1", port=9876):
    code = """
import importlib, sys, bpy

reloaded = []
targets = [
    a.module for a in bpy.context.preferences.addons
    if "rextools" in a.module.lower()
]
for mod_name in targets:
    mod = sys.modules.get(mod_name)
    if mod is not None:
        mod.unregister()
    for name in [k for k in sys.modules if k == mod_name or k.startswith(mod_name + ".")]:
        del sys.modules[name]
    mod = importlib.import_module(mod_name)
    mod.register()
    reloaded.append(mod_name)

wm = getattr(bpy.context, "window_manager", None)
if wm is not None:
    for win in wm.windows:
        for area in win.screen.areas:
            area.tag_redraw()

result = {"reloaded": reloaded}
""".strip()
    payload = {
        "type": "execute",
        "code": code,
        "strict_json": True,
    }
    try:
        with socket.create_connection((host, port), timeout=5.0) as sock:
            sock.settimeout(5.0)
            sock.sendall((json.dumps(payload) + "\0").encode("utf-8"))
            buf = bytearray()
            while b"\0" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
        raw = bytes(buf.split(b"\0", 1)[0]).decode("utf-8", errors="replace").strip()
        if not raw:
            print(f"Socket bridge ({host}:{port}) returned an empty response.")
            return False
        resp = json.loads(raw)
        if resp.get("status") != "ok":
            print(f"Socket bridge error: {resp.get('message', resp)}")
            return False
        reloaded = resp.get("result", {}).get("reloaded", [])
        if not reloaded:
            print("Socket bridge connected, but no RexTools add-on was enabled.")
            return False
        print(f"Add-on reloaded via Blender MCP ({host}:{port}): {', '.join(reloaded)}")
        return True
    except OSError:
        return False
    except Exception as e:
        print(f"Socket bridge error: {e}")
        return False


def reload_addon():
    if reload_via_socket_bridge():
        return True

    pids = get_blender_pids()
    if not pids:
        print("Blender is not running.")
        return False
        
    ports = get_listening_ports(pids)
    if not ports:
        print("No listening ports found for Blender.")
        return False

    success = False
    for port in ports:
        # 1. Ping to see if it's our Blender Flask server
        try:
            ping_url = f"http://127.0.0.1:{port}/ping"
            with urllib.request.urlopen(ping_url, timeout=1) as response:
                if response.read().decode().strip() == "OK":
                    print(f"Found Blender Flask server on port {port}")
                    
                    # 2. Send reload request
                    import os
                    root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                    addon_name = os.path.basename(root_dir)
                    reload_url = f"http://127.0.0.1:{port}/"
                    data = {
                        "type": "reload",
                        "names": [addon_name, "RexTools3", "RexToolsBlender"],
                        "dirs": [root_dir]
                    }
                    body = json.dumps(data).encode("utf-8")
                    req = urllib.request.Request(reload_url, data=body, method="POST")
                    req.add_header("Content-Type", "application/json")
                    with urllib.request.urlopen(req, timeout=2) as reload_resp:
                        if reload_resp.read().decode().strip() == "OK":
                            print("Add-on reload triggered successfully!")
                            success = True
                            break
        except Exception:
            # Silent fail for other ports (like debugpy, which will fail the HTTP request)
            continue
            
    if not success:
        print("Failed to trigger reload. Make sure Blender is running and connected via the VS Code Blender extension.")
        return False
    return True

if __name__ == '__main__':
    reload_addon()
