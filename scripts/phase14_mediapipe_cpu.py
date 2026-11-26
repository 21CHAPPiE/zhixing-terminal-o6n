#!/usr/bin/env python3
"""Independent CPU experiment; never publishes gestures or enables actions.

Explicit graph options are read from the frozen pbtxt. Implicit calculator
semantics require a separately audited same-version source supplement.
"""
import hashlib
import json
import math
from pathlib import Path
import re
import time

import cv2
import numpy as np


def blocks(text, marker):
    start = 0
    while True:
        found = text.find(marker, start)
        if found < 0:
            return
        begin = text.index('{', found); depth = 1; end = begin+1
        while depth:
            if end>=len(text):raise ValueError('Truncated graph block')
            depth += (text[end] == '{')-(text[end] == '}'); end += 1
        yield text[found:end]
        start = end


def scalar(text, key, default=None):
    m = re.search(r'\b'+re.escape(key)+r':\s*("[^"]*"|[^\s{}]+)', text)
    if not m:
        if default is None:
            raise ValueError('Required graph field missing: '+key)
        return default
    value = m[1].strip('"')
    if value in ('true', 'false'):
        return value == 'true'
    try:
        return float(value) if any(x in value for x in '.eE') else int(value)
    except ValueError:
        return value


def graph_contract(path, source_folder):
    path = Path(path); text = path.read_text(); nodes = list(blocks(text, 'node {'))
    def node(name):
        hits = [n for n in nodes if scalar(n, 'name', '') == name or scalar(n, 'calculator') == name]
        if len(hits) != 1:
            raise ValueError('Ambiguous/missing graph node '+name)
        return hits[0]
    def fields(name, keys):
        n = node(name); return {k: scalar(n, k) for k in keys}
    source = Path(source_folder)/'hand_landmarks_to_rect_calculator.cc'
    implementation = source.read_text()
    subset = re.search(r'kPartialLandmarkIndices\[\]\{([^}]+)\}', implementation, re.S)
    if not subset:
        raise ValueError('Missing audited implementation; never guess tracking indices')
    indices = [int(x) for x in re.findall(r'\d+', subset[1])]
    indices_local = {k: int(re.search(r'constexpr int '+k+r' = (\d+)', implementation)[1])
                     for k in ['kWristJoint', 'kMiddleFingerPIPJoint', 'kIndexFingerPIPJoint', 'kRingFingerPIPJoint']}
    result = dict(graph_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        palm_tensor=fields('palmdetectioncpu__ImageToTensorCalculator', ['output_tensor_width','output_tensor_height']),
        hand_tensor=fields('handlandmarkcpu__ImageToTensorCalculator', ['output_tensor_width','output_tensor_height']),
        anchors=fields('palmdetectioncpu__SsdAnchorsCalculator', ['min_scale','max_scale','anchor_offset_x','anchor_offset_y','num_layers','fixed_anchor_size']),
        detection=fields('palmdetectioncpu__TensorsToDetectionsCalculator', ['num_boxes','num_coords','num_keypoints','keypoint_coord_offset','x_scale','y_scale','w_scale','h_scale','min_score_thresh','score_clipping_thresh','sigmoid_score','reverse_output_order']),
        palm_rotation=fields('palmdetectiondetectiontoroi__DetectionsToRectsCalculator', ['rotation_vector_start_keypoint_index','rotation_vector_end_keypoint_index','rotation_vector_target_angle_degrees']),
        palm_transform=fields('palmdetectiondetectiontoroi__RectTransformationCalculator', ['scale_x','scale_y','shift_y','square_long']),
        tracking_transform=fields('handlandmarklandmarkstoroi__RectTransformationCalculator', ['scale_x','scale_y','shift_y','square_long']),
        landmark=fields('handlandmarkcpu__TensorsToLandmarksCalculator_1', ['num_landmarks','input_image_width','input_image_height','normalize_z']),
        nms_iou=scalar(node('palmdetectioncpu__NonMaxSuppressionCalculator'), 'min_suppression_threshold'),
        association_iou=scalar(node('AssociationNormRectCalculator'), 'min_similarity_threshold'),
        presence=scalar(node('handlandmarkcpu__ThresholdingCalculator'), 'threshold'),
        implementation_supplement=dict(partial_indices=indices, local_indices=indices_local,
          sha256=hashlib.sha256(source.read_bytes()).hexdigest(), source=str(source),
          target_angle_radians=math.pi/2, border_hand='replicate', interpolation='linear',
          anchor_interpolated_scale_aspect_ratio=1.,
          limitation='These implicit implementation details are NOT encoded in graph.pbtxt; strict graph-only provenance is incomplete'))
    anchor_node = node('palmdetectioncpu__SsdAnchorsCalculator')
    result['anchors']['strides'] = [int(x) for x in re.findall(r'\bstrides:\s*(\d+)', anchor_node)]
    result['anchors']['aspect_ratios'] = [float(x) for x in re.findall(r'\baspect_ratios:\s*([\d.]+)', anchor_node)]
    if not result['anchors']['fixed_anchor_size'] or result['anchors']['aspect_ratios'] != [1.]:
        raise ValueError('Only the audited fixed square anchor graph is supported')
    for n in ['palmdetectioncpu__ImageToTensorCalculator','handlandmarkcpu__ImageToTensorCalculator']:
        tensor_node=node(n); ranges=list(blocks(tensor_node,'output_tensor_float_range {'))
        if len(ranges)!=1 or scalar(ranges[0],'min')!=0 or scalar(ranges[0],'max')!=1 or not scalar(tensor_node,'keep_aspect_ratio'):
            raise ValueError('Graph input range/aspect contract differs from audited pipeline')
    if scalar(node('palmdetectioncpu__NonMaxSuppressionCalculator'),'algorithm')!='WEIGHTED':
        raise ValueError('Unsupported graph NMS algorithm')
    return result


def anchors(spec):
    o = spec['anchors']; size = spec['palm_tensor']['output_tensor_width']; result = []
    for stride in dict.fromkeys(o['strides']):
        repeats = o['strides'].count(stride)*(len(o['aspect_ratios'])+1)
        cells = math.ceil(size/stride)
        for y in range(cells):
            for x in range(cells):
                result.extend([((x+o['anchor_offset_x'])/cells,(y+o['anchor_offset_y'])/cells)]*repeats)
    if len(result) != spec['detection']['num_boxes']:
        raise ValueError('Anchor defaults incompatible with graph')
    return np.array(result, dtype=np.float32)


def iou(box, boxes):
    boxes = np.asarray(boxes); low = np.maximum(box[:2], boxes[:, :2]); high = np.minimum(box[2:], boxes[:, 2:])
    inter = np.maximum(high-low, 0).prod(-1)
    area = np.maximum(box[2:]-box[:2], 0).prod()+np.maximum(boxes[:, 2:]-boxes[:, :2], 0).prod(-1)
    return inter/np.maximum(area-inter, 1e-12)


def rect_box(rect):
    c, s = np.asarray(rect[:2]), np.asarray(rect[2:4])/2
    return np.r_[c-s, c+s]


def normalized_angle(value):
    return (value+math.pi) % (2*math.pi)-math.pi


def transformed(rect, options):
    x,y,w,h,a = rect; shift = options['shift_y']
    x -= h*shift*math.sin(a); y += h*shift*math.cos(a)
    if options['square_long']:
        w = h = max(w,h)
    return np.array([x,y,w*options['scale_x'],h*options['scale_y'],a], np.float32)


def warp(rgb, rect, size, border):
    rect = np.asarray(rect, np.float32).copy()
    if rect.shape!=(5,) or not np.isfinite(rect).all() or np.any(rect[2:4]<=0) or size<=0:
        raise ValueError('Invalid ROI; refuse a fabricated network input')
    rect[2:4] = max(rect[2:4])  # keep_aspect_ratio, both graph tensor sizes square
    src = cv2.boxPoints(((float(rect[0]),float(rect[1])),(float(rect[2]),float(rect[3])),float(rect[4]*180/math.pi)))
    dst = np.array([[0,size],[0,0],[size,0],[size,size]], np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    image = cv2.warpPerspective(rgb,matrix,(size,size),flags=cv2.INTER_LINEAR,borderMode=border)
    return image.astype(np.float32)[None]*np.float32(1/255.), rect


class Network:
    def __init__(self, path, kind='tflite', threads=2):
        self.kind = kind; self.last_ms = 0
        if kind == 'tflite':
            from tflite_runtime.interpreter import Interpreter
            self.engine = Interpreter(model_path=str(path), num_threads=threads); self.engine.allocate_tensors()
            self.input = self.engine.get_input_details()[0]; self.outputs = self.engine.get_output_details()
        elif kind == 'onnx':
            import onnxruntime as ort
            options=ort.SessionOptions(); options.intra_op_num_threads=threads; options.inter_op_num_threads=1
            self.engine=ort.InferenceSession(str(path),options,providers=['CPUExecutionProvider'])
        else:
            raise ValueError('Only CPU references allowed before equivalence gate')

    def __call__(self, tensor):
        t=time.perf_counter()
        if self.kind == 'tflite':
            self.engine.set_tensor(self.input['index'],np.ascontiguousarray(tensor,np.float32)); self.engine.invoke()
            result={v['name']:self.engine.get_tensor(v['index']) for v in self.outputs}
        else:
            values=self.engine.run(None,{self.engine.get_inputs()[0].name:tensor})
            result={v.name:x for v,x in zip(self.engine.get_outputs(),values)}
        self.last_ms=(time.perf_counter()-t)*1000
        return result


class IndependentHands:
    shadow_only = True
    def __init__(self, spec, models, backend='tflite', max_hands=2, capture=None):
        self.spec=spec; self.max_hands=max_hands; self.previous=[]; self.capture=capture
        suffix='tflite' if backend=='tflite' else 'onnx'
        self.palm=Network(Path(models)/('palm_detection_lite.'+suffix),backend)
        self.hand=Network(Path(models)/('hand_landmark_lite.'+suffix),backend)
        self.anchors=anchors(spec)

    def detect(self,rgb):
        o=self.spec['detection']; h,w=rgb.shape[:2]; size=self.spec['palm_tensor']['output_tensor_width']
        tensor, padded=warp(rgb,[w/2,h/2,w,h,0],size,cv2.BORDER_CONSTANT)
        if self.capture is not None:self.capture('palm',tensor)
        out=self.palm(tensor); raw=out['Identity'][0]; logit=out['Identity_1'][0,:,0]
        scores=1/(1+np.exp(-np.clip(logit,-o['score_clipping_thresh'],o['score_clipping_thresh'])))
        mask=scores>=o['min_score_thresh']; raw=raw[mask]; scores=scores[mask]; anchor=self.anchors[mask]
        centers=raw[:,:2]/[o['x_scale'],o['y_scale']]+anchor
        wh=raw[:,2:4]/[o['w_scale'],o['h_scale']]
        boxes=np.c_[centers-wh/2,centers+wh/2]
        kpts=raw[:,o['keypoint_coord_offset']:].reshape(-1,o['num_keypoints'],2)/[o['x_scale'],o['y_scale']]+anchor[:,None]
        order=np.argsort(-scores); detections=[]
        while len(order):
            overlap=iou(boxes[order[0]], boxes[order])>self.spec['nms_iou']
            group=order[overlap]; weights=scores[group]; norm=weights.sum()
            box=(boxes[group]*weights[:,None]).sum(0)/norm
            points=(kpts[group]*weights[:,None,None]).sum(0)/norm
            detections.append((box,points)); order=order[~overlap]
        rois=[]; r=self.spec['palm_rotation']
        for box,points in detections[:self.max_hands]:
            # Convert padded tensor normalized coordinates back to source pixels.
            box=box*max(w,h)+np.array([w/2-max(w,h)/2,h/2-max(w,h)/2]*2)
            points=points*max(w,h)+np.array([w/2-max(w,h)/2,h/2-max(w,h)/2])
            delta=points[r['rotation_vector_end_keypoint_index']]-points[r['rotation_vector_start_keypoint_index']]
            angle=normalized_angle(math.radians(r['rotation_vector_target_angle_degrees'])-math.atan2(-delta[1],delta[0]))
            rois.append(transformed([*(box[:2]+box[2:])/2,*(box[2:]-box[:2]),angle],self.spec['palm_transform']))
        return rois

    def roi_from_landmarks(self,xy):
        s=self.spec['implementation_supplement']; p=xy[s['partial_indices']]; idx=s['local_indices']
        wrist=p[idx['kWristJoint']]
        tip=((p[idx['kIndexFingerPIPJoint']]+p[idx['kRingFingerPIPJoint']])/2+p[idx['kMiddleFingerPIPJoint']])/2
        delta=tip-wrist; a=normalized_angle(s['target_angle_radians']-math.atan2(-delta[1],delta[0]))
        center=(p.max(0)+p.min(0))/2; c,si=math.cos(a),math.sin(a)
        rot=np.array([[c,-si],[si,c]]); local=(p-center)@rot
        low,high=local.min(0),local.max(0); final=(low+high)/2@rot.T+center
        return transformed([*final,*(high-low),a],self.spec['tracking_transform'])

    def process(self,bgr):
        t=time.perf_counter(); meters={}; rgb=cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB)
        meters['color_ms']=(time.perf_counter()-t)*1000
        detected=len(self.previous)<self.max_hands; t=time.perf_counter()
        rois=self.detect(rgb) if detected else []
        meters['palm_total_ms']=(time.perf_counter()-t)*1000
        meters['palm_inference_ms']=self.palm.last_ms if detected else 0
        # Later input stream (previous ROI) has higher priority in native association.
        for rect in self.previous:
            rois=[r for r in rois if iou(rect_box(rect),np.array([rect_box(r)]))[0]<=self.spec['association_iou']]
            rois.append(rect)
        self.last_rois=[r.copy() for r in rois]; self.last_palm_ran=detected; self.last_presence=[]
        results=[]; previous=[]; meters.update(roi_ms=0.,landmark_ms=0.,postprocess_ms=0.)
        for rect in rois:
            t=time.perf_counter(); tensor,padded=warp(rgb,rect,self.spec['hand_tensor']['output_tensor_width'],cv2.BORDER_REPLICATE)
            meters['roi_ms']+=(time.perf_counter()-t)*1000
            if self.capture is not None:self.capture('landmark',tensor)
            out=self.hand(tensor); meters['landmark_ms']+=self.hand.last_ms
            t=time.perf_counter(); presence=float(out['Identity_1'][0,0]); self.last_presence.append(presence)
            if presence<=self.spec['presence']:continue
            raw=out['Identity'].reshape(21,3); o=self.spec['landmark']; norm=raw.copy()
            norm[:,0]/=o['input_image_width']; norm[:,1]/=o['input_image_height']
            norm[:,2]/=o['input_image_width']*o['normalize_z']
            c,si=math.cos(padded[4]),math.sin(padded[4]); rot=np.array([[c,-si],[si,c]])
            xy=(norm[:,:2]-.5)*padded[2:4]; xy=xy@rot.T+padded[:2]
            # Match original tracker's stored XY pixels and its unusual z scaling.
            points=np.c_[xy,norm[:,2]*padded[2]/bgr.shape[1]]
            probability=float(out['Identity_2'][0,0]); model_label='Left' if probability>=.5 else 'Right'
            results.append(dict(points=points.tolist(),handness=int(model_label=='Left'),
                                handedness_probability_left=probability,presence=presence,roi=rect.tolist()))
            previous.append(self.roi_from_landmarks(xy)); meters['postprocess_ms']+=(time.perf_counter()-t)*1000
        self.previous=previous
        return results,dict(**meters,palm_ran=detected)
