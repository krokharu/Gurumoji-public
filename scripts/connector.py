"""Desktop launcher for the installed Gurumoji Web UI (local mode only)."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import webbrowser

from connector_status import register_status_route, show_status

ROOT = Path(__file__).resolve().parents[1]
HOST, PORT = "127.0.0.1", 7860
URL = f"http://{HOST}:{PORT}/"
HEALTH_PATH = "/api/v1/health"
PROBE_ENV = "MOJIOKOSI_CONNECTOR_PROBE"
PROBE_HEADER = "X-Gurumoji-Connector-Probe"
HEALTH = {"ok": True, "service": "gurumoji", "api_version": 1}


def backend_environment(probe: str, python: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(ROOT / "src"),
        "MOJIOKOSI_HOST": HOST,
        "MOJIOKOSI_PORT": str(PORT),
        "MOJIOKOSI_NO_BROWSER": "1",
        "MOJIOKOSI_ALLOW_REMOTE": "0",
        "MOJIOKOSI_ENABLE_REMOTE_LOCAL_PATHS": "0",
        "MOJIOKOSI_ALLOWED_ORIGINS": "",
        "MOJIOKOSI_TRUSTED_HOSTS": "",
        PROBE_ENV: probe,
    })
    env.pop("MOJIOKOSI_ACCESS_TOKEN", None)
    paths = [str(python.parent)]
    if os.name == "nt":
        paths.append(str(ROOT / ".venv" / "Lib" / "site-packages" / "torch" / "lib"))
    env["PATH"] = os.pathsep.join(paths + [env.get("PATH", "")])
    return env


def probe_ready(probe: str) -> bool:
    if not probe:
        return False
    conn = http.client.HTTPConnection(HOST, PORT, timeout=0.25)
    try:
        conn.request("GET", HEALTH_PATH, headers={PROBE_HEADER: probe})
        reply = conn.getresponse()
        return reply.status == 200 and json.loads(reply.read(512)) == HEALTH
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        conn.close()


class Connector:
    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.probe = ""
        self.stopping = False

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self) -> None:
        if self.running():
            return
        python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            raise RuntimeError("先に既存のセットアップを完了してください。")
        try:
            with socket.create_connection((HOST, PORT), timeout=0.25):
                occupied = True
        except ConnectionRefusedError:
            occupied = False
        if occupied:
            raise RuntimeError("ポート7860は使用中です。既存のサーバーを終了してください。")
        self.probe = secrets.token_hex(32)
        self.process = subprocess.Popen(
            [str(python), "-u", str(Path(__file__).resolve()), "--serve"],
            cwd=ROOT, env=backend_environment(self.probe, python), stdin=subprocess.PIPE,
        )
        self.stopping = False

    def ready(self) -> bool:
        return self.running() and not self.stopping and probe_ready(self.probe) and self.running()

    def stop(self) -> None:
        if not self.running() or self.stopping:
            return
        self.stopping = True
        self.probe = ""
        # Closing the private pipe requests shutdown; never kill an unknown process.
        if self.process is not None and self.process.stdin is not None:
            self.process.stdin.close()


def serve() -> int:
    probe = os.environ.pop(PROBE_ENV, "")
    if len(probe) != 64 or os.environ.get("MOJIOKOSI_ALLOW_REMOTE") != "0":
        return 2
    if os.environ.get("MOJIOKOSI_HOST") != HOST or os.environ.get("MOJIOKOSI_PORT") != str(PORT):
        return 2
    from flask import jsonify, request
    from werkzeug.serving import make_server
    from gurumoji import app as core
    from gurumoji.services.transcription_readiness import transcription_readiness

    register_status_route(core.app, probe, core.get_machine_profile, transcription_readiness)

    @core.app.get(HEALTH_PATH)
    def connector_health():
        supplied = request.headers.get(PROBE_HEADER, "")
        if (request.remote_addr != HOST or request.headers.get("Origin")
                or request.headers.get("Sec-Fetch-Site")
                or not secrets.compare_digest(supplied.encode(), probe.encode())):
            return jsonify({"ok": False}), 404
        return jsonify(HEALTH)

    # Bind first: a competing listener must not cause data initialization.
    server = make_server(HOST, PORT, core.app, threaded=True)
    initialized = False
    try:
        core.prepare_output_root("")
        core.initialize_application()
        initialized = True

        def wait_for_parent():
            try:
                sys.stdin.buffer.read(1)
            finally:
                server.shutdown()

        threading.Thread(target=wait_for_parent, daemon=True).start()
        server.serve_forever()
    finally:
        server.server_close()
        if initialized:
            core.application_lifecycle().shutdown()
    return 0


def gui() -> None:
    import tkinter as tk
    from tkinter import messagebox, ttk

    manager = Connector()
    root = tk.Tk()
    root.title("Gurumoji Connector")
    root.minsize(560, 220)
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Gurumoji Connector", font=("TkDefaultFont", 16, "bold")).pack(anchor="w")
    ttk.Label(frame, text="完全ローカルモード | 127.0.0.1:7860").pack(anchor="w", pady=(4, 12))
    status = tk.StringVar(value="停止中")
    ttk.Label(frame, textvariable=status).pack(anchor="w", pady=(0, 12))
    closing = False

    def start():
        try:
            manager.start()
        except (OSError, RuntimeError) as exc:
            messagebox.showerror("起動できません", str(exc), parent=root)
        refresh()

    def stop():
        if not manager.running() or manager.stopping:
            return True
        if not messagebox.askyesno("停止の確認", "処理が完了し、編集内容が保存済みであることを確認してから停止してください。停止しますか？", parent=root):
            return False
        manager.stop()
        refresh()
        return True

    def open_ui():
        if manager.ready():
            webbrowser.open(URL)
        else:
            refresh()

    def close():
        nonlocal closing
        if stop():
            closing = True
            refresh()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    start_button = ttk.Button(buttons, text="起動", command=start)
    stop_button = ttk.Button(buttons, text="停止", command=stop)
    open_button = ttk.Button(buttons, text="グルモジを開く", command=open_ui)
    status_button = ttk.Button(buttons, text="GPU・モデル", command=lambda: show_status(root, manager, HOST, PORT))
    for button in (start_button, stop_button, open_button, status_button):
        button.pack(side="left", padx=(0, 8))
    ttk.Label(frame, text="このアプリは外部Web接続・利用統計の送信を行いません。", wraplength=410).pack(anchor="w", pady=(16, 0))

    def refresh():
        running = manager.running()
        ready = running and manager.ready()
        if running:
            status.set("停止処理中" if manager.stopping else "稼働中" if ready else "起動中・応答待ち")
        elif manager.process is not None and manager.process.returncode:
            status.set(f"終了 (コード {manager.process.returncode})。端末の出力を確認してください。")
        else:
            status.set("停止中")
        start_button.configure(state="disabled" if running or closing else "normal")
        stop_button.configure(state="normal" if running and not manager.stopping else "disabled")
        open_button.configure(state="normal" if ready and not closing else "disabled")
        status_button.configure(state="normal" if ready and not closing else "disabled")
        if closing and not running:
            root.destroy()

    def tick():
        refresh()
        if not closing or manager.running():
            root.after(750, tick)

    root.protocol("WM_DELETE_WINDOW", close)
    tick()
    root.mainloop()


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        raise SystemExit(serve())
    gui()
