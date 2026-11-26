#!/usr/bin/env python3
"""Record the ASR test set through the production microphone path (Stage 2).

Same device and stream settings as src/audio_capture.py in production: the ReSpeaker
XVF3800 (C48K2Ch), 48 kHz, 2 channels, int16, blocksize 512.  The raw two-channel WAV
is kept so CH0/CH1, resampling and endpointing can be compared offline later.

Usage (stop the demo first: the backend holds the microphone exclusively):
    scripts/stop_all.sh
    source scripts/o6n_env.sh
    .venv/bin/python scripts/asr_eval/record_testset.py --set near    # 30 sentences, ~0.5 m
    .venv/bin/python scripts/asr_eval/record_testset.py --set far     # 10 sentences, ~1 m
    scripts/start_all.sh --detach

Per sentence: Enter = start, Enter = stop, then
    Enter/n = keep and go on, p = play back, r = re-record, s = skip, q = quit.
Already recorded sentences are kept; rerunning continues with the missing ones.
Output (not in git): .cache/asr-testset-<date>/<set>/NN.wav + manifest.jsonl
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RATE, CHANNELS, BLOCK = 48000, 2, 512
PLAYBACK_DEVICE = os.environ.get("O6N_TTS_DEVICE", "plughw:C48K2Ch,0")

# kind: object = map/catalog object names, flood = business questions, control = control words,
# number = digits/units, action = registered actions.  "objects" lists the names whose hit
# rate is scored; "controls" the control words.
SENTENCES = {
    "near": [
        ("定位到古贤水利枢纽", "object", ["古贤水利枢纽"], []),
        ("选中薛峰水库", "object", ["薛峰水库"], []),
        ("龙潭水库现在的水位是多少", "object", ["龙潭水库"], []),
        ("看一下东庄水库的库容", "object", ["东庄水库"], []),
        ("小道口水库有没有超过汛限水位", "object", ["小道口水库"], []),
        ("尚书水库和五一水库哪个蓄水更多", "object", ["尚书水库", "五一水库"], []),
        ("打开喜家岭调蓄水库的详细信息", "object", ["喜家岭调蓄水库"], []),
        ("合阳县和澄城县的受灾风险怎么样", "object", ["合阳县", "澄城县"], []),
        ("韩城市经济开发区在淹没范围内吗", "object", ["韩城市经济开发区"], []),
        ("东雷一级泵站现在运行正常吗", "object", ["东雷一级泵站"], []),
        ("新建太合调蓄池还剩多少调蓄容量", "object", ["太合调蓄池"], []),
        ("东雷抽黄灌区今天引了多少水", "object", ["东雷抽黄灌区"], []),
        ("交口抽渭灌区离堡崖一级泵站远吗", "object", ["交口抽渭灌区", "堡崖一级泵站"], []),
        ("打开洪水分析面板", "action", [], []),
        ("显示古贤水库下游的淹没范围", "action", ["古贤水库"], []),
        ("清除分析结果", "action", [], []),
        ("未来二十四小时降雨超过五十毫米会有什么影响", "number", [], []),
        ("把下泄流量调到每秒三千五百立方米", "number", [], []),
        ("古贤水库的汛限水位是六百一十六点二米吗", "number", ["古贤水库"], []),
        ("二零二五年七月最大入库流量是多少", "number", [], []),
        ("现在要不要启动防汛四级应急响应", "flood", [], []),
        ("大荔县有多少群众需要转移", "flood", ["大荔县"], []),
        ("请生成今天的防汛简报", "flood", [], []),
        ("继续", "control", [], ["继续"]),
        ("取消", "control", [], ["取消"]),
        ("撤销", "control", [], ["撤销"]),
        ("不对", "control", [], ["不对"]),
        ("重新选择", "control", [], ["重新选择"]),
        ("不对，我说的是薛峰水库", "control", ["薛峰水库"], ["不对"]),
        ("撤销刚才的操作，回到上一步", "control", [], ["撤销"]),
    ],
    "far": [
        ("定位到古贤水利枢纽", "object", ["古贤水利枢纽"], []),
        ("选中薛峰水库", "object", ["薛峰水库"], []),
        ("龙潭水库现在的水位是多少", "object", ["龙潭水库"], []),
        ("东雷一级泵站现在运行正常吗", "object", ["东雷一级泵站"], []),
        ("打开洪水分析面板", "action", [], []),
        ("未来二十四小时降雨超过五十毫米会有什么影响", "number", [], []),
        ("继续", "control", [], ["继续"]),
        ("取消", "control", [], ["取消"]),
        ("撤销", "control", [], ["撤销"]),
        ("不对，我说的是东庄水库", "control", ["东庄水库"], ["不对"]),
    ],
}
DISTANCE = {"near": 0.5, "far": 1.0}


def find_device(sd):
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] >= CHANNELS and re.search(r"respeaker|C48K2Ch", device["name"], re.I):
            return index, device["name"]
    return None, None


def levels(audio: np.ndarray) -> dict:
    out = {}
    for ch in range(audio.shape[1]):
        x = audio[:, ch].astype(np.float32) / 32768.0
        peak = float(np.max(np.abs(x))) if len(x) else 0.0
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        out[f"ch{ch}"] = {
            "peak_dbfs": round(20 * np.log10(max(peak, 1e-9)), 1),
            "rms_dbfs": round(20 * np.log10(max(rms, 1e-9)), 1),
            "clipped_samples": int(np.sum(np.abs(audio[:, ch].astype(np.int32)) >= 32767)),
        }
    return out


def write_wav(path: Path, audio: np.ndarray):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(CHANNELS)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(audio.astype("<i2").tobytes())


def record(sd, device) -> np.ndarray:
    chunks, peak = [], [0.0]
    lock = threading.Lock()

    def callback(indata, _frames, _time, status):
        with lock:
            chunks.append(indata.copy())
            peak[0] = max(peak[0], float(np.max(np.abs(indata))) / 32768.0)

    stop = threading.Event()

    def meter():
        while not stop.is_set():
            with lock:
                value, peak[0] = peak[0], 0.0
            db = 20 * np.log10(max(value, 1e-9))
            bar = "#" * max(0, min(40, int((db + 60) / 60 * 40)))
            sys.stdout.write(f"\r  ● 录音中 {db:6.1f} dBFS |{bar:<40}|  说完停一秒再按 Enter ")
            sys.stdout.flush()
            time.sleep(0.1)

    with sd.InputStream(device=device, channels=CHANNELS, samplerate=RATE, dtype=np.int16,
                        blocksize=BLOCK, callback=callback):
        thread = threading.Thread(target=meter, daemon=True)
        thread.start()
        input()
        stop.set()
        thread.join()
    print()
    return np.concatenate(chunks) if chunks else np.zeros((0, CHANNELS), np.int16)


def play(audio: np.ndarray):
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        path = Path(handle.name)
    try:
        write_wav(path, audio)
        subprocess.run(["aplay", "-q", "-D", PLAYBACK_DEVICE, str(path)], check=False)
    finally:
        path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set", choices=sorted(SENTENCES), default="near")
    parser.add_argument("--out", default=str(ROOT / f".cache/asr-testset-{dt.date.today():%Y%m%d}"))
    parser.add_argument("--redo", type=int, nargs="*", default=[], help="sentence numbers to record again")
    args = parser.parse_args()

    import sounddevice as sd
    device, name = find_device(sd)
    if device is None:
        sys.exit("找不到 ReSpeaker（C48K2Ch）录音设备。演示服务占用麦克风时请先运行 scripts/stop_all.sh。")
    out = Path(args.out) / args.set
    out.mkdir(parents=True, exist_ok=True)
    manifest = out / "manifest.jsonl"
    done = {}
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                done[item["id"]] = item
    items = SENTENCES[args.set]
    print(f"设备: [{device}] {name}  {RATE} Hz × {CHANNELS} 声道 int16（与生产采集一致）")
    print(f"测试集: {args.set}（约 {DISTANCE[args.set]} 米），共 {len(items)} 句，输出 {out}")
    print("每句：按 Enter 开始，看到“● 录音中”后再说，说完停一秒按 Enter 结束。\n")

    for number, (text, kind, objects, controls) in enumerate(items, 1):
        key = f"{args.set}-{number:02d}"
        if key in done and number not in args.redo:
            continue
        while True:
            print(f"[{number:02d}/{len(items)}]  请读：\n\n        {text}\n")
            start = input("  按 Enter 开始录音（s 跳过，q 退出）: ").strip().lower()
            if start in {"s", "q"}:
                choice = start
                break
            audio = record(sd, device)
            stats = levels(audio)
            seconds = len(audio) / RATE
            ch0 = stats.get("ch0", {})
            print(f"  时长 {seconds:.1f}s  CH0 峰值 {ch0.get('peak_dbfs')} dBFS  CH1 峰值 "
                  f"{stats.get('ch1', {}).get('peak_dbfs')} dBFS  削波 {ch0.get('clipped_samples', 0)}")
            if seconds < 0.8:
                print("  ⚠ 太短，请重录。")
            elif ch0.get("peak_dbfs", -99) < -35:
                print("  ⚠ 声音偏小，可以靠近一点或大声一点再录。")
            choice = input("  Enter/n 保存下一句 · p 回放 · r 重录 · s 跳过 · q 退出: ").strip().lower()
            while choice == "p":
                play(audio)
                choice = input("  Enter/n 保存下一句 · p 回放 · r 重录 · s 跳过 · q 退出: ").strip().lower()
            if choice == "r":
                continue
            if choice in {"", "n"}:
                path = out / f"{number:02d}.wav"
                write_wav(path, audio)
                done[key] = {"id": key, "set": args.set, "index": number, "text": text, "kind": kind,
                             "objects": objects, "controls": controls, "file": path.name,
                             "distance_m": DISTANCE[args.set], "seconds": round(seconds, 2),
                             "rate": RATE, "channels": CHANNELS, "levels": stats,
                             "recorded_at": dt.datetime.now().isoformat(timespec="seconds")}
                manifest.write_text("".join(json.dumps(done[k], ensure_ascii=False) + "\n"
                                            for k in sorted(done)), encoding="utf-8")
                print(f"  ✓ 已保存 {path.name}\n")
            break
        if choice == "q":
            break
    print(f"完成：{len(done)}/{len(items)} 句已录，清单 {manifest}")


if __name__ == "__main__":
    main()
