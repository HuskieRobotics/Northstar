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

import cv2
import numpy
from config.config import ConfigStore, ImageROI, center_image_roi, update_camera_matrix
from output.VideoWriter import FRAMERATE as RECORDING_FRAMERATE
from pypylon import genicam, pylon

# AVFoundation (pyobjc) exists only on macOS. Importing it unconditionally kept
# the whole pipeline from starting anywhere else.
if sys.platform == "darwin":
    import AVFoundation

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


class ReplayCapture(Capture):
    """Plays a recording as if it were coming from the camera.

    For comparing machines on identical frames and for benchmarking without
    cameras; see claude/NUC-EVALUATION.md. The rest of the pipeline runs as
    deployed: config and tag layout from NetworkTables, detection, pose
    estimation, publishing and the stream.

    Frames play in real time at the recording's frame rate, and each is
    delivered replay_repeat times, evenly spaced. A 25 fps recording with
    replay_repeat 2 therefore feeds the pipeline 50 frames a second, as a
    camera does. A repeated frame costs as much as a new one: nothing in the
    pipeline keeps state between frames, and the AprilTag worker copies a frame
    before drawing on it. If the pipeline falls behind, frames are skipped to
    stay in real time, as a camera's would be. Playback starts replay_start_s
    into the recording and loops.

    Decoding a recording costs about as much CPU as detecting tags in it, which
    a camera doesn't need. For CPU measurements, set replay_preload_s: that many
    seconds are decoded into memory at startup and played from there, with no
    decoding while the pipeline runs. Otherwise frames stream from the file.
    """

    STATS_INTERVAL_S = 30
    MISSING_FILE_LOG_INTERVAL_S = 5

    # Frames must arrive as evenly as a camera's. The pipelines' rate gate
    # (FPS_LIMIT_TOLERANCE in __init__.py) drops a frame that comes less than
    # 0.9 of an interval after the last one, so one late frame would cost the
    # next. A sleep can wake late, by about 3 ms on a Mac (timer coalescing)
    # and much less on Linux. So the replay learns how late its sleeps wake,
    # sleeps that much less, and yields for the rest of the wait, so it is
    # never early. Each frame also waits at least MIN_SPACING of the interval
    # after the last one, so a late frame is made up over the next few rather
    # than by one early one.
    MIN_SPACING = 0.95

    # The main loop releases capture._camera when calibration ends
    _camera = None

    def __init__(self) -> None:
        self._opened = False
        self._video: Union[None, cv2.VideoCapture] = None  # when streaming
        self._frames: Union[None, list] = None  # when preloaded
        self._path = ""
        self._repeat = 1
        self._interval = 0.0  # seconds between deliveries
        self._start = 0.0  # time.monotonic() of delivery slot 0
        self._slot = -1  # last delivery slot returned
        self._played = -1  # frames played since the start point, for self._frame
        self._frame: Union[None, numpy.ndarray] = None
        self._last_delivery = 0.0  # time.monotonic() when the last frame was returned
        self._sleep_overshoot = 0.0  # how late a sleep wakes, smoothed, in seconds
        self._roi_inputs = None  # (calibration matrix, width, height) the ROI was set for
        self._missing_file_last_log = 0.0
        self._stats_start = 0.0
        self._stats_delivered = 0
        self._stats_decoded = 0
        self._stats_skipped = 0

    @staticmethod
    def _gray(image: numpy.ndarray) -> numpy.ndarray:
        # The cameras are mono; a recording decodes as BGR
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image

    def _open(self, config_store: ConfigStore, timeString: str) -> bool:
        """Open the recording, skip to the start point, and preload if asked. Resets the timeline."""
        local = config_store.local_config
        self._path = local.replay_file
        if not os.path.isfile(self._path):
            if time.time() - self._missing_file_last_log > self.MISSING_FILE_LOG_INTERVAL_S:
                self._missing_file_last_log = time.time()
                print(timeString, f"Replay file not found: '{self._path}' (set replay_file in the config JSON)")
            return False

        video = cv2.VideoCapture(self._path)
        if not video.isOpened():
            print(timeString, f"Can't open replay file '{self._path}'")
            return False
        fps = video.get(cv2.CAP_PROP_FPS)
        if not 0 < fps <= 240:
            print(timeString, f"Replay file reports {fps} fps; taking it as {RECORDING_FRAMERATE}, the recording rate")
            fps = RECORDING_FRAMERATE
        self._repeat = local.replay_repeat if isinstance(local.replay_repeat, int) and local.replay_repeat >= 1 else 1
        if self._repeat != local.replay_repeat:
            print(timeString, f"replay_repeat must be a whole number of at least 1, not {local.replay_repeat}; using 1")

        skip = max(0, round(local.replay_start_s * fps))
        if local.replay_preload_s > 0:
            count = max(1, round(local.replay_preload_s * fps))
            started = time.time()
            frames = self._load_cache(skip, count, timeString)
            source = "from the cache"
            if frames is None:
                if not self._skip(video, skip, local.replay_start_s, timeString):
                    return False
                # Decode into one array, so saving it needs no second copy
                frames = None
                decoded = 0
                for _ in range(count):
                    success, image = video.read()
                    if not success:
                        break
                    gray = self._gray(image)
                    if frames is None:
                        frames = numpy.empty((count,) + gray.shape, dtype=gray.dtype)
                    elif gray.shape != frames.shape[1:]:
                        print(timeString, f"Replay file '{self._path}' changes frame size; preloading up to there")
                        break
                    frames[decoded] = gray
                    decoded += 1
                if frames is None:
                    print(timeString, f"Replay file '{self._path}' has no frames after the start point")
                    video.release()
                    return False
                frames = frames[:decoded]
                self._save_cache(skip, count, frames, timeString)
                source = "by decoding"
            video.release()
            megabytes = frames.nbytes / 1e6
            # Decoding can take minutes, so stamp what follows with the time now
            timeString = _time_string()
            print(
                timeString,
                f"Preloaded {len(frames)} frames ({len(frames) / fps:g} s, {megabytes:.0f} MB) "
                f"{source} in {time.time() - started:.1f} s",
            )
            self._frames, self._video = list(frames), None
        else:
            if not self._skip(video, skip, local.replay_start_s, timeString):
                return False
            self._frames, self._video = None, video

        self._opened = True
        self._interval = 1.0 / (fps * self._repeat)
        self._start = time.monotonic()
        self._slot = -1
        self._played = -1
        print(
            _time_string(),
            f"Replaying '{self._path}' from {skip / fps:g} s at {fps:g} fps, each frame {self._repeat}x: "
            f"{fps * self._repeat:g} frames a second, {'from memory' if self._frames else 'streaming from the file'}",
        )
        return True

    def _skip(self, video: cv2.VideoCapture, skip: int, start_s: float, timeString: str) -> bool:
        """Decode up to the start point. Recordings have no index (the robot
        stops them abruptly), and OpenCV's seek lands on the wrong frame."""
        started = time.time()
        for _ in range(skip):
            if not video.grab():
                print(timeString, f"Replay file '{self._path}' is shorter than replay_start_s ({start_s} s)")
                video.release()
                return False
        if skip > 0:
            print(_time_string(), f"Skipped {skip} frames to the start point in {time.time() - started:.1f} s")
        return True

    def _cache_path(self, skip: int, count: int) -> str:
        return f"{self._path}.frames{skip}-{skip + count}.npy"

    def _load_cache(self, skip: int, count: int, timeString: str) -> Union[None, numpy.ndarray]:
        """Preloaded frames saved by an earlier run, if newer than the recording.

        Decoding up to a start point minutes into a recording takes a while, and
        an instance restarts whenever NetworkTables drops, so the decoded frames
        are kept next to the recording.
        """
        path = self._cache_path(skip, count)
        try:
            if os.path.getmtime(path) < os.path.getmtime(self._path):
                return None
            return numpy.load(path)
        except (OSError, ValueError):
            return None

    def _save_cache(self, skip: int, count: int, frames: numpy.ndarray, timeString: str) -> None:
        path = self._cache_path(skip, count)
        temporary = path + f".{os.getpid()}.tmp"
        try:
            with open(temporary, "wb") as file:
                numpy.save(file, frames)
            os.replace(temporary, path)
            print(_time_string(), f"Saved the decoded frames to '{path}' for the next start")
        except OSError as error:
            print(_time_string(), f"Couldn't save the decoded frames to '{path}': {error}")
            try:
                os.remove(temporary)
            except OSError:
                pass

    def _close(self) -> None:
        if self._video is not None:
            self._video.release()
        self._video = None
        self._frames = None
        self._opened = False

    def _advance_to(self, played: int) -> bool:
        """Make self._frame the frame `played` frames after the start point. False at the end of the file."""
        if self._frames is not None:
            # Preloaded frames loop without reopening
            self._frame = self._frames[played % len(self._frames)]
            self._played = played
            return True
        while self._played < played - 1:
            if not self._video.grab():
                return False
            self._played += 1
            self._stats_decoded += 1
        if self._played < played:
            success, image = self._video.read()
            if not success:
                return False
            self._played += 1
            self._stats_decoded += 1
            self._frame = self._gray(image)
        return True

    def _update_roi(self, config_store: ConfigStore, timeString: str) -> None:
        """Center the image in the calibration's image, as a cropped camera's is, whenever either changes."""
        local = config_store.local_config
        height, width = self._frame.shape[:2]
        inputs = (local.calibration_camera_matrix, width, height)
        if (
            self._roi_inputs is not None
            and inputs[0] is self._roi_inputs[0]
            and inputs[1:] == self._roi_inputs[1:]
        ):
            return
        self._roi_inputs = inputs
        if local.calibration_camera_matrix is not None:
            center_image_roi(local, width, height, timeString)

    def _wait_until(self, due_at: float) -> None:
        """Return at due_at (time.monotonic()), never before it."""
        sleep_for = due_at - time.monotonic() - self._sleep_overshoot
        if sleep_for > 0:
            woke_due = time.monotonic() + sleep_for
            time.sleep(sleep_for)
            late = time.monotonic() - woke_due
            self._sleep_overshoot = min(
                max(self._sleep_overshoot + 0.1 * (late - self._sleep_overshoot), 0.0), 0.5 * self._interval
            )
        # Yield rather than sleep for the rest: at most a few milliseconds
        while time.monotonic() < due_at:
            time.sleep(0)

    def _log_stats(self, timeString: str) -> None:
        now = time.monotonic()
        if self._stats_start == 0.0:
            self._stats_start = now
            return
        elapsed = now - self._stats_start
        if elapsed < self.STATS_INTERVAL_S:
            return
        print(
            timeString,
            f"Replay: {self._stats_delivered / elapsed:.1f} frames/s delivered, "
            f"{self._stats_decoded / elapsed:.1f} decoded, {self._stats_skipped} skipped to keep up; "
            f"sleeps wake {self._sleep_overshoot * 1000:.1f} ms late",
        )
        self._stats_start = now
        self._stats_delivered = self._stats_decoded = self._stats_skipped = 0

    def get_frame(self, config_store: ConfigStore) -> Tuple[bool, cv2.Mat]:
        timeString = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))
        if not self._opened and not self._open(config_store, timeString):
            return False, None

        # The next slot, or the current one if the pipeline fell behind
        due = int((time.monotonic() - self._start) / self._interval)
        slot = max(self._slot + 1, due)
        self._stats_skipped += slot - self._slot - 1

        if not self._advance_to(slot // self._repeat):
            print(timeString, f"Replay reached the end after {self._played + 1} frames; starting again")
            self._close()
            if not self._open(config_store, timeString):
                return False, None
            slot = 0
            if not self._advance_to(0):
                print(timeString, f"Replay file '{self._path}' has no frames after the start point")
                self._close()
                return False, None

        due_at = max(
            self._start + slot * self._interval,
            self._last_delivery + self.MIN_SPACING * self._interval,
        )
        self._wait_until(due_at)
        self._last_delivery = time.monotonic()
        self._slot = slot

        self._update_roi(config_store, timeString)
        self._stats_delivered += 1
        self._log_stats(timeString)
        return True, self._frame


CAPTURE_IMPLS = {
    "": DefaultCapture,
    "replay": ReplayCapture,
    "pylon": lambda: PylonCapture(),
    "pylon-flipped": lambda: PylonCapture(is_flipped=True),
    "pylon-color": lambda: PylonCapture("color"),
    "pylon-color-flipped": lambda: PylonCapture("color", is_flipped=True),
    "pylon-cropped": lambda: PylonCapture("cropped"),
    "pylon-cropped-flipped": lambda: PylonCapture("cropped", is_flipped=True),
    "gstreamer": GStreamerCapture,
}
if sys.platform == "darwin":
    CAPTURE_IMPLS["avfoundation"] = AVFoundationCapture
