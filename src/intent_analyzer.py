#!/usr/bin/env python3
"""
意图分析模块（占位版）

当手势触发停止录音后，由此模块对录制的音频进行分析。
当前为占位实现，仅记录日志并返回示例结果。

# TODO: hook up real ASR/LLM intent analysis later, whisper offline ASR intentionally deferred per user request
"""

import os
import logging

from logger_setup import setup_logger

logger = setup_logger(__name__)


def analyze_intent(audio_path: str) -> dict:
    """
    分析录制音频的意图（占位实现）

    Args:
        audio_path: 录制音频文件的路径（WAV 格式）

    Returns:
        dict: 包含占位意图分析结果的字典
            - transcript (str): 占位转写文本
            - intent (str): 占位意图类别
            - confidence (float): 置信度（占位值）
            - audio_path (str): 输入音频路径
            - duration_s (float): 音频时长（秒），从文件大小估算

    # TODO: hook up real ASR/LLM intent analysis later, whisper offline ASR intentionally deferred per user request
    """
    duration_s = _estimate_duration(audio_path)

    logger.info(
        f"[INTENT] 正在分析录制音频: {audio_path}, "
        f"时长估算={duration_s:.1f}s  "
        f"（占位分析，实际 ASR/LLM 待接入）"
    )

    result = {
        "transcript": "[占位] 用户语音内容（待 ASR 转写）",
        "intent": "unknown",
        "confidence": 0.0,
        "audio_path": audio_path,
        "duration_s": duration_s,
    }

    logger.info(f"[INTENT] 分析结果（占位）: intent={result['intent']}, duration={duration_s:.1f}s")
    return result


def _estimate_duration(audio_path: str, sample_rate: int = 16000, bits: int = 16, channels: int = 1) -> float:
    """从 WAV 文件大小估算音频时长（秒）"""
    try:
        size = os.path.getsize(audio_path)
        # WAV 头约 44 字节，剩余为 PCM 数据
        pcm_bytes = max(0, size - 44)
        bytes_per_second = sample_rate * (bits // 8) * channels
        return pcm_bytes / bytes_per_second if bytes_per_second > 0 else 0.0
    except Exception:
        return 0.0
