"""Local-only Connector hardware and model inventory; no provider calls."""
from __future__ import annotations

import http.client
import json
import math
import queue
import secrets
import threading

STATUS_PATH = "/api/v1/connector/status"
PROBE_HEADER = "X-Gurumoji-Connector-Probe"
MODEL_NAMES = ("tiny", "base", "small", "medium", "large-v1", "large-v2", "large-v3", "turbo")
MAX_RESPONSE = 32768


def mapping(value):
    return value if isinstance(value, dict) else {}


def short_text(value):
    return "".join(c for c in value[:160] if c.isprintable()) if isinstance(value, str) else ""


def number(value):
    if type(value) in (int, float) and 0 <= value <= 1000000 and math.isfinite(value):
        return value
    return None


def environment_state(value):
    blockers = mapping(value).get("blockers")
    if not isinstance(blockers, list):
        return "unknown"
    return "missing" if blockers else "configured"


def build_status(machine, readiness):
    machine, readiness = mapping(machine), mapping(readiness)
    cpu, gpu = mapping(machine.get("cpu")), mapping(machine.get("gpu"))
    recommended = mapping(machine.get("recommended"))
    whisper = mapping(readiness.get("whisperx"))
    cache = mapping(whisper.get("models"))
    models = {}
    for device in ("cpu", "cuda"):
        entries = mapping(cache.get(device))
        models[device] = {}
        for model in MODEL_NAMES:
            state = mapping(entries.get(model)).get("status")
            models[device][model] = state if state in ("cached", "missing", "unknown") else "unknown"
    return {
        "ok": True, "service": "gurumoji", "api_version": 1,
        "cpu": {"name": short_text(cpu.get("name")), "threads": number(cpu.get("logical_threads"))},
        "memory_gib": number(machine.get("memory_gib")),
        "gpu": {"name": short_text(gpu.get("name")), "vram_gib": number(gpu.get("vram_gib")),
                "cuda": gpu.get("cuda_available") if type(gpu.get("cuda_available")) is bool else None,
                "cuda_version": short_text(gpu.get("cuda_version"))},
        "recommended": {key: short_text(recommended.get(key)) for key in ("model_name", "device", "diarization_device")},
        "model_cache": models,
        "environments": {"whisperx": environment_state(whisper),
                         "haas_ja": environment_state(readiness.get("haas_ja")),
                         "qwen3_nemotron": environment_state(readiness.get("qwen3_nemotron")),
                         "reuse": environment_state(mapping(readiness.get("audio_preprocess")).get("reuse"))},
    }


def authorized_probe(probe, req):
    return bool(probe) and req.remote_addr == "127.0.0.1" and not any(
        req.headers.get(name) for name in ("Origin", "Referer", "Sec-Fetch-Site")
    ) and secrets.compare_digest(req.headers.get(PROBE_HEADER, "").encode(), probe.encode())


def register_status_route(app, probe, machine_profile, readiness):
    from flask import jsonify, request

    @app.get(STATUS_PATH)
    def connector_status():
        if not authorized_probe(probe, request):
            return jsonify({"ok": False}), 404
        try:
            return jsonify(build_status(machine_profile(), readiness()))
        except Exception:
            # Do not return exception messages, filesystem paths, or configuration.
            return jsonify({"ok": False}), 503


def fetch_status(host, port, probe):
    if host != "127.0.0.1" or not probe:
        raise ValueError("Local Connector session required")
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        conn.request("GET", STATUS_PATH, headers={PROBE_HEADER: probe})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Status unavailable")
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("Status response too large")
        data = mapping(json.loads(raw))
        if data.get("ok") is not True or data.get("service") != "gurumoji" or data.get("api_version") != 1:
            raise ValueError("Invalid status response")
        return data
    finally:
        conn.close()


def format_status(data):
    cpu, gpu = mapping(data.get("cpu")), mapping(data.get("gpu"))
    rec = mapping(data.get("recommended"))
    def shown(value):
        return str(value) if value is not None and value != "" else "未確認"
    cuda = gpu.get("cuda")
    lines = [
        "ハードウェア",
        f"CPU: {shown(cpu.get('name'))} / {shown(cpu.get('threads'))} threads",
        f"RAM: {shown(data.get('memory_gib'))} GiB",
        "CUDA: " + ("利用可能" if cuda is True else "利用不可" if cuda is False else "未確認"),
        f"GPU: {shown(gpu.get('name'))} / VRAM {shown(gpu.get('vram_gib'))} GiB",
        f"CUDA version: {shown(gpu.get('cuda_version'))}",
        "", "推奨設定（自動適用しません）",
        f"モデル: {shown(rec.get('model_name'))} / 文字起こし: {shown(rec.get('device'))} / 話者分離: {shown(rec.get('diarization_device'))}",
        "", "Whisper モデルキャッシュ（読込み・権限は未検証）",
    ]
    labels = {"cached": "候補あり", "missing": "未取得", "unknown": "未確認"}
    cache = mapping(data.get("model_cache"))
    for model in MODEL_NAMES:
        states = [labels.get(mapping(cache.get(d)).get(model), "未確認") for d in ("cpu", "cuda")]
        lines.append(f"{model}: CPU {states[0]} / CUDA {states[1]}")
    lines.extend(["", "追加実行環境（モデル取得・動作保証ではありません）"])
    env = mapping(data.get("environments"))
    labels = {"configured": "環境あり", "missing": "未準備", "unknown": "未確認"}
    for key, label in (("whisperx", "WhisperX"), ("haas_ja", "Haas-ja"), ("qwen3_nemotron", "Qwen3 / Nemotron"), ("reuse", "RE-USE")):
        lines.append(f"{label}: {labels.get(env.get(key), '未確認')}")
    lines.extend(["", "モデル・追加環境の準備は既存の利用開始ガイドを参照してください。", "この画面は診断のみです。ダウンロード・削除・設定変更は行いません。"])
    return "\n".join(lines)


def show_status(parent, manager, host, port):
    import tkinter as tk
    from tkinter import ttk

    if not manager.running() or manager.stopping or not manager.probe:
        return
    session = manager.probe
    window = tk.Toplevel(parent)
    window.title("GPU・モデル管理")
    window.geometry("650x540")
    window.minsize(440, 300)
    window.transient(parent)
    window.grab_set()
    frame = ttk.Frame(window, padding=12)
    frame.pack(fill="both", expand=True)
    label = tk.StringVar(value="診断中…")
    ttk.Label(frame, textvariable=label).pack(anchor="w")
    content = ttk.Frame(frame)
    content.pack(fill="both", expand=True, pady=8)
    body = tk.Text(content, wrap="word", state="disabled")
    scroll = ttk.Scrollbar(content, orient="vertical", command=body.yview)
    body.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    body.pack(side="left", fill="both", expand=True)
    actions = ttk.Frame(frame)
    actions.pack(fill="x")
    results = queue.Queue(maxsize=1)
    after_id = None

    def replace(text):
        body.configure(state="normal")
        body.delete("1.0", "end")
        body.insert("1.0", text)
        body.configure(state="disabled")

    def worker():
        try:
            results.put((True, format_status(fetch_status(host, port, session))))
        except (OSError, ValueError, TypeError, http.client.HTTPException):
            results.put((False, "診断情報を取得できませんでした。サーバーの状態を確認してください。"))

    def poll():
        nonlocal after_id
        after_id = None
        if not manager.running() or manager.stopping or manager.probe != session:
            label.set("接続が終了しました")
            replace("")
            return
        try:
            ok, text = results.get_nowait()
        except queue.Empty:
            after_id = window.after(100, poll)
            return
        label.set("診断結果" if ok else "診断失敗")
        replace(text)
        refresh.configure(state="normal")

    def load():
        nonlocal after_id
        refresh.configure(state="disabled")
        label.set("診断中…")
        replace("")
        threading.Thread(target=worker, daemon=True).start()
        after_id = window.after(100, poll)

    def close():
        if after_id is not None:
            window.after_cancel(after_id)
        window.destroy()

    refresh = ttk.Button(actions, text="再確認", command=load)
    refresh.pack(side="left")
    ttk.Button(actions, text="閉じる", command=close).pack(side="right")
    window.protocol("WM_DELETE_WINDOW", close)
    load()
