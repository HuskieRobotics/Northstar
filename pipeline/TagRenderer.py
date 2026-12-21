"""Render the AprilTags that a calibrated camera would see from a pose on the field.

SimCapture uses this to stand in for a camera on a simulated robot. The image is
what the real camera would deliver: the same size, the same intrinsics and the
same lens distortion, so the detector and pose estimator run on it unchanged.
Only the tags are drawn, sharp and evenly lit, on a plain background. Nothing
blocks the camera's view of a tag, and there is no motion blur or sensor noise.
"""

import math
from typing import Dict, Tuple

import cv2
import numpy
import numpy.typing
from pipeline.coordinate_systems import wpilibTranslationToOpenCv
from wpimath.geometry import Pose3d, Translation3d

# Pixel values, chosen to look like a mono camera's image of a tag on a wall
BACKGROUND = 90
BLACK = 25
WHITE = 210

# An AprilTag 36h11 is 10 cells across: a white border, a black border and 6x6
# data cells. The fiducial size the robot publishes is the black square's width.
TAG_CELLS = 10
BLACK_SQUARE_CELLS = 8

# Each pixel is the average of SUBPIXELS x SUBPIXELS samples of the scene, so
# edges are antialiased as a camera's pixels antialias them
SUBPIXELS = 2

# A tag is drawn from a texture with about one texel per sample, so a distant
# tag is averaged rather than aliased. This caps the detail for tags right in
# front of the camera.
MAX_TEXTURE_PIXELS_PER_CELL = 64

# Tags with a corner closer to the camera's image plane than this are skipped,
# since a tag that reaches behind the camera has no homography to the image.
NEAR_LIMIT_M = 0.05

# Points sampled along each edge of a tag to find the area it covers in the
# distorted image, where its straight edges become curves
EDGE_SAMPLES = 16

_APRILTAG_DICTIONARY = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)


class TagRenderer:
    """Draws tags into images for one camera's intrinsics and image size."""

    def __init__(
        self,
        camera_matrix: numpy.typing.NDArray[numpy.float64],
        distortion_coefficients: numpy.typing.NDArray[numpy.float64],
        width: int,
        height: int,
    ) -> None:
        """camera_matrix must be the one the pipeline uses for this image size.

        After a crop, that is the calibration's matrix with the principal point
        shifted (refer to update_camera_matrix), not the calibration's own.
        """
        self._camera_matrix = numpy.array(camera_matrix, dtype=numpy.float64)
        self._distortion_coefficients = numpy.array(distortion_coefficients, dtype=numpy.float64).flatten()
        self._width = width
        self._height = height
        self._fold_radius = self._distortion_fold_radius(self._distortion_coefficients)
        self._undistorted_x, self._undistorted_y = self._undistortion_map()
        self._textures: Dict[Tuple[int, int], numpy.typing.NDArray[numpy.float32]] = {}

    def render(
        self, field_to_camera: Pose3d, tag_layout: Dict[int, Pose3d], fiducial_size_m: float
    ) -> numpy.typing.NDArray[numpy.uint8]:
        """Return the mono image the camera would capture from field_to_camera."""
        image = numpy.full((self._height, self._width), BACKGROUND, dtype=numpy.uint8)

        # Draw the farthest tags first, so a nearer tag covers one behind it
        visible = []
        for tag_id, field_to_tag in tag_layout.items():
            corners = self._tag_corners(field_to_camera, field_to_tag, fiducial_size_m)
            if corners is not None:
                visible.append((float(numpy.linalg.norm(corners.mean(axis=0))), tag_id, corners))
        visible.sort(key=lambda tag: tag[0], reverse=True)

        for _, tag_id, corners in visible:
            self._draw_tag(image, tag_id, corners)
        return image

    @staticmethod
    def _tag_corners(
        field_to_camera: Pose3d, field_to_tag: Pose3d, fiducial_size_m: float
    ) -> numpy.typing.NDArray[numpy.float64]:
        """The black square's corners in OpenCV camera coordinates, or None if the camera can't see it.

        The corners are listed in the order the detector reports them, and
        each one is placed where MultiTargetCameraPoseEstimator expects it, so
        the pose solved from the image is the pose the image was drawn from.
        """
        camera_to_tag = field_to_tag.relativeTo(field_to_camera)
        rotation = camera_to_tag.rotation()
        center = numpy.array(wpilibTranslationToOpenCv(camera_to_tag.translation()))
        normal = numpy.array(wpilibTranslationToOpenCv(Translation3d(1, 0, 0).rotateBy(rotation)))
        y_axis = numpy.array(wpilibTranslationToOpenCv(Translation3d(0, 1, 0).rotateBy(rotation)))
        z_axis = numpy.array(wpilibTranslationToOpenCv(Translation3d(0, 0, 1).rotateBy(rotation)))

        # A tag's x axis points out of its face, so the camera sees only tags
        # whose x axis points back toward it
        if numpy.dot(normal, -center) <= 0:
            return None

        half = fiducial_size_m / 2.0
        corners = numpy.array(
            [
                center + half * y_axis - half * z_axis,
                center - half * y_axis - half * z_axis,
                center - half * y_axis + half * z_axis,
                center + half * y_axis + half * z_axis,
            ]
        )

        # The white border reaches past the black square, and all of it must be
        # in front of the camera
        outer = center + (corners - center) * (TAG_CELLS / BLACK_SQUARE_CELLS)
        if numpy.any(outer[:, 2] < NEAR_LIMIT_M):
            return None
        return corners

    def _draw_tag(
        self, image: numpy.typing.NDArray[numpy.uint8], tag_id: int, corners: numpy.typing.NDArray[numpy.float64]
    ) -> None:
        bounds = self._distorted_bounds(corners)
        if bounds is None:
            return
        x0, y0, x1, y1 = bounds

        # Where the corners would be without lens distortion
        undistorted = (self._camera_matrix @ (corners / corners[:, 2:3]).T).T[:, :2]

        # Each pixel averages SUBPIXELS x SUBPIXELS samples, so use a texture
        # with about one texel per sample. Then every texel lands on some
        # sample, and an edge between cells is spread over a pixel, as a
        # camera's pixel spreads it by integrating the light that falls on it.
        side_pixels = max(numpy.linalg.norm(undistorted[i] - undistorted[(i + 1) % 4]) for i in range(4))
        texels_wanted = SUBPIXELS * side_pixels / BLACK_SQUARE_CELLS
        pixels_per_cell = 1
        while pixels_per_cell * 2 <= texels_wanted and pixels_per_cell < MAX_TEXTURE_PIXELS_PER_CELL:
            pixels_per_cell *= 2
        texture = self._texture(tag_id, pixels_per_cell)
        size = texture.shape[0]

        # Map undistorted image coordinates to texture coordinates. Pixel
        # centers are at whole numbers in both, so the black square's outer
        # edge, one cell in from the texture's edge, is half a texel before the
        # first black texel's center.
        first = pixels_per_cell - 0.5
        last = (TAG_CELLS - 1) * pixels_per_cell - 0.5
        texture_corners = numpy.array([[first, first], [last, first], [last, last], [first, last]], dtype=numpy.float32)
        h = cv2.getPerspectiveTransform(undistorted.astype(numpy.float32), texture_corners)

        grid_x, grid_y = numpy.meshgrid(
            numpy.arange(x0, x1, dtype=numpy.float32), numpy.arange(y0, y1, dtype=numpy.float32)
        )
        total = numpy.zeros(grid_x.shape, dtype=numpy.float32)
        coverage = numpy.zeros(grid_x.shape, dtype=numpy.float32)
        offsets = (numpy.arange(SUBPIXELS, dtype=numpy.float32) + 0.5) / SUBPIXELS - 0.5
        for offset_y in offsets:
            for offset_x in offsets:
                # Where this sample would be without distortion. Samples beyond
                # the lens model's range are NaN, and fall outside the tag below.
                sample_x, sample_y = grid_x + offset_x, grid_y + offset_y
                undistorted_x = cv2.remap(
                    self._undistorted_x, sample_x, sample_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
                )
                undistorted_y = cv2.remap(
                    self._undistorted_y, sample_x, sample_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
                )
                w = h[2, 0] * undistorted_x + h[2, 1] * undistorted_y + h[2, 2]
                texture_x = (h[0, 0] * undistorted_x + h[0, 1] * undistorted_y + h[0, 2]) / w
                texture_y = (h[1, 0] * undistorted_x + h[1, 1] * undistorted_y + h[1, 2]) / w
                inside = (texture_x >= -0.5) & (texture_x <= size - 0.5) & (texture_y >= -0.5) & (texture_y <= size - 0.5)
                sampled = cv2.remap(
                    texture,
                    numpy.where(inside, texture_x, 0).astype(numpy.float32),
                    numpy.where(inside, texture_y, 0).astype(numpy.float32),
                    cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_REPLICATE,
                )
                total += numpy.where(inside, sampled, 0)
                coverage += inside

        # Blend with what's already there where the tag covers only part of a pixel
        drawn = coverage > 0
        if not numpy.any(drawn):
            return
        samples = SUBPIXELS * SUBPIXELS
        region = image[y0:y1, x0:x1]
        blended = (total + region * (samples - coverage)) / samples
        region[drawn] = numpy.clip(numpy.rint(blended[drawn]), 0, 255).astype(numpy.uint8)

    def _distorted_bounds(self, corners: numpy.typing.NDArray[numpy.float64]) -> Tuple[int, int, int, int]:
        """The part of the image that the tag, white border included, may cover.

        Returns (x0, y0, x1, y1), with x1 and y1 exclusive, or None if the tag
        is entirely outside the image.
        """
        center = corners.mean(axis=0)
        outer = center + (corners - center) * (TAG_CELLS / BLACK_SQUARE_CELLS)
        steps = numpy.linspace(0.0, 1.0, EDGE_SAMPLES, endpoint=False)[:, None]
        border = numpy.concatenate([outer[i] + steps * (outer[(i + 1) % 4] - outer[i]) for i in range(4)])
        normalized = border[:, :2] / border[:, 2:3]

        # Past the fold radius the lens model is no use, and the image covers
        # only the part of the tag inside it. Radial distortion keeps a point's
        # direction from the center, so pulling the samples beyond the fold in
        # to it still bounds that part.
        radius = numpy.hypot(normalized[:, 0], normalized[:, 1])
        beyond = radius >= self._fold_radius
        if numpy.all(beyond):
            # The whole border is beyond the fold, so the tag either surrounds
            # the part of the image the model covers or misses it entirely
            outer_normalized = (outer[:, :2] / outer[:, 2:3]).astype(numpy.float32)
            if cv2.pointPolygonTest(outer_normalized, (0.0, 0.0), False) < 0:
                return None
        normalized[beyond] *= (0.999 * self._fold_radius / radius[beyond])[:, None]

        points = numpy.concatenate([normalized, numpy.ones((normalized.shape[0], 1))], axis=1)
        projected, _ = cv2.projectPoints(
            points, numpy.zeros(3), numpy.zeros(3), self._camera_matrix, self._distortion_coefficients
        )
        projected = projected.reshape(-1, 2)
        # The edges bow outward between samples, so pad the box
        x0 = max(0, int(math.floor(projected[:, 0].min())) - 3)
        y0 = max(0, int(math.floor(projected[:, 1].min())) - 3)
        x1 = min(self._width, int(math.ceil(projected[:, 0].max())) + 4)
        y1 = min(self._height, int(math.ceil(projected[:, 1].max())) + 4)
        if x0 >= x1 or y0 >= y1:
            return None
        return x0, y0, x1, y1

    def _texture(self, tag_id: int, pixels_per_cell: int) -> numpy.typing.NDArray[numpy.float32]:
        """The tag, white border included, with each cell pixels_per_cell pixels across."""
        key = (tag_id, pixels_per_cell)
        if key not in self._textures:
            marker = cv2.aruco.generateImageMarker(
                _APRILTAG_DICTIONARY, tag_id, BLACK_SQUARE_CELLS * pixels_per_cell, borderBits=1
            )
            marker = cv2.copyMakeBorder(
                marker, pixels_per_cell, pixels_per_cell, pixels_per_cell, pixels_per_cell, cv2.BORDER_CONSTANT, value=255
            )
            self._textures[key] = numpy.where(marker > 127, WHITE, BLACK).astype(numpy.float32)
        return self._textures[key]

    def _undistortion_map(self) -> Tuple[numpy.typing.NDArray[numpy.float32], numpy.typing.NDArray[numpy.float32]]:
        """For each pixel of the distorted image, where it would be without distortion.

        Pixels the lens model can't account for are NaN. A wide lens's
        calibration often bends back on itself near the image's corners: past
        some distance from the center, more distant points land closer in. Only
        the part before that fold is a real lens, so pixels beyond it are left
        out, as are any the inverse doesn't converge for.
        """
        grid_y, grid_x = numpy.mgrid[0 : self._height, 0 : self._width].astype(numpy.float64)
        pixels = numpy.stack([grid_x.ravel(), grid_y.ravel()], axis=1).reshape(-1, 1, 2)
        normalized = cv2.undistortPointsIter(
            pixels,
            self._camera_matrix,
            self._distortion_coefficients,
            None,
            None,
            (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 100, 1e-10),
        ).reshape(-1, 2)

        # Check each point by distorting it again
        points = numpy.concatenate([normalized, numpy.ones((normalized.shape[0], 1))], axis=1)
        reprojected, _ = cv2.projectPoints(
            points, numpy.zeros(3), numpy.zeros(3), self._camera_matrix, self._distortion_coefficients
        )
        error = numpy.linalg.norm(reprojected.reshape(-1, 2) - pixels.reshape(-1, 2), axis=1)
        radius = numpy.hypot(normalized[:, 0], normalized[:, 1])
        valid = (error < 0.01) & (radius < self._fold_radius)

        fx, fy = self._camera_matrix[0, 0], self._camera_matrix[1, 1]
        cx, cy = self._camera_matrix[0, 2], self._camera_matrix[1, 2]
        undistorted_x = numpy.where(valid, fx * normalized[:, 0] + cx, numpy.nan)
        undistorted_y = numpy.where(valid, fy * normalized[:, 1] + cy, numpy.nan)
        shape = (self._height, self._width)
        return undistorted_x.reshape(shape).astype(numpy.float32), undistorted_y.reshape(shape).astype(numpy.float32)

    @staticmethod
    def _distortion_fold_radius(distortion_coefficients: numpy.typing.NDArray[numpy.float64]) -> float:
        """The undistorted radius, in normalized coordinates, where radial distortion turns back.

        Returns infinity if it never does within any plausible field of view.
        The tangential terms are small enough to leave out.
        """
        k = numpy.zeros(8)
        k[: min(8, distortion_coefficients.size)] = distortion_coefficients[:8]
        k1, k2, k3, k4, k5, k6 = k[0], k[1], k[4], k[5], k[6], k[7]
        r = numpy.linspace(0.0, 4.0, 40001)
        r2 = r * r
        distorted = (
            r * (1 + k1 * r2 + k2 * r2**2 + k3 * r2**3) / (1 + k4 * r2 + k5 * r2**2 + k6 * r2**3)
        )
        turning = numpy.nonzero(numpy.diff(distorted) <= 0)[0]
        return float(r[turning[0]]) if turning.size > 0 else math.inf
