#!/usr/bin/env python3
"""Run every frame of a recording through AprilTag detection and pose estimation.

For comparing machines, or detector paths, on identical frames. Unlike the
"replay" capture, this reads frames in order and processes each exactly once,
with no NetworkTables and no frame dropping, so two runs of the same recording
can be compared frame by frame. See claude/NUC-EVALUATION.md, step 3.

  # One row per frame: tags, corners, pose, and how long detection took
  python tools/replay_detections.py run --video replay/northstar_BL_..._q2.mkv \\
      --camera-id 40708556 --layout 2026-official.json --out bl-nuc.csv

  # Compare two runs
  python tools/replay_detections.py compare bl-mac-metal.csv bl-nuc.csv

Run from the repository root, in the same venv as Northstar. On the Mac, set
NORTHSTAR_ARUCO_CPU=1 to time the CPU threshold instead of Metal.
"""

import argparse
import csv
import json
import os
import statistics
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import cv2  # noqa: E402
import numpy  # noqa: E402

COLUMNS = [
    "frame",
    "detect_ms",
    "pose_ms",
    "tag_ids",
    "corners",
    "pose_0",
    "error_0",
    "pose_1",
    "error_1",
]


def _pose_fields(pose):
    if pose is None:
        return ""
    t = pose.translation()
    q = pose.rotation().getQuaternion()
    return " ".join(f"{v:.6f}" for v in (t.X(), t.Y(), t.Z(), q.W(), q.X(), q.Y(), q.Z()))


def _load_layout(path):
    """Accept both the 2026 ("tags") and 2027 ("field-tags") layout schemas."""
    with open(path) as f:
        layout = json.load(f)
    tags = layout.get("field-tags", layout.get("tags"))
    if not isinstance(tags, list):
        sys.exit(f"{path} has neither a 'field-tags' nor a 'tags' list")
    return {"tags": tags}


def run(args):
    from config.config import ConfigStore, LocalConfig, RemoteConfig, center_image_roi
    from config.ConfigSource import CalibrationConfigSource
    from pipeline.CameraPoseEstimator import MultiTargetCameraPoseEstimator

    if args.detector == "aruco_max":
        from pipeline.FiducialDetector import ArucoMaxFiducialDetector as Detector
    else:
        from pipeline.FiducialDetector import ArucoFiducialDetector as Detector

    config = ConfigStore(LocalConfig(), RemoteConfig())
    config.local_config.calibration_folder = os.path.join(REPO, "cameras", "calibrations")
    config.remote_config.camera_id = str(args.camera_id)
    CalibrationConfigSource().update(config)
    if not config.local_config.has_calibration:
        sys.exit(f"No usable calibration for camera {args.camera_id}")
    config.remote_config.tag_layout = _load_layout(args.layout)
    config.remote_config.fiducial_size_m = args.tag_size

    video = cv2.VideoCapture(args.video)
    if not video.isOpened():
        sys.exit(f"Can't open {args.video}")

    detector = Detector(cv2.aruco.DICT_APRILTAG_36h11)
    estimator = MultiTargetCameraPoseEstimator()
    time_string = time.strftime("%Y-%m-%d %H:%M:%S")

    detect_times = []
    frames_with_tags = 0
    frame_index = -1
    wall_start = time.perf_counter()
    with open(args.out, "w", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(COLUMNS)
        while True:
            success, image = video.read()
            if not success:
                break
            frame_index += 1
            if frame_index < args.start:
                continue
            if args.frames and frame_index >= args.start + args.frames:
                break
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image
            if frame_index == args.start:
                height, width = gray.shape
                center_image_roi(config.local_config, width, height, time_string)

            start = time.perf_counter()
            observations = detector.detect_fiducials(gray, config)
            detected = time.perf_counter()
            pose = estimator.solve_camera_pose(observations, config)
            solved = time.perf_counter()

            observations = sorted(observations, key=lambda o: o.tag_id)
            detect_ms = (detected - start) * 1000
            detect_times.append(detect_ms)
            if observations:
                frames_with_tags += 1
            writer.writerow(
                [
                    frame_index,
                    f"{detect_ms:.3f}",
                    f"{(solved - detected) * 1000:.3f}",
                    " ".join(str(int(o.tag_id)) for o in observations),
                    ";".join(
                        " ".join(f"{v:.4f}" for v in numpy.asarray(o.corners, dtype=float).reshape(-1))
                        for o in observations
                    ),
                    _pose_fields(pose.pose_0) if pose else "",
                    f"{pose.error_0:.6f}" if pose else "",
                    _pose_fields(pose.pose_1) if pose else "",
                    f"{pose.error_1:.6f}" if pose and pose.error_1 is not None else "",
                ]
            )
            if len(detect_times) % 1000 == 0:
                print(f"{len(detect_times)} frames", file=sys.stderr)

    wall = time.perf_counter() - wall_start
    if not detect_times:
        sys.exit("No frames were processed")
    detect_times.sort()
    print(f"{args.video}: {len(detect_times)} frames in {wall:.1f} s, {frames_with_tags} with tags")
    print(
        "Detection time per frame: "
        f"mean {statistics.fmean(detect_times):.2f} ms, "
        f"median {detect_times[len(detect_times) // 2]:.2f} ms, "
        f"p95 {detect_times[int(len(detect_times) * 0.95)]:.2f} ms"
    )
    print(f"Wrote {args.out}")


def _read(path):
    with open(path, newline="") as f:
        return {int(row["frame"]): row for row in csv.DictReader(f)}


def _corners(row):
    return [numpy.array([float(v) for v in tag.split()]) for tag in row["corners"].split(";") if tag]


def _position(field):
    return numpy.array([float(v) for v in field.split()[:3]]) if field else None


def _percentile(values, fraction):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * fraction))]


def compare(args):
    a, b = _read(args.a), _read(args.b)
    frames = sorted(set(a) & set(b))
    if not frames:
        sys.exit("The two files have no frames in common")

    same_tags = 0
    differing = []
    corner_diffs = []  # largest corner difference per frame, px
    pose_diffs = []  # camera position difference per frame, mm
    for frame in frames:
        ra, rb = a[frame], b[frame]
        if ra["tag_ids"] != rb["tag_ids"]:
            differing.append((frame, ra["tag_ids"], rb["tag_ids"]))
            continue
        same_tags += 1
        if not ra["tag_ids"]:
            continue
        corner_diffs.append(max(float(numpy.max(numpy.abs(x - y))) for x, y in zip(_corners(ra), _corners(rb))))
        # A single tag gives two candidate poses whose order can swap, so take the closer pairing
        pa = [p for p in (_position(ra["pose_0"]), _position(ra["pose_1"])) if p is not None]
        pb = [p for p in (_position(rb["pose_0"]), _position(rb["pose_1"])) if p is not None]
        if pa and pb:
            pose_diffs.append(min(float(numpy.linalg.norm(x - y)) for x in pa[:1] for y in pb) * 1000)

    print(f"A: {args.a}\nB: {args.b}")
    print(f"Frames compared: {len(frames)} (A has {len(a)}, B has {len(b)})")
    print(f"Same tag IDs: {same_tags} ({100 * same_tags / len(frames):.3f} %)")
    if differing:
        print(f"Different tag IDs in {len(differing)} frames; the first few (frame: A | B):")
        for frame, ta, tb in differing[:10]:
            print(f"  {frame}: {ta or '-'} | {tb or '-'}")
    if corner_diffs:
        within = sum(d <= args.corner_tolerance for d in corner_diffs)
        print(
            f"Largest corner difference per frame, over {len(corner_diffs)} frames with tags: "
            f"median {statistics.median(corner_diffs):.4f} px, p99 {_percentile(corner_diffs, 0.99):.4f} px, "
            f"max {max(corner_diffs):.4f} px; "
            f"within {args.corner_tolerance} px in {100 * within / len(corner_diffs):.3f} %"
        )
    if pose_diffs:
        print(
            f"Camera position difference: median {statistics.median(pose_diffs):.2f} mm, "
            f"p99 {_percentile(pose_diffs, 0.99):.2f} mm, max {max(pose_diffs):.2f} mm"
        )
    for name, rows in (("A", a), ("B", b)):
        times = [float(rows[f]["detect_ms"]) for f in frames]
        print(
            f"{name} detection time: mean {statistics.fmean(times):.2f} ms, "
            f"median {statistics.median(times):.2f} ms, p95 {_percentile(times, 0.95):.2f} ms"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    run_parser = commands.add_parser("run", help="Detect tags in every frame of a recording and write a CSV")
    run_parser.add_argument("--video", required=True, help="Recording to read, e.g. a *_raw_*.mkv")
    run_parser.add_argument("--camera-id", required=True, help="Serial of the camera that made the recording")
    run_parser.add_argument("--layout", required=True, help="AprilTag layout JSON the robot used")
    run_parser.add_argument("--tag-size", type=float, default=0.1651, help="Tag size in meters (default 0.1651)")
    run_parser.add_argument("--out", required=True, help="CSV to write")
    run_parser.add_argument("--start", type=int, default=0, help="First frame to process")
    run_parser.add_argument("--frames", type=int, default=0, help="How many frames to process (default: all)")
    run_parser.add_argument(
        "--detector",
        choices=["aruco_max", "opencv"],
        default="aruco_max",
        help="aruco_max (what Northstar runs), or OpenCV's detector for trying the script where aruco_max isn't built",
    )
    run_parser.set_defaults(func=run)

    compare_parser = commands.add_parser("compare", help="Compare two CSVs from 'run'")
    compare_parser.add_argument("a")
    compare_parser.add_argument("b")
    compare_parser.add_argument("--corner-tolerance", type=float, default=0.1, help="Pixels (default 0.1)")
    compare_parser.set_defaults(func=compare)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
