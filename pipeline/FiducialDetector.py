# Copyright (c) 2025 FRC 6328
# http://github.com/Mechanical-Advantage
#
# Use of this source code is governed by an MIT-style
# license that can be found in the LICENSE file at
# the root directory of this project.

from typing import List

import cv2
import numpy
from config.config import ConfigStore
from pipeline.CornerRefinement import refine_corners_with_edge_lines
from vision_types import FiducialImageObservation


class FiducialDetector:
    def __init__(self) -> None:
        raise NotImplementedError

    def detect_fiducials(self, image: cv2.Mat, config_store: ConfigStore) -> List[FiducialImageObservation]:
        raise NotImplementedError


class ArucoFiducialDetector(FiducialDetector):
    def __init__(self, dictionary_id) -> None:
        self._aruco_dict = cv2.aruco.getPredefinedDictionary(dictionary_id)
        self._aruco_params = cv2.aruco.DetectorParameters()

    def detect_fiducials(self, image: cv2.Mat, config_store: ConfigStore) -> List[FiducialImageObservation]:
        corners, ids, _ = cv2.aruco.detectMarkers(image, self._aruco_dict, parameters=self._aruco_params)
        if len(corners) == 0:
            return []
        return [FiducialImageObservation(id[0], corner) for id, corner in zip(ids, corners)]


class ArucoMaxFiducialDetector(FiducialDetector):
    def __init__(self, dictionary_id) -> None:
        import aruco_max
        self._detector = aruco_max.ArucoMaxDetector(cv2.aruco.DICT_APRILTAG_36h11)

    def detect_fiducials(self, image: cv2.Mat, config_store: ConfigStore) -> List[FiducialImageObservation]:
        if len(image.shape) > 2:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        corners, ids = self._detector.detect(image)
        if len(corners) == 0:
            return []
        local_config = config_store.local_config
        if local_config.apriltag_corner_refinement == "edge_lines" and local_config.camera_matrix is not None:
            # aruco_max's own refinement pulls corners inward (refer to
            # CornerRefinement). Keep its corners for a tag whose edges don't fit.
            gray = image.astype(numpy.float32)
            refined = [
                refine_corners_with_edge_lines(
                    gray, corner, local_config.camera_matrix, local_config.distortion_coefficients
                )
                for corner in corners
            ]
            corners = [corner if better is None else better for corner, better in zip(corners, refined)]
        return [FiducialImageObservation(id, corner) for id, corner in zip(ids, corners)]
