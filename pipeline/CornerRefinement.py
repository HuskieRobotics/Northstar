"""Refine AprilTag corners by fitting a line to each edge of the tag's black square.

aruco_max refines each corner with cv::cornerSubPix, which looks for the point
that every image gradient in a small window around the corner points across.
That suits a checkerboard's corner, but a tag's corner has other edges inside
the window: the black border is one cell wide, with data cells inside it and
the white border outside. They pull the corner inward, by about 0.1 to 0.4 px
in sharp images and more as blur grows, so the tag looks small and the camera
too far away.

Here each corner is instead the intersection of the lines fitted to the two
edges that meet there. Edge points are found away from the corners, across
each edge, within a window that stays inside the black border and the white
border. They are undistorted with the camera's calibration before fitting, so
the edges are straight lines.
"""

from typing import Union

import cv2
import numpy
import numpy.typing

# The part of each edge that is sampled, as fractions of its length from one
# corner. Near the corners, the other edge is inside the window.
EDGE_SAMPLE_START = 0.12
EDGE_SAMPLE_END = 0.88

# Edge points per edge: about one per two pixels of edge, within these limits
MIN_EDGE_POINTS = 8
MAX_EDGE_POINTS = 40

# How far across the edge to look, as a fraction of a cell, and in pixels.
# Less than half a cell keeps the window inside the black border on one side
# and the white border on the other.
SEARCH_CELL_FRACTION = 0.45
MIN_SEARCH_PX = 1.0
MAX_SEARCH_PX = 4.0
SEARCH_STEP_PX = 0.25

# Edge points whose edge is much weaker than the rest of the tag's, such as
# where something blocks part of the tag, are left out
MIN_RELATIVE_EDGE_STRENGTH = 0.25

# Each pass samples the edges where the last pass put them
PASSES = 2

# Refined corners farther than this from the detector's are taken as a failed
# fit, and the detector's corners are kept: 2 px, or half a cell on a larger
# tag. The detector's corners can be well over a pixel off on a small, blurred
# tag, since aruco_max refines those in a window only 3 px across.
MAX_CORNER_MOVE_PX = 2.0
MAX_CORNER_MOVE_CELLS = 0.5

# An AprilTag 36h11's black square is 8 cells across
BLACK_SQUARE_CELLS = 8

_UNDISTORT_CRITERIA = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 50, 1e-8)


def refine_corners_with_edge_lines(
    gray: numpy.typing.NDArray[numpy.float32],
    corners: numpy.typing.NDArray[numpy.float32],
    camera_matrix: numpy.typing.NDArray[numpy.float64],
    distortion_coefficients: numpy.typing.NDArray[numpy.float64],
) -> Union[None, numpy.typing.NDArray[numpy.float32]]:
    """Return the tag's corners refined from its edges, or None if the fit fails.

    gray is the image as float32, so it is converted once per frame rather
    than once per tag. corners are the detector's, shaped (1, 4, 2), in the
    detector's order; the result has the same shape and order.
    """
    original = corners.reshape(4, 2).astype(numpy.float64)
    refined = original
    for _ in range(PASSES):
        refined = _refine_once(gray, refined, camera_matrix, distortion_coefficients)
        if refined is None:
            return None
    side = numpy.mean([numpy.linalg.norm(original[i] - original[(i + 1) % 4]) for i in range(4)])
    max_move = max(MAX_CORNER_MOVE_PX, MAX_CORNER_MOVE_CELLS * side / BLACK_SQUARE_CELLS)
    if numpy.max(numpy.linalg.norm(refined - original, axis=1)) > max_move:
        return None
    return refined.reshape(1, 4, 2).astype(numpy.float32)


def _refine_once(gray, corners, camera_matrix, distortion_coefficients):
    side = numpy.mean([numpy.linalg.norm(corners[i] - corners[(i + 1) % 4]) for i in range(4)])
    reach = float(numpy.clip(SEARCH_CELL_FRACTION * side / BLACK_SQUARE_CELLS, MIN_SEARCH_PX, MAX_SEARCH_PX))
    offsets = numpy.arange(-reach, reach + 1e-9, SEARCH_STEP_PX)
    midpoints = (offsets[:-1] + offsets[1:]) / 2
    center = corners.mean(axis=0)

    edge_points = []
    strengths = []
    for i in range(4):
        start, end = corners[i], corners[(i + 1) % 4]
        direction = (end - start) / numpy.linalg.norm(end - start)
        outward = numpy.array([direction[1], -direction[0]])
        if numpy.dot(outward, (start + end) / 2 - center) < 0:
            outward = -outward
        count = int(numpy.clip(numpy.linalg.norm(end - start) / 2, MIN_EDGE_POINTS, MAX_EDGE_POINTS))
        along = start + numpy.linspace(EDGE_SAMPLE_START, EDGE_SAMPLE_END, count)[:, None] * (end - start)

        # Brightness across the edge, from inside the black border out to the
        # white border, at each point along it
        across = along[:, None, :] + offsets[None, :, None] * outward
        profiles = cv2.remap(
            gray, across[..., 0].astype(numpy.float32), across[..., 1].astype(numpy.float32), cv2.INTER_LINEAR
        )
        # Where the tag runs off the image, the search would find the image's edge
        height, width = gray.shape[:2]
        inside_image = numpy.all(
            (across[..., 0] >= 0) & (across[..., 0] <= width - 1) & (across[..., 1] >= 0) & (across[..., 1] <= height - 1),
            axis=1,
        )

        # The edge is where brightness rises, at the center of the rise
        rise = numpy.maximum(numpy.diff(profiles, axis=1), 0)
        strength = rise.sum(axis=1)
        usable = (strength > 1e-6) & inside_image
        position = numpy.zeros(count)
        position[usable] = (rise[usable] * midpoints).sum(axis=1) / strength[usable]
        edge_points.append(along + position[:, None] * outward)
        strengths.append(numpy.where(usable, strength, 0))

    typical_strength = numpy.median(numpy.concatenate(strengths))
    if typical_strength <= 0:
        return None

    lines = []
    for points, strength in zip(edge_points, strengths):
        points = points[strength >= MIN_RELATIVE_EDGE_STRENGTH * typical_strength]
        if len(points) < MIN_EDGE_POINTS // 2:
            return None
        undistorted = cv2.undistortPointsIter(
            points.reshape(-1, 1, 2), camera_matrix, distortion_coefficients, None, camera_matrix, _UNDISTORT_CRITERIA
        ).reshape(-1, 2)
        vx, vy, x0, y0 = cv2.fitLine(undistorted.astype(numpy.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
        lines.append((numpy.array([x0, y0], dtype=numpy.float64), numpy.array([vx, vy], dtype=numpy.float64)))

    # Corner i is where the edge ending at it meets the edge starting from it
    undistorted_corners = []
    for i in range(4):
        (p1, d1), (p2, d2) = lines[(i - 1) % 4], lines[i]
        matrix = numpy.array([d1, -d2]).T
        if abs(numpy.linalg.det(matrix)) < 1e-6:
            return None
        t = numpy.linalg.solve(matrix, p2 - p1)
        undistorted_corners.append(p1 + t[0] * d1)
    undistorted_corners = numpy.array(undistorted_corners)

    # Back to the distorted image
    normalized = numpy.linalg.solve(
        camera_matrix, numpy.concatenate([undistorted_corners, numpy.ones((4, 1))], axis=1).T
    ).T
    distorted, _ = cv2.projectPoints(normalized, numpy.zeros(3), numpy.zeros(3), camera_matrix, distortion_coefficients)
    return distorted.reshape(4, 2)
