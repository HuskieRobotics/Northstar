"""Compare aruco_max's corner refinement with edge lines on recorded video.

Recordings have no ground truth, so this reports two things for each video:

- how far aruco_max's corners, refined with cornerSubPix, are from the
  edge-line corners, toward the tag's center (negative is inward);
- for frames with two or more tags, the reprojection error of the multi-tag
  pose solved from each method's corners. Corners that match the tags' true
  geometry fit the layout better.

Example, for BL at Roboteer Rumble, where the image sat 8 px up and left of
the calibration's image (refer to "Cropped cameras" in the README):

    python3 utils/compare_corner_refinement.py \\
        --calibration cameras/calibrations/calibration40708556.yml \\
        --principal-point-shift 8 8 --layout 2026-official.json \\
        northstar_BL_20261024_154753_raw_iltrr_e6.mkv

aruco_max must be importable (refer to aruco_max_cpp/install.sh). Where it isn't,
--detector opencv uses OpenCV's detector with the same cornerSubPix call and
window rule as aruco_max instead.
"""

import argparse
import json
import os
import sys

import cv2
import numpy

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pipeline.CornerRefinement import refine_corners_with_edge_lines  # noqa: E402


def opencv_subpix(gray, corners):
    """cornerSubPix with aruco_max's window: half the perimeter / 106.6 px, from 1 to 5 px."""
    perimeter = sum(numpy.linalg.norm(corners[i] - corners[(i + 1) % 4]) for i in range(4))
    half = max(1, min(5, int(perimeter / 106.6)))
    criteria = (cv2.TERM_CRITERIA_MAX_ITER | cv2.TERM_CRITERIA_EPS, 30, 0.01)
    refined = cv2.cornerSubPix(gray, corners.reshape(-1, 1, 2).astype(numpy.float32).copy(), (half, half), (-1, -1), criteria)
    return refined.reshape(4, 2)


def tag_corner_points(layout, tag_id, size):
    """The tag's corners in OpenCV field coordinates, ordered as MultiTargetCameraPoseEstimator orders them."""
    tag = layout[tag_id]
    translation = tag["pose"]["translation"]
    q = tag["pose"]["rotation"]["quaternion"]
    w, x, y, z = q["W"], q["X"], q["Y"], q["Z"]
    rotation = numpy.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )
    center = numpy.array([translation["x"], translation["y"], translation["z"]])
    points = []
    for dy, dz in ((size / 2, -size / 2), (-size / 2, -size / 2), (-size / 2, size / 2), (size / 2, size / 2)):
        field = center + rotation @ numpy.array([0.0, dy, dz])
        points.append([-field[1], -field[2], field[0]])
    return points


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("videos", nargs="+")
    parser.add_argument("--calibration", required=True, help="the camera's calibration<serial>.yml")
    parser.add_argument(
        "--principal-point-shift",
        nargs=2,
        type=float,
        default=(0.0, 0.0),
        metavar=("DX", "DY"),
        help="pixels to add to the calibration's principal point for the recorded image",
    )
    parser.add_argument("--layout", required=True, help="the AprilTag layout JSON the robot used")
    parser.add_argument("--tag-size", type=float, default=0.1651, help="the black square's width in meters")
    parser.add_argument("--every", type=int, default=2, help="use every Nth frame")
    parser.add_argument("--max-frames", type=int, default=0, help="frames to read from each video (0 for all)")
    parser.add_argument(
        "--detector",
        choices=("aruco_max", "opencv"),
        default="aruco_max",
        help="aruco_max, as Northstar runs, or OpenCV's detector with aruco_max's cornerSubPix",
    )
    args = parser.parse_args()

    calibration = cv2.FileStorage(args.calibration, cv2.FILE_STORAGE_READ)
    camera_matrix = calibration.getNode("camera_matrix").mat()
    distortion = calibration.getNode("distortion_coefficients").mat()
    camera_matrix[0, 2] += args.principal_point_shift[0]
    camera_matrix[1, 2] += args.principal_point_shift[1]
    layout_json = json.load(open(args.layout))
    layout = {int(tag["ID"]): tag for tag in layout_json.get("field-tags", layout_json.get("tags", []))}
    if args.detector == "aruco_max":
        import aruco_max

        aruco_max_detector = aruco_max.ArucoMaxDetector(cv2.aruco.DICT_APRILTAG_36h11)

        def detect(gray):
            """aruco_max's corners, already refined with cornerSubPix"""
            corners, ids = aruco_max_detector.detect(gray)
            return [corner.reshape(4, 2) for corner in corners], [int(tag_id) for tag_id in ids]

    else:
        opencv_detector = cv2.aruco.ArucoDetector(
            cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11), cv2.aruco.DetectorParameters()
        )

        def detect(gray):
            corners, ids, _ = opencv_detector.detectMarkers(gray)
            if ids is None:
                return [], []
            refined = [opencv_subpix(gray, corner.reshape(4, 2)) for corner in corners]
            return refined, [int(tag_id) for tag_id in ids.flatten()]

    for path in args.videos:
        video = cv2.VideoCapture(path)
        inward, reprojection, kept, tags, frame_number = [], {"subpix": [], "edge_lines": []}, 0, 0, 0
        while args.max_frames <= 0 or frame_number < args.max_frames:
            ok, frame = video.read()
            if not ok:
                break
            frame_number += 1
            if frame_number % args.every:
                continue
            gray = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            corners, ids = detect(gray)
            if not ids:
                continue
            gray_float = gray.astype(numpy.float32)
            per_method, tag_ids = {"subpix": [], "edge_lines": []}, []
            for subpix, tag_id in zip(corners, ids):
                if tag_id not in layout:
                    continue
                edge = refine_corners_with_edge_lines(
                    gray_float, subpix.reshape(1, 4, 2).astype(numpy.float32), camera_matrix, distortion
                )
                tags += 1
                if edge is None:
                    kept += 1
                    edge = subpix
                edge = edge.reshape(4, 2)
                center = edge.mean(axis=0)
                inward.append(
                    numpy.mean(
                        [numpy.dot(subpix[k] - edge[k], (edge[k] - center) / numpy.linalg.norm(edge[k] - center)) for k in range(4)]
                    )
                )
                per_method["subpix"].append(subpix)
                per_method["edge_lines"].append(edge)
                tag_ids.append(int(tag_id))
            if len(tag_ids) >= 2:
                object_points = numpy.array(sum((tag_corner_points(layout, t, args.tag_size) for t in tag_ids), []))
                for method, image_corners in per_method.items():
                    _, _, _, errors = cv2.solvePnPGeneric(
                        object_points,
                        numpy.concatenate(image_corners).astype(numpy.float64),
                        camera_matrix,
                        distortion,
                        flags=cv2.SOLVEPNP_SQPNP,
                    )
                    reprojection[method].append(float(errors[0][0]))

        print(os.path.basename(path))
        print(f"  {tags} tags; edge lines kept aruco_max's corners for {kept}")
        if inward:
            print(f"  cornerSubPix relative to edge lines: median {numpy.median(inward):+.3f} px (negative is inward)")
        subpix_errors, edge_errors = numpy.array(reprojection["subpix"]), numpy.array(reprojection["edge_lines"])
        if len(subpix_errors):
            print(
                f"  {len(subpix_errors)} multi-tag frames: median reprojection error {numpy.median(subpix_errors):.3f} px "
                f"with subpix, {numpy.median(edge_errors):.3f} px with edge lines; edge lines lower in "
                f"{numpy.mean(edge_errors < subpix_errors) * 100:.0f}% of frames"
            )


if __name__ == "__main__":
    main()
