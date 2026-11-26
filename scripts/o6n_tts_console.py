#!/usr/bin/env python3
"""Persistent sentence-pipelined Melo console; ReSpeaker output and cancellation."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import wave

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "src/local_speech/streaming_tts.py").is_file())
sys.path.insert(0, str(ROOT))
from src.local_speech.streaming_tts import AplaySink, MeloSynthesizer, SentencePlayer


def percent(value):
    number = int(value)
    if not 0 <= number <= 100:
        raise ValueError("音量必须为 0–100")
    return number


def set_volume(card, value):
    for control in ("PCM,0", "PCM,1"):
        subprocess.run(["amixer", "-c", card, "sset", control, f"{value}%", "unmute"],
                       check=True, capture_output=True, timeout=3)


class FileSink:
    def __init__(self, path):
        self.path, self.parts = path, []
    def write(self, pcm):
        self.parts.append(pcm)
    def finish(self):
        with self.path.open("xb") as output:
            with wave.open(output, "wb") as file:
                file.setnchannels(2); file.setsampwidth(2); file.setframerate(48000)
                file.writeframes(b"".join(self.parts))
    def abort(self):
        self.parts.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="plughw:C48K2Ch,0")
    parser.add_argument("--card", default="C48K2Ch")
    parser.add_argument("--volume", type=percent)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--no-playback", action="store_true")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须大于0")
    cache = ROOT / ".cache/tts-console"
    cache.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=cache))
    volume = args.volume
    if volume is None:
        volume = 90
        if not args.no_playback:
            state = subprocess.run(["amixer", "-c", args.card, "sget", "PCM,1"],
                                   capture_output=True, text=True, check=True, timeout=3)
            match = re.search(r"\[(\d+)%\]", state.stdout)
            if match: volume = int(match.group(1))
    elif not args.no_playback:
        set_volume(args.card, volume)
    def event(job, kind):
        if kind == "first_pcm":
            label = "首PCM（仅合成模式）" if args.no_playback else "开始播放，首PCM送入播放器"
            print(f"\n{label}：{job.snapshot()['first_pcm_seconds']:.2f}s", flush=True)
        if kind in ("completed", "cancelled", "error"):
            status = job.snapshot()
            print(f"\n播报 {kind}；总耗时 {status['total_seconds']:.2f}s", flush=True)
            with (output / f"{job.request_id}.json").open("x", encoding="utf-8") as file:
                json.dump({"text": job.text, **status}, file, ensure_ascii=False, indent=2)
    def sink(job):
        if args.no_playback: return FileSink(output / f"{job.request_id}.wav")
        return AplaySink(args.device, output / f"{job.request_id}-aplay.log")
    synth = MeloSynthesizer(output / "synthesis", root=ROOT, timeout=args.timeout)
    player = SentencePlayer(synth, sink, on_event=event)
    print(f"证据目录：{output}", flush=True)
    print("启动预合成常用短句，模型只加载一次……", flush=True)
    try:
        if not player.ready.wait(30) or player.warmup_error:
            raise RuntimeError("Melo预热失败，检查本轮melo-worker.log")
        print("已就绪：输入中文播放；新一句立即替换旧一句；取消 或 /stop 打断；/vol 90；+/-；/wait；/quit。", flush=True)
        if args.no_playback: print("仅合成模式，不访问音频设备；不模拟实际播放时间。", flush=True)
        current = None
        while True:
            try: text = input("tts> ").strip()
            except EOFError:
                if current: current.done.wait(120)
                break
            if not text: continue
            if text in ("/quit", "/q", "退出"): break
            if text in ("取消", "/stop"):
                player.cancel(); continue
            if text == "/wait":
                if current and not current.done.wait(120): print("等待超时，请 /stop", flush=True)
                continue
            if text in ("/status", "/help"):
                print(f"音量{volume}%；当前：{current.snapshot() if current else '空闲'}", flush=True); continue
            try:
                if text in ("+", "-") or text.startswith(("/vol ", "/volume ", "/v ", "音量 ")):
                    value = max(0, min(100, volume + (5 if text == "+" else -5))) if text in ("+", "-") else percent(text.split(maxsplit=1)[1])
                    if not args.no_playback: set_volume(args.card, value)
                    volume = value; print(f"音量 {volume}%", flush=True); continue
                if text.startswith("/"): print("未知命令，输入 /help", flush=True); continue
                current = player.submit(text)
            except Exception as error:
                print(f"本次失败：{type(error).__name__}: {error}，可继续输入。", flush=True)
    finally:
        player.close()
        print("已退出；只调整运行时音量，没有写系统配置。", flush=True)
    return 0


if __name__ == "__main__":
    try: raise SystemExit(main())
    except KeyboardInterrupt: pass
