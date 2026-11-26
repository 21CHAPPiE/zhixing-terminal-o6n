import numpy as np
from math import pi, atan2, cos, sin, floor


CONTROL_ENABLE_GESTURE = '大拇指朝上'
CONTROL_DISABLE_GESTURE = '胜利'
SYSTEM_GESTURES = frozenset((CONTROL_ENABLE_GESTURE, CONTROL_DISABLE_GESTURE))
HANDNESS_BY_NAME = {'left': 0, 'right': 1}


def normalize_primary_hand(value):
    name = str(value or 'right').strip().lower()
    return name if name in HANDNESS_BY_NAME else 'right'


# ──────────────────────────────────────────────────────────────────────────────
#  OneEuro Filter — 时序关键点滤波 (Phase 1)
#  参考: Casiez et al., CHI 2012
#  低速时低截止频率(去抖), 高速时高截止频率(减延迟)
#  已被 Chrome/Unreal/NVIDIA DeepStream 采用
# ──────────────────────────────────────────────────────────────────────────────

class OneEuroFilter:
    """1€ Filter: 自适应低通滤波器，仅2个参数，CPU开销极小。"""

    def __init__(self, mincutoff=1.0, beta=0.007, dcutoff=1.0):
        self.mincutoff = mincutoff
        self.beta = beta
        self.dcutoff = dcutoff
        self.x_prev = None
        self.dx_prev = 0.0
        self.t_prev = None

    @staticmethod
    def _alpha(cutoff, dt):
        tau = 1.0 / (2 * pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def filter(self, x, t):
        if self.t_prev is None:
            self.t_prev = t
            self.x_prev = x
            return x
        dt = t - self.t_prev
        if dt <= 1e-6:
            # 无时间进度（测试环境 dt=0）：更新状态但返回新值
            self.x_prev = x
            return x
        # 估计导数
        a_d = self._alpha(self.dcutoff, dt)
        dx = (x - self.x_prev) / dt
        dx_hat = a_d * dx + (1 - a_d) * self.dx_prev
        # 自适应截止频率: 速度越快截止频率越高
        cutoff = self.mincutoff + self.beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = a * x + (1 - a) * self.x_prev
        self.x_prev = x_hat
        self.dx_prev = dx_hat
        self.t_prev = t
        return x_hat


class KeypointSmoother:
    """为21个关键点的 x,y 各维护独立 OneEuroFilter，并跟踪捏合状态和挥手模式。

    Phase 1: 关键点时序滤波
    Phase 2: 捏合状态锁存 + 指尖速度追踪
    Wave:    振荡检测器（替换旧的 trajectory_dx 方法）
    """

    def __init__(self, mincutoff=1.0, beta=0.007):
        self._mincutoff = mincutoff
        self._beta = beta
        self._fx = [OneEuroFilter(mincutoff, beta) for _ in range(21)]
        self._fy = [OneEuroFilter(mincutoff, beta) for _ in range(21)]
        # Pinch state latching
        self.pinch_active = False
        self.pinch_frames = 0
        # Previous fingertip positions for velocity
        self._prev_tips = {}
        self._prev_ts = None
        # Wave oscillation detector（手掌左右平移）
        self.wave_detector = WaveDetector()
        # Wave oscillation detector（手腕原地左右转动摆手，不依赖手在画面里
        # 平移——很多人拜拜其实是转手腕，手的位置基本不动，update_wave
        # 覆盖不到）。角度单位是弧度，min_amplitude=0.15 约合半摆幅8.6°。
        self.rotation_wave_detector = WaveDetector(min_amplitude=0.15)
        self._rotation_unwrapped = None
        self._rotation_prev_raw = None

    def smooth(self, landmarks, ts):
        """对 21×N landmarks 做 x,y 时序滤波，返回平滑后的副本。"""
        result = landmarks.copy()
        # 检查手消失重出现 (>1s gap)，重置所有时序状态
        first_fx = self._fx[0]
        if first_fx.t_prev is not None and ts - first_fx.t_prev > 1.0:
            self.wave_detector.reset()
            self.rotation_wave_detector.reset()
            self._rotation_unwrapped = None
            self._rotation_prev_raw = None
        for i in range(21):
            fx, fy = self._fx[i], self._fy[i]
            if fx.t_prev is not None and ts - fx.t_prev > 1.0:
                fx.t_prev = None; fx.x_prev = None; fx.dx_prev = 0.0
                fy.t_prev = None; fy.x_prev = None; fy.dx_prev = 0.0
            result[i, 0] = fx.filter(float(landmarks[i, 0]), ts)
            result[i, 1] = fy.filter(float(landmarks[i, 1]), ts)
        return result

    def update_wave(self, x, ts, eligible=True):
        """仅在完整张掌候选态累计挥手轨迹。"""
        if not eligible:
            self.wave_detector.reset()
            return False
        return self.wave_detector.update(x, ts)

    def update_wave_rotation(self, rotation, ts, eligible=True):
        """用手部旋转角度检测挥手，覆盖"手腕原地转动摆手、手在画面里
        几乎不平移"的场景（update_wave 只看位置平移，这种摆法覆盖不到）。

        rotation 是 atan2 算出来的角度，会在 ±pi 处回绕；先展开成连续
        值再喂给跟位置版共用的同一套振荡检测算法，避免回绕瞬间被误判
        成一次巨大的方向反转。
        """
        if not eligible or rotation <= -4:  # -4: classify_gesture_full 默认哨兵值，代表未知
            self.rotation_wave_detector.reset()
            self._rotation_unwrapped = None
            self._rotation_prev_raw = None
            return False
        if self._rotation_prev_raw is None:
            self._rotation_unwrapped = rotation
        else:
            delta = rotation - self._rotation_prev_raw
            delta -= 2 * pi * round(delta / (2 * pi))
            self._rotation_unwrapped += delta
        self._rotation_prev_raw = rotation
        return self.rotation_wave_detector.update(self._rotation_unwrapped, ts)

    def update_pinch_state(self, is_pinch):
        """捏合状态锁存：进入后至少保持3帧才允许退出。"""
        if is_pinch:
            if not self.pinch_active:
                self.pinch_active = True
                self.pinch_frames = 1
            else:
                self.pinch_frames += 1
            return True
        else:
            if self.pinch_active and self.pinch_frames < 3:
                self.pinch_frames += 1
                return True  # 锁存中
            self.pinch_active = False
            self.pinch_frames = 0
            return False

    def get_fingertip_velocity(self, landmarks, ts):
        """计算拇指(4)、食指(8)、中指(12)指尖速度 (px/s)。"""
        vels = {'thumb': 0.0, 'index': 0.0, 'middle': 0.0}
        if self._prev_ts is not None and ts > self._prev_ts:
            dt = ts - self._prev_ts
            for name, idx in [('thumb', 4), ('index', 8), ('middle', 12)]:
                if idx in self._prev_tips:
                    dx = landmarks[idx, 0] - self._prev_tips[idx][0]
                    dy = landmarks[idx, 1] - self._prev_tips[idx][1]
                    vels[name] = (dx * dx + dy * dy) ** 0.5 / dt
        self._prev_tips = {
            4:  (float(landmarks[4, 0]), float(landmarks[4, 1])),
            8:  (float(landmarks[8, 0]), float(landmarks[8, 1])),
            12: (float(landmarks[12, 0]), float(landmarks[12, 1])),
        }
        self._prev_ts = ts
        return vels


# 模块级 smoother 池: handness → KeypointSmoother
_smoothers = {}


def get_smoother(handness, reset=False):
    """获取或重置指定手的 KeypointSmoother。"""
    key = int(handness)
    if reset or key not in _smoothers:
        _smoothers[key] = KeypointSmoother(mincutoff=1.0, beta=0.007)
    return _smoothers[key]


def reset_all_smoothers():
    """重置所有 smoother（测试用）。"""
    _smoothers.clear()


def reset_hand_smoother(handness):
    """手离开画面时清除该手的捏合、速度与挥手时序状态。"""
    _smoothers.pop(int(handness), None)


class GestureStabilizer:
    """按手分别稳定候选手势，候选变化时重新计数。

    候选尚未稳定时输出 ``无``，避免上一个动作继续累积长按时间。
    系统手势使用更长的驻留时间，其中关闭控制需要显式保持 1 秒。
    """

    DEFAULT_RULE = (2, 0.04)
    RULES = {
        '捏合': (2, 0.06),
        '挥手': (1, 0.0),
        CONTROL_ENABLE_GESTURE: (3, 0.30),
        CONTROL_DISABLE_GESTURE: (6, 1.00),
    }

    def __init__(self):
        self._states = {}

    def reset(self, handness=None):
        if handness is None:
            self._states.clear()
        else:
            self._states.pop(handness, None)

    def update(self, handness, candidate, now):
        candidate = candidate or '无'
        now = float(now)
        state = self._states.setdefault(handness, {
            'accepted': '无',
            'candidate': None,
            'candidate_count': 0,
            'candidate_since': now,
        })

        if candidate == '无':
            state.update(accepted='无', candidate=None,
                         candidate_count=0, candidate_since=now)
            return '无'

        if candidate == state['accepted']:
            state.update(candidate=None, candidate_count=0,
                         candidate_since=now)
            return candidate

        if candidate != state['candidate']:
            state.update(candidate=candidate, candidate_count=1,
                         candidate_since=now)
        else:
            state['candidate_count'] += 1

        min_frames, min_hold_s = self.RULES.get(candidate, self.DEFAULT_RULE)
        held_s = max(0.0, now - state['candidate_since'])
        if state['candidate_count'] >= min_frames and held_s >= min_hold_s:
            state.update(accepted=candidate, candidate=None,
                         candidate_count=0, candidate_since=now)
            return candidate

        return '无'


# ──────────────────────────────────────────────────────────────────────────────
#  WaveDetector — 挥手振荡检测器
#  追踪手部 x 位置的时间序列，检测方向反转次数。
#  当 ≥ min_reversals 次有效方向反转在 time_window 秒内发生时触发。
#  触发后保持 hold_s 秒激活状态，确保通过稳定性过滤。
# ──────────────────────────────────────────────────────────────────────────────

class WaveDetector:
    """检测左右振荡（挥手）模式。

    用户定义：5指张开 + 手掌左右摆动来回3次。
    3次振荡 = 6次方向反转，但设 min_reversals=4 (2次振荡)
    以提高灵敏度，在第3次摆动过程中即触发。
    """

    def __init__(self, min_amplitude=0.03, min_reversals=4,
                 time_window=2.5, hold_s=0.5):
        self.min_amplitude = min_amplitude  # 最小摆动幅度（归一化 x）
        self.min_reversals = min_reversals  # 触发所需方向反转次数
        self.time_window = time_window      # 回溯窗口（秒）
        self.hold_s = hold_s                # 触发后保持激活时长（秒）

        self._history = []          # [(ts, x), ...]
        self._direction = 0          # 1=右移, -1=左移, 0=初始
        self._reversals = []         # [ts, ...] 有效方向反转时间戳
        self._last_extreme_x = None  # 当前方向正在追踪的运行极值
        self._confirmed_extreme_x = None  # 上一次方向反转时确认下来的极值
        self._last_trigger_ts = -999.0

    def update(self, x, ts):
        """输入手部 x 位置（归一化 0-1）和时间戳，返回是否处于挥手状态。"""
        # 触发后的保持期内，持续返回 True
        if ts - self._last_trigger_ts < self.hold_s:
            self._track(x, ts)
            return True

        self._track(x, ts)

        # 检查是否积累足够的方向反转
        if len(self._reversals) >= self.min_reversals:
            self._reversals.clear()
            self._direction = 0
            self._last_extreme_x = None
            self._confirmed_extreme_x = None
            self._last_trigger_ts = ts
            return True

        return False

    def _track(self, x, ts):
        """追踪位置并检测方向反转。"""
        # 清理过期数据
        cutoff = ts - self.time_window
        self._history = [(t, px) for t, px in self._history if t > cutoff]
        self._reversals = [t for t in self._reversals if t > cutoff]

        self._history.append((ts, x))

        if len(self._history) < 3:
            return

        # 从最近两个位置计算瞬时方向
        prev_t, prev_x = self._history[-2]
        dx = x - prev_x

        if abs(dx) < 0.002:  # 死区过滤微抖
            return

        cur_dir = 1 if dx > 0 else -1

        if self._direction == 0:
            # 初始方向：把起始点同时当作"上一次确认极值"，让第一次真正的
            # 方向反转也能算出摆动幅度（否则第一次反转永远因为没有参照
            # 点而白白浪费，等效于凭空多要求一次反转才能触发）。
            self._direction = cur_dir
            self._last_extreme_x = prev_x
            self._confirmed_extreme_x = prev_x
            return

        if cur_dir != self._direction:
            # 方向反转！检查刚结束这段摆动的幅度：应该比较"这次反转确认
            # 下来的极值"与"上一次反转确认下来的极值"（两次连续极值之间
            # 的真实摆动深度），而不是拿当前点（新方向刚起步、必然只比
            # 极值多走了一帧的距离，几乎恒小于阈值）去比——原实现算的是
            # 单帧步长，不是摆动幅度，导致方向反转永远算不出有效摆动。
            if self._confirmed_extreme_x is not None and self._last_extreme_x is not None:
                amplitude = abs(self._last_extreme_x - self._confirmed_extreme_x)
                if amplitude >= self.min_amplitude:
                    self._reversals.append(ts)
            self._confirmed_extreme_x = self._last_extreme_x
            self._direction = cur_dir
            self._last_extreme_x = x
        else:
            # 同方向 — 更新极值
            if self._direction == 1:
                if self._last_extreme_x is None or x > self._last_extreme_x:
                    self._last_extreme_x = x
            else:
                if self._last_extreme_x is None or x < self._last_extreme_x:
                    self._last_extreme_x = x

    def reset(self):
        """重置所有状态（手消失重出现时调用）。"""
        self._history.clear()
        self._direction = 0
        self._reversals.clear()
        self._last_extreme_x = None
        self._confirmed_extreme_x = None
        self._last_trigger_ts = -999.0


# ──────────────────────────────────────────────────────────────────────────────
#  关节角度法 — 旋转不变的手指状态检测
# ──────────────────────────────────────────────────────────────────────────────

def _joint_angle(a, b, c):
    """计算 b 点处的关节角度（度）。

    a-b-c 三个关键点，b 是关节顶点。
    返回 0-180°，180° = 完全伸直，0° = 完全折叠。
    """
    ba = a - b
    bc = c - b
    nba = np.linalg.norm(ba)
    nbc = np.linalg.norm(bc)
    if nba < 1e-6 or nbc < 1e-6:
        return 180.0
    cos_angle = np.dot(ba, bc) / (nba * nbc)
    return float(np.degrees(np.arccos(np.clip(cos_angle, -1.0, 1.0))))


def _finger_curl_metrics(lm, mcp, pip, dip, tip):
    """计算单根手指的弯曲度指标（旋转不变）。

    返回 (pip_angle, ext_ratio):
      pip_angle: PIP关节角度(0-180°)，180=完全伸直
      ext_ratio: 指尖到MCP距离 / 手指骨骼总长
        > 0.85 → 伸直
        < 0.55 → 弯曲
    """
    pip_angle = _joint_angle(lm[mcp], lm[pip], lm[dip])
    bone_len = (np.linalg.norm(lm[pip] - lm[mcp]) +
                np.linalg.norm(lm[dip] - lm[pip]) +
                np.linalg.norm(lm[tip] - lm[dip]))
    tip_mcp_dist = np.linalg.norm(lm[tip] - lm[mcp])
    ext_ratio = tip_mcp_dist / bone_len if bone_len > 1e-6 else 0.0
    return pip_angle, ext_ratio


def _finger_states_angle(lm):
    """旋转不变的手指状态检测（多角度鲁棒）。

    综合三个旋转不变指标（按可靠性排序）：
      1. 距离比率 curl_r = |指尖-腕| / |MCP-腕|  (主指标，对2D投影退化鲁棒)
         伸直 > 1.3，弯曲 < 0.9
      2. PIP关节角度 (辅指标，对非共线关节有效)
         伸直 > 145°，弯曲 < 110°
      3. 指尖伸展比 ext_r (补充指标)
         伸直 > 0.70

    返回: (index, middle, ring, little) 各为 0=弯曲, 1=伸直
    """
    def state(mcp, pip, dip, tip):
        pip_ang, ext_r = _finger_curl_metrics(lm, mcp, pip, dip, tip)
        curl_r = _finger_curl_ratio(lm, tip, mcp)

        # 主指标: curl_ratio（对2D投影中共线的弯曲手指也有效）
        if curl_r > 1.3:
            return 1  # 伸直
        if curl_r < 0.9:
            return 0  # 弯曲

        # 辅指标: PIP角度（用于curl_r在0.9~1.3之间的边界情况）
        if pip_ang > 145 and ext_r > 0.70:
            return 1
        return 0

    idx = state(5,  6,  7,  8)
    mid = state(9,  10, 11, 12)
    rin = state(13, 14, 15, 16)
    lit = state(17, 18, 19, 20)
    return idx, mid, rin, lit


# ──────────────────────────────────────────────────────────────────────────────
#  辅助函数（保留兼容）
# ──────────────────────────────────────────────────────────────────────────────

def _finger_curl_ratio(lm_form, tip, mcp):
    """距离比率法判定手指弯曲度（保留兼容，建议用 _finger_curl_metrics）。

    比率 = 指尖到腕距离 / MCP到腕距离
    """
    d_tip = np.linalg.norm(lm_form[tip])
    d_mcp = np.linalg.norm(lm_form[mcp])
    if d_mcp < 1e-6:
        return 0.0
    return d_tip / d_mcp


def _thumb_angle_detect(lm_form):
    """Thumb extension detection via 3-segment joint angle sum.
    Returns True if thumb is fully extended (thumbs-up position).
    """
    def angle_deg(a, b, c):
        ba = a - b; bc = c - b
        nba = np.linalg.norm(ba); nbc = np.linalg.norm(bc)
        if nba < 1e-6 or nbc < 1e-6:
            return 0.0
        return np.degrees(np.arccos(np.clip(np.dot(ba, bc) / (nba * nbc), -1.0, 1.0)))

    a0 = angle_deg(lm_form[0], lm_form[1], lm_form[2])
    a1 = angle_deg(lm_form[1], lm_form[2], lm_form[3])
    a2 = angle_deg(lm_form[2], lm_form[3], lm_form[4])
    total = a0 + a1 + a2

    d2_3 = np.linalg.norm(lm_form[2] - lm_form[3])
    d3_5 = np.linalg.norm(lm_form[3] - lm_form[5])
    if d2_3 < 1e-6:
        return False
    ratio = d3_5 / d2_3

    return total > 460 and ratio > 1.2


def _formulate_landmarks(landmarks):
    """旋转校正：将手部关键点旋转到标准朝向（腕→掌心方向朝上）。

    注意：此函数只做2D平面旋转校正（roll），
    不处理3D旋转（yaw/pitch）。手指状态检测已改用关节角度法，
    不依赖此函数的旋转校正结果。
    """
    xy = landmarks[:, :2] if landmarks.ndim == 2 and landmarks.shape[1] >= 2 else landmarks
    rotation = pi - atan2(
        ((xy[5][0] + xy[9][0] + xy[13][0]) / 3 - xy[0][0]),
        ((xy[5][1] + xy[9][1] + xy[13][1]) / 3 - xy[0][1]),
    )
    rotation = rotation - 2 * pi * floor((rotation + pi) / (2 * pi))
    landmarks_formulated = np.array([
        (x * cos(rotation) + y * sin(rotation), -x * sin(rotation) + y * cos(rotation))
        for x, y in xy
    ])
    landmarks_formulated = landmarks_formulated - landmarks_formulated[0]
    return landmarks_formulated


GESTURE_MATCH_NAMES = (
    '张开手掌', '握拳', '捏合', 'OK', '挥手',
    CONTROL_ENABLE_GESTURE, '食指弯曲', CONTROL_DISABLE_GESTURE,
)


def _ramp(value, low, high):
    if high <= low:
        return float(value >= high)
    return float(np.clip((float(value) - low) / (high - low), 0.0, 1.0))


def _finger_pose_confidence(lm_form, mcp, pip, dip, tip):
    """返回单指的（伸直匹配度, 弯曲匹配度），范围 0..1。"""
    pip_angle, ext_ratio = _finger_curl_metrics(lm_form, mcp, pip, dip, tip)
    curl_ratio = _finger_curl_ratio(lm_form, tip, mcp)
    extended = max(
        _ramp(curl_ratio, 0.95, 1.35),
        min(_ramp(pip_angle, 120.0, 160.0), _ramp(ext_ratio, 0.55, 0.82)),
    )
    curled = max(
        _ramp(1.08 - curl_ratio, 0.0, 0.32),
        min(_ramp(138.0 - pip_angle, 0.0, 48.0),
            _ramp(0.76 - ext_ratio, 0.0, 0.28)),
    )
    return float(extended), float(curled)


def _gesture_match_scores_from_form(lm_form, landmark_scores=None):
    matches = {name: 0.0 for name in GESTURE_MATCH_NAMES}
    hand_ref = float(np.linalg.norm(lm_form[9]))
    if hand_ref <= 1e-9:
        return matches

    idx_ext, idx_curl = _finger_pose_confidence(lm_form, 5, 6, 7, 8)
    mid_ext, mid_curl = _finger_pose_confidence(lm_form, 9, 10, 11, 12)
    rin_ext, rin_curl = _finger_pose_confidence(lm_form, 13, 14, 15, 16)
    lit_ext, lit_curl = _finger_pose_confidence(lm_form, 17, 18, 19, 20)
    thumb_index_ratio = float(np.linalg.norm(lm_form[4] - lm_form[8]) / hand_ref)
    thumb_middle_ratio = float(np.linalg.norm(lm_form[4] - lm_form[12]) / hand_ref)
    separated = _ramp(thumb_index_ratio, 0.28, 0.48)
    index_close = _ramp(0.46 - thumb_index_ratio, 0.0, 0.24)
    middle_close = _ramp(0.46 - thumb_middle_ratio, 0.0, 0.24)
    thumb_direction = _ramp((-float(lm_form[4][1]) / hand_ref), 0.35, 0.75)
    thumb_straight = 1.0 if _thumb_angle_detect(lm_form) else 0.0

    matches['张开手掌'] = min(idx_ext, mid_ext, rin_ext, lit_ext, separated)
    matches['握拳'] = min(idx_curl, mid_curl, rin_curl, lit_curl)
    matches['捏合'] = min(max(index_close, middle_close),
                              max(idx_curl, mid_curl, 0.55))
    matches['OK'] = min(index_close, mid_ext, max(rin_ext, lit_ext))
    matches['挥手'] = matches['张开手掌']
    matches[CONTROL_ENABLE_GESTURE] = min(
        thumb_straight, thumb_direction, separated,
        idx_curl, mid_curl, rin_curl, lit_curl,
    )
    matches['食指弯曲'] = min(idx_curl, mid_ext)
    matches[CONTROL_DISABLE_GESTURE] = min(
        idx_ext, mid_ext, rin_curl, lit_curl)

    if landmark_scores is not None:
        values = np.asarray(landmark_scores, dtype=np.float64).reshape(-1)
        if values.size < 21 or not np.all(np.isfinite(values[:21])):
            return {name: 0.0 for name in GESTURE_MATCH_NAMES}
        quality = float(np.clip(
            0.6 * np.min(values[:21]) + 0.4 * np.mean(values[:21]), 0.0, 1.0))
        matches = {name: float(score * quality) for name, score in matches.items()}
    return matches


def compute_gesture_match_scores(landmarks, scores=None):
    """返回各已支持手势的 0..1 几何匹配度，不改变主分类器的二元返回协议。"""
    points = np.asarray(landmarks, dtype=np.float64)
    if points.ndim == 1 and points.size in (42, 63):
        points = points.reshape(21, points.size // 21)
    if (points.ndim != 2 or points.shape[0] != 21 or points.shape[1] < 2
            or not np.all(np.isfinite(points[:, :2]))):
        return {name: 0.0 for name in GESTURE_MATCH_NAMES}
    return _gesture_match_scores_from_form(_formulate_landmarks(points), scores)


# ──────────────────────────────────────────────────────────────────────────────
#  主分类器
# ──────────────────────────────────────────────────────────────────────────────

def classify_gesture_full(landmarks, prev_hand_gesture, prev_ts, prev_x, prev_y,
                          cur_x, cur_y, cur_ts, trajectory_dx=0.0,
                          scores=None, rotation=-4, hand_z=0, trajectory_dir='Unknown',
                          handness=1, edge_factor=1.0):
    """统一手势分类器（关节角度法版，旋转不变）。

    输入:
        landmarks:   21×3 (x, y, z/conf) — rtmpose_hand 输出的手部关键点
        prev_*:      前一帧的手势/位置/时间 (当前版本未使用，保留接口)
        trajectory_dx: 归一化累计位移 (总路径长度 / CAM_W)
        scores:       21个关键点的置信度 (None 则跳过 P0 降级)
        rotation:     手部整体旋转角度 (弧度；用于手腕原地转动式挥手检测)
        hand_z:       手部 z 坐标（保留接口兼容，归一化分类不再依赖其像素尺度）
        trajectory_dir: 运动方向 (用于挥手检测)

    返回:
        (gesture_cn: str, is_system: bool)
        gesture_cn ∈ {
            张开手掌, 握拳, 捏合, OK, 挥手, 大拇指朝上,
            食指弯曲, 胜利, 无
        }
    """
    landmarks = np.asarray(landmarks, dtype=np.float64)
    if landmarks.ndim == 1 and landmarks.size == 63:
        landmarks = landmarks.reshape(21, 3)
    if landmarks.ndim == 1 and landmarks.size == 42:
        landmarks = landmarks.reshape(21, 2)

    if (landmarks.ndim != 2 or landmarks.shape[0] != 21
            or landmarks.shape[1] < 2
            or not np.all(np.isfinite(landmarks[:, :2]))):
        reset_hand_smoother(handness)
        return '无', False

    # 使用无量纲掌面展开度排除退化关键点，不再依赖固定像素宽度。
    palm_length = float(np.linalg.norm(landmarks[9, :2] - landmarks[0, :2]))
    palm_width = float(np.linalg.norm(landmarks[17, :2] - landmarks[5, :2]))
    if palm_length <= 1e-9 or palm_width <= 1e-9:
        reset_hand_smoother(handness)
        return '无', False
    palm_cross = abs(float(np.cross(
        landmarks[9, :2] - landmarks[0, :2],
        landmarks[17, :2] - landmarks[5, :2],
    )))
    if palm_cross / (palm_length * palm_width) < 0.05:
        reset_hand_smoother(handness)
        return '无', False

    confidence_floor = None
    if scores is not None:
        score_values = np.asarray(scores, dtype=np.float64).reshape(-1)
        if score_values.size < 21 or not np.all(np.isfinite(score_values[:21])):
            get_smoother(handness, reset=True)
            return '无', False
        confidence_floor = float(np.min(score_values[:21]))
        if confidence_floor < 0.20:
            get_smoother(handness, reset=True)
            return '无', False

    # ── Phase 1: OneEuro 时序滤波 ──
    smoother = get_smoother(handness)
    landmarks = smoother.smooth(landmarks, cur_ts)

    lm_form = _formulate_landmarks(landmarks)

    hand_ref = np.linalg.norm(lm_form[9])
    if hand_ref < 0.01:
        hand_ref = 0.1

    # 后续所有距离阈值都以 hand_ref 归一化，不随分辨率改变。
    size_factor = 1.0

    # ── 主检测: 关节角度法（旋转不变）──
    idx, mid, rin, lit = _finger_states_angle(lm_form)

    # 挥手历史只允许完整张掌姿态参与，姿势变化立即清空历史。
    # 两种摆法都算挥手：手在画面里左右平移，或者手腕原地左右转动
    # （很多人实际拜拜时手基本不挪位置，只是转手腕）。
    wave_eligible = (idx == 1 and mid == 1 and rin == 1 and lit == 1)
    is_waving = smoother.update_wave(cur_x, cur_ts, eligible=wave_eligible)
    is_waving = smoother.update_wave_rotation(
        rotation, cur_ts, eligible=wave_eligible) or is_waving

    # ── 每根手指的详细指标（用于严格判定）──
    idx_pip, idx_ext_r = _finger_curl_metrics(lm_form, 5, 6, 7, 8)
    mid_pip, mid_ext_r = _finger_curl_metrics(lm_form, 9, 10, 11, 12)
    rin_pip, rin_ext_r = _finger_curl_metrics(lm_form, 13, 14, 15, 16)
    lit_pip, lit_ext_r = _finger_curl_metrics(lm_form, 17, 18, 19, 20)

    # ── 距离比率（用于状态验证）──
    idx_curl_r = _finger_curl_ratio(lm_form, 8, 5)
    mid_curl_r = _finger_curl_ratio(lm_form, 12, 9)

    gesture = "无"
    is_system = False

    # P2: 拇指关节角度检测
    thumb_extended = _thumb_angle_detect(lm_form)

    # 手部距离已由 hand_ref 抵消；不再用与模型/像素尺度绑定的 z=80 常量。
    z_scale = 1.0

    # ── 拇指与各指尖距离 ──
    thumb_index_dist = np.linalg.norm(lm_form[4] - lm_form[8])
    thumb_middle_dist = np.linalg.norm(lm_form[4] - lm_form[12])

    # ── Phase 2: 捏合专项优化 ──
    # 2a. 迟滞阈值: 进入 < 退出, 防止边界闪烁
    pinch_enter = hand_ref * 0.25 * z_scale * size_factor * edge_factor
    pinch_exit  = hand_ref * 0.35 * z_scale * size_factor * edge_factor
    pinch_loose_enter = hand_ref * 0.40 * z_scale * size_factor * edge_factor
    pinch_loose_exit  = hand_ref * 0.50 * z_scale * size_factor * edge_factor
    thumb_up_y = -hand_ref * 0.45 * z_scale

    # 当前阈值取决于锁存状态 (迟滞)
    if smoother.pinch_active:
        cur_pinch = pinch_exit
        cur_loose = pinch_loose_exit
    else:
        cur_pinch = pinch_enter
        cur_loose = pinch_loose_enter

    # ── 严格伸展 (用于 OK 判定) ──
    mid_clear_ext = (mid == 1) and mid_pip > 155
    rin_clear_ext = (rin == 1) and rin_pip > 155
    lit_clear_ext = (lit == 1) and lit_pip > 155

    # ── 全部弯曲 ──
    all_bent = (idx == 0 and mid == 0 and rin == 0 and lit == 0)

    # 2b. 多指联合判定 (拇指-食指、拇指-中指、食指-中指)
    index_middle_dist = np.linalg.norm(lm_form[8] - lm_form[12])
    fingers_close = sum([
        thumb_index_dist  < cur_pinch,
        thumb_middle_dist < cur_pinch,
        index_middle_dist < cur_pinch * 1.2,
    ])
    multi_finger_pinch = fingers_close >= 2

    # 2c. 指尖速度辅助：换算为“掌长/秒”，避免 300px/s 随分辨率漂移。
    velocities = smoother.get_fingertip_velocity(landmarks, cur_ts)
    fingertip_slow = (
        velocities['thumb'] / hand_ref < 4.0
        and velocities['index'] / hand_ref < 4.0
    )

    # 单指捏合 (保留高灵敏度)
    pinch_index  = thumb_index_dist  < cur_pinch
    pinch_middle = thumb_middle_dist < cur_pinch
    pinch_any    = pinch_index or pinch_middle
    pinch_loose  = (thumb_index_dist  < cur_loose or
                    thumb_middle_dist < cur_loose)

    # 综合捏合判定: 多指 OR (单指 + 速度慢)
    raw_pinch = (multi_finger_pinch or (pinch_any and fingertip_slow)) and not all_bent
    raw_pinch_loose = pinch_loose and not all_bent and \
                      not (idx == 1 and mid == 1 and rin == 1 and lit == 1)

    # 2d. 状态锁存: 进入后至少保持3帧才允许退出
    is_pinch = smoother.update_pinch_state(raw_pinch or raw_pinch_loose)

    match_scores = _gesture_match_scores_from_form(lm_form, scores)

    not_ok_middle = not mid_clear_ext

    # ═══════════════════════════════════════════════════════════════
    # 手势优先级（新）:
    #   P0: 系统手势 (大拇指朝上=开启, 胜利=关闭) — 覆盖一切
    #   P1: 张开手掌 — 4指全伸 + 拇食距大
    #   P2: 捏合 — 拇指碰食指/中指 + 非全弯 + 中指未明确伸直(区分OK)
    #   P3: 握拳 — 全部手指弯曲
    #   P4: OK — 拇食指靠近 + 中指明确伸展
    #   P5: 胜利 (系统手势: 关闭) — 食指+中指伸, 无名指+小指弯
    #   P6: 食指弯曲 → 滚轮 — 食指弯, 其他至少一个伸
    #   default: 无（未明确匹配不会驱动光标或系统动作）
    # ═══════════════════════════════════════════════════════════════

    # ── P0: 系统手势 ──────────────────────────────────────────────
    # 大拇指朝上
    if (thumb_extended
            and lm_form[4][1] < thumb_up_y
            and lm_form[4][1] < lm_form[5][1]
            and idx == 0 and mid == 0 and rin == 0 and lit == 0
            and thumb_index_dist > hand_ref * 0.30
            and match_scores[CONTROL_ENABLE_GESTURE] >= 0.55):
        gesture = CONTROL_ENABLE_GESTURE
        is_system = True
    # 挥手 (非系统手势: 张开手掌 + 左右振荡摆动)
    # WaveDetector 追踪手部 x 位置的方向反转，检测到 ≥4 次有效反转即触发
    elif is_waving and idx == 1 and mid == 1:
        gesture = "挥手"

    # ── P1: 张开手掌 (最高非系统优先级) ──────────────────────────
    # 条件: 4指全伸 + 拇食距 > 0.30*hand_ref (避免与捏合/OK冲突)
    elif (idx == 1 and mid == 1 and rin == 1 and lit == 1
          and thumb_index_dist > hand_ref * 0.30):
        gesture = "张开手掌"

    # ── P2: 捏合 (Phase 2优化: 迟滞+多指+速度+锁存) ────────
    # 使用锁存状态 is_pinch, 已合并松散捏合(P2.5)
    # 与OK的区分: 中指弯→捏合; 中指伸但食指紧密弯曲(curl_r<0.55)→捏合; 否则→OK
    elif (is_pinch
          and not all_bent
          and (not_ok_middle or idx_curl_r < 0.55)):
        gesture = "捏合"

    # ── P3: 握拳 ──────────────────────────────────────────
    # 条件: 全部弯曲 或 中指+无名指明显弯曲
    elif all_bent and match_scores['握拳'] >= 0.55:
        gesture = "握拳"
    # 兜底: 关节角度法判定全弯但未触发 above
    elif idx == 0 and mid == 0 and rin == 0 and lit == 0:
        gesture = "握拳"

    # ── P4: OK ────────────────────────────────────────────
    # 条件: 拇食指靠近 + 中指明确伸展 + (无名指或小指至少一个伸展)
    # OK与捏合的区分: OK时中指明确伸直, 捏合时中指弯曲或半弯
    elif (pinch_index
          and mid_clear_ext
          and (rin_clear_ext or lit_clear_ext)):
        gesture = "OK"
    # 宽松OK: 拇食指靠近 + 中指+无名指都伸展
    elif (pinch_index
          and mid == 1 and rin == 1):
        gesture = "OK"

    # ── P5: 胜利 (系统手势: 关闭手势识别) ────────────────────────
    # 条件: 食指+中指伸, 无名指+小指弯
    elif (idx == 1 and mid == 1 and rin == 0 and lit == 0
          and match_scores[CONTROL_DISABLE_GESTURE] >= 0.55):
        gesture = CONTROL_DISABLE_GESTURE
        is_system = True

    # ── P6: 食指弯曲 → 滚轮 ─────────────────────────────────────
    # 条件: 食指弯, 其他至少一个伸
    elif idx == 0 and mid == 1:
        gesture = "食指弯曲"

    # 删除或模糊手势（三指/四指/摇滚/指向/拇指朝下）保持为“无”。

    # 普通手势可在中等置信度下工作，但系统动作必须来自完整、清晰的手。
    if is_system and confidence_floor is not None and confidence_floor < 0.35:
        return '无', False
    if is_system and edge_factor < 0.80:
        return '无', False

    return gesture, is_system


def compute_finger_states(lm_form):
    """公开接口：返回手指状态字典。
    用于单元测试和外部调用。
    """
    lm_form = np.asarray(lm_form, dtype=np.float64)
    if lm_form.ndim == 1 and lm_form.size == 63:
        lm_form = lm_form.reshape(21, 3)
    if lm_form.ndim == 1 and lm_form.size == 42:
        lm_form = lm_form.reshape(21, 2)
    if lm_form.ndim == 2 and lm_form.shape[0] != 21:
        lm_form = _formulate_landmarks(lm_form)

    idx, mid, rin, lit = _finger_states_angle(lm_form)
    return {
        'index': idx,
        'middle': mid,
        'ring': rin,
        'little': lit,
    }
