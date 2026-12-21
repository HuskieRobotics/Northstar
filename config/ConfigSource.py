# Copyright (c) 2025 FRC 6328
# http://github.com/Mechanical-Advantage
#
# Use of this source code is governed by an MIT-style
# license that can be found in the LICENSE file at
# the root directory of this project.

import json
import os

import cv2
import time
import ntcore
import numpy
from typing import Dict, Union
from config.config import ConfigStore, LocalConfig, RemoteConfig, sanitize_camera_id, update_camera_matrix
from config.tag_layout import parse_tag_layout
from wpimath.geometry import Pose3d


APRILTAG_CORNER_REFINEMENTS = ("subpix", "edge_lines")


class ConfigSource:
    def update(self, config_store: ConfigStore) -> None:
        raise NotImplementedError


class FileConfigSource(ConfigSource):
    def __init__(self, config_filename: str) -> None:
        self._config_filename = config_filename
        pass

    def update(self, config_store: ConfigStore) -> None:
        # Get config
        with open(self._config_filename, "r") as config_file:
            config_data = json.loads(config_file.read())
            config_store.local_config.device_id = config_data["device_id"]
            config_store.local_config.server_ip = config_data["server_ip"]
            config_store.local_config.apriltags_stream_port = config_data["apriltags_stream_port"]
            config_store.local_config.objdetect_stream_port = config_data["objdetect_stream_port"]
            config_store.local_config.capture_impl = config_data["capture_impl"]
            config_store.local_config.apriltag_max_fps = config_data["apriltag_max_fps"]
            config_store.local_config.obj_detect_model = config_data["obj_detect_model"]
            config_store.local_config.obj_detect_max_fps = config_data["obj_detect_max_fps"]
            config_store.local_config.apriltags_enable = config_data["apriltags_enable"]
            config_store.local_config.objdetect_enable = config_data["objdetect_enable"]
            config_store.local_config.tagangle_enable = config_data["tagangle_enable"]
            config_store.local_config.powermetrics_enable = config_data["powermetrics_enable"]
            config_store.local_config.video_folder = config_data["video_folder"]
            config_store.local_config.calibration_folder = config_data.get(
                "calibration_folder", LocalConfig.calibration_folder
            )
            refinement = config_data.get("apriltag_corner_refinement", LocalConfig.apriltag_corner_refinement)
            if refinement not in APRILTAG_CORNER_REFINEMENTS:
                timeString = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))
                print(
                    timeString,
                    f"Unknown apriltag_corner_refinement {refinement!r}; using "
                    f"{LocalConfig.apriltag_corner_refinement!r} (choices: {', '.join(APRILTAG_CORNER_REFINEMENTS)})",
                )
                refinement = LocalConfig.apriltag_corner_refinement
            config_store.local_config.apriltag_corner_refinement = refinement


class CalibrationConfigSource(ConfigSource):
    """Load the calibration for the camera identified by the remote config."""

    # Camera ID of the most recent load attempt, successful or not
    _loaded_camera_id: Union[str, None] = None

    def update(self, config_store: ConfigStore) -> None:
        camera_id = config_store.remote_config.camera_id
        if camera_id == self._loaded_camera_id:
            return
        self._loaded_camera_id = camera_id

        # Discard the previous camera's calibration before loading the new one
        config_store.local_config.has_calibration = False
        config_store.local_config.camera_matrix = None
        config_store.local_config.distortion_coefficients = None
        config_store.local_config.calibration_camera_matrix = None
        config_store.local_config.calibration_resolution = None

        timeString = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))
        if camera_id == "":
            print(timeString, "Waiting for camera ID to load calibration")
            return

        filename = os.path.join(
            config_store.local_config.calibration_folder, "calibration" + sanitize_camera_id(camera_id) + ".yml"
        )
        if not os.path.exists(filename):
            print(timeString, "No calibration file for camera", camera_id, "at", filename)
            return

        calibration_store = cv2.FileStorage(filename, cv2.FILE_STORAGE_READ)
        camera_matrix = calibration_store.getNode("camera_matrix").mat()
        distortion_coefficients = calibration_store.getNode("distortion_coefficients").mat()
        # Stored as (height, width), the order of an image's shape
        resolution = calibration_store.getNode("camera_resolution").mat()
        calibration_store.release()
        if type(camera_matrix) == numpy.ndarray and type(distortion_coefficients) == numpy.ndarray:
            config_store.local_config.calibration_camera_matrix = camera_matrix
            if type(resolution) == numpy.ndarray and resolution.size == 2:
                resolution = resolution.flatten()
                config_store.local_config.calibration_resolution = (int(resolution[1]), int(resolution[0]))
            update_camera_matrix(config_store.local_config, timeString)
            config_store.local_config.distortion_coefficients = distortion_coefficients
            config_store.local_config.has_calibration = True
            print(timeString, "Loaded calibration for camera", camera_id, "from", filename)
        else:
            print(timeString, "Failed to read calibration for camera", camera_id, "from", filename)


class NTConfigSource(ConfigSource):
    _init_complete: bool = False
    _camera_id_sub: ntcore.StringSubscriber
    _camera_resolution_width_sub: ntcore.IntegerSubscriber
    _camera_resolution_height_sub: ntcore.IntegerSubscriber
    _camera_auto_exposure_sub: ntcore.IntegerSubscriber
    _camera_exposure_sub: ntcore.IntegerSubscriber
    _camera_gain_sub: ntcore.DoubleSubscriber
    _camera_denoise_sub: ntcore.DoubleSubscriber
    _camera_balance_red_sub: ntcore.DoubleSubscriber
    _camera_balance_blue_sub: ntcore.DoubleSubscriber 
    _fiducial_size_m_sub: ntcore.DoubleSubscriber
    _tag_layout_sub: ntcore.StringSubscriber
    _tag_layout_json: Union[str, None] = None  # The tag_layout string last parsed
    _is_recording_sub: ntcore.BooleanSubscriber
    _timestamp_sub: ntcore.IntegerSubscriber
    _event_name_sub: ntcore.StringSubscriber
    _match_type_sub: ntcore.IntegerSubscriber
    _match_number_sub: ntcore.IntegerSubscriber
    _throttle_fps_sub: ntcore.DoubleSubscriber

    def update(self, config_store: ConfigStore) -> None:
        timeString = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))
        # Initialize subscribers on first call
        if not self._init_complete:
            nt_table = ntcore.NetworkTableInstance.getDefault().getTable(
                "/" + config_store.local_config.device_id + "/config"
            )
            print (timeString, "Subscribing to NT config topics...")
            self._camera_id_sub = nt_table.getStringTopic("camera_id").subscribe(RemoteConfig.camera_id)
            self._camera_resolution_width_sub = nt_table.getIntegerTopic("camera_resolution_width").subscribe(
                RemoteConfig.camera_resolution_width
            )
            self._camera_resolution_height_sub = nt_table.getIntegerTopic("camera_resolution_height").subscribe(
                RemoteConfig.camera_resolution_height
            )
            self._camera_auto_exposure_sub = nt_table.getIntegerTopic("camera_auto_exposure").subscribe(
                RemoteConfig.camera_auto_exposure
            )
            self._camera_exposure_sub = nt_table.getIntegerTopic("camera_exposure").subscribe(
                RemoteConfig.camera_exposure
            )
            self._camera_gain_sub = nt_table.getDoubleTopic("camera_gain").subscribe(RemoteConfig.camera_gain)
            self._camera_denoise_sub = nt_table.getDoubleTopic("camera_denoise").subscribe(RemoteConfig.camera_denoise)
            self._camera_balance_red_sub = nt_table.getDoubleTopic("camera_balance_red").subscribe(RemoteConfig.camera_balance_red)
            self._camera_balance_blue_sub = nt_table.getDoubleTopic("camera_balance_blue").subscribe(RemoteConfig.camera_balance_blue)
            self._fiducial_size_m_sub = nt_table.getDoubleTopic("fiducial_size_m").subscribe(
                RemoteConfig.fiducial_size_m
            )
            self._tag_layout_sub = nt_table.getStringTopic("tag_layout").subscribe("")
            self._is_recording_sub = nt_table.getBooleanTopic("is_recording").subscribe(False)
            self._timestamp_sub = nt_table.getIntegerTopic("timestamp").subscribe(0)
            self._event_name_sub = nt_table.getStringTopic("event_name").subscribe("")
            self._match_type_sub = nt_table.getIntegerTopic("match_type").subscribe(0)
            self._match_number_sub = nt_table.getIntegerTopic("match_number").subscribe(0)
            self._throttle_fps_sub = nt_table.getDoubleTopic("throttle_fps").subscribe(-1)
            self._init_complete = True

        # Read config data
        config_store.remote_config.camera_id = self._camera_id_sub.get()
        config_store.remote_config.camera_resolution_width = self._camera_resolution_width_sub.get()
        config_store.remote_config.camera_resolution_height = self._camera_resolution_height_sub.get()
        config_store.remote_config.camera_auto_exposure = self._camera_auto_exposure_sub.get()
        config_store.remote_config.camera_exposure = self._camera_exposure_sub.get()
        config_store.remote_config.camera_gain = self._camera_gain_sub.get()
        config_store.remote_config.camera_denoise = self._camera_denoise_sub.get()
        config_store.remote_config.camera_balance_red = self._camera_balance_red_sub.get()
        config_store.remote_config.camera_balance_blue = self._camera_balance_blue_sub.get()
        config_store.remote_config.fiducial_size_m = self._fiducial_size_m_sub.get()
        # Parse the layout only when it changes: it arrives as one JSON string
        # and is the same on every loop, and a problem with it is logged once.
        tag_layout_json = self._tag_layout_sub.get()
        if tag_layout_json != self._tag_layout_json:
            self._tag_layout_json = tag_layout_json
            config_store.remote_config.tag_layout = self._parse_tag_layout(tag_layout_json, timeString)
        config_store.remote_config.is_recording = self._is_recording_sub.get()
        config_store.remote_config.timestamp = self._timestamp_sub.get()
        config_store.remote_config.event_name = self._event_name_sub.get()
        config_store.remote_config.match_type = self._match_type_sub.get()
        config_store.remote_config.match_number = self._match_number_sub.get()
        config_store.remote_config.throttle_fps = self._throttle_fps_sub.get()

    @staticmethod
    def _parse_tag_layout(tag_layout_json: str, timeString: str) -> Union[Dict[int, Pose3d], None]:
        """Parse tag_layout, logging the result. None means no usable layout."""
        if tag_layout_json == "":
            print(timeString, "No tag layout from the robot yet; camera poses are not published without one")
            return None
        try:
            tag_layout = parse_tag_layout(tag_layout_json)
        except ValueError as e:
            print(timeString, f"Error: {e}. Camera poses are not published until the robot sends a usable layout.")
            return None
        print(timeString, "Loaded tag layout with", len(tag_layout), "tags")
        return tag_layout
