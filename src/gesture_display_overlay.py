#!/usr/bin/env python3
"""
gesture_display_overlay.py — 手势识别画面叠加显示
将 GesturePipeline 的识别结果渲染到 Rock5a 外接屏幕上（全屏窗口）。

OSD 布局:
  ┌──────────────────────────────────────────────────────────┐
  │ 🖥 Rock5A  192.168.1.100                  FPS 15.2  #1234 │ top bar
  ├──────────────────────────────────────────────────────────┤
  │                     (摄像头画面)                          │
  ├──────────────────────────────────────────────────────────┤
  │ 右手: 张开手掌 → 光标    左手: 无手势                      │ gesture line1
  │ 联动动作: --  |  控制: ✓已启用 (大拇指朝上)                 │ gesture line2
  │ NPU: Core0 35%  Core1 42%  Core2 18%                     │ npu line
  └──────────────────────────────────────────────────────────┘
"""

import cv2
import os
import time
import logging
import socket
import numpy as np
from typing import Optional

logger = logging.getLogger(__name__)

from PIL import Image, ImageDraw, ImageFont

# ── 中文字体 ────────────────────────────────────────────────────────────────
# CJK 字体（中文）— DroidSansFallbackFull 只含 CJK，不含 ASCII
_CJK_FONT_PATHS = [
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
]

# Latin 字体（英文/数字/符号）— 补充 CJK 字体缺失的 ASCII 字符
_LATIN_FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/droid/DroidSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
]

_cjk_font_path = None
for fp in _CJK_FONT_PATHS:
    if os.path.exists(fp):
        _cjk_font_path = fp
        break

_latin_font_path = None
for fp in _LATIN_FONT_PATHS:
    if os.path.exists(fp):
        _latin_font_path = fp
        break

# 预加载不同尺寸的字体（CJK + Latin 各一套）
_FONT_SIZES = {20: {}, 28: {}, 42: {}, 56: {}}
for sz in _FONT_SIZES:
    if _cjk_font_path:
        _FONT_SIZES[sz]['cjk'] = ImageFont.truetype(_cjk_font_path, sz)
    else:
        _FONT_SIZES[sz]['cjk'] = ImageFont.load_default()
    if _latin_font_path:
        _FONT_SIZES[sz]['latin'] = ImageFont.truetype(_latin_font_path, sz)
    else:
        _FONT_SIZES[sz]['latin'] = ImageFont.load_default()

# 兼容旧引用
_FONT_SMALL  = _FONT_SIZES[20]['cjk']
_FONT_NORMAL = _FONT_SIZES[28]['cjk']
_FONT_LARGE  = _FONT_SIZES[42]['cjk']
_FONT_XLARGE = _FONT_SIZES[56]['cjk']

_cjk_font = _cjk_font_path

# ── NPU 监控 ───────────────────────────────────────────────────────────────
try:
    from npu_monitor import read_npu_load
except ImportError:
    def read_npu_load():
        return [None, None, None]

# ── 视觉配置 ────────────────────────────────────────────────────────────────
C_ACCENT  = (255, 200, 0)
C_ACTIVE  = (120, 255, 0)
C_TEXT    = (230, 230, 230)
C_DIM     = (100, 100, 100)
C_BG      = (0, 0, 0)
C_PANEL   = (35, 20, 20)
C_WARN    = (255, 140, 0)
C_NPU_HI  = (80, 160, 255)    # NPU 高占用 (橙)
C_NPU_OK  = C_ACTIVE          # NPU 正常 (绿)
C_VOL_BAR = (80, 200, 255)    # 音量条颜色
C_VOL_BG  = (40, 40, 50)      # 音量条背景

SCREEN_W  = 1280
SCREEN_H  = 720

TOP_BAR_H = 50
BOTTOM_BAR_H = 160           # 增大底部：手势信息 + NPU + 触摸音量控制
BOTTOM_BAR_Y = SCREEN_H - BOTTOM_BAR_H

# ── 手势 → 动作映射 ────────────────────────────────────────────────────────
GESTURE_ACTION_MAP = {
    '张开手掌':   '光标移动',
    '捏合':       '点击',
    'OK':         'OK确认',
    '握拳':       '唤醒语音',
    '挥手':       '返回/退出',
    '大拇指朝上': '开启控制',
    '大拇指朝下': '取消操作',
    '食指弯曲':   '滚动页面',
    '食指指向':   '指向控制',
    '胜利':       '语音发送',
    '三指':       '三指操作',
    '四指':       '切换窗口',
    '摇滚':       '特殊操作',
    '无':         '--',
    '无手势':     '--',
    'none':       '--',
    'NONE':       '--',
}

def _get_local_ip() -> str:
    """获取本机局域网 IP"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        s.connect(('192.168.1.1', 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except Exception:
        return '?.?.?.?'


def _has_cjk(text: str) -> bool:
    for ch in text:
        cp = ord(ch)
        if (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or
            0x2000 <= cp <= 0x206F or 0x3000 <= cp <= 0x303F or
            0xFF00 <= cp <= 0xFFEF or 0x3040 <= cp <= 0x309F or
            0x30A0 <= cp <= 0x30FF):
            return True
    return False


def _is_cjk_char(ch: str) -> bool:
    """判断单个字符是否为 CJK 字符"""
    cp = ord(ch)
    return (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or
            0x3000 <= cp <= 0x303F or 0xFF00 <= cp <= 0xFFEF or
            0x3040 <= cp <= 0x309F or 0x30A0 <= cp <= 0x30FF)


def _split_text_runs(text: str):
    """将文本按 CJK / 非 CJK 分段，返回 [(is_cjk, segment), ...]"""
    if not text:
        return []
    runs = []
    cur_cjk = _is_cjk_char(text[0])
    cur_seg = text[0]
    for ch in text[1:]:
        ch_cjk = _is_cjk_char(ch)
        if ch_cjk == cur_cjk:
            cur_seg += ch
        else:
            runs.append((cur_cjk, cur_seg))
            cur_cjk = ch_cjk
            cur_seg = ch
    runs.append((cur_cjk, cur_seg))
    return runs


def _get_font(font_size: int, is_cjk: bool) -> ImageFont.FreeTypeFont:
    """根据字号和类型获取字体"""
    sizes = sorted(_FONT_SIZES.keys())
    for sz in sizes:
        if font_size <= sz:
            return _FONT_SIZES[sz]['cjk' if is_cjk else 'latin']
    return _FONT_SIZES[sizes[-1]]['cjk' if is_cjk else 'latin']


def put_text(img: np.ndarray, text: str, x: int, y: int,
             scale: float = 0.7, color: tuple = C_TEXT,
             thickness: int = 2, font_size: int = None):
    """
    渲染文本（支持中英文混排）— 批量模式

    将文本按 CJK / 非 CJK 分段，分别用对应字体渲染，避免方框。
    使用 _TEXT_QUEUE 批量收集，由 flush_text() 一次性渲染，避免每帧多次 PIL 转换。
    """
    if font_size is None:
        font_size = max(14, int(scale * 28))
    _TEXT_QUEUE.append((x, y, text, color[::-1], font_size))  # BGR -> RGB


def flush_text(img: np.ndarray):
    """
    一次性渲染所有排队的文字。

    旧方案：每次 put_text 都做 BGR->RGB->PIL->RGB->BGR（1280x720x3 = 2.7MB 拷贝 x2），
    每帧调用约 11 次 = 22 次全图拷贝，严重拖慢 FPS。

    新方案：收集所有文字请求，只做 1 次 PIL 转换 + 1 次回来。
    """
    if not _TEXT_QUEUE:
        return

    pil_img = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_img)

    for x, y, text, rgb_color, font_size in _TEXT_QUEUE:
        cur_x = x
        for is_cjk, seg in _split_text_runs(text):
            font = _get_font(font_size, is_cjk)
            # 描边（黑色阴影）
            for dx, dy in [(-1, -1), (-1, 1), (1, -1), (1, 1)]:
                draw.text((cur_x + dx, y + dy), seg, font=font, fill=(0, 0, 0))
            # 正文
            draw.text((cur_x, y), seg, font=font, fill=rgb_color)
            # 推进 x 坐标
            bbox = draw.textbbox((cur_x, y), seg, font=font)
            cur_x = bbox[2]

    img[:] = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    _TEXT_QUEUE.clear()


# 文字渲染队列（全局，由 flush_text 一次性处理）
_TEXT_QUEUE = []


class GestureDisplayOverlay:

    def __init__(self, window_name: str = "Gesture Display",
                 screen_w: int = SCREEN_W, screen_h: int = SCREEN_H,
                 fullscreen: bool = True, audio_player=None):
        if not os.environ.get('DISPLAY'):
            for d in [':0', ':1']:
                sock = f'/tmp/.X11-unix/X{d[1:]}'
                if os.path.exists(sock):
                    os.environ['DISPLAY'] = d
                    break
            else:
                os.environ.setdefault('DISPLAY', ':0')

        self._win = window_name
        self._sw = screen_w
        self._sh = screen_h
        self._fullscreen = fullscreen

        # 音频播放器引用（用于音量控制）
        self._audio_player = audio_player

        # 触摸点击状态
        self._click_pos = None       # 最近一次点击坐标 (x, y)
        self._btn_flash = {}         # 按钮闪烁动画 {btn_id: expire_time}
        self._mute_vol = 0.0         # 静音前的音量

        # 触摸按钮区域（在 _draw_volume_controls 中更新）
        self._btn_regions = {}       # {btn_id: (x0, y0, x1, y1)}

        self._frame: Optional[np.ndarray] = None
        self._gesture: str = "无"
        self._left_gesture: str = "无"
        self._right_gesture: str = "无"
        self._confidence: float = 0.0
        self._control_enabled: bool = False

        self._local_ip = _get_local_ip()

        self._frame_count = 0
        self._fps_time = time.time()
        self._fps_val = 0.0
        self._last_gesture_time = time.time()

        # NPU 采样（每 30 帧刷新一次，避免频繁读 sysfs）
        self._npu_load = [None, None, None]
        self._npu_counter = 0

        self._gesture_names = {
            'open_palm': '张开手掌', 'fist': '握拳', 'pinch': '捏合',
            'wave': '挥手', 'ok': 'OK确认', 'thumb_up': '点赞',
            'thumb_down': '反对', 'peace': 'V胜利', 'three': '三指',
            'four': '四指', 'five': '五指', 'six': '六指',
            'point': '指向', 'rock': '摇滚', 'spiderman': '蜘蛛侠',
            'telephone': '打电话', 'heart': '比心', 'iloveyou': '我爱你',
            'none': '无手势', 'NONE': '无手势',
            '张开手掌': '张开手掌', '捏合': '捏合', 'OK': 'OK确认', '握拳': '握拳',
            '挥手': '挥手', '大拇指朝上': '大拇指朝上',
            '大拇指朝下': '大拇指朝下', '食指弯曲': '食指弯曲',
            '食指指向': '食指指向', '胜利': '胜利',
            '三指': '三指', '四指': '四指', '摇滚': '摇滚', '无': '--',
        }

    def on_frame(self, frame: np.ndarray, gesture_str: str, confidence: float,
                 left_gesture: str = '无', right_gesture: str = '无',
                 control_enabled: bool = False, combined_gesture: str = 'none'):
        self._frame = frame
        self._gesture = gesture_str
        self._left_gesture = left_gesture
        self._right_gesture = right_gesture or gesture_str
        self._confidence = confidence
        self._control_enabled = control_enabled
        self._combined = combined_gesture
        self._frame_count += 1

        if gesture_str not in ('none', 'NONE', '', '无') and confidence > 0.1:
            self._last_gesture_time = time.time()

    def _draw_top_bar(self, canvas):
        cv2.rectangle(canvas, (0, 0), (self._sw, TOP_BAR_H), C_PANEL, -1)
        cv2.line(canvas, (0, TOP_BAR_H), (self._sw, TOP_BAR_H), C_ACCENT, 1)

        title = f'Rock5A  {self._local_ip}'
        put_text(canvas, title, 14, 36, scale=0.7, color=C_ACCENT)

        now = time.time()
        if self._frame_count % 30 == 0:
            elapsed = now - self._fps_time
            if elapsed > 0:
                self._fps_val = 30 / elapsed
            self._fps_time = now

        fps_color = C_ACTIVE if self._fps_val >= 10 else (0, 165, 255)
        put_text(canvas, f'FPS {self._fps_val:.1f}', self._sw - 190, 36,
                 scale=0.55, color=fps_color)
        put_text(canvas, f'#{self._frame_count}', self._sw - 340, 36,
                 scale=0.45, color=C_DIM)

    def _draw_bottom_bar(self, canvas, now):
        bar_y = BOTTOM_BAR_Y
        cv2.rectangle(canvas, (0, bar_y), (self._sw, self._sh), C_PANEL, -1)
        cv2.line(canvas, (0, bar_y), (self._sw, bar_y), C_ACCENT, 2)

        gesture_active = (now - self._last_gesture_time) < 3.0
        left_name = self._gesture_names.get(self._left_gesture, self._left_gesture)
        right_name = self._gesture_names.get(self._right_gesture, self._right_gesture)
        left_action = GESTURE_ACTION_MAP.get(self._left_gesture, '--')
        right_action = GESTURE_ACTION_MAP.get(self._right_gesture, '--')

        # Line 1: 左右手分别手势 + 映射动作
        if gesture_active:
            y1 = bar_y + 22
            left_display = f'{left_name} > {left_action}' if left_name not in ('--', '无手势') else '无手势'
            right_display = f'{right_name} > {right_action}' if right_name not in ('--', '无手势') else '无手势'
            status_text = f'右手: {right_display}    左手: {left_display}'
            put_text(canvas, status_text, 20, y1, scale=0.55, color=C_ACTIVE, font_size=22)
        else:
            status_text = "请将手放入摄像头视野 | 举起手激活检测"
            put_text(canvas, status_text, 20, bar_y + 22, scale=0.55, color=C_DIM, font_size=22)

        # Line 2: 控制状态 + 联动动作
        y2 = bar_y + 50
        if self._control_enabled:
            ctrl_text = '控制: [ON] 已启用'
            ctrl_color = C_ACTIVE
        else:
            ctrl_text = '控制: [OFF] 未启用 (做"大拇指朝上"开启)'
            ctrl_color = C_WARN

        # 联动动作 (双手组合)
        combined_map = {
            'scale_drag': '缩放/拖拽',
            'exit_system': '退出系统',
            'voice_activate': '语音激活',
            'drag': '拖拽',
            'none': '--',
        }
        combined_action = getattr(self, '_combined', None)
        if combined_action is None:
            combined_action = '--'
            if self._right_gesture == '捏合' and self._left_gesture not in ('无', '--'):
                combined_action = '拖拽'
            if self._right_gesture == '握拳' and self._left_gesture == '握拳':
                combined_action = '退出系统'
        else:
            combined_action = combined_map.get(combined_action, '--')

        line2 = f'联动: {combined_action}  |  {ctrl_text}'
        put_text(canvas, line2, 20, y2, scale=0.45, color=ctrl_color, font_size=20)

        # Line 3: NPU 利用率
        self._npu_counter += 1
        if self._npu_counter >= 30:
            self._npu_counter = 0
            self._npu_load = read_npu_load()

        y3 = bar_y + 78
        cores = self._npu_load
        npu_parts = []
        for i in range(3):
            pct = cores[i] if i < len(cores) else None
            if pct is not None:
                color = C_NPU_HI if pct > 70 else C_NPU_OK
                npu_parts.append(f'Core{i} {pct}%')
            else:
                npu_parts.append(f'Core{i} --')
        npu_text = 'NPU: ' + '    '.join(npu_parts)
        put_text(canvas, npu_text, 20, y3, scale=0.42, color=C_DIM, font_size=18)

        # Line 4: NPU 下方留空给触摸控件
        # 触摸音量控件区域（右侧）
        self._draw_volume_controls(canvas, bar_y)

    def _draw_volume_controls(self, canvas, bar_y):
        """
        绘制触摸式音量控制：[-] [音量条] [+] [M]
        按钮大尺寸（60x60px），适合触摸屏点击
        """
        vol = 0.0
        if self._audio_player:
            vol = self._audio_player.volume

        # ── 布局参数 ──
        btn_size = 56           # 按钮边长
        btn_y = bar_y + 90      # 按钮顶部 y
        bar_h = 28              # 音量条高度
        bar_y0 = btn_y + (btn_size - bar_h) // 2  # 垂直居中

        # 从右到左布局：[M] [+] [音量条] [-]
        margin = 16
        btn_mute_x  = self._sw - btn_size - margin
        btn_plus_x  = btn_mute_x - btn_size - margin
        bar_w       = 240
        bar_x       = btn_plus_x - bar_w - margin
        btn_minus_x = bar_x - btn_size - margin

        now = time.time()

        # ── [-] 按钮 ──
        self._draw_touch_button(canvas, 'vol_down', btn_minus_x, btn_y, btn_size,
                                '-', C_WARN, now)

        # ── 音量条 ──
        # 标签
        vol_pct = int(min(vol / 10.0 * 100, 100))
        put_text(canvas, f'音量 {vol_pct}%', bar_x, bar_y0 - 22,
                 scale=0.5, color=C_VOL_BAR, font_size=20)

        # 背景条
        cv2.rectangle(canvas, (bar_x, bar_y0), (bar_x + bar_w, bar_y0 + bar_h),
                      C_VOL_BG, -1)
        # 填充条
        fill_w = int(bar_w * min(vol / 10.0, 1.0))
        if fill_w > 0:
            if vol <= 3.0:
                fill_color = C_ACTIVE
            elif vol <= 6.0:
                fill_color = C_ACCENT
            else:
                fill_color = C_WARN
            cv2.rectangle(canvas, (bar_x, bar_y0), (bar_x + fill_w, bar_y0 + bar_h),
                          fill_color, -1)
        # 边框
        cv2.rectangle(canvas, (bar_x, bar_y0), (bar_x + bar_w, bar_y0 + bar_h),
                      C_DIM, 1)
        # 刻度线（每 25% 一条）
        for pct in [25, 50, 75]:
            tx = bar_x + bar_w * pct // 100
            cv2.line(canvas, (tx, bar_y0), (tx, bar_y0 + bar_h), (60, 60, 70), 1)

        # 记录音量条区域（可点击调音量）
        self._btn_regions['vol_bar'] = (bar_x, bar_y0, bar_x + bar_w, bar_y0 + bar_h)

        # ── [+] 按钮 ──
        self._draw_touch_button(canvas, 'vol_up', btn_plus_x, btn_y, btn_size,
                                '+', C_ACTIVE, now)

        # ── [M] 静音按钮 ──
        is_muted = (vol <= 0)
        mute_color = C_DIM if is_muted else C_VOL_BAR
        self._draw_touch_button(canvas, 'vol_mute', btn_mute_x, btn_y, btn_size,
                                'M' if not is_muted else 'X',
                                mute_color, now)

    def _draw_touch_button(self, canvas, btn_id: str, x: int, y: int,
                           size: int, label: str, color: tuple, now: float):
        """绘制一个触摸按钮（圆角矩形 + 居中文字）"""
        # 闪烁效果：点击后短暂高亮
        flash = self._btn_flash.get(btn_id, 0)
        is_flashing = now < flash

        # 按钮背景
        bg_color = (60, 60, 75) if not is_flashing else (100, 100, 120)
        cv2.rectangle(canvas, (x, y), (x + size, y + size), bg_color, -1)

        # 边框（闪烁时更亮）
        border_color = color if is_flashing else (80, 80, 95)
        border_thick = 3 if is_flashing else 2
        cv2.rectangle(canvas, (x, y), (x + size, y + size), border_color, border_thick)

        # 按钮文字（大号）
        text_x = x + size // 2 - 12
        text_y = y + size // 2 - 22
        put_text(canvas, label, text_x, text_y, scale=1.2,
                 color=color, font_size=42)

        # 记录点击区域
        self._btn_regions[btn_id] = (x, y, x + size, y + size)

    def _on_mouse(self, event, x, y, flags, param):
        """鼠标/触摸回调"""
        if event == cv2.EVENT_LBUTTONDOWN:
            self._click_pos = (x, y)

    def _handle_click(self):
        """处理触摸点击"""
        if self._click_pos is None:
            return
        cx, cy = self._click_pos
        self._click_pos = None

        if not self._audio_player:
            return

        now = time.time()
        for btn_id, (x0, y0, x1, y1) in self._btn_regions.items():
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                # 触发闪烁动画
                self._btn_flash[btn_id] = now + 0.3  # 300ms

                if btn_id == 'vol_up':
                    self._audio_player.volume_up(0.5)
                elif btn_id == 'vol_down':
                    self._audio_player.volume_down(0.5)
                elif btn_id == 'vol_mute':
                    if self._audio_player.volume > 0:
                        self._mute_vol = self._audio_player.volume
                        self._audio_player.set_volume(0)
                    elif self._mute_vol > 0:
                        self._audio_player.set_volume(self._mute_vol)
                elif btn_id == 'vol_bar':
                    # 点击音量条：按比例设置音量
                    ratio = (cx - x0) / max(1, (x1 - x0))
                    self._audio_player.set_volume(ratio * 10.0)
                break

    def show(self):
        try:
            cv2.namedWindow(self._win, cv2.WND_PROP_FULLSCREEN)
            if self._fullscreen:
                cv2.setWindowProperty(self._win, cv2.WND_PROP_FULLSCREEN,
                                      cv2.WINDOW_FULLSCREEN)
        except cv2.error as e:
            logger.warning(f"无法打开显示窗口: {e}, DISPLAY={os.environ.get('DISPLAY', '未设置')}")
            logger.warning("降级为无头模式")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            return

        print(f"[Display] 全屏手势显示已启动: {self._sw}x{self._sh}")
        print(f"[Display] 本机 IP: {self._local_ip}")
        print(f"[Display] 中文字体: {_cjk_font or '未找到 (英文模式)'}")
        print("[Display] 按 Q / ESC 关闭显示窗口")
        print("[Display] 触摸点击 [-] [+] 调节音量，[M] 静音")

        # 注册鼠标回调（触摸屏点击 = 鼠标左键）
        cv2.setMouseCallback(self._win, self._on_mouse)

        # ── 性能优化：预分配 canvas 缓冲区，避免每帧 np.full 分配 ──
        _canvas = np.full((self._sh, self._sw, 3), (10, 10, 15), dtype=np.uint8)
        _last_frame_count = -1   # 上次渲染的帧号，用于跳帧

        while True:
            frame = self._frame
            now = time.time()

            # ── 帧跳过：如果 pipeline 还没产生新帧，跳过渲染 ──
            if self._frame_count == _last_frame_count:
                # 仍然处理事件和点击，但不重绘
                self._handle_click()
                key = cv2.waitKey(1) & 0xFF
                if key in (ord('q'), ord('Q'), 27):
                    break
                continue
            _last_frame_count = self._frame_count

            # 复用 canvas 缓冲区（只填充背景色，比 np.full 快）
            _canvas[:] = (10, 10, 15)

            # 摄像头画面
            if frame is not None:
                fh, fw = frame.shape[:2]
                avail_h = self._sh - TOP_BAR_H - BOTTOM_BAR_H
                scale = avail_h / fh
                disp_w = int(fw * scale)
                if disp_w > self._sw:
                    scale = self._sw / fw
                    disp_w = self._sw
                    disp_h = int(fh * scale)
                else:
                    disp_h = int(fh * scale)
                disp_h = min(disp_h, avail_h)

                # INTER_NEAREST 比 INTER_LINEAR 快 3-5 倍（ARM 上差异更大）
                disp = cv2.resize(frame, (disp_w, disp_h), interpolation=cv2.INTER_NEAREST)
                x0 = (self._sw - disp_w) // 2
                y0 = TOP_BAR_H + (avail_h - disp_h) // 2
                _canvas[y0:y0 + disp_h, x0:x0 + disp_w] = disp

                # ── 绘制手势识别边界框 (12% margin) ──
                # 略小于摄像头画面，提示用户在此区域内操作
                margin = 0.12
                bx0 = int(x0 + disp_w * margin)
                by0 = int(y0 + disp_h * margin)
                bx1 = int(x0 + disp_w * (1 - margin))
                by1 = int(y0 + disp_h * (1 - margin))
                # 绿色虚线边界框
                cv2.rectangle(_canvas, (bx0, by0), (bx1, by1), (0, 200, 0), 1)
                # 四角标记（更醒目）
                corner_len = 20
                cv2.line(_canvas, (bx0, by0), (bx0 + corner_len, by0), (0, 255, 0), 3)
                cv2.line(_canvas, (bx0, by0), (bx0, by0 + corner_len), (0, 255, 0), 3)
                cv2.line(_canvas, (bx1, by0), (bx1 - corner_len, by0), (0, 255, 0), 3)
                cv2.line(_canvas, (bx1, by0), (bx1, by0 + corner_len), (0, 255, 0), 3)
                cv2.line(_canvas, (bx0, by1), (bx0 + corner_len, by1), (0, 255, 0), 3)
                cv2.line(_canvas, (bx0, by1), (bx0, by1 - corner_len), (0, 255, 0), 3)
                cv2.line(_canvas, (bx1, by1), (bx1 - corner_len, by1), (0, 255, 0), 3)
                cv2.line(_canvas, (bx1, by1), (bx1, by1 - corner_len), (0, 255, 0), 3)

            self._draw_top_bar(_canvas)
            self._draw_bottom_bar(_canvas, now)

            # 批量渲染所有文字（一次性 PIL 转换，避免每帧 22 次全图拷贝）
            flush_text(_canvas)

            cv2.imshow(self._win, _canvas)

            # 处理触摸/鼠标点击
            self._handle_click()

            key = cv2.waitKey(1) & 0xFF
            if key in (ord('q'), ord('Q'), 27):
                break

            # 键盘快捷键（备用）
            if self._audio_player:
                if key in (ord('+'), ord('=')):
                    self._audio_player.volume_up(0.5)
                elif key in (ord('-'), ord('_')):
                    self._audio_player.volume_down(0.5)
                elif key in (ord('m'), ord('M')):
                    if self._audio_player.volume > 0:
                        self._mute_vol = self._audio_player.volume
                        self._audio_player.set_volume(0)
                    elif self._mute_vol > 0:
                        self._audio_player.set_volume(self._mute_vol)

        cv2.destroyWindow(self._win)
        print("[Display] 手势显示窗口已关闭")

    def close(self):
        try:
            cv2.destroyWindow(self._win)
        except Exception:
            pass
