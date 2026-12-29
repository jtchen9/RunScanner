#!/usr/bin/env python3
import argparse
import sys
import time
from pathlib import Path

import cv2


DEFAULT_CAMERA_INDEX = 0
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 720
DEFAULT_WARMUP_SEC = 1.0


def capture_snapshot(
    output_path: str,
    camera_index: int = DEFAULT_CAMERA_INDEX,
    video_dev: str = "",
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    warmup_sec: float = DEFAULT_WARMUP_SEC,
) -> dict:
    out = Path(output_path)

    cap_src = video_dev if video_dev else camera_index
    cap = cv2.VideoCapture(cap_src)
    if not cap.isOpened():
        return {
            "ok": False,
            "error": f"cannot_open_camera_{cap_src}",
            "output_path": str(out),
        }

    try:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)

        # Let webcam settle a bit
        time.sleep(warmup_sec)

        # Read a few frames and keep the latest one
        frame = None
        for _ in range(5):
            ret, img = cap.read()
            if ret and img is not None:
                frame = img
            time.sleep(0.05)

        if frame is None:
            return {
                "ok": False,
                "error": "frame_read_failed",
                "output_path": str(out),
            }

        out.parent.mkdir(parents=True, exist_ok=True)
        ok = cv2.imwrite(str(out), frame)
        if not ok:
            return {
                "ok": False,
                "error": "image_write_failed",
                "output_path": str(out),
            }

        return {
            "ok": True,
            "error": "",
            "output_path": str(out),
            "width": int(frame.shape[1]),
            "height": int(frame.shape[0]),
        }

    finally:
        cap.release()
        time.sleep(0.3)
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass



def capture_series(cap, profile, detector, output_path, pause=time.sleep):
    """Read and analyze in the same session. Parent bounds blocking device calls."""
    import numpy as np
    from config import C2_READ_LIMIT, C2_SCENE_RMS, C2_MIN_TAGS
    from robot.mobility.apriltag_snapshot_pose import measure_frame, aggregate

    start = time.monotonic()
    diag = dict(reads=0, successful=0, resets=0, ippe_failures=0, recovery=False)
    stable, observations = [], []
    previous = None
    for attempt in range(C2_READ_LIMIT):
        diag["reads"] += 1
        ok, image = cap.read()
        pause(.05)
        if not ok or image is None:
            continue
        if image.shape[:2] != (profile["height"], profile["width"]):
            raise ValueError("camera resolution differs from calibration profile")
        diag["successful"] += 1
        if diag["successful"] <= 2:
            continue
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA).astype(float)
        small = (small-small.mean()) / max(small.std(), 1e-6)
        if previous is not None and np.sqrt(np.mean((previous-small)**2)) > C2_SCENE_RMS:
            diag["resets"] += 1
            if diag["recovery"]:
                break  # never combine observations across a scene change
            stable.clear()
        previous = small
        stable.append(gray)
        if len(stable) < 3:
            continue
        if len(stable) == 3:
            observations = [measure_frame(g, detector, profile, diag) for g in stable]
            tags, audit = aggregate(observations)
            partial = any(a["accepted"] == 0 for a in audit.values())
            if partial or len(tags) < C2_MIN_TAGS:
                diag.update(recovery=True, partial=partial, sparse=len(tags)<C2_MIN_TAGS)
                continue
        else:
            observations.append(measure_frame(gray, detector, profile, diag))
            if len(stable) < 5:
                continue
            tags, audit = aggregate(observations)
        if not cv2.imwrite(str(output_path), image):
            raise OSError("snapshot write failed")
        diag.update(discarded=diag["successful"]-len(stable), tags=audit,
                    elapsed_ms=round(1000*(time.monotonic()-start), 2))
        return dict(ok=True, error="", tags=tags, count=len(tags), camera_role=profile["camera_role"],
                    image_path=str(output_path), image_width=profile["width"],
                    image_height=profile["height"], c2=diag,
                    camera_params={k: profile[k] for k in ("fx","fy","cx","cy","tag_size_m")})
    raise RuntimeError(f"no complete stable window: {diag}")


def run_series(role, output_path, keepalive):
    import json
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from config import get_apriltag_camera_profile
    from pupil_apriltags import Detector
    profile = get_apriltag_camera_profile(role)
    cap = cv2.VideoCapture(profile["video_dev"], cv2.CAP_V4L2)
    try:
        if not cap.isOpened():
            print(json.dumps(dict(ok=False, error="camera_busy")))
            return 2
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, profile["width"])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, profile["height"])
        time.sleep(DEFAULT_WARMUP_SEC)
        detector = Detector(families="tag36h11", nthreads=1, quad_decimate=1.0,
                            quad_sigma=0., refine_edges=1, decode_sharpening=.25)
        keepalive.append(detector)
        print(json.dumps(capture_series(cap, profile, detector, output_path), allow_nan=False))
        return 0
    finally:
        cap.release()


def main():
    if sys.argv[1:2] == ["--series"]:
        # A single-use worker owns the native detector. Some pupil builds
        # crash while freeing the tag family before the detector. Release the
        # camera explicitly, flush the result and let the OS reclaim native state.
        import os
        import traceback
        keepalive = []
        try:
            status = run_series(*sys.argv[2:], keepalive)
        except Exception:
            traceback.print_exc()
            status = 1
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(status)
    ap = argparse.ArgumentParser()
    ap.add_argument("output_path", help="Path to save snapshot image")
    ap.add_argument("--camera-index", type=int, default=DEFAULT_CAMERA_INDEX)
    ap.add_argument("--video-dev", default="")    
    ap.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    ap.add_argument("--height", type=int, default=DEFAULT_HEIGHT)
    ap.add_argument("--warmup-sec", type=float, default=DEFAULT_WARMUP_SEC)
    args = ap.parse_args()

    result = capture_snapshot(
        output_path=args.output_path,
        camera_index=args.camera_index,
        video_dev=args.video_dev,
        width=args.width,
        height=args.height,
        warmup_sec=args.warmup_sec,
    )

    import json
    ...
    if result["ok"]:
        print(json.dumps(result, ensure_ascii=False))
        raise SystemExit(0)
    else:
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
    