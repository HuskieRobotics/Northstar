# Copyright (c) 2025 FRC 6328
# http://github.com/Mechanical-Advantage
#
# Use of this source code is governed by an MIT-style
# license that can be found in the LICENSE file at
# the root directory of this project.

import dataclasses
import os
import signal
import subprocess
import sys
import time
import traceback
from typing import Tuple, Union

import AVFoundation
import cv2
import ntcore
import numpy
from config.config import ConfigStore, ImageROI, update_camera_matrix
from output.VideoWriter import FRAMERATE as RECORDING_FRAMERATE
from pipeline.TagRenderer import TagRenderer
from pypylon import genicam, pylon
from wpimath.geometry import Pose2d, Pose3d, Quaternion, Rotation3d, Transform3d, Translation3d

# How long a restart may take to release the camera and shut Python down. A
# camera that hangs while still attached answers nothing, so every request pylon
# sends it on the way out waits for its own timeout. That has held a restart up
# for over 100 s.
RESTART_EXIT_TIMEOUT_S = 5


def exit_for_restart(camera: Union[None, pylon.InstantCamera] = None) -> None:
    """Release the camera, if given, and exit so the launcher script restarts us.

    If that takes longer than RESTART_EXIT_TIMEOUT_S, SIGALRM kills the process.
    Its default action works even while the main thread is blocked inside pylon,
    where a Python watchdog thread could not run, and it also covers interpreter
    shutdown. The kernel releases the camera either way. The launcher's shell
    then reports "Alarm clock" on stderr, so the error log shows that it fired.
    """
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(RESTART_EXIT_TIMEOUT_S)
    if camera is not None:
        start = time.time()
        camera.DestroyDevice()
        print(_time_string(), f"Released camera in {time.time() - start:.1f} s")
    sys.exit(0)


def _time_string() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))


class Capture:
    """Interface for receiving camera frames."""

    def __init__(self) -> None:
        raise NotImplementedError

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        """Return the next frame from the camera."""
        raise NotImplementedError

    def get_capture_timestamp(self) -> Union[None, float]:
        """When the frame get_frame() last returned was captured, in seconds on ntcore's clock.

        None means the frame is stamped with the time get_frame() returned,
        which is the best a real camera's capture can do.
        """
        return None

    @classmethod
    def _config_changed(cls, config_a: ConfigStore, config_b: ConfigStore) -> bool:
        return cls._restart_required_changed(config_a, config_b) or cls._live_tunable_changed(config_a, config_b)

    @classmethod
    def _restart_required_changed(cls, config_a: ConfigStore, config_b: ConfigStore) -> bool:
        """Changes that cannot be applied to a capture session already running."""
        if config_a == None and config_b == None:
            return False
        if config_a == None or config_b == None:
            return True

        remote_a = config_a.remote_config
        remote_b = config_b.remote_config

        return (
            remote_a.camera_id != remote_b.camera_id
            or remote_a.camera_resolution_width != remote_b.camera_resolution_width
            or remote_a.camera_resolution_height != remote_b.camera_resolution_height
            or remote_a.camera_auto_exposure != remote_b.camera_auto_exposure
        )

    @classmethod
    def _live_tunable_changed(cls, config_a: ConfigStore, config_b: ConfigStore) -> bool:
        """Image-quality values a grabbing camera can accept without reopening.

        These are the ones adjusted interactively during field calibration, so
        a backend that can apply them in place should do that rather than exit.
        """
        if config_a == None or config_b == None:
            return False

        remote_a = config_a.remote_config
        remote_b = config_b.remote_config

        return (
            remote_a.camera_exposure != remote_b.camera_exposure
            or remote_a.camera_gain != remote_b.camera_gain
            or remote_a.camera_denoise != remote_b.camera_denoise
            or remote_a.camera_balance_red != remote_b.camera_balance_red
            or remote_a.camera_balance_blue != remote_b.camera_balance_blue
        )


class DefaultCapture(Capture):
    """ "Read from camera with default OpenCV config."""

    def __init__(self) -> None:
        pass

    _video = None
    _last_config: ConfigStore

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        if self._video != None and self._config_changed(self._last_config, config_store):
            print("Restarting capture session")
            self._video.release()
            self._video = None

        if self._video == None:
            print("camera_id: ", config_store.remote_config.camera_id)
            if config_store.remote_config.camera_id == "":
                print("No camera ID, waiting to start capture session")
                return False, None
            self._video = cv2.VideoCapture(int(config_store.remote_config.camera_id))
            self._video.set(cv2.CAP_PROP_FRAME_WIDTH, config_store.remote_config.camera_resolution_width)
            self._video.set(cv2.CAP_PROP_FRAME_HEIGHT, config_store.remote_config.camera_resolution_height)
            self._video.set(cv2.CAP_PROP_AUTO_EXPOSURE, config_store.remote_config.camera_auto_exposure)
            self._video.set(cv2.CAP_PROP_EXPOSURE, config_store.remote_config.camera_exposure)
            self._video.set(cv2.CAP_PROP_GAIN, int(config_store.remote_config.camera_gain))

        self._last_config = config_store

        retval, image = self._video.read()
        return retval, image


class AVFoundationCapture(Capture):
    """ "Read from camera with OpenCV and AVFoundation."""

    def __init__(self) -> None:
        pass

    _video = None
    _last_config: ConfigStore

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        if self._video != None and self._config_changed(self._last_config, config_store):
            print("Restarting capture session")
            self._video.release()
            self._video = None
            sys.exit(1)

        if self._video == None:
            camera_id_split = config_store.remote_config.camera_id.split(":")
            if config_store.remote_config.camera_id == "" or len(camera_id_split) != 3:
                print("No camera ID, waiting to start capture session")
            else:
                devices = list(AVFoundation.AVCaptureDevice.devicesWithMediaType_(AVFoundation.AVMediaTypeVideo))
                devices.sort(key=lambda x: x.uniqueID())
                for index, device in enumerate(devices):
                    if device.uniqueID() == config_store.remote_config.camera_id.replace(":", ""):
                        camera_location_id = camera_id_split[0]
                        camera_vendor_id = camera_id_split[1]
                        camera_product_id = camera_id_split[2]

                        subprocess.run(
                            [
                                "./ns-iokit-ctl/build/ns_iokit_ctl",
                                camera_vendor_id,
                                camera_product_id,
                                camera_location_id,
                                str(config_store.remote_config.camera_auto_exposure),
                                str(config_store.remote_config.camera_exposure),
                                str(int(config_store.remote_config.camera_gain)),
                            ],
                            check=True,
                        )

                        self._video = cv2.VideoCapture(index, cv2.CAP_AVFOUNDATION)
                        self._video.set(cv2.CAP_PROP_FRAME_WIDTH, config_store.remote_config.camera_resolution_width)
                        self._video.set(cv2.CAP_PROP_FRAME_HEIGHT, config_store.remote_config.camera_resolution_height)
                        break

        self._last_config = ConfigStore(
            dataclasses.replace(config_store.local_config), dataclasses.replace(config_store.remote_config)
        )

        if self._video == None:
            if config_store.remote_config.camera_id != "":
                print("Camera not found, restarting")
                sys.exit(1)
            return False, None
        else:
            retval, image = self._video.read()
            if not retval:
                print("Capture session failed, restarting")
                self._video.release()
                self._video = None  # Force reconnect
                sys.exit(1)
            return retval, image


class PylonCapture(Capture):
    """Reads from a Basler camera using pylon."""
    failed_time_restart_timeout = 6
    failed_connection_timeout = 15

    def __init__(self, mode: str = "", is_flipped: bool = False) -> None:
        self._mode = mode
        self._is_flipped = is_flipped

    _camera: Union[None, pylon.InstantCamera] = None
    _device: Union[None, pylon.DeviceInfo] = None
    _converter: Union[None, pylon.ImageFormatConverter] = None
    _last_config: ConfigStore
    _last_failed_time: Union[None, float] = None
    _last_failed_connection_time: Union[None, float] = None

    @staticmethod
    def _set_aligned(node, value: float) -> None:
        """Set an integer node, clamping to its range and rounding down to its increment."""
        minimum = node.GetMin()
        maximum = node.GetMax()
        value = min(max(int(value), minimum), maximum)
        try:
            increment = node.GetInc()
        except Exception:
            increment = 1
        if increment > 1:
            # Valid values are offset from the minimum by a multiple of the increment
            value = minimum + (value - minimum) // increment * increment
        node.SetValue(value)

    @staticmethod
    def _set_clamped(node, value: float) -> float:
        """Set a float node, clamping to the range it reports right now.

        Ranges are not fixed: the usable maximum for gain depends on the
        current exposure, so a value that was legal a moment ago can be out of
        range now. SetValue() raises on a violation, and during interactive
        tuning that would restart the process on the very adjustment the
        operator is watching. Returns the value actually applied, which is what
        the log should report -- a request that was clamped did not take effect
        as asked, and the operator needs to see that from the stream's log.
        """
        clamped = min(max(value, node.GetMin()), node.GetMax())
        node.SetValue(clamped)
        return clamped

    def _apply_live_config(self, config_store: ConfigStore, timeString: str) -> bool:
        """Push exposure/gain/denoise/white balance to the camera while it grabs.

        Returns False if the camera will not take a value in place, so the
        caller can fall back to the restart path rather than run on settings
        that silently did not apply.
        """
        node_map = self._camera.GetNodeMap()
        remote = config_store.remote_config

        targets = [("ExposureTime", remote.camera_exposure), ("Gain", remote.camera_gain)]
        if self._mode != "color" and remote.camera_denoise != 0.0:
            targets.append(("BslNoiseReduction", remote.camera_denoise))

        applied = []
        try:
            for name, value in targets:
                node = node_map.GetNode(name)
                if node is None or not genicam.IsWritable(node):
                    print(timeString, "Not writable while grabbing:", name)
                    return False
                applied.append((name, value, self._set_clamped(node, value)))

            if self._mode == "color":
                if not genicam.IsWritable(self._camera.BalanceRatio):
                    print(timeString, "Not writable while grabbing: BalanceRatio")
                    return False
                for selector, value in (("Red", remote.camera_balance_red), ("Blue", remote.camera_balance_blue)):
                    self._camera.BalanceRatioSelector.SetValue(selector)
                    applied.append(
                        ("Balance" + selector, value, self._set_clamped(self._camera.BalanceRatio, value))
                    )
        except Exception:
            print(timeString, "Failed to apply config in place:", traceback.format_exc())
            return False

        # Report what the camera took, flagging anything the hardware clamped.
        summary = " ".join(
            f"{name}={got}" if got == want else f"{name}={got}(requested {want}, clamped)"
            for name, want, got in applied
        )
        print(timeString, "Applied in place -", summary)
        return True

    @staticmethod
    def _find_node(node_map, name: str):
        """Look up a node, or None if this camera model does not have it.

        GetNode() raises rather than returning None for a missing node.
        """
        try:
            return node_map.GetNode(name)
        except genicam.LogicalErrorException:
            return None

    @staticmethod
    def _frame_rate_limit(config_store: ConfigStore) -> float:
        """Rate to cap the camera at, or -1 to let it run as fast as it can.

        The pipelines' max fps settings and throttle_fps already limit how often
        the pipelines run, but the frames they skip still cross USB. Capping the
        camera itself cuts that traffic. The camera feeds every enabled
        pipeline, so it runs as fast as the fastest one needs, and a pipeline
        with no limit leaves it uncapped unless throttle_fps caps it. Recordings
        are encoded at a fixed rate, so while recording the cap never drops
        below it, or the video would play back faster than real time.
        """
        local = config_store.local_config
        remote = config_store.remote_config

        pipeline_limits = []
        if local.apriltags_enable:
            pipeline_limits.append(local.apriltag_max_fps)
        if local.objdetect_enable:
            pipeline_limits.append(local.obj_detect_max_fps)
        if len(pipeline_limits) > 0 and all(limit > 0 for limit in pipeline_limits):
            fps = max(pipeline_limits)
        else:
            fps = -1

        if remote.throttle_fps > 0:
            fps = remote.throttle_fps if fps < 0 else min(fps, remote.throttle_fps)
        if fps < 0:
            return -1
        if remote.is_recording:
            return max(fps, RECORDING_FRAMERATE)
        return fps

    def _apply_frame_rate(self, fps: float, timeString: str) -> bool:
        """Cap the camera at fps, or remove the cap when fps is negative.

        Returns False if the camera will not take the change in place, so the
        caller can fall back to the restart path. A camera without frame rate
        control is not an error: the fps limits then only apply to the pipelines.
        """
        node_map = self._camera.GetNodeMap()
        enable = self._find_node(node_map, "AcquisitionFrameRateEnable")
        rate = self._find_node(node_map, "AcquisitionFrameRate")
        if enable is None or rate is None:
            print(timeString, "Camera has no frame rate control, not capping it")
            return True

        try:
            if not genicam.IsWritable(enable):
                print(timeString, "Not writable while grabbing: AcquisitionFrameRateEnable")
                return False
            if fps < 0:
                enable.SetValue(False)
                summary = "uncapped"
            else:
                enable.SetValue(True)
                if not genicam.IsWritable(rate):
                    print(timeString, "Not writable while grabbing: AcquisitionFrameRate")
                    return False
                applied = self._set_clamped(rate, fps)
                summary = f"capped at {applied}" + ("" if applied == fps else f" (requested {fps}, clamped)")
        except Exception:
            print(timeString, "Failed to set frame rate:", traceback.format_exc())
            return False

        # Exposure and the link throughput limit can hold the camera below the
        # cap, so report what it will actually deliver.
        resulting = self._find_node(node_map, "ResultingFrameRate")
        if resulting is not None and genicam.IsReadable(resulting):
            summary += f", resulting {resulting.GetValue():.1f} fps"
        print(timeString, "Camera frame rate", summary)
        return True

    def _configure_roi(self, config_store: ConfigStore, timeString: str) -> None:
        """Set the image ROI, and record where it sits on the sensor.

        The sensor is larger than the image the camera delivers at power-on: a
        daA1920-160um has a 1936x1216 sensor and powers up with a 1920x1200 ROI
        at (8, 8). The sensor size is read from WidthMax and HeightMax with the
        offsets zeroed first, because the maximums shrink as the offsets grow.
        Width is no use for this: it is whatever the last session left.

        A cropped camera centres its crop on the sensor, and switches to the
        full sensor while calibration is active. Uncropped modes keep the ROI
        the camera powered up with, which is the image their calibrations were
        made from. Either way, update_camera_matrix() shifts the principal
        point by where this image sits relative to the calibration's image.
        """
        node_map = self._camera.GetNodeMap()
        found_offset_x = node_map.GetNode("OffsetX").GetValue()
        found_offset_y = node_map.GetNode("OffsetY").GetValue()
        node_map.GetNode("OffsetX").SetValue(0)
        node_map.GetNode("OffsetY").SetValue(0)
        sensor_width = node_map.GetNode("WidthMax").GetValue()
        sensor_height = node_map.GetNode("HeightMax").GetValue()

        if self._mode != "cropped":
            # Width and Height are unchanged, so the offsets they had are still valid
            node_map.GetNode("OffsetX").SetValue(found_offset_x)
            node_map.GetNode("OffsetY").SetValue(found_offset_y)
        elif config_store.local_config.calibrating:
            node_map.GetNode("Width").SetValue(sensor_width)
            node_map.GetNode("Height").SetValue(sensor_height)
        else:
            width = config_store.remote_config.camera_resolution_width
            height = config_store.remote_config.camera_resolution_height
            node_map.GetNode("Width").SetValue(width)
            node_map.GetNode("Height").SetValue(height)
            self._set_aligned(node_map.GetNode("OffsetX"), (sensor_width - width) / 2)
            self._set_aligned(node_map.GetNode("OffsetY"), (sensor_height - height) / 2)

        # Read back what the camera took: the offsets are rounded to its increment
        roi = ImageROI(
            offset_x=node_map.GetNode("OffsetX").GetValue(),
            offset_y=node_map.GetNode("OffsetY").GetValue(),
            width=node_map.GetNode("Width").GetValue(),
            height=node_map.GetNode("Height").GetValue(),
            sensor_width=sensor_width,
            sensor_height=sensor_height,
        )
        print(
            timeString,
            f"Image ROI {roi.width}x{roi.height} at ({roi.offset_x}, {roi.offset_y}) "
            f"on a {roi.sensor_width}x{roi.sensor_height} sensor",
        )
        # The shift assumes the offset is measured in the image as delivered.
        # Whether the camera measures it from the mirrored edge when flipped is
        # unverified, and only matters if the crop is off-center.
        margins_differ = (
            roi.offset_x != roi.sensor_width - roi.width - roi.offset_x
            or roi.offset_y != roi.sensor_height - roi.height - roi.offset_y
        )
        if self._is_flipped and margins_differ:
            print(timeString, "Warning: off-center crop on a flipped camera; the principal point shift may be wrong")

        config_store.local_config.image_roi = roi
        update_camera_matrix(config_store.local_config, timeString)

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        timeString = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))
        if self._camera != None:
            if self._restart_required_changed(self._last_config, config_store):
                print(timeString, "Config changed, restarting")
                exit_for_restart()
            elif self._live_tunable_changed(self._last_config, config_store):
                # Exposure, gain and denoise are tuned interactively during field
                # calibration while someone watches the stream. Exiting here would
                # drop the MJPEG connection and force a browser refresh on every
                # adjustment, so apply them to the running camera instead.
                if not self._apply_live_config(config_store, timeString):
                    print(timeString, "Could not apply in place, restarting")
                    exit_for_restart()
            frame_rate_limit = self._frame_rate_limit(config_store)
            if frame_rate_limit != self._frame_rate_limit(self._last_config):
                if not self._apply_frame_rate(frame_rate_limit, timeString):
                    print(timeString, "Could not apply in place, restarting")
                    exit_for_restart()
            if (
                self._mode == "cropped"
                and config_store.local_config.calibrating != self._last_config.local_config.calibrating
            ):
                # Calibration captures the full sensor, and the ROI can only
                # change while the camera is not grabbing.
                self._camera.StopGrabbing()
                self._configure_roi(config_store, timeString)
                self._camera.StartGrabbing(pylon.GrabStrategy_LatestImageOnly)

        if self._camera is None and config_store.remote_config.camera_id == "":
            # Wait for NetworkTables to name the camera before enumerating.
            # Enumeration opens every Basler on the Mac, and one camera that has
            # hung stalls it for tens of seconds in every instance at once.
            # configPower never gets a camera ID, so it used to enumerate every
            # second for as long as it ran.
            self._last_failed_connection_time = None
        elif self._camera is None:
            if self._device == None:
                enumerate_start = time.time()
                tl_factory = pylon.TlFactory.GetInstance()
                di_filter = pylon.DeviceInfo()
                di_filter.SetDeviceClass("BaslerUsb")
                device_infos: list[pylon.DeviceInfo] = tl_factory.EnumerateDevices([di_filter])
                self._device: Union[None, any] = None  # Native object type
                # Enumeration can take tens of seconds, so stamp what follows
                # with the time it finished, not the time get_frame() started.
                timeString = _time_string()
                enumerate_elapsed = time.time() - enumerate_start
                if enumerate_elapsed > 1.0:
                    print(timeString, f"Enumerating cameras took {enumerate_elapsed:.1f} s")
                print(timeString, "Looking for camera: ", config_store.remote_config.camera_id)
                for device_info in device_infos:
                    print(timeString, "Found local device: ", device_info.GetSerialNumber())
                    if device_info.GetSerialNumber() == config_store.remote_config.camera_id:
                        self._device = pylon.TlFactory.GetInstance().CreateDevice(device_info)
            if self._device == None:
                print(timeString, "Unable to find matching device")
                if self._last_failed_connection_time == None:
                    self._last_failed_connection_time =  time.time()
                elif time.time() - self._last_failed_connection_time > PylonCapture.failed_connection_timeout:
                    print(timeString, "No device found after ", PylonCapture.failed_connection_timeout, " seconds, restarting")
                    exit_for_restart()
            else:
                print(timeString, "Starting capture session")
                self._last_failed_connection_time = None
                self._camera = pylon.InstantCamera(self._device)
                self._camera.Open()
                self._camera.GrabLoopThreadPriorityOverride = True
                self._camera.GrabLoopThreadPriority = 85
                self._camera.InternalGrabEngineThreadPriorityOverride = True
                self._camera.InternalGrabEngineThreadPriority = 95
                self._camera.GetNodeMap().GetNode("DeviceLinkThroughputLimitMode").SetValue("On")
                max_bandwidth = int(150e6) if self._mode == "color" else int(160e6)
                self._camera.GetNodeMap().GetNode("DeviceLinkThroughputLimit").SetValue(max_bandwidth)
                self._camera.GetNodeMap().GetNode("ExposureAuto").SetValue("Off")
                self._camera.GetNodeMap().GetNode("AcquisitionMode").SetValue("Continuous")
                self._camera.GetNodeMap().GetNode("ExposureTime").SetValue(config_store.remote_config.camera_exposure)
                self._camera.GetNodeMap().GetNode("GainAuto").SetValue("Off")
                self._camera.GetNodeMap().GetNode("Gain").SetValue(config_store.remote_config.camera_gain)

                if self._mode != "color" and config_store.remote_config.camera_denoise != 0.0:
                    self._camera.GetNodeMap().GetNode("BslNoiseReduction").SetValue(
                        config_store.remote_config.camera_denoise
                    )

                if self._mode == "color":
                    self._converter = pylon.ImageFormatConverter()
                    self._converter.OutputPixelFormat = pylon.PixelType_RGB8packed
                    self._converter.OutputBitAlignment = pylon.OutputBitAlignment_MsbAligned

                    # Disable auto white balance
                    self._camera.GetNodeMap().GetNode("BalanceWhiteAuto").SetValue("Off")
                    self._camera.BalanceRatioSelector.SetValue("Red")
                    self._camera.BalanceRatio.SetValue(config_store.remote_config.camera_balance_red)

                    self._camera.BalanceRatioSelector.SetValue("Blue")
                    self._camera.BalanceRatio.SetValue(config_store.remote_config.camera_balance_blue)

                self._configure_roi(config_store, timeString)

                self._camera.GetNodeMap().GetNode("ReverseX").SetValue(self._is_flipped)
                self._camera.GetNodeMap().GetNode("ReverseY").SetValue(self._is_flipped)

                self._apply_frame_rate(self._frame_rate_limit(config_store), timeString)

                self._camera.StartGrabbing(pylon.GrabStrategy_LatestImageOnly)
                print(_time_string(), "Capture session ready")

        self._last_config = ConfigStore(
            dataclasses.replace(config_store.local_config), dataclasses.replace(config_store.remote_config)
        )

        if self._camera is None:
            return False, None
        else:
            try:
                with self._camera.RetrieveResult(100, pylon.TimeoutHandling_Return) as grab_result:
                    if grab_result and grab_result.GrabSucceeded():
                        self._last_failed_time = None
                        if self._converter == None:
                            return True, grab_result.Array
                        else:
                            return True, self._converter.Convert(grab_result).Array
                    else:
                        if grab_result:
                            print(timeString, "Grab Failed: ", grab_result.GetErrorCode(), " ", grab_result.GetErrorDescription())
                        else:
                            print(timeString, "Grab Result is None")
                        
                        if self._last_failed_time == None:
                            self._last_failed_time =  time.time()
                        elif time.time() - self._last_failed_time > PylonCapture.failed_time_restart_timeout:
                            print(timeString, "Multiple consecutive capture failures, restarting")
                            exit_for_restart(self._camera)
                        
                        return False, None
            except Exception:
                print(timeString, "Error when capturing frame:", traceback.format_exc())
                if self._last_failed_time == None:
                    self._last_failed_time =  time.time()
                elif time.time() - self._last_failed_time > PylonCapture.failed_time_restart_timeout:
                    print(timeString, "Multiple consecutive capture failures, restarting")
                    exit_for_restart(self._camera)
                return False, None


class GStreamerCapture(Capture):
    """ "Read from camera with GStreamer."""

    def __init__(self) -> None:
        pass

    _video = None
    _last_config: ConfigStore

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        if self._video != None and self._config_changed(self._last_config, config_store):
            print("Config changed, stopping capture session")
            self._video.release()
            self._video = None
            time.sleep(2)

        if self._video == None:
            if config_store.remote_config.camera_id == "":
                print("No camera ID, waiting to start capture session")
            else:
                print("Starting capture session")
                self._video = cv2.VideoCapture(
                    "v4l2src device="
                    + str(config_store.remote_config.camera_id)
                    + ' extra_controls="c,exposure_auto='
                    + str(config_store.remote_config.camera_auto_exposure)
                    + ",exposure_absolute="
                    + str(config_store.remote_config.camera_exposure)
                    + ",gain="
                    + str(int(config_store.remote_config.camera_gain))
                    + ',sharpness=0,brightness=0" ! image/jpeg,format=MJPG,width='
                    + str(config_store.remote_config.camera_resolution_width)
                    + ",height="
                    + str(config_store.remote_config.camera_resolution_height)
                    + " ! jpegdec ! video/x-raw ! appsink drop=1",
                    cv2.CAP_GSTREAMER,
                )
                print("Capture session ready")

        self._last_config = ConfigStore(
            dataclasses.replace(config_store.local_config), dataclasses.replace(config_store.remote_config)
        )

        if self._video != None:
            retval, image = self._video.read()
            if not retval:
                print("Capture session failed, restarting")
                self._video.release()
                self._video = None  # Force reconnect
                sys.exit(1)
            return retval, image
        else:
            return False, cv2.Mat(numpy.ndarray([]))


class SimCapture(Capture):
    """Renders the frames a camera on a simulated robot would capture.

    This runs Northstar against a robot simulation instead of a robot. Rather
    than reading a camera, it subscribes over NetworkTables to the simulated
    robot's pose and to the camera's robot-to-camera transform, and draws the
    AprilTags the camera would see from there (refer to TagRenderer). The image
    has the size the robot configures and the intrinsics and lens distortion of
    the camera's calibration, so detection, pose estimation and publishing run
    exactly as they do on the robot.

    Each frame shows the latest pose Northstar has heard about, and is stamped
    with the time of the robot loop that pose is from rather than the time it
    was drawn, since the robot's values reach Northstar some time after the
    loop that set them. A frame waits for a later moment than the last one, as
    a camera can't capture a moment the simulation hasn't reached. The robot
    sends its values every 100 ms unless it flushes NetworkTables more often,
    and a frame per loop needs it to flush every loop.

    Like a cropped Basler camera's, the image is centered on the calibration's
    image, so the principal point is shifted by the same amount as on the
    robot. Exposure, gain and the other image settings have no effect.
    """

    # The simulated robot's true pose. AdvantageKit publishes every logged
    # output to NetworkTables in simulation, and 3061-lib logs the pose from
    # the wheels and gyro alone here. The wheels never slip in simulation, so
    # it is the true pose. The estimated pose would not do: vision corrects it,
    # so the camera's own observations would move the pose it is drawn from.
    ROBOT_POSE_TOPIC = "/AdvantageKit/RealOutputs/Drivetrain/OdometryPose"

    # AdvantageKit publishes the time of every robot loop here, but publishes
    # an output only when it changes. So the pose is the robot's pose as of
    # the latest loop, even while the robot is still.
    ROBOT_LOOP_TOPIC = "/AdvantageKit/Timestamp"

    # The robot's loop period. A pose this recent may be followed by another
    # that is still on its way (refer to _wait_for_next_moment).
    ROBOT_LOOP_PERIOD_S = 0.02

    # How long to wait for the robot's next loop before giving up on a frame,
    # such as while the simulation is paused
    ROBOT_LOOP_TIMEOUT_S = 0.5

    # The rate when nothing caps the camera's frame rate. The real cameras are
    # never run faster than this.
    MAX_FPS = 50.0

    # Nothing to release on a restart (refer to exit_for_restart)
    _camera = None

    def __init__(self) -> None:
        self._pose_subscriber: Union[None, ntcore.StructSubscriber] = None
        self._robot_loop_subscriber: Union[None, ntcore.IntegerSubscriber] = None
        self._robot_to_camera_subscriber: Union[None, ntcore.DoubleArraySubscriber] = None
        self._renderer: Union[None, TagRenderer] = None
        # What the renderer was built from, to tell when it must be rebuilt
        self._renderer_calibration = None
        self._renderer_resolution: Union[None, Tuple[int, int]] = None
        self._next_frame_time = 0.0
        # The moment the last frame showed, in microseconds on ntcore's clock
        self._last_moment = 0
        self._capture_timestamp: Union[None, float] = None
        self._waiting_for: Union[None, str] = None

    def get_capture_timestamp(self) -> Union[None, float]:
        return self._capture_timestamp

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        timeString = _time_string()
        if self._pose_subscriber is None:
            nt = ntcore.NetworkTableInstance.getDefault()
            self._pose_subscriber = nt.getStructTopic(self.ROBOT_POSE_TOPIC, Pose2d).subscribe(Pose2d())
            self._robot_loop_subscriber = nt.getIntegerTopic(self.ROBOT_LOOP_TOPIC).subscribe(0)
            config_table = nt.getTable("/" + config_store.local_config.device_id + "/config")
            self._robot_to_camera_subscriber = config_table.getDoubleArrayTopic("robot_to_camera").subscribe([])
        self._capture_timestamp = None

        self._wait_for_next_frame(config_store)

        missing = self._missing_input(config_store)
        if missing is None:
            moment = self._wait_for_next_moment()
            if moment is None:
                missing = "the robot's next loop (is the simulation paused?)"
        if missing is not None:
            if missing != self._waiting_for:
                print(timeString, "Simulated camera is waiting for", missing)
                self._waiting_for = missing
            return False, None
        if self._waiting_for is not None:
            print(timeString, "Simulated camera is rendering frames")
            self._waiting_for = None

        self._update_renderer(config_store, timeString)
        values = self._robot_to_camera_subscriber.get()
        robot_to_camera = Transform3d(
            Translation3d(values[0], values[1], values[2]),
            Rotation3d(Quaternion(values[3], values[4], values[5], values[6])),
        )
        robot_pose, moment_time = moment
        field_to_camera = Pose3d(robot_pose).transformBy(robot_to_camera)
        image = self._renderer.render(
            field_to_camera, config_store.remote_config.tag_layout, config_store.remote_config.fiducial_size_m
        )
        self._last_moment = moment_time
        self._capture_timestamp = moment_time / 1000000.0
        return True, image

    def _wait_for_next_moment(self) -> Union[None, Tuple[Pose2d, int]]:
        """The robot's pose at a moment later than the last frame's, and that moment.

        Returns None if no later moment arrives soon. The moment is the time
        of a robot loop, as AdvantageKit logged it, converted by ntcore to its
        own clock, in microseconds.

        A pose's own timestamp is the loop that set it. AdvantageKit sends the
        loop's time before its outputs, on a thread of its own, so the time of
        a loop can arrive before that loop's pose. While the robot is moving,
        then, a frame is stamped with its pose's time, not the latest loop's.
        Once the pose has been unchanged for two loops, the robot is still, and
        the pose is its pose as of the latest loop.
        """
        deadline = time.monotonic() + self.ROBOT_LOOP_TIMEOUT_S
        while True:
            loop_time = self._robot_loop_subscriber.getAtomic().time
            pose = self._pose_subscriber.getAtomic()
            if loop_time - pose.time < 1.5 * self.ROBOT_LOOP_PERIOD_S * 1000000:
                moment_time = pose.time
            else:
                moment_time = loop_time
            if moment_time > self._last_moment:
                return pose.value, moment_time
            if time.monotonic() > deadline:
                return None
            time.sleep(0.001)

    def _wait_for_next_frame(self, config_store: ConfigStore) -> None:
        """Deliver frames at the rate the real camera would be capped at."""
        fps = PylonCapture._frame_rate_limit(config_store)
        if fps <= 0 or fps > self.MAX_FPS:
            fps = self.MAX_FPS
        now = time.monotonic()
        if now < self._next_frame_time:
            time.sleep(self._next_frame_time - now)
        # Keep to the schedule, unless rendering has fallen behind it
        self._next_frame_time = max(self._next_frame_time, now) + 1.0 / fps

    def _missing_input(self, config_store: ConfigStore) -> Union[None, str]:
        """What the next frame can't be drawn without, or None if nothing is missing."""
        local = config_store.local_config
        remote = config_store.remote_config
        if not local.has_calibration:
            # CalibrationConfigSource logs why
            return "a calibration for the camera"
        if local.calibration_resolution is None and (
            remote.camera_resolution_width <= 0 or remote.camera_resolution_height <= 0
        ):
            return "the camera resolution, which the calibration doesn't record"
        if remote.tag_layout is None:
            return "the tag layout"
        if remote.fiducial_size_m <= 0:
            return "the tag size"
        if len(self._robot_to_camera_subscriber.get()) != 7:
            return (
                f"the robot-to-camera transform on /{local.device_id}/config/robot_to_camera "
                "(x, y, z, qw, qx, qy, qz)"
            )
        if self._pose_subscriber.getAtomic().time == 0:
            return f"the robot's pose on {self.ROBOT_POSE_TOPIC}"
        if self._robot_loop_subscriber.getAtomic().time == 0:
            return f"the robot's loop time on {self.ROBOT_LOOP_TOPIC}"
        return None

    def _update_renderer(self, config_store: ConfigStore, timeString: str) -> None:
        """Size the image and set up the renderer when the calibration or resolution changes."""
        local = config_store.local_config
        remote = config_store.remote_config
        resolution = (remote.camera_resolution_width, remote.camera_resolution_height)
        calibration = (local.calibration_camera_matrix, local.distortion_coefficients)
        if (
            self._renderer is not None
            and resolution == self._renderer_resolution
            and all(a is b for a, b in zip(calibration, self._renderer_calibration))
        ):
            return

        width, height = resolution
        if local.calibration_resolution is None:
            # Nothing to center the image in, so take it as the calibration's image
            local.image_roi = None
            print(timeString, f"Simulated image {width}x{height}, the size of the calibration image")
        else:
            calibration_width, calibration_height = local.calibration_resolution
            if not (0 < width <= calibration_width and 0 < height <= calibration_height):
                width, height = calibration_width, calibration_height
            local.image_roi = ImageROI(
                offset_x=(calibration_width - width) // 2,
                offset_y=(calibration_height - height) // 2,
                width=width,
                height=height,
                sensor_width=calibration_width,
                sensor_height=calibration_height,
            )
            print(
                timeString,
                f"Simulated image {width}x{height} at ({local.image_roi.offset_x}, {local.image_roi.offset_y}) "
                f"in the {calibration_width}x{calibration_height} calibration image",
            )
        update_camera_matrix(local, timeString)

        start = time.time()
        self._renderer = TagRenderer(local.camera_matrix, local.distortion_coefficients, width, height)
        self._renderer_calibration = calibration
        self._renderer_resolution = resolution
        print(_time_string(), f"Prepared the simulated camera's lens model in {time.time() - start:.1f} s")


CAPTURE_IMPLS = {
    "": DefaultCapture,
    "avfoundation": AVFoundationCapture,
    "pylon": lambda: PylonCapture(),
    "pylon-flipped": lambda: PylonCapture(is_flipped=True),
    "pylon-color": lambda: PylonCapture("color"),
    "pylon-color-flipped": lambda: PylonCapture("color", is_flipped=True),
    "pylon-cropped": lambda: PylonCapture("cropped"),
    "pylon-cropped-flipped": lambda: PylonCapture("cropped", is_flipped=True),
    "gstreamer": GStreamerCapture,
    "sim": SimCapture,
}
