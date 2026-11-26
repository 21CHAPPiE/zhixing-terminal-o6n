#!/usr/bin/env python3
"""Build disjoint-source augmented handpose calibration, not an accuracy set."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase14_handpose_experiment import digest, preprocess, square_roi


def check_disjoint(source_sha, pixel_sha, evaluation):
    if source_sha == evaluation['video_sha256']:
        raise ValueError('Calibration source is the evaluation video, even if renamed')
    if pixel_sha in set(evaluation['decoded_frame_sha256']):
        raise ValueError('Calibration frame is from evaluation video')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--sources', required=True)
    ap.add_argument('--evaluation', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--count', type=int, default=300)
    ap.add_argument('--seed', type=int, default=14027)
    args = ap.parse_args()
    if args.count < 300:
        raise ValueError('At least 300 augmented examples required')
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    evaluation = json.loads(Path(args.evaluation).read_text())
    sources = Path(args.sources)
    downloaded = json.loads((sources/'download.json').read_text())
    import mediapipe as mp
    cv2.setNumThreads(1)
    hands, source_info = [], []
    with mp.solutions.hands.Hands(static_image_mode=True, max_num_hands=2,
                                  model_complexity=0, min_detection_confidence=.5) as detector:
        for item in downloaded:
            if 'error' in item:
                continue
            path = sources/item['name']; image = cv2.imread(str(path))
            if image is None:
                raise ValueError('Cannot decode '+str(path))
            sha = digest(path); pixels = hashlib.sha256(image.tobytes()).hexdigest()
            check_disjoint(sha, pixels, evaluation)
            result = detector.process(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
            landmarks = []
            for points in result.multi_hand_landmarks or []:
                p = np.array([[v.x*image.shape[1], v.y*image.shape[0]] for v in points.landmark])
                hands.append((item['name'], image, p)); landmarks.append(p.tolist())
            source_info.append(dict(**item, pixel_sha256=pixels, shape=list(image.shape),
                                    landmarks=landmarks, detector='MediaPipe 0.10.15 hands lite static'))
    if not hands:
        raise RuntimeError('No detected calibration hands; no fabricated crops')
    rgb = np.lib.format.open_memmap(out/'cal_rgb01.npy', mode='w+', dtype=np.float32,
                                    shape=(args.count, 3, 256, 256))
    bgr = np.lib.format.open_memmap(out/'cal_raw_bgr.npy', mode='w+', dtype=np.float32,
                                    shape=(args.count, 3, 256, 256))
    bgr01 = np.lib.format.open_memmap(out/'cal_bgr01.npy', mode='w+', dtype=np.float32,
                                      shape=(args.count, 3, 256, 256))
    eval_inputs = np.load(Path(args.evaluation).parent/'cix-inputs.npy', mmap_mode='r')
    forbidden = {hashlib.sha256(x.tobytes()).hexdigest() for x in eval_inputs}
    rng = np.random.default_rng(args.seed); rows = []; seen = set()
    attempts = 0
    while len(rows) < args.count:
        attempts += 1
        if attempts > args.count*50:
            raise ValueError('Insufficient distinct crops after bounded augmentation; add sources')
        i = len(rows)
        name, image, points = hands[int(rng.integers(len(hands)))]
        factor = float(rng.uniform(1.10, 1.35)); jitter = rng.uniform(-.03, .03, 2)
        roi, _ = square_roi(points, image.shape, factor, jitter)
        x1, y1, x2, y2 = roi; crop = image[y1:y2, x1:x2]
        mirror = bool(rng.random() < .5)
        if mirror:
            crop = crop[:, ::-1]
        ci = preprocess(crop, 'cix')[0]; raw = preprocess(crop, 'raw_bgr')[0]
        sha = hashlib.sha256(ci.tobytes()).hexdigest()
        if sha in forbidden:
            raise ValueError('Evaluation tensor leakage')
        if sha in seen:
            continue  # Clipping can collapse distinct augmentation draws to one crop.
        seen.add(sha); rgb[i] = ci; bgr[i] = raw; bgr01[i] = raw/255.
        rows.append(dict(index=i, source=name, roi=roi, expansion=factor,
                         jitter_fraction=jitter.tolist(), mirror=mirror, cix_tensor_sha256=sha))
    rgb.flush(); bgr.flush(); bgr01.flush()
    manifest = dict(samples=args.count, seed=args.seed, augmentation_attempts=attempts,
                    duplicate_draws_rejected=attempts-args.count, independent_source_images=len(source_info),
                    detected_source_hands=len(hands), sources=source_info, rows=rows,
                    evaluation_video_sha256=evaluation['video_sha256'], disjoint_checks_passed=True,
                    limitations='300 augmented crops, NOT 300 independent images; diagnostic calibration only; public asset redistribution license needs deployment review',
                    files={p.name: dict(bytes=p.stat().st_size, sha256=digest(p)) for p in [out/'cal_rgb01.npy', out/'cal_raw_bgr.npy', out/'cal_bgr01.npy']})
    (out/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print(json.dumps({k: manifest[k] for k in ['samples', 'independent_source_images', 'detected_source_hands', 'files']}, indent=2))


if __name__ == '__main__':
    main()
