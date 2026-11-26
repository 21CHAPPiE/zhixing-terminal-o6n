#!/usr/bin/env python3
"""Offline ASR comparison on the recorded test set (Stage 2).

Every system sees the same recordings.  Streaming systems are fed in 100 ms chunks
(as in production) and their endpoint decides when the utterance is final; the
"final latency" is measured from the end of speech (energy VAD on the recording)
to the moment the final text exists:

    latency = (endpoint position - speech end) + decode wall time still pending then
              [+ second-pass offline decode wall time]

Front ends (--frontends):
    prod   CH0, production resampler (src/audio_ws_stream.resample_to_int16 on 320 ms blocks)
    ch1    CH1, production resampler
    soxr   CH0, one continuous soxr HQ resampler (no block edges)

Systems (--systems):
    ctc            production streaming Zipformer CTC (rules 2.0 / 0.8 / 120)
    ctc-ep05       same, rule2 trailing silence 0.5 s
    rnnt           streaming Zipformer transducer, greedy
    rnnt-hw        transducer + modified_beam_search + hotwords (auto list)
    2p-sensevoice  ctc partials, SenseVoice-Small int8 on the endpointed utterance
    2p-paraformer  ctc partials, Paraformer-zh int8 second pass
    2p-zipctc      ctc partials, offline Zipformer CTC int8 second pass
    2p-*-ep05      the same with the 0.5 s endpoint

Run with the streaming-asr venv (sherpa-onnx, soxr, scipy):
    .tools/streaming-asr/venv/bin/python scripts/asr_eval/evaluate.py \
        --testset .cache/asr-testset-20261125 --out .cache/asr-eval-<ts>
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import statistics
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
PROD_MODELS = ROOT / ".tools/streaming-asr/models"
EVAL_MODELS = ROOT / ".tools/asr-eval-models"
CTC_DIR = PROD_MODELS / "sherpa-onnx-streaming-zipformer-ctc-zh-int8-2025-06-30"
RNNT_DIR = EVAL_MODELS / "sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30"
OFFLINE = {
    "sensevoice": EVAL_MODELS / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09",
    "paraformer": EVAL_MODELS / "sherpa-onnx-paraformer-zh-int8-2025-10-07",
    "zipctc": EVAL_MODELS / "sherpa-onnx-zipformer-ctc-zh-int8-2025-07-03",
}
CHUNK_S = 0.1
HOTWORDS_SCORE = 2.0
CONTROL_WORDS = ["继续", "取消", "撤销", "不对", "重新选择", "确认", "撤回", "重新来"]
ACTION_PHRASES = ["洪水分析面板", "淹没范围", "分析结果", "汛限水位", "下泄流量", "入库流量", "应急响应", "防汛简报"]
PUNCT = re.compile(r"[\s，。,.！!？?、；;：:“”\"'（）()《》<>\-—…·]")


# ---------------------------------------------------------------- hotwords
def catalog_names() -> list[str]:
    """Object names from the map data and the reservoir catalog (the action targets)."""
    names = set()
    position = (ROOT / "apps/guxian_vue/src/common/js/position.js").read_text(encoding="utf-8")
    for match in re.finditer(r"""['"]?name['"]?\s*:\s*['"]([^'"]{2,20})['"]""", position):
        names.add(match.group(1))
    catalog = (ROOT / "apps/guxian_vue/src/services/reservoirCatalog.js").read_text(encoding="utf-8")
    for match in re.finditer(r"name: '([^']+)'", catalog):
        names.add(match.group(1))
    for match in re.finditer(r"aliases: \[([^\]]*)\]", catalog):
        names.update(re.findall(r"'([^']+)'", match.group(1)))
    keep = {n for n in names if re.fullmatch(r"[一-鿿]{2,16}", n)}
    generic = {"视频监控", "坝体位移", "水库信息", "农田", "居民区", "工业区"}
    return sorted(keep - generic)


def write_hotwords(path: Path, token_list: list[str]) -> list[str]:
    """Hotwords as plain text + a bpe.vocab built from tokens.txt.

    The streaming transducer is a SentencePiece model with byte fallback, and 25 domain
    characters (贤 薛 潭 汛 ...) exist only as UTF-8 byte pieces.  "cjkchar" mode cannot
    express those, so sherpa-onnx encodes the hotwords itself in "bpe" mode; byte pieces
    get a low score so that in-vocabulary characters are always preferred."""
    words = list(dict.fromkeys(catalog_names() + CONTROL_WORDS + ACTION_PHRASES))
    path.write_text("\n".join(words) + "\n", encoding="utf-8")
    with (path.parent / "bpe.vocab").open("w", encoding="utf-8") as handle:
        for token in token_list:
            score = -1000.0 if token in ("<blk>", "<sos/eos>", "<unk>") else (-100.0 if token.startswith("<0x") else 0.0)
            handle.write(f"{token}\t{score}\n")
    return words


def make_corrector():
    """Option c: replace a span whose pinyin equals a catalog name (>= 3 chars) with that name."""
    from src.assistant_runtime import target_names as tn
    names = sorted({n for n in catalog_names() + ACTION_PHRASES if len(n) >= 3}, key=len, reverse=True)
    keyed = [(n, tn._pinyin(n, loose=True)) for n in names]

    def correct(text: str) -> str:
        text = normalize(text)
        for name, key in keyed:
            if name in text:
                continue
            size = len(name)
            for start in range(0, len(text) - size + 1):
                window = text[start:start + size]
                if tn._pinyin(window, loose=True) == key:
                    text = text[:start] + name + text[start + size:]
                    break
        return text
    return correct


# ---------------------------------------------------------------- audio
def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        rate, channels = handle.getframerate(), handle.getnchannels()
        data = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
    return data.reshape(-1, channels), rate


def frontend(audio: np.ndarray, rate: int, kind: str) -> np.ndarray:
    channel = 1 if kind == "ch1" else 0
    x = audio[:, min(channel, audio.shape[1] - 1)]
    if rate == 16000:
        return x.astype(np.float32) / 32768.0
    if kind == "soxr":
        import soxr
        return soxr.resample(x.astype(np.float32) / 32768.0, rate, 16000, quality="HQ").astype(np.float32)
    from src.audio_ws_stream import AudioWSStream, resample_to_int16
    block = int(rate * AudioWSStream.RESAMPLE_INPUT_CHUNK_MS / 1000)
    out = [resample_to_int16(x[i:i + block], rate, 16000) for i in range(0, len(x), block)]
    return np.concatenate(out).astype(np.float32) / 32768.0


def pad_room_tone(x: np.ndarray, seconds: float = 3.0, rate: int = 16000) -> np.ndarray:
    """Append the recording's own quietest 300 ms, tiled, so endpointing can fire as it would on
    a continuing live stream (the recordings stop ~1 s after speech)."""
    win = int(0.3 * rate)
    if len(x) < win * 2:
        return np.concatenate([x, np.zeros(int(seconds * rate), np.float32)])
    energies = [float(np.mean(x[i:i + win] ** 2)) for i in range(0, len(x) - win, win // 2)]
    start = int(np.argmin(energies)) * (win // 2)
    tone = x[start:start + win]
    reps = int(np.ceil(seconds * rate / win))
    return np.concatenate([x, np.tile(tone, reps)[: int(seconds * rate)]])


def speech_bounds(x: np.ndarray, rate: int = 16000) -> tuple[float, float]:
    frame = int(0.03 * rate)
    n = len(x) // frame
    if n == 0:
        return 0.0, len(x) / rate
    rms = np.sqrt(np.mean(x[: n * frame].reshape(n, frame) ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    floor = np.percentile(db, 15)
    voiced = np.where(db > max(floor + 12, -55))[0]
    if len(voiced) == 0:
        return 0.0, len(x) / rate
    return voiced[0] * frame / rate, (voiced[-1] + 1) * frame / rate


# ---------------------------------------------------------------- recognizers
def online(kind: str, rule2: float, hotwords: Path | None = None):
    import sherpa_onnx as so
    rules = dict(enable_endpoint_detection=True, rule1_min_trailing_silence=2.0,
                 rule2_min_trailing_silence=rule2, rule3_min_utterance_length=120)
    if kind == "ctc":
        return so.OnlineRecognizer.from_zipformer2_ctc(
            tokens=str(CTC_DIR / "tokens.txt"), model=str(CTC_DIR / "model.int8.onnx"),
            num_threads=2, provider="cpu", **rules)
    extra = {}
    if hotwords is not None:
        extra = dict(decoding_method="modified_beam_search", max_active_paths=4,
                     hotwords_file=str(hotwords), hotwords_score=HOTWORDS_SCORE,
                     modeling_unit="bpe", bpe_vocab=str(hotwords.parent / "bpe.vocab"))
    return so.OnlineRecognizer.from_transducer(
        tokens=str(RNNT_DIR / "tokens.txt"), encoder=str(RNNT_DIR / "encoder.int8.onnx"),
        decoder=str(RNNT_DIR / "decoder.onnx"), joiner=str(RNNT_DIR / "joiner.int8.onnx"),
        num_threads=2, provider="cpu", **rules, **extra)


def offline(kind: str):
    import sherpa_onnx as so
    root = OFFLINE[kind]
    if kind == "sensevoice":
        return so.OfflineRecognizer.from_sense_voice(model=str(root / "model.int8.onnx"),
                                                     tokens=str(root / "tokens.txt"), num_threads=4,
                                                     use_itn=False, language="zh")
    if kind == "paraformer":
        return so.OfflineRecognizer.from_paraformer(paraformer=str(root / "model.int8.onnx"),
                                                    tokens=str(root / "tokens.txt"), num_threads=4)
    return so.OfflineRecognizer.from_zipformer_ctc(model=str(root / "model.int8.onnx"),
                                                   tokens=str(root / "tokens.txt"), num_threads=4)


def run_streaming(recognizer, x: np.ndarray):
    """Feed 100 ms chunks; return final text, endpoint position (s) and decode cost."""
    stream = recognizer.create_stream()
    step = int(CHUNK_S * 16000)
    endpoint_at, cpu, wall_after_endpoint = None, 0.0, 0.0
    for start in range(0, len(x), step):
        t0, c0 = time.perf_counter(), time.process_time()
        stream.accept_waveform(16000, x[start:start + step])
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        cpu += time.process_time() - c0
        if recognizer.is_endpoint(stream):
            endpoint_at = (start + len(x[start:start + step])) / 16000
            wall_after_endpoint = time.perf_counter() - t0  # the chunk that crossed the endpoint
            break
    if endpoint_at is None:  # no endpoint inside the recording: flush at the end
        t0, c0 = time.perf_counter(), time.process_time()
        stream.input_finished()
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        cpu += time.process_time() - c0
        wall_after_endpoint = time.perf_counter() - t0
    text = recognizer.get_result(stream)
    return text, endpoint_at, wall_after_endpoint, cpu


def run_offline(recognizer, x: np.ndarray):
    t0, c0 = time.perf_counter(), time.process_time()
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, x)
    recognizer.decode_stream(stream)
    return stream.result.text, time.perf_counter() - t0, time.process_time() - c0


# ---------------------------------------------------------------- metrics
def normalize(text: str) -> str:
    return PUNCT.sub("", text or "").lower()


def edits(ref: str, hyp: str) -> int:
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1]


def pct(values, q):
    values = sorted(values)
    if not values:
        return None
    k = (len(values) - 1) * q
    lo, hi = int(np.floor(k)), int(np.ceil(k))
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summarize(rows, fixed=False):
    key = "hyp_fixed" if fixed else "hyp"
    ref_chars = sum(len(normalize(r["ref"])) for r in rows)
    total = sum(r["edits_fixed" if fixed else "edits"] for r in rows)
    obj = [(o in normalize(r[key])) for r in rows for o in r["objects"]]
    ctl = [(c in normalize(r[key])) for r in rows for c in r["controls"]]
    lat = [r["latency_s"] for r in rows if r["latency_s"] is not None]
    audio = sum(r["audio_s"] for r in rows)
    return {
        "n": len(rows), "cer": round(total / max(ref_chars, 1), 4),
        "object_hit": round(sum(obj) / len(obj), 3) if obj else None, "object_n": len(obj),
        "control_hit": round(sum(ctl) / len(ctl), 3) if ctl else None, "control_n": len(ctl),
        "latency_p50": round(pct(lat, .5), 3) if lat else None,
        "latency_p95": round(pct(lat, .95), 3) if lat else None,
        "no_endpoint": sum(1 for r in rows if r["endpoint_at"] is None),
        "cpu_per_audio_s": round(sum(r["cpu_s"] for r in rows) / max(audio, 1e-6), 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--testset", required=True)
    parser.add_argument("--sets", nargs="+", default=["near", "far"])
    parser.add_argument("--frontends", nargs="+", default=["prod", "ch1", "soxr"])
    parser.add_argument("--systems", nargs="+", default=[
        "ctc", "ctc-ep05", "rnnt", "rnnt-hw", "2p-sensevoice", "2p-paraformer", "2p-zipctc",
        "2p-sensevoice-ep05", "2p-paraformer-ep05"])
    parser.add_argument("--hotwords-score", type=float, default=HOTWORDS_SCORE)
    parser.add_argument("--out", default=str(ROOT / f".cache/asr-eval-{dt.datetime.now():%Y%m%d-%H%M%S}"))
    args = parser.parse_args()
    globals()["HOTWORDS_SCORE"] = args.hotwords_score
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)  # never overwrite earlier evidence

    items = []
    for name in args.sets:
        manifest = Path(args.testset) / name / "manifest.jsonl"
        if manifest.exists():
            for line in manifest.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    item["path"] = manifest.parent / item["file"]
                    items.append(item)
    if not items:
        sys.exit("no recordings found")

    token_list = [line.split()[0] for line in (RNNT_DIR / "tokens.txt").read_text(encoding="utf-8").splitlines() if line.strip()]
    hotwords_file = out / "hotwords.txt"
    write_hotwords(hotwords_file, token_list)

    cache = {}
    correct = make_corrector()

    def get_online(kind, rule2, hw=False):
        key = (kind, rule2, hw)
        if key not in cache:
            cache[key] = online(kind, rule2, hotwords_file if hw else None)
        return cache[key]

    def get_offline(kind):
        if kind not in cache:
            cache[kind] = offline(kind)
        return cache[kind]

    signals = {}
    for item in items:
        audio, rate = read_wav(item["path"])
        for fe in args.frontends:
            signals[(item["id"], fe)] = pad_room_tone(frontend(audio, rate, fe))

    rows = []
    for fe in args.frontends:
        for system in args.systems:
            rule2 = 0.5 if system.endswith("-ep05") else 0.8
            base = system.removesuffix("-ep05")
            for item in items:
                x = signals[(item["id"], fe)]
                _, speech_end = speech_bounds(x)
                if base in ("ctc", "rnnt", "rnnt-hw"):
                    rec = get_online("rnnt" if base.startswith("rnnt") else "ctc", rule2, base == "rnnt-hw")
                    text, endpoint_at, pending, cpu = run_streaming(rec, x)
                    final_at = endpoint_at if endpoint_at is not None else len(x) / 16000
                    latency = max(0.0, final_at - speech_end) + pending
                else:
                    first, endpoint_at, pending, cpu1 = run_streaming(get_online("ctc", rule2), x)
                    cut = int((endpoint_at if endpoint_at is not None else len(x) / 16000) * 16000)
                    text, wall2, cpu2 = run_offline(get_offline(base.split("-", 1)[1]), x[:cut])
                    final_at = cut / 16000
                    latency = max(0.0, final_at - speech_end) + pending + wall2
                    cpu = cpu1 + cpu2
                fixed_text = correct(text)
                rows.append({"frontend": fe, "system": system, "id": item["id"], "set": item["set"],
                             "ref": item["text"], "hyp": text, "edits": edits(normalize(item["text"]), normalize(text)),
                             "hyp_fixed": fixed_text, "edits_fixed": edits(normalize(item["text"]), fixed_text),
                             "objects": item.get("objects", []), "controls": item.get("controls", []),
                             "speech_end": round(speech_end, 3), "endpoint_at": endpoint_at,
                             "latency_s": round(latency, 3), "cpu_s": round(cpu, 3), "audio_s": round(len(x) / 16000, 3)})
            print(f"done {fe:5s} {system}", flush=True)

    with (out / "rows.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    summary = []
    for fe in args.frontends:
        for system in args.systems:
            for subset in ["all"] + args.sets:
                chosen = [r for r in rows if r["frontend"] == fe and r["system"] == system
                          and (subset == "all" or r["set"] == subset)]
                if chosen:
                    summary.append({"frontend": fe, "system": system, "set": subset, **summarize(chosen)})
                    summary.append({"frontend": fe, "system": system + "+pyfix", "set": subset, **summarize(chosen, True)})
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'frontend':8} {'system':20} {'set':5} {'CER':>6} {'obj':>5} {'ctl':>5} {'P50':>6} {'P95':>6} {'noEP':>4} {'CPU':>6}")
    for s in summary:
        print(f"{s['frontend']:8} {s['system']:20} {s['set']:5} {s['cer']:6.3f} {str(s['object_hit']):>5} "
              f"{str(s['control_hit']):>5} {str(s['latency_p50']):>6} {str(s['latency_p95']):>6} "
              f"{s['no_endpoint']:4d} {s['cpu_per_audio_s']:6.3f}")
    print(f"evidence: {out}")


if __name__ == "__main__":
    main()
