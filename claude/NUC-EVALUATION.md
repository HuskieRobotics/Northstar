# Is the NUC a viable replacement for the Mac mini?

**Status:** not started. As of 2026-12-16 the RAM and SSD are due within a few days.

**Goal:** decide, with measurements, whether the ASUS NUC 15 Pro can replace the M4 Mac mini as the
robot's coprocessor for 2027. The outcome is one of **Go**, **Go with conditions**, or **No-go**
([step 10](#step-10--decide)).

This plan is the **order of work and the pass criteria**. The commands for installing and porting are
in [NUC-PORT.md](NUC-PORT.md); each step below links to the phase it needs. Only the parts of the port
that affect the decision happen before the decision. The dashboard ([Phase 7](NUC-PORT.md#phase-7--web-dashboard)),
Linux power metrics ([4.7](NUC-PORT.md#47-power-metrics)), and the OpenVINO and VA-API code
([Phases 8](NUC-PORT.md#phase-8--object-detection-with-openvino) and [9](NUC-PORT.md#phase-9--match-recording-with-va-api))
wait for a Go, unless 2027 needs them ([step 9](#step-9--headroom-for-2027-extras-only-if-needed)).

**Two kinds of input:**

- **Replayed video from Roboteer Rumble.** It runs on both machines, and on the NUC before any camera
  is connected. Because every run sees the same frames, it's the fair way to compare detection and
  CPU cost between the Mac and the NUC.
- **The real Basler cameras.** Only they can test USB: which ports share a host controller, link
  speed, bandwidth, unplug and recovery, and boot.

---

## Contents

- [What "viable" means](#what-viable-means)
- [Ground rules](#ground-rules)
- [Code for the tests](#code-for-the-tests)
- [Measurement kit](#measurement-kit)
- [Step 0 — Before the parts arrive](#step-0--before-the-parts-arrive)
- [Step 1 — Assemble, BIOS and Ubuntu](#step-1--assemble-bios-and-ubuntu)
- [Step 2 — Build Northstar](#step-2--build-northstar)
- [Step 3 — Replay Roboteer Rumble on the NUC](#step-3--replay-roboteer-rumble-on-the-nuc)
- [Step 4 — USB host controllers and the port map](#step-4--usb-host-controllers-and-the-port-map)
- [Step 5 — Four real cameras](#step-5--four-real-cameras)
- [Step 6 — Run unattended](#step-6--run-unattended)
- [Step 7 — Reliability tests](#step-7--reliability-tests)
- [Step 8 — On the robot](#step-8--on-the-robot)
- [Step 9 — Headroom for 2027 extras (only if needed)](#step-9--headroom-for-2027-extras-only-if-needed)
- [Step 10 — Decide](#step-10--decide)
- [If a step fails](#if-a-step-fails)
- [Results](#results)

---

## What "viable" means

The NUC is viable if it meets every criterion below. Criteria marked *proposed* are starting points;
change them before testing, not after.

| # | Criterion | Pass | Measured in |
| --- | --- | --- | --- |
| C1 | **Legal** | Within the 2027 rules, including how a barebone plus separately bought RAM and SSD is valued | [Step 0](#step-0--before-the-parts-arrive) |
| C2 | **Detection parity** | Replaying the same frames, the NUC finds the same tags as the Mac in at least 99.9 % of frames, with corners within 0.1 px *(proposed)* | [Step 3](#step-3--replay-roboteer-rumble-on-the-nuc) |
| C3 | **Throughput** | Four cameras each hold 50 fps (at least 49 averaged over 30 minutes) with tags in view | [Steps 5](#step-5--four-real-cameras), [7](#step-7--reliability-tests) |
| C4 | **CPU headroom** | Whole machine under 60 % busy with four cameras, recording off ([test 2](NUC-PORT.md#phase-10--acceptance-tests)) | [Steps 3](#step-3--replay-roboteer-rumble-on-the-nuc), [5](#step-5--four-real-cameras) |
| C5 | **Latency** | Median `latencySecs` on the robot no more than 10 ms above the Mac's, measured in the same session *(proposed)* | [Steps 5](#step-5--four-real-cameras), [8](#step-8--on-the-robot) |
| C6 | **USB** | Every camera stays at 5 Gb/s, with no more grab failures than the Mac has on the same cameras | [Steps 4](#step-4--usb-host-controllers-and-the-port-map), [5](#step-5--four-real-cameras) |
| C7 | **Boots unattended** | 20 of 20 power cuts come back publishing, with no keyboard or monitor, before the robot code is ready | [Step 7](#step-7--reliability-tests) |
| C8 | **Recovers** | An unplugged camera is back within 10 s of being plugged in, the other cameras keep running, and a port cycle brings a camera back | [Step 7](#step-7--reliability-tests) |
| C9 | **Thermals** | No sustained throttling in the robot's enclosure over 30 minutes | [Step 8](#step-8--on-the-robot) |
| C10 | **Power** | No reboots during hard driving and pushing, powered through the DC-DC converter | [Step 8](#step-8--on-the-robot) |
| C11 | **Object detection headroom** | The model takes under 20 ms a frame (one frame at 50 fps) on the GPU or the NPU. While it runs flat out, the four AprilTag replays still hold 50 fps with the NUC under 60 % busy. That's a worst case: if the replays slow down only under it, the full test in step 9 decides *(proposed)* | [Step 3](#step-3--replay-roboteer-rumble-on-the-nuc) |
| C12 | *(if needed)* **Recording** | Four cameras record a full match without breaking C3–C5 | [Step 9](#step-9--headroom-for-2027-extras-only-if-needed) |

---

## Ground rules

- **Run the same Northstar commit on both machines.** Until #21 merges, that's the
  `linux-platform-guards` branch. It doesn't change the Mac's default behavior, and the Mac has
  already run it.
- **Only one machine at a time publishes a given camera's `device_id`.** Keep the Mac at `10.30.61.10`
  and give the NUC `10.30.61.11` ([2.3](NUC-PORT.md#23-network)). Before running a camera's instance on
  the NUC, stop it on the Mac, and start it again afterwards:

  ```bash
  launchctl unload ~/Library/LaunchAgents/org.team3061.northstar.configBL.plist   # stop on the Mac
  launchctl load ~/Library/LaunchAgents/org.team3061.northstar.configBL.plist     # restore
  ```

- **Compare in the same session.** The NT time offset is measured once per connection (#14), so
  latency from two different days isn't comparable. Measure the Mac and the NUC back to back.
- **Record each result** in the [Results](#results) table with the date and commit.

---

## Code for the tests

Most of the evaluation needs no new code. Three pieces do.

| Code | Needed by | Status |
| --- | --- | --- |
| **Replay capture** (`capture_impl: "replay"`) | [Step 3](#step-3--replay-roboteer-rumble-on-the-nuc) | Written; see below |
| **Offline replay script** ([tools/replay_detections.py](../tools/replay_detections.py)) | [Step 3](#step-3--replay-roboteer-rumble-on-the-nuc) | Written; see below |
| **Unattended operation**: launchers, port reset, systemd unit, perf monitor | [Step 6](#step-6--run-unattended) | To write. [NUC-PORT 5.2, 5.3, 6 and 4.8](NUC-PORT.md#phase-5--usb-port-map-and-camera-reset); needs the port paths from [step 4](#step-4--usb-host-controllers-and-the-port-map) |

### The replay capture

`ReplayCapture` in [Capture.py](../pipeline/Capture.py) plays a recording as if it came from the
camera. The rest of the pipeline runs as deployed: config and tag layout from NetworkTables,
detection, pose estimation, publishing and the stream server.

There's one replay config per camera in [cameras/robots/replay/](../cameras/robots/replay/), copied
from `competition/` and set up for the q2 recordings below. Put the recordings in `~/Northstar/replay/`,
which git ignores. The keys:

| Key | Meaning |
| --- | --- |
| `replay_file` | The recording to play, relative to the repository |
| `replay_camera_id` | The serial of the camera **that made the recording**. Its calibration is used whatever `camera_id` the robot publishes. This matters: at Roboteer Rumble, BCL was camera 24608715, not today's 24608727 |
| `replay_repeat` | How many times to deliver each frame. Playback always runs in real time at the recorded 25 fps, so `2` gives the pipeline 50 frames a second, as a camera does, and `1` gives 25 |
| `replay_start_s` | Where in the recording to start (default 0) |
| `replay_preload_s` | If positive, decode that many seconds into memory at startup and play them from there. Use this for every CPU measurement; see below |

How it behaves:

- **A repeated frame costs as much as a new one.** `aruco_max` and the pose estimator keep nothing
  from one frame to the next; there's no tracking. The AprilTag worker also copies a frame before
  drawing the stream overlay on it, so a repeated frame arrives clean. A repeat may still be in the
  CPU cache, which saves little, because detection reads each frame many times anyway.
- **Decoding is expensive, so preload for CPU measurements.** Decoding the HEVC recordings takes about
  14 ms of CPU per frame on an M1 Pro dev Mac. Streaming one camera's recording costs about 54 % of a core before
  any detection, about as much as the detection being measured. With `replay_preload_s` set, the replay
  costs about 4 % of a core with detection off. Preloading needs about 58 MB per second of a
  1920 × 1200 recording, about 200 MB per second for all four cameras; 20 s of all four is about 4 GB.
  Streaming is for long runs where CPU isn't being measured.
- **The first start is slow; later ones aren't.** OpenCV can't seek in these recordings, because the
  robot stops them without writing an index. So the first start decodes everything up to
  `replay_start_s`, about 15 s per camera on an M1 Pro for 250 s, and longer with four at once. It saves
  the preloaded frames next to the recording (`<recording>.frames<first>-<last>.npy`, about 4 GB on
  disk for all four), and later starts load them in about a second. That matters because an instance
  restarts whenever NetworkTables drops. A recording newer than its saved frames is decoded again.
- **Frames arrive as evenly as a camera's.** The pipeline's frame-rate gate drops a frame that comes
  less than 0.9 of an interval after the last one. On a Mac, `time.sleep` wakes about 3 ms late, so
  the replay learns how late its sleeps wake and corrects for it; its stats line reports the figure.
  Measured on a dev Mac, replaying BL at 50 fps, the pipeline held 50–51 fps, as BL did live at
  Roboteer Rumble.
- **If the pipeline falls behind**, frames are skipped to stay in real time, as a camera's would be.
  Every 30 s the Out log prints a line like
  `Replay: 50.0 frames/s delivered, 0.0 decoded, 0 skipped to keep up; sleeps wake 3.0 ms late`.
- **Frames** are converted to grayscale, because the cameras are mono. The image is centred in the
  calibration's image, as a cropped camera's is (#18), so the principal point comes out the same as
  live. The q2 recordings are the same size as their calibrations, so there's no shift.
- **Timestamps** use the NT clock when each frame is delivered, as a live camera's do (#14).
- **Real time keeps the timing honest.** Because playback isn't sped up, the robot-side poses and
  `latencySecs` follow the match as it happened.

### The offline replay script

[tools/replay_detections.py](../tools/replay_detections.py) runs every frame of a recording, in
order and exactly once, through `aruco_max` and the pose estimator. It uses no NetworkTables and drops
no frames. It writes one CSV row per frame: tag IDs, corners, the camera pose, and how long detection
and pose estimation took.

```bash
# From the repository root, in Northstar's venv
python tools/replay_detections.py run --video replay/northstar_BL_20261024_091013_raw_iltrr_q2.mkv \
  --camera-id 40708556 --layout <2026 tag layout json> --out bl-nuc.csv
python tools/replay_detections.py compare bl-mac-metal.csv bl-nuc.csv
```

`compare` reports the share of frames with the same tag IDs, the corner and camera-position
differences, and each run's detection time; those are the C2 figures. The layout is the JSON the robot
sends as `tag_layout`, from 3061-lib's `src/main/deploy/apriltags/`. Both the 2026 (`tags`) and 2027
(`field-tags`) schemas work. Where `aruco_max` isn't built, `--detector opencv` runs OpenCV's detector
instead, to try the script out; its results aren't comparable with `aruco_max`'s.

### Which footage

Roboteer Rumble's **qualification match 2 (q2)** is the only match with raw recordings from all four
cameras running together. All four recorded from 09:10:13 until about 09:15:00, when BR and BCH hung
in the USB fault described in #19. That fault came as the match began, so the four-camera footage is
mostly the robot on the field before the match, with at most its first 30 seconds.

That's fine for comparing machines, since both see the same frames. For CPU measurements, though, all
four cameras should be seeing tags. Over the first 280 s, BL sees tags in 86 % of frames and BR in
52 %, but BCL and BCH in under 7 %. In the **250–270 s** window all four see tags in 63–77 % of
frames, so the replay configs start there (`replay_start_s: 250`) and preload 20 s
(`replay_preload_s: 20`). For long streaming runs, set `replay_preload_s` to 0 and `replay_start_s`
to 0.

| Camera | File (in `Roboteer Rumble/Northstar/videos/`) | Serial at the event | Size |
| --- | --- | --- | --- |
| BR | `northstar_BR_20261024_091013_raw_iltrr_q2.mkv` | 40708542 | 1920 × 1200 |
| BL | `northstar_BL_20261024_091013_raw_iltrr_q2.mkv` | 40708556 | 1920 × 1200 |
| BCL | `northstar_BCL_20261024_091013_raw_iltrr_q2.mkv` | **24608715** | 1280 × 960 |
| BCH | `northstar_BCH_20261024_091013_raw_iltrr_q2.mkv` | 40777404 | 1920 × 1200 |

All four are HEVC at 25 fps. The robot stopped them abruptly, so the files have no duration in the
header and ffmpeg warns `File ended prematurely`; read them from the start. The matching robot log is
`akit_26-10-24_14-10-26_iltrr_q2.wpilog`, which is the Mac's live baseline for the same match.

**The replayed frames aren't exactly what the camera saw.** They were HEVC-compressed at 25 fps, while
the Mac processed the uncompressed 50 fps stream. That's fine for comparing machines, because both
replay the same frames. It isn't a way to check the live Mac's detections frame by frame.

---

## Measurement kit

Install once ([step 2](#step-2--build-northstar)): `sudo apt install -y sysstat smartmontools`.

Start these together for a timed run. This example runs 30 minutes, 360 samples 5 s apart:

```bash
mkdir -p ~/eval && cd ~/eval && T=$(date +%m%d-%H%M)
pidstat -u -C python3 5 360 > pidstat-$T.log &       # CPU per process; "Average:" lines are the result
mpstat 5 360 > mpstat-$T.log &                       # whole machine; busy = 100 - %idle
sudo turbostat --quiet --show PkgWatt,PkgTmp,Busy%,Bzy_MHz -i 5 -n 360 > turbostat-$T.log &
( for n in $(seq 360); do
    for d in /sys/bus/usb/devices/*; do
      [ "$(cat $d/idVendor 2>/dev/null)" = 2676 ] && echo "$(date +%T) $(cat $d/serial) $(cat $d/speed)"
    done; sleep 5
  done ) > usb-speed-$T.log &
```

Afterwards:

```bash
awk '$3 != 5000' ~/eval/usb-speed-$T.log      # any camera that fell back from 5 Gb/s
grep -h -E 'Grab Failed|Grab Result is None|restarting|Alarm clock|Device has been removed' \
  ~/Northstar/logs/config*.log | tail -n 50
```

`pidstat` and `top` count 100 % per core, so the four cameras' total can exceed 100 %. Compare whole
machines with `mpstat`'s busy percentage, because the NUC has 14 cores and the Mac has 10.

**On the robot side**, open the robot's log in AdvantageScope. Per camera, under
`/AdvantageKit/Vision/<location>/`, read `AprilTags/Fps`, and `latencySecs` inside
`PoseObservations`. The struct layout is in
[webAppDesign.md §7.3.2](webAppDesign.md#732-decoding-poseobservation).

**Running instances by hand**, before [step 6](#step-6--run-unattended) adds systemd. Without the
launcher there's no automatic restart, so rerun an instance if it exits (for example when the robot
code restarts):

```bash
cd ~/Northstar && source venv/bin/activate && mkdir -p logs
for i in BR BL BCL BCH; do
  nohup python3 __init__.py --config cameras/robots/competition/config$i.json \
    >> logs/config${i}Out.log 2>> logs/config${i}Error.log &
done
pkill -f '__init__.py --config'      # stop them all
```

---

## Step 0 — Before the parts arrive

1. **Ask the FRC Q&A** how a barebone plus separately bought RAM and SSD is valued (C1). Then check the
   2027 game manual's cost and coprocessor rules at kickoff. The same rules also decide whether the Mac
   mini is still legal.
2. **Collect the Mac baseline from Roboteer Rumble q2.** The CPU figures are already in the
   [Results](#results). From the q2 wpilog, add each camera's average `AprilTags/Fps` and its median
   and 95th-percentile `latencySecs`.
3. **Time the Mac's boot** on the robot. Start a stopwatch when you switch the robot on. Note when the
   Driver Station shows robot code, and when every camera's `Vision/<location>/ReceivingFrames` turns
   true. C7 compares the NUC with these times.
4. **Order the 19 V DC-DC converter** and a barrel plug that fits the NUC
   ([Phase 11](NUC-PORT.md#phase-11--putting-it-on-the-robot)). It's the longest lead item and isn't
   needed until [step 8](#step-8--on-the-robot).
5. **Gather** a USB stick with Ubuntu Server 24.04 LTS, a monitor and keyboard for the install, an
   Ethernet cable, and camera cables that fit the NUC's ports: Type-A to Micro-B, and USB-C to Micro-B
   for the Thunderbolt ports.
6. **Try the replay tools on the robot's Mac mini** ([Code for the tests](#code-for-the-tests)): one
   replay instance, and the offline script on one recording. That also produces the Mac's half of the
   step 3 comparisons.
7. **Export the object detection model to OpenVINO**, for the headroom check in step 3. The model is
   `wave_fuel_detect`. OpenVINO needs the original `.pt` training weights, because a CoreML model
   can't be converted back; the weights exist. On any machine with Ultralytics:

   ```bash
   yolo export model=wave_fuel_detect.pt format=openvino imgsz=640 half=True
   ```

   Copy the resulting `wave_fuel_detect_openvino_model/` folder to `~/Northstar/models/` on the NUC.

   **The Mac's baseline.** The CoreML model Northstar can use is `wave_fuel_detect-2.mlpackage`,
   exported with Ultralytics 8.4.8 and `nms=True`. That export includes the duplicate filter (NMS) and
   outputs the `coordinates` and `confidence` that `CoreMLObjectDetector` reads. Its weights are
   16-bit, even though `half` was left off, so it runs on the Neural Engine. On an M1 Pro it took
   about 4 ms a frame with the Neural Engine and 16 ms on the CPU alone. The robot's M4 has a faster
   Neural Engine, so take 4 ms as the most the Mac needs. `wave_fuel_detect.mlpackage`, the day-earlier
   export, has no NMS and outputs only the raw `(1, 5, 8400)` tensor, which `CoreMLObjectDetector`
   can't read.

---

## Step 1 — Assemble, BIOS and Ubuntu

Follow [Phase 1](NUC-PORT.md#phase-1--hardware-and-bios) and [Phase 2](NUC-PORT.md#phase-2--install-and-harden-ubuntu).
Then check:

| Check | Command | Expect |
| --- | --- | --- |
| Both DIMMs at full speed | `sudo dmidecode -t memory \| grep -E 'Locator\|Size\|Configured Memory Speed'` | Two 8 GB modules at 5600 MT/s |
| SSD health (it may be old stock) | `sudo smartctl -a /dev/nvme0` | Percentage Used, Power On Hours and Media and Data Integrity Errors all near 0 |
| HWE kernel | `uname -r` | 6.11 or later, not 6.8 |
| USB buffer | `cat /sys/module/usbcore/parameters/usbfs_memory_mb` | `1000` |
| Wireless off | `rfkill list`; `ip link` | Nothing listed; no `wl*` interface |
| Power-on after power loss | Pull the power cord while it's running, then plug it back in | It boots without the power button |

Optional: one overnight pass of MemTest86 from a USB stick, since the memory came through a reseller.

---

## Step 2 — Build Northstar

Follow [Phase 3](NUC-PORT.md#phase-3--toolchain-and-python-environment) on the `linux-platform-guards`
branch, and add `sysstat smartmontools` to the packages.

- **Pass:** `python -c "import aruco_max, pypylon, ntcore; print('ok')"` prints `ok`. That ticks the
  last box on #21, which can then merge.
- **Record**, without blocking on it: does `clinfo` list the Arc GPU, and does `vainfo` list HEVC
  encode? This settles the open question on Arrow Lake support in Intel's packages. The GPU matters
  for the object detection check in step 3, and the encoder for recording in
  [step 9](#step-9--headroom-for-2027-extras-only-if-needed). For the NPU, install its driver
  ([3.2](NUC-PORT.md#32-intel-gpu-media-and-npu-stack)) and check that `/dev/accel/accel0` exists.

---

## Step 3 — Replay Roboteer Rumble on the NUC

No cameras are needed. Copy the four q2 recordings to `~/Northstar/replay/` on the NUC, and to the
same place on the robot's Mac mini for the comparisons.

**NT server:** use the robot on its cart, with the Mac's four instances stopped. It publishes each
camera's config and the field layout, and its log captures `latencySecs`. The alternative is 3061-lib
running in simulation on a laptop ([webAppDesign.md §14.1](webAppDesign.md#141-test-fixture-simulation-plus-a-real-camera)),
with `server_ip` in the replay configs set to the laptop.

1. **One instance.** Run `cameras/robots/replay/configBL.json` by hand (as in the
   [measurement kit](#measurement-kit), with `replay` in place of `competition`). The Out log should
   say `aruco_max adaptive threshold: CPU` and `Replaying …`, the stream should show at
   `http://10.30.61.11:8004/stream.mjpg`, and `fps_apriltags` should read about 50.
2. **Detection parity (C2).** Run the offline script on all four recordings three times: on the
   robot's Mac mini (Metal), on the same Mac with `NORTHSTAR_ARUCO_CPU=1`, and on the NUC. A dev Mac
   won't do, because `aruco_max` doesn't load there (#25). Diff the CSVs. This also settles
   "Verify parity" in [NUC-PORT 4.1](NUC-PORT.md#41-aruco_max-cpu-threshold-path). Use the 2026 tag
   layout the robot used at the event.
3. **Compute cost (C4, first estimate).** From the same runs, compare the average detector time per
   frame on each machine. Then run all four replay configs, preloaded (`replay_preload_s`) and at
   50 fps, for 10 minutes on the NUC with the [measurement kit](#measurement-kit) running. Do it
   twice, once with `apriltags_enable: false` and once as configured; the difference is the
   pipeline's cost. Check that each Out log's `Replay:` line shows 0 skipped. Repeat on the Mac.
4. **Where the work runs.** The 225H has 4 performance cores, 8 efficiency cores and 2 low-power
   efficiency cores. List them with `cat /sys/devices/cpu_core/cpus` (performance) and
   `cat /sys/devices/cpu_atom/cpus` (both kinds of efficiency core). If the detector time varies a lot
   between frames, or `fps_apriltags` won't hold 50, the scheduler may be putting pipelines on
   efficiency cores. Try pinning one instance with `taskset -c <performance cores>` and compare.
5. **Object detection headroom (C11).** This needs no new code, only the model exported in step 0.7
   and OpenVINO's `benchmark_app`, which comes with the `openvino` pip package
   (`pip install openvino` in Northstar's venv). Start the four AprilTag replays and the measurement
   kit as in 3.3, then run the model on each device in turn:

   ```bash
   M=models/wave_fuel_detect_openvino_model/wave_fuel_detect.xml
   benchmark_app -m $M -d GPU -hint latency -t 120
   benchmark_app -m $M -d NPU -hint latency -t 120
   ```

   Record each device's median latency. Compare the replays' `fps_apriltags`, their `Replay:`
   skipped counts, `mpstat` busy, and `turbostat`'s `Bzy_MHz` with the 3.3 run without detection.
   A drop in `Bzy_MHz` means the GPU is taking power from the CPU cores.

   `benchmark_app` runs the model as fast as it can, which is harder than a detection camera capped
   at 50 fps. Treat it as the worst case: if the AprilTag cameras hold up under it, they'll hold up
   under the real detector. If they don't, that isn't yet a failure. The real test then waits for
   the OpenVINO detector ([step 9](#step-9--headroom-for-2027-extras-only-if-needed)), and the NPU,
   which leaves the CPU and GPU alone, becomes the likelier choice.

**Go on if** parity passes and four instances at 50 fps leave the NUC well under 60 % busy. If the
NUC can't keep up on replayed frames, real cameras won't do better. Stop and see
[If a step fails](#if-a-step-fails). If 2027 may need object detection, C11 should pass too.

---

## Step 4 — USB host controllers and the port map

This needs the real cameras. Follow [Phase 5.1](NUC-PORT.md#51-map-the-ports):

1. With nothing plugged in, run `lsusb -t`. Record **how many xHCI host controllers** there are and
   which bus belongs to each.
2. Plug one camera into each of the six USB 3 ports in turn. Record the port's SuperSpeed and
   High-Speed paths, its controller, and the speed the camera negotiates.
3. Write it up as `NUCPorts.md`, in the format of [MacMiniPorts.md](../MacMiniPorts.md).
4. **Choose the camera-to-port assignment.** Spread the cameras across controllers, and give BCL,
   the busiest camera, the least-shared one. Check that every cable end fits the port it's assigned.
5. **One live camera.** With the robot on its cart, stop the Mac's instance for BL, move BL's cable to
   the NUC and run `configBL` by hand. Pass: 50 fps, `speed` = `5000`, and tags detected on the stream.

---

## Step 5 — Four real cameras

Move all four cameras to the NUC on the ports from step 4, and stop all four of the Mac's instances.
Put tags in view of every camera; detection cost depends on what's in view. Run for 30 minutes by hand
with the [measurement kit](#measurement-kit), and leave the dashboard streams closed.

- **C3:** every camera at 50 fps throughout.
- **C4:** `mpstat` busy under 60 %. Compare with [step 3](#step-3--replay-roboteer-rumble-on-the-nuc)'s
  replay figure; the difference is what pylon and USB cost.
- **C6:** no camera below 5000 in the USB speed log, and grab failures no worse than on the Mac.
  The Mac logged `Payload data has been discarded … insufficient bandwidth` on BL during Roboteer
  Rumble, so count those on both machines.
- **C5:** move the four cables back to the Mac and run the same 10 minutes there, so the latency
  comparison comes from the same session.

**If the controllers are shared** and a camera loses frames, try another assignment from step 4
before concluding anything.

---

## Step 6 — Run unattended

Now write and install the unattended-operation code: launchers with the OS `case` around the reset,
`ns-usb-port-cycle`, the `northstar@` systemd unit, and the Linux perf monitor
([NUC-PORT 5.2, 5.3, 6, 4.8](NUC-PORT.md#phase-5--usb-port-map-and-camera-reset)). Use the port paths
from `NUCPorts.md`.

Check that the error logs show no pylon thread-priority warnings. The unit's `LimitRTPRIO` lets the grab
threads run at real-time priority, which they couldn't do in the hand-run tests.

Then repeat the 30-minute run from [step 5](#step-5--four-real-cameras) under systemd. This is the
formal [test 2](NUC-PORT.md#phase-10--acceptance-tests); its figures go in the Results.

---

## Step 7 — Reliability tests

Under systemd, on the bench:

| Test | How | Pass |
| --- | --- | --- |
| **Cold boot (C7)**, [test 1](NUC-PORT.md#phase-10--acceptance-tests) | Cut power at the wall 20 times. Time each boot as in step 0.3; `systemd-analyze` shows where the time goes | 20 of 20 come back publishing, before the robot code is ready |
| **Unplug (C8)**, test 5 | Pull one camera for 30 s mid-run, then plug it back in. Repeat for each camera | Back within 10 s of being plugged in; the other cameras' logs show no `restarting` and their fps doesn't dip |
| **Port cycle (C8)**, test 6 | `sudo ns-usb-port-cycle <path>` on each camera's port while it streams | Camera drops off and returns every time. If the port's `disable` file doesn't exist, note it; that changes the reset design ([5.2](NUC-PORT.md#52-reset-script-replaces-reenumerate)) |
| **Live tuning**, test 8 | Change `camera_exposure` and `camera_gain` from the robot | Applied without a restart, as on the Mac |
| **NT restart** | Restart the robot code | Each instance restarts once and resumes publishing, as on the Mac |

The hung-but-attached camera from #19 can't be reproduced on demand, so it isn't tested here.

---

## Step 8 — On the robot

Wire the converter and mount the NUC ([Phase 11](NUC-PORT.md#phase-11--putting-it-on-the-robot)).

1. **Power draw.** With an inline meter on the converter's output, run four cameras and record the
   watts, both at idle and at full load. Check that the converter is rated well above the full-load
   figure.
2. **Thermals (C9).** Run the 30-minute load with the enclosure closed and `turbostat` logging.
   `Bzy_MHz` falling under steady load, or `PkgTmp` near 100 °C, means throttling.
3. **Pose parity on the field.** Park the robot facing several tags. Log 60 s with the Mac, then move
   the four cables and log 60 s with the NUC. In AdvantageScope compare `RobotPosesAccepted` (mean and
   spread) and the accepted and rejected counts. Also compare median `latencySecs` (C5).
4. **Brownout (C10).** Drive hard, then push against a wall or another robot. Afterwards,
   `journalctl --list-boots` should show no new boot, and the Driver Station log shows how low the
   battery went. The 9 V minimum input of the candidate converters is the risk to watch.
5. **A full practice session** with the NUC as the only coprocessor. Afterwards, check the logs for
   restarts, grab failures and USB speed drops.

---

## Step 9 — Headroom for 2027 extras (only if needed)

Skip this unless 2027's game calls for object detection or match recording.

- **Object detection.** The headroom check is in [step 3](#step-3--replay-roboteer-rumble-on-the-nuc).
  If 2027 needs detection, write `OpenVINOObjectDetector`
  ([Phase 8](NUC-PORT.md#phase-8--object-detection-with-openvino), steps 3–5) and check it against the
  CoreML model on the same frames. Then run `configCenter` on the color camera alongside the four
  AprilTag cameras for [test 11](NUC-PORT.md#phase-10--acceptance-tests). The color camera is a fifth
  USB camera, so place it using the controller map from step 4.
- **Recording.** The encoder check in [Phase 9](NUC-PORT.md#phase-9--match-recording-with-va-api) shows
  whether VA-API HEVC works. Measuring the real cost needs the `VideoWriter` change. For comparison,
  the Mac's encoders at Roboteer Rumble used about 15 % of a core each, and there are two per camera.

---

## Step 10 — Decide

Fill in the [Results](#results) and choose:

- **Go.** Finish the port: dashboard, power metrics, the README's "Bringing up a NUC" section, and
  whichever extras 2027 needs. Keep both platforms working, so either machine can go on the robot.
  Update the status line in [NUC-PORT.md](NUC-PORT.md).
- **Go with conditions.** Viable once something specific changes: a different converter, more cooling,
  pinned cores, a different port assignment. List each condition and retest it.
- **No-go.** Record which criterion failed and by how much. The fallbacks are another coprocessor, or
  splitting the cameras across two machines. Each camera is its own process talking to
  NetworkTables, so a split needs almost no code.

---

## If a step fails

| Symptom | Check first |
| --- | --- |
| A camera holds less than 50 fps while CPU is available | Controller sharing: try another assignment from step 4. Look for `Payload data has been discarded` in that camera's log |
| Grabs fail intermittently under load | `usbfs_memory_mb` isn't `1000` ([2.2](NUC-PORT.md#22-robot-specific-hardening)) |
| A camera negotiates 480 instead of 5000 | The cable or port; try the same cable on another port |
| High CPU, or detector time varies a lot from frame to frame | Efficiency-core scheduling ([step 3.4](#step-3--replay-roboteer-rumble-on-the-nuc)); the BIOS performance mode; `energy_performance_preference` set to `performance` |
| High latency with normal CPU | Compare with the Mac in the same session (#14); a stream left open in a browser costs CPU |
| Doesn't come back after a power cut | BIOS *After Power Failure*; `GRUB_RECORDFAIL_TIMEOUT=0` |
| Throttling in the enclosure | The fan profile in the BIOS; airflow around the intake |
| Reboots while driving | The converter's minimum input voltage against the battery's low point in the DS log |

---

## Results

Fill in as you go. The Mac figures already here came from earlier measurements.

| Measurement | Mac mini (M4) | NUC 15 Pro | Criterion | Date, commit |
| --- | --- | --- | --- | --- |
| CPU, 4 cameras, Metal, recording off (match) | 171 % total, 22 % busy | — | | 2026-10 |
| CPU, 3 cameras, CPU threshold (field) | 194 % total (57–71 % each), 25 % busy | — | | 2026-12-02 |
| CPU, 4 cameras, Metal, recording on (Roboteer Rumble q2) | 42–47 % each, 177 % total; encoders ≈15 % each; 33 % busy | — | | 2026-10-24 |
| Detection parity on replayed q2 | Metal vs CPU: | NUC vs Mac: | C2 | |
| Detector time per frame, replayed q2 (ms) | | | | |
| Replay, 4 × 50 fps, detection cost (busy %) | | | C4 | |
| Live, 4 cameras, 30 min: fps per camera | | | C3 | |
| Live, 4 cameras, 30 min: busy % | | | C4 | |
| Median / p95 `latencySecs` | | | C5 | |
| USB speed drops; grab failures | | | C6 | |
| Host controllers; camera-to-port assignment | — | | C6 | |
| Boot to publishing (s); robot code ready (s) | | | C7 | |
| Cold boots that came back | — | / 20 | C7 | |
| Unplug recovery (s); port cycle works | | | C8 | |
| Package temperature, throttling (enclosure) | — | | C9 | |
| Power draw, idle / full (W) | — | | C10 | |
| Reboots while driving | — | | C10 | |
| Object detection latency, GPU / NPU (ms) | ≈4 ms on the Neural Engine, 16 ms CPU only (CoreML with NMS, M1 Pro; the M4 should be faster) | | C11 | 2026-12-16 |
| AprilTag replays during detection: fps, busy %, `Bzy_MHz` | — | | C11 | |
| Recording, 4 cameras *(if needed)* | | | C12 | |
| **Decision** | | | | |
