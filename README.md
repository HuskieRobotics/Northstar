# Northstar — Huskie Robotics, FRC Team 3061

Team 3061's fork of [6328's Northstar](https://github.com/Mechanical-Advantage/Northstar), the
AprilTag tracking and object-detection coprocessor system, running on a Mac mini on the robot.

> Upstream's notice still applies to their code: it is provided for reference and **6328 does not
> support other teams using it**. If you are arriving here looking for a vision solution, use
> [PhotonVision](https://photonvision.org) or [Limelight](https://limelightvision.io).
>
> This fork carries local changes and is periodically hand-merged from upstream. Where this
> repository and upstream differ, **this repository is what runs on our robot** — do not assume
> upstream documentation describes our behaviour.

Object detection models are **not** in this repo (they are large). They live
[in Google Drive](https://drive.google.com/drive/folders/1l3Bx3FGBGiY3hcpaPtvrNNPMZHChCi9w) under an
AGPL-3.0 licence, alongside their licence file.

---

## Contents

- [How it runs](#how-it-runs) — the process model, in one picture
- [Bringing up a new Mac mini](#bringing-up-a-new-mac-mini) — the full checklist
- [Day-to-day operation](#day-to-day-operation)
- [Reference](#reference) — ports, cameras, robot configurations
- [Running against a robot simulation](#running-against-a-robot-simulation) — simulated cameras
  drawn from the simulated robot's pose
- [Testing at home with the test platform](#testing-at-home-with-the-test-platform) — real cameras,
  with the robot code simulated on a laptop
- [Development notes](#development-notes) — the things that were hard to work out
- [Calibration](#calibration) — the target, the capture strategy, producing the intrinsics
- [History](#history) — superseded configurations, kept for context

Further reading in this repo:

| Document | What it covers |
| --- | --- |
| [`webapp/README.md`](webapp/README.md) | The status dashboard: running it, deploying it, troubleshooting |
| [`claude/webAppDesign.md`](claude/webAppDesign.md) | Design record — how Northstar behaves, every NT key, and *why* each decision was made. The most complete description of this system's runtime behaviour |
| [`claude/MOVE-TO-HOME.md`](claude/MOVE-TO-HOME.md) | One-time migration of the deployment off `~/Documents` |
| [`MacMiniPorts.md`](MacMiniPorts.md) | Physical port layout, front and back |
| [`claude/NUC-PORT.md`](claude/NUC-PORT.md) | Plan for porting Northstar to an ASUS NUC 15 Pro running Ubuntu, the fallback if the Mac mini is not legal for 2027 |

---

## How it runs

Northstar is **not one process**. It is one Python process per camera, each with its own config
file, NetworkTables device ID, and MJPEG stream ports:

```
launchd  →  cameras/robots/<profile>/config<X>.sh  →  python3 __init__.py --config config<X>.json
 (plist)      (while-true wrapper, re-enumerates USB)         (the actual pipeline)
```

Five consequences that catch people out:

- **The launchd PID is the shell wrapper, not Python.** The wrapper restarts Python in a `while true`
  loop, so launchd can report a service as running while Python crash-loops.
- **Northstar exits when it loses NetworkTables.** The wrapper restarts it. One restart per instance
  follows every roboRIO reboot or code redeploy — that is normal, not a fault.
- **A restart gets 5 s to exit, then is killed.** A camera that hangs while still attached answers
  nothing, and pylon used to spend over 100 s timing out while releasing it. Every restart path now
  goes through `exit_for_restart()` in `pipeline/Capture.py`, which arms `SIGALRM` first. When it
  fires, the error log shows the wrapper's `Alarm clock: 14` line. That means the camera was not
  answering, not that Northstar crashed.
- **A frame that raises is skipped; a worker that dies restarts the instance.** The AprilTag and
  object detection pipelines each run in a worker thread. An exception while processing a frame is
  logged and that frame dropped, so the pipeline keeps running and its FPS shows how many frames
  fail. The error log gets the first traceback, then at most one every 5 s with a count of the
  frames skipped since. If a worker thread still dies, the main loop logs `The <pipeline> worker has
  stopped; restarting` and exits through `exit_for_restart()`. Before, a dead worker left the process
  running but publishing nothing for that pipeline.
- **stdout and stderr go to `logs/config<X>Out.log` and `logs/config<X>Error.log`**, appended
  indefinitely with no rotation. **Both are timestamped** — stdout by Python's own prints, stderr by a
  wrapper in `config*.sh`, because OpenCV, Pylon and tracebacks write bare lines. Since launchd never
  truncates these files, a line without a date is older than that wrapper and can be ignored.

Each instance publishes to `/{device_id}/output` and reads camera settings from `/{device_id}/config`
on the roboRIO's NetworkTables server. Full key list in
[`claude/webAppDesign.md` §7](claude/webAppDesign.md).

---

## Bringing up a new Mac mini

Ordered so each step only depends on earlier ones. Budget a couple of hours.

### 1. Hardware and macOS

- 2024 Mac mini (M-series). Ours is **MU9D3LL/A**.
- macOS Sequoia 15.7.1 *(spare unit runs macOS 26.2)*.
- **System Settings → Energy:**
  - ✅ *Start up automatically after a power failure* — this is what powers the mini on when the robot
    is switched on. Without it nothing else here matters.
  - ✅ *Prevent automatic sleeping when the display is off*

### 2. Network

The Mac mini needs a **static IP** so the dashboard is always at a known address and nothing depends
on the radio's DHCP lease.

**System Settings → Network → Ethernet → Details… → TCP/IP**

| Setting | Value |
| --- | --- |
| Configure IPv4 | **Manually** |
| IP Address | **`10.30.61.10`** |
| Subnet Mask | `255.255.255.0` |
| Router | *(leave blank)* |

This follows the FRC `10.TE.AM.x` convention for team 3061: the radio is `.1`, the roboRIO is `.2`,
and `.10` sits below the radio's DHCP pool so it cannot collide with a leased address.

Wire it to the robot radio or the onboard switch — this is the interface the roboRIO is reached on,
not Wi-Fi.

**Leave Router blank** so the Mac can use Wi-Fi for the internet while it is wired to the robot.
macOS sends anything that isn't on a local subnet to the router of its highest-priority network, and
with `10.30.61.1` filled in that can be the radio, which has no internet. Without it, Ethernet
carries only `10.30.61.x` traffic, which is everything Northstar talks to. Turn Wi-Fi off for
competition: FRC rules don't allow wireless devices on the robot other than the radio.

Verify once the robot is powered:

```bash
ping -c 3 10.30.61.2         # the roboRIO
route -n get 10.30.61.2      # interface: the Ethernet port (usually en0)
route -n get default         # interface: Wi-Fi when it's on; an error when it's off
```

The dashboard is then at **`http://10.30.61.10:5800`**, and each camera's debug stream at
`http://10.30.61.10:<port>/stream.mjpg`.

> `server_ip` in every `cameras/robots/*/config*.json` must point at the roboRIO — `10.30.61.2`.
> Check this before an event: a config left at `127.0.0.1` from bench testing will start cleanly,
> connect to nothing, and look like a camera fault.

### 3. Accounts and permissions

- User account: `nnrobot`.
- **Passwordless sudo** — `power_metrics.py` shells out to `sudo powermetrics`:
  ```bash
  sudo visudo
  # add:
  nnrobot ALL=(ALL) NOPASSWD: ALL
  ```
  ([background](https://stackoverflow.com/questions/30731782/run-sudo-as-specific-user-without-password))
- **Full Disk Access** for `/bin/bash` — on macOS 26.2 add **Terminal** instead.
  ([why this is invisible in Settings](https://apple.stackexchange.com/questions/376474/enabling-bin-bash-on-catalina-invisible-to-system-preferences-security-p))

  > 🗑️ **Probably obsolete — verify, then delete this step.** It existed to work around TCC while the
  > repo lived in `~/Documents`. With the repo at `~/Northstar` nothing should need the grant. Confirm
  > on a fresh bring-up by leaving it out and checking that the launch agents still start, then remove
  > this bullet. Do not remove it on assumption: a silent TCC failure looks like a camera that never
  > comes up.

> ⚠️ **Clone the repo to `~/Northstar`, not `~/Documents`.** macOS protects `~/Documents` with TCC and
> grants access **per executable**. Terminal has that grant, so everything works interactively, but a
> launchd agent has none and cannot prompt for one — it simply gets `EPERM` on files that plainly
> exist. See [`claude/MOVE-TO-HOME.md`](claude/MOVE-TO-HOME.md).

### 4. Performance and noise reduction

**First give Terminal Full Disk Access:** **System Settings → Privacy & Security → Full Disk
Access**, add **Terminal**, then quit and reopen Terminal. The two `com.apple.universalaccess` lines
below need it, because macOS lets only an app with Full Disk Access write that domain. Without it
they fail with `Could not write domain com.apple.universalaccess; exiting`. On macOS 15, step 3's
grant to `/bin/bash` doesn't cover this: commands typed in Terminal run with Terminal's permissions.
(On macOS 26.2, step 3 already added Terminal.)

```bash
sudo pmset -a sleep 0 displaysleep 0 disksleep 0
sudo mdutil -i off -a                       # disable Spotlight indexing
defaults write com.apple.Accessibility DifferentiateWithoutColor -int 1
defaults write com.apple.Accessibility ReduceMotionEnabled -int 1
defaults write com.apple.universalaccess reduceMotion -int 1         # needs Full Disk Access
defaults write com.apple.universalaccess reduceTransparency -int 1   # needs Full Disk Access
```

Also disable the screensaver.

### 5. Toolchain

| Tool | Notes |
| --- | --- |
| **Xcode** | Install and **accept the licence agreement** — builds fail cryptically otherwise |
| **Homebrew** | |
| **Python 3.12.10** | **From [python.org](https://www.python.org/downloads/), not Homebrew** — installs to `/Library/Frameworks/Python.framework/Versions/3.12/`, which is the path the venv step below uses. Newest version Core ML Tools 8.1 supports |
| **cmake 3.31.8** | Download the source and build per its README |
| **ffmpeg** | `brew install ffmpeg` — used for match recording |
| **opencv@4** | `brew install opencv@4` — needed to build `aruco_max_cpp` |
| **Pylon 25.09** | From Basler, for the cameras. Includes the pylon Viewer |
| **Node ≥ 24** | Only for the web dashboard. System-wide install, **not nvm** |
| **GitHub Desktop, VS Code** | Convenience |

> ⚠️ **Create the virtualenv with Python 3.12 explicitly.** Homebrew puts a newer `python3` (3.14 at
> time of writing) first on `PATH`, and `python3 -m venv venv` will either fail in `ensurepip` or
> silently build the wrong interpreter. Every pin in `requirements.txt` — `coremltools==8.1`,
> `pyntcore`, `pypylon` — is a 3.12-era wheel with no 3.14 build.
>
> ```bash
> cd ~/Northstar
> /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 -m venv venv
> source venv/bin/activate
> python -V                        # must print 3.12.x
> pip install -r requirements.txt
> ```
>
> The launcher scripts are unaffected by the Homebrew Python because `source ./venv/bin/activate`
> puts `venv/bin` first. The exposure is only when creating the venv or running Python outside it.

### 6. Build the native helpers

```bash
cd ~/Northstar/reenumerate && make          # USB port re-enumeration
cd ~/Northstar/ns-iokit-ctl && mkdir -p build && cd build && cmake .. && make
cd ~/Northstar/aruco_max_cpp && ./install.sh
```

`ns-iokit-ctl/build` is not in the repo. If `cmake` says its `CMakeCache.txt` was created in a
different directory, the folder is left over from a clone that still had a build committed from
another machine: `rm -rf ~/Northstar/ns-iokit-ctl/build` and run that line again.

Verify `reenumerate` before trusting it — see [Development notes](#reenumerate).

### 7. Cameras

1. Mount the cameras and connect them to the intended ports
   ([port map](#mac-mini-usb-ports-and-locations)).

2. **Focus each lens** using the camera focus target:
   - Focus against the target, then tighten the stop nut to hold it.
   - **Hot glue the stop nut.** Robot vibration will otherwise walk the lens out of focus over a
     session, and a slowly defocusing camera degrades tag detection long before anyone thinks to
     re-check focus.

3. **Exposure and gain are set from the roboRIO**, not on the camera. They are tunable over
   NetworkTables as `camera_exposure` and `camera_gain` under `/{device_id}/config`, so they can be
   adjusted for the venue without touching the Mac mini. Nothing needs configuring in pylon Viewer.

   pylon Viewer is still useful for confirming a camera enumerates and for eyeballing an image, but
   do not use its *Automatic Image Adjustment* to set operating values — they would be overwritten by
   the values NT publishes.

   **These apply live.** Changing `camera_exposure`, `camera_gain`, `camera_denoise` or the white
   balance ratios pushes straight to the running camera, so the stream keeps playing and you can
   watch the effect while you tune at a venue. Changing `camera_id`, the resolution or
   `camera_auto_exposure` still restarts the instance, because those cannot be applied to a capture
   session already grabbing. If the camera refuses a value in place, the log says so and the instance
   restarts as it used to — the settings never silently fail to take. See
   [Live camera tuning](#live-camera-tuning).

4. Note each camera's serial number — it is the `camera_id` the robot code publishes, and the
   filename of its calibration (`cameras/calibrations/calibration<serial>.yml`).

5. Calibrate ([Calibration](#calibration)).

### 8. Install the launch agents

```bash
mkdir -p ~/Library/LaunchAgents       # a new account doesn't have it
cp ~/Northstar/cameras/robots/competition/org.team3061.northstar.*.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/org.team3061.northstar.<name>.plist
```

Copy **only the plists for cameras this robot actually has** — the config folder is a superset.
([background](https://stackoverflow.com/questions/6442364/running-script-upon-login-in-mac-os-x/13372744#13372744))

The `.sh` launchers derive their own paths from their location, so they need no editing if the repo
moves. The `.plist` files carry absolute paths, because launchd requires them.

### 9. The web dashboard *(optional but recommended)*

See [`webapp/README.md`](webapp/README.md). Briefly:

```bash
cd ~/Northstar/webapp
npm ci && npm run build
cp deploy/org.team3061.northstar.webapp.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/org.team3061.northstar.webapp.plist
```

Then browse to `http://10.30.61.10:5800`.

### 10. Prove it

**Power-cycle the Mac mini and confirm everything returns unattended.** This is the only test that
proves the deployment, and it is worth doing before an event rather than at one.

---

## Day-to-day operation

```bash
# What is loaded and running?
launchctl list | grep org.team3061.northstar

# Watch an instance
tail -f ~/Northstar/logs/configBCHOut.log
tail -f ~/Northstar/logs/configBCHError.log

# Restart one instance
launchctl kickstart -k gui/$(id -u)/org.team3061.northstar.configBCH
```

Or open the dashboard, which shows all of the above at once plus stream previews, calibration status,
USB link quality and disk space.

**Camera debug streams** are served per instance on the ports in its config JSON (8000–8009,
9000–9001), at `http://10.30.61.10:<port>/stream.mjpg`. Note that frames are only encoded while a
client is attached, so leaving a stream open costs real CPU on a machine already running several
pipelines at `nice -20`.

---

## Reference

### Mac mini USB ports and locations

Port numbering below is ours, left to right as you look at the ports.
[`MacMiniPorts.md`](MacMiniPorts.md) has the physical layout including the non-USB ports.

| Port | Face | USB 3 location | USB 2 location |
| --- | --- | --- | --- |
| 0 | back | `0x01200000` | `0x01100000` |
| 1 | back | `0x00200000` | `0x00100000` |
| 2 | back | `0x03200000` | `0x03100000` |
| 3 | front | `0x02220000` | `0x02120000` |
| 4 | front | `0x02210000` | `0x02110000` |

A device reports the USB 3 location when it enumerates at USB 3 and the USB 2 location when it falls
back — which is why both are listed, and why a camera silently dropping to USB 2 is worth detecting.
The dashboard does exactly that; see [`webapp/README.md`](webapp/README.md#usb-link-diagnostics-whatcable).

### Camera hardware

| Model | Vendor ID | Product ID |
| --- | --- | --- |
| Basler daA1920-160um | `0x2676` | `0xba06` |
| Basler daA1280-54um / 54uc | `0x2676` | `0xba03` |

Serial number = `camera_id` in NetworkTables = the `calibration<serial>.yml` filename.

### 2026 competition robot

| Instance | Location | Pipeline | Stream ports | Capture | Deployed |
| --- | --- | --- | --- | --- | --- |
| `configBR` | `BR` | AprilTags | 8000 / 8001 | `pylon-cropped` | ✅ |
| `configBL` | `BL` | AprilTags | 8004 / 8005 | `pylon-cropped` | ✅ |
| `configBCL` | `BCL` | AprilTags | 8006 / 8007 | `pylon` | ✅ |
| `configBCH` | `BCH` | AprilTags | 8008 / 8009 | `pylon-cropped` | ✅ |
| `configPower` | — | Power metrics only | 9000 / 9001 | `pylon` | ✅ |
| `configCenter` | `center` | Object detection | 8002 / 8003 | `pylon-color` | ❌ [see below](#configcenter--retained-not-deployed) |

Camera assignments as last recorded:

| Instance | Model | Serial | Port |
| --- | --- | --- | --- |
| BL | daA1920-160um | 40708556 | 2 (`0x03200000`) |
| BR | daA1920-160um | 40708542 | 0 (`0x01200000`) |
| BCL | daA1280-54um | 24608727 | 3 (`0x02220000`) |
| BCH | daA1920-160um | 40777404 | 1 (`0x00200000`) |

#### `configCenter` — retained, not deployed

The centre camera was **dropped as a requirement** for the competition robot, so its plist is not
installed and no instance runs. Its files are kept deliberately:

- It is the only **colour** camera configuration (`pylon-color`) and the only **object detection**
  pipeline we have working end to end.
- Reconstructing that setup from scratch — capture implementation, model path, stream ports — would
  be avoidable work if object detection is wanted again.

Its launcher still re-enumerates port 1, which BCH now uses. Point `configCenter.sh` at a free port
before installing it, or each of its restarts resets BCH's camera.

Treat it as a working reference, not dead code. This is also the concrete reason the config folder is
a *superset* of what any given robot runs, and why instance discovery must come from the installed
launch agents rather than from a directory listing.

### Practice robot

| Instance | Location | Pipeline | Stream ports | Capture | Deployed |
| --- | --- | --- | --- | --- | --- |
| `configFL` | `FL` | AprilTags | 8000 / 8001 | `pylon` | ✅ |
| `configFR` | `FR` | AprilTags | 8004 / 8005 | `pylon` | ✅ |
| `configBL` | `BL` | AprilTags | 8006 / 8007 | `pylon` | ✅ |
| `configBR` | `BR` | AprilTags | 8002 / 8003 | `pylon` | ❌ no camera yet |

Camera assignments as last recorded:

| Instance | Model | Serial | Port |
| --- | --- | --- | --- |
| FL | daA1920-160um | 40708542 | 0 (`0x01200000`) |
| FR | daA1920-160um | 40777404 | 1 (`0x00200000`) |
| BL | daA1920-160um | 40708556 | 3 (`0x02220000`) |
| BR | — | — | — |

These are the 2026 competition robot's BR, BCH and BL cameras. Install the three that have cameras:

```bash
mkdir -p ~/Library/LaunchAgents       # a new account doesn't have it
cd ~/Northstar/cameras/robots/practice
for c in FL FR BL; do
  cp org.team3061.northstar.config$c.plist ~/Library/LaunchAgents/
  launchctl load ~/Library/LaunchAgents/org.team3061.northstar.config$c.plist
done
```

If BL's agent was already loaded from before, reboot the Mac mini afterwards so it starts with its
new port (it used to reset port 1, which FR now uses).

**Don't install `configBR` until BR has a camera.** Its launcher still re-enumerates port 3, which BL
now uses: point `configBR.sh` at BR's port before installing it, or each of its restarts resets BL's
camera. On a Mac mini that already has it installed, remove it:

```bash
launchctl unload ~/Library/LaunchAgents/org.team3061.northstar.configBR.plist
rm ~/Library/LaunchAgents/org.team3061.northstar.configBR.plist
```

> **A config nothing runs gets no validation.** `configCenter.json` and both `practice/` configs had
> drifted and were missing required keys, so they would have raised `KeyError` in
> [`FileConfigSource.update()`](config/ConfigSource.py) before the camera was even opened. Nobody
> noticed because no agent loads them. If you revive one of these, load it once before trusting it.

> The authoritative source is always the robot itself: the dashboard's Cameras page shows the live
> `camera_id` per instance alongside whether its calibration exists. Bench testing with a substitute
> camera will show a different serial, which is expected and not a discrepancy.

### Network addressing

| Device | Address |
| --- | --- |
| Robot radio | `10.30.61.1` |
| roboRIO (NetworkTables server) | `10.30.61.2` |
| Mac mini (static) | `10.30.61.10` |

The Mac mini's address is set manually ([bring-up step 2](#2-network)). The roboRIO's address is what
every `server_ip` in `cameras/robots/*/config*.json` must point at, and the default the dashboard
uses unless `NORTHSTAR_NT_SERVER` says otherwise.

### NetworkTables

Northstar publishes `/{device_id}/output/*` and subscribes to `/{device_id}/config/*`. 3061-lib
publishes per-camera status under `/AdvantageKit/Vision/<location>/` and
`/AdvantageKit/RealOutputs/Vision/<location>/`.

`device_id` is `northstar_<camera location>`; 3061-lib uses the bare location.

**`tag_layout`** is the AprilTag field layout as WPILib JSON, which 3061-lib sends unchanged from
`src/main/deploy/apriltags/`. Northstar reads the tag list from `field-tags`, the name WPILib uses
from 2027, or from `tags` in older layouts, so robots on either version of 3061-lib work. It parses
the layout when the string changes, not every frame, and logs `Loaded tag layout with N tags`. A
layout that is missing, is not valid JSON, has neither list, or has a malformed tag gets one log
line saying so and is treated as no layout. AprilTag detection and `fps_apriltags` carry on, but no
camera poses are published until the robot sends a usable layout.

**Published camera poses are in the field frame of the layout the robot sends.** Northstar computes
every field pose from the tag poses in that layout and has no field frame of its own. Through 2026
the origin is a corner of the field on the blue alliance wall. From 2027, WPILib puts the origin at
the center of the field, with +X toward the blue alliance wall
([allwpilib #9590](https://github.com/wpilibsuite/allwpilib/pull/9590)), so x runs from −L/2 to
L/2 for a field of length L. Northstar needs no change for this: its poses follow whichever layout
3061-lib sends.

**`robot_to_camera`** is where the camera is on the robot, as `x, y, z, qw, qx, qy, qz` in meters,
from the camera's configuration in 3061-lib. Only the `sim` capture reads it (refer to
[Running against a robot simulation](#running-against-a-robot-simulation)).

The complete key list, with measured behaviour and the traps (counters that are *absent* rather than
zero, booleans that oscillate at frame rate, arrays that count different things), is in
[`claude/webAppDesign.md` §7](claude/webAppDesign.md).

---

## Running against a robot simulation

Northstar can run against 3061-lib's robot simulation on a dev computer, with the `sim` capture in
place of each camera. It draws the AprilTags the camera would see from the simulated robot's pose,
and detection, pose estimation and publishing run on those frames as they do on the robot. The robot
code processes the observations with `VisionIONorthstar`, as on the robot, instead of
`VisionIONorthstarSim`, which simulates what Northstar would report.

1. In 3061-lib, set `SIMULATE_WITH_NORTHSTAR` to `true` in `Constants.java`, and start the
   simulation with `ROBOT_SIMBOT`.
2. Activate Northstar's virtual environment and run `cameras/robots/sim/run.sh`. It starts an
   instance for each camera on the 2026 competition robot (BR, BL, BCL and BCH), connected to the
   NetworkTables server at `127.0.0.1`, with the stream ports they use on the robot (8000, 8004, 8006
   and 8008). Each line of output starts with its config's name. Ctrl-C stops them all.

Either can start first. Until the robot sends what an instance needs, it logs
`Simulated camera is waiting for …` and what it is waiting for. Then it logs
`Simulated camera is rendering frames`.

| From the robot | What the `sim` capture does with it |
| --- | --- |
| `/{device_id}/config/camera_id` | Loads that camera's calibration, as on the robot |
| `camera_resolution_width/height` | Sizes the image. It is centered in the calibration's image, as a cropped Basler's is, so the principal point shifts as it does on the robot |
| `tag_layout`, `fiducial_size_m` | Where the tags are, and how big |
| `robot_to_camera` | Where the camera is on the robot |
| `/AdvantageKit/RealOutputs/Drivetrain/OdometryPose` | The robot's true pose: the pose from the wheels and gyro alone, which never slip in simulation. The estimated pose would not do: vision corrects it, so the cameras would move the pose their own frames are drawn from |
| `/AdvantageKit/Timestamp` | The time of each robot loop |

**Each frame is stamped with the time of the robot loop its pose is from, not the time it was
drawn.** The robot's values reach Northstar some time after the loop that set them. Stamped when
drawn, every frame would show the robot where it was earlier, and vision would pull the estimated
pose back along the robot's path. AdvantageKit publishes an output only when it changes, so once the
pose has been unchanged for two loops, the robot is still and the frame is stamped with the latest
loop's time instead. (Not the latest loop's time while moving: AdvantageKit sends a loop's time
before its outputs, from a thread of its own, so the newest loop's pose can still be on its way.) A
frame waits for a moment it hasn't shown yet, for up to 0.5 s, then logs that it is waiting for the
robot's next loop, as while the simulation is paused. Frames are capped at 50 fps, like the cameras.
NetworkTables sends values every 100 ms unless they are flushed, which would give a frame every
100 ms. With `SIMULATE_WITH_NORTHSTAR`, the robot flushes every loop, so there is a frame for every
loop.

**What it leaves out.** Only the tags are drawn: sharp, evenly lit, on a plain gray background, with
nothing blocking them. There is no motion blur or sensor noise, and exposure and gain have no
effect. The lens is the calibration's model, so the image matches the intrinsics the pipeline uses
exactly; a real lens differs from its calibration. Where a calibration's distortion model folds back
on itself, as it does in the corners of BR's image, those pixels are left blank.

**How closely it matches.** Checked on a dev Mac with a stand-in for the robot simulation publishing
the topics above, and OpenCV's ArUco detector refining corners with `cornerSubPix`, as `aruco_max`
does, in place of `aruco_max`:

- From known poses, the median camera position error was 5 to 11 mm for each camera. Detected
  corners sit inward of where they should be: by about 0.12 px on a tag 125 px across, and 0.27 px
  on one 43 px across. Tags look slightly small, so a pose solved from one tag comes out slightly
  far: by about 2 mm at 1 to 2 m, 10 mm at 2 to 3.5 m, and 30 mm at 3.5 to 6 m. That comes from
  `cornerSubPix` on an ideal tag: an image of the same tag rendered at 16× and averaged down gives
  the same offsets.
- With the robot driving a circle at about 1 m/s and four instances running, each camera published
  33 to 39 frames a second. For BR, BL and BCH, the median error of the robot pose was 16 to 24 mm
  while driving and 1 to 8 mm while stopped, and the poses fit the robot's true pose best at their
  own timestamps, to within the 5 ms checked. That held when the robot's loop time arrived before
  its pose in half the loops, as it can from AdvantageKit. BCL's median was 22 mm while driving and
  52 mm stopped, where it saw only a distant tag and an oblique one.

---

## Testing at home with the test platform

3061-lib's `ROBOT_NORTHSTAR_TEST_PLATFORM` has the practice bot's cameras (FL, FR and BL) and no
drivetrain. Run it in the robot simulation on a laptop, and the practice Mac mini, with those cameras
on a bench, runs Northstar's practice configs against it as it would against the robot: real
cameras and detection, with the robot code receiving the observations. Put the laptop and the Mac
mini on the same network.

1. **On the laptop**, in 3061-lib, set `ROBOT` to `ROBOT_NORTHSTAR_TEST_PLATFORM` in
   `Constants.java`, leave `SIMULATE_WITH_NORTHSTAR` false, and start the simulation. If macOS asks
   whether `java` may accept incoming connections, allow it: the Mac mini connects to the laptop.
   Note the laptop's address (`ipconfig getifaddr en0` on a Mac). A home router may give it a
   different one another day.
2. **Point the Northstar instances at the laptop.** On the Mac mini, set `server_ip` to the laptop's
   address in `configFL.json`, `configFR.json` and `configBL.json` in `cameras/robots/practice/`. An
   instance reads its config only when it starts, so restart each:

   ```bash
   for c in FL FR BL; do launchctl kickstart -k gui/$(id -u)/org.team3061.northstar.config$c; done
   ```

   Each restarts once more when the robot code first sends it its camera settings, which is
   expected.
3. **Point the dashboard at the laptop.** It uses `NORTHSTAR_NT_SERVER`, not the configs:

   ```bash
   launchctl setenv NORTHSTAR_NT_SERVER <laptop's address>
   launchctl kickstart -k gui/$(id -u)/org.team3061.northstar.webapp
   ```

   Without this it still runs, but everything it reads from NetworkTables shows as unreachable.

**Before the Mac mini goes back on the robot, put the configs back.** The `server_ip` edits stay until
you do, and an instance pointed at the laptop starts cleanly on the robot and connects to nothing.
This discards any other changes to those three files:

```bash
cd ~/Northstar && git restore cameras/robots/practice/config{FL,FR,BL}.json
```

The dashboard's setting lasts only until the Mac mini restarts. To undo it sooner, run
`launchctl unsetenv NORTHSTAR_NT_SERVER` and the same `kickstart` line.

---

## Development notes

The things that were genuinely hard to work out, kept because they will be needed again.

### reenumerate

Power-cycles a USB port so a camera re-enumerates. The launcher scripts call it before starting
Python, which is how a wedged camera gets recovered at startup.

It has to open the device first. If another process holds it open, it retries once a second for up
to five tries, then logs `USBDeviceOpen returned 0x…, not re-enumerating` to stderr. That other
process is usually a Northstar instance enumerating, because pylon opens every Basler on the Mac
while it enumerates. That is also why a pylon instance does not enumerate until NetworkTables has
given it a camera ID: `configPower` never gets one, and it used to enumerate every second. Rebuild
it after pulling a change (`cd reenumerate && make`): the binary is not checked in. A Makefile from
before November 2026 lists no dependency on `reenumerate.c`, so `make` reports the old binary as up
to date. Use `make -B` the first time to force the rebuild.

```bash
# Find a device's location ID by vendor/product
./reenumerate -v 0x2676,0xba06
#   Found "Arducam OV2311 USB Camera" @ 0x00110000

# Re-enumerate that port
./reenumerate -v -l 0x00110000
```

### ns-iokit-ctl

Sets camera properties directly via IOKit:

```bash
./ns_iokit_ctl <vendorID> <productID> <locationID> <?> <property> <value>
./ns_iokit_ctl 0x0C45 0x6366 0x00110000 0 157 2
```

### Capture backends

`capture_impl` in each config JSON selects the backend. We use the **Pylon** variants
(`pylon`, `pylon-cropped`, `pylon-color`) for the Basler cameras, and `sim` for a simulated camera
(refer to [Running against a robot simulation](#running-against-a-robot-simulation)).

Two earlier findings, kept because the code paths still exist:

- **`DefaultCapture`** passes the NT `camera_id` string straight to `cv2.VideoCapture`, which needs an
  integer. Converting it fixed capture. 6328 presumably never hit this because they use Basler
  cameras through Pylon.
- **`AVFoundationCapture`** wants a device id shaped `"0x110000:0c45:6366"` — location, vendor,
  product. **No leading zeros on the location, no `0x` on vendor or product, all lowercase.** Getting
  this exactly right took a while. Setting gain to 0 raised the frame rate from 16 to 50 fps.

### NetworkTables timing

Subscribed values are **not** available immediately after subscribing. `get_frame` needs a guard for
an empty `camera_id` and must return early rather than trying to open a camera with no id.

### Frame timestamps

Frames are stamped with ntcore's clock (`ntcore._now()`), not `time.time()`, because ntcore converts
a published timestamp to the robot's time using an offset measured against its own clock. ntcore
measures that offset only once per connection, so it is off by any delay on that one ping and drifts
by tens of milliseconds an hour. [`output/TimeSyncClient.py`](output/TimeSyncClient.py) measures it
again every second with PhotonVision's time sync protocol (UDP port 5810) and corrects each
timestamp before publishing.

The robot has to run photonlib's `TimeSyncServer`; 3061-lib's `VisionIONorthstar` starts it. If the
robot doesn't answer, Northstar falls back on ntcore's offset and publishes
`/{device_id}/output/time_synced` as false, and 3061-lib raises an alert.
`/{device_id}/output/time_sync_correction` is how far ntcore's offset is off, in seconds, and
`time_sync_rtt` is the round trip of the last ping.

### Calibration is gated

Publishing lives inside `if config.local_config.has_calibration:` in `__init__.py`. A camera without
`cameras/calibrations/calibration<serial>.yml` connects to NetworkTables and then publishes
**nothing**, logging only once every five seconds. This looks exactly like a broken NT client and is
the most common silent failure — the dashboard has a dedicated indicator for it.

### Testing capture outside Northstar

```bash
./openpnp-capture-test              # list device IDs and format IDs
./openpnp-capture-test 0 8          # device 0, format 8 (1600x1200 @ 50 FPS)
```

### Throughput

System Information reports each camera drawing **4.48 W (896 mA)** and negotiating **5 Gb/s**. The
dashboard now reports negotiated link speed per camera continuously and records when it changes, so
a camera dropping to USB 2 is caught rather than inferred.

### Live camera tuning

`PylonCapture.get_frame()` used to call `sys.exit(0)` on **any** change to `/{device_id}/config`, and
the `while true` wrapper restarted the process. That is fine for a camera swap, but exposure, gain
and denoise are tuned interactively at a venue while someone watches the stream — and every
adjustment tore down the MJPEG server, forcing a browser refresh to see the result of the change you
just made.

The change predicate is now split in two:

| | Fields | On change |
| --- | --- | --- |
| **Restart required** | `camera_id`, `camera_resolution_width/height`, `camera_auto_exposure` | `sys.exit(0)`, as before |
| **Live tunable** | `camera_exposure`, `camera_gain`, `camera_denoise`, `camera_balance_red/blue` | Written to the open camera; the process keeps running |

Only `PylonCapture` takes the live path. `DefaultCapture` and `GStreamerCapture` still use the
combined `_config_changed()`, whose result is unchanged — verified field by field against the
original predicate.

Three things make this safe to run unattended:

- **Writability is checked, not assumed.** `genicam.IsWritable()` is consulted before each node is
  written. If a node reports that it cannot be set while grabbing, the instance falls back to the old
  restart rather than running on settings that did not apply.
- **Values are clamped to the range the camera reports right now.** That range moves — the usable
  maximum gain depends on the current exposure — so a value that was legal a moment ago can be
  rejected. The log names anything clamped and what was requested, so a value that appears stuck is
  explained rather than mysterious.
- **Any exception falls back to the restart path.** The worst case is the behaviour we had before.

> **Not yet confirmed on hardware.** The routing, the clamping and both fallbacks are covered by a
> test against a fake node map, but no Basler camera was connected when this was written. What
> remains to check on a real camera is that `ExposureTime`, `Gain` and `BslNoiseReduction` report as
> writable while grabbing. If one does not, the log line is `Not writable while grabbing: <node>` and
> the instance restarts — visibly, not silently.
### Keeping the error logs readable

`logs/config<X>Error.log` exists to surface faults, and two things worked against that.

**Routine requests were being logged as if they were errors.** Python's `BaseHTTPRequestHandler`
writes *every* request to stderr, and the dashboard connects and disconnects every few seconds per
camera to refresh its thumbnails — roughly two lines a second across four cameras, all of them
`"GET /stream.mjpg" 200`. [`output/StreamServer.py`](output/StreamServer.py) overrides
`log_request()` to a no-op. Only accepted requests are dropped: `send_error()` logs through
`log_error()` on a separate path, so 404s and malformed requests are still recorded.

**Nothing on stderr carried a date.** Every `config*.sh` now opens with this before its restart
loop:

```bash
exec 3>&2
exec 2> >(while IFS= read -r line || [ -n "$line" ]; do
            printf '%s %s\n' "$(date +'%Y-%m-%d %H:%M:%S')" "$line"
          done >&3)
```

Python timestamps its own stdout prints, but stderr is written by OpenCV, Pylon and Python
tracebacks, none of which timestamp anything. launchd appends to these files forever and never
truncates, so an undated error line is indistinguishable from one written months ago — the exact
confusion that made a pre-July `calibration.yml` error look like a live fault. It also lets the dashboard's boot divider and "errors in the last N seconds"
filters work on error logs, which they previously could not.

**Why it looks like that.** macOS ships **bash 3.2**, so `printf '%(%F %T)T'` (bash 4.2+) is out, and
its `awk` is the one-true-awk with no `strftime`. `moreutils`' `ts` is not installed. A `read` loop
forking `date` per line is the portable option, and stderr volume is low enough that the cost does
not matter. `exec 3>&2` captures the real log descriptor first so the timestamper writes to the file
rather than back into its own pipe. The `|| [ -n "$line" ]` guard keeps a final line that a crash
left without a trailing newline.

Child processes inherit the redirected fd 2, so Python's stderr is timestamped without Python
knowing. `npm run check-coupling` fails if any launcher loses the block or changes the date format,
since [`webapp/lib/contract.ts`](webapp/lib/contract.ts) parses it.

---

## Calibration

Camera calibration is a **two-step process**: Northstar captures the image set, and a separate
desktop app turns it into the intrinsics file.

The result lands at `cameras/calibrations/calibration<serial>.yml`, matched at runtime against
whatever `camera_id` NetworkTables reports for that instance. A camera without a matching file
connects and then publishes **nothing** — see
[Calibration is gated](#calibration-is-gated).

### The calibration target

> ⚠️ **Using the wrong board silently produces a wrong calibration.** The detector is configured for
> one specific board; a different dictionary or square size will either fail to detect or, worse,
> detect and produce plausible-looking garbage.

From [`calibration/CalibrationSession.py`](calibration/CalibrationSession.py):

| Property | Value |
| --- | --- |
| ArUco dictionary | `DICT_4X4_1000` |
| Board layout | **15 × 15** squares |
| Square length | **0.030 m** (30 mm) |
| Marker length | **0.020 m** (20 mm) |

```python
self._aruco_dict    = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_1000)
self._charuco_board = cv2.aruco.CharucoBoard((15, 15), 0.030, 0.020, self._aruco_dict)
```

We have a large printed ChArUco target matching this. **Measure a square on the physical board before
trusting it** — printing at anything other than 100% scale changes the real square length, and the
calibration silently inherits the error.

### Step 1 — capture images with Northstar

1. Set `/{device_id}/calibration/active` to **true** in NetworkTables.
2. A live preview appears on **port 7999** (`http://10.30.61.10:7999/stream.mjpg`). Detected markers
   and interpolated ChArUco corners are drawn on it, so use it to confirm the board is being seen.
3. Move the board through the frame — varied angles, distances and positions, including the corners
   of the image where distortion is greatest. See [Capture strategy](#capture-strategy) below for the
   specific poses to cover.
4. Frames are saved **automatically, roughly one per second**, to:

   ```
   calibrations/<timestamp>_<device_id>_<camera_id>/calibration_<n>.jpg
   ```

   Note this is the top-level `calibrations/` folder (gitignored), **not** `cameras/calibrations/`
   where the finished `.yml` files live.
5. Set `active` back to **false** when done.

> **`capture_flag` is vestigial.** The NT entry still exists and `CalibrationCommandSource` still
> implements `get_capture_flag()`, but `__init__.py` never calls it — every frame is saved while
> `active` is true. Ignore any older instructions that tell you to toggle it.

> **Ending calibration exits the instance.** When `active` goes false, Northstar destroys the capture
> device and calls `sys.exit(0)`; the `while true` wrapper then restarts it. That is by design, not a
> crash.

### Capture strategy

Where you put the board matters more than how many frames you collect. The following zone-based plan
is from a vendor guide ([CalibVision](https://calibvision.com), who sell ChArUco boards) — treat the
image counts as a sensible starting recipe rather than something we have measured on our cameras.

**Zone-based approach** *(recommended for most applications)*

| Zone | Images | What to do |
| --- | --- | --- |
| **Central region** | 4–5 | Board filling **40–70% of the frame**, perpendicular to the camera, at varied depths |
| **Edge regions** | 8–10 | Board positioned to place corners in **all four quadrants'** peripheral areas, with moderate tilt angles (**30–45°**) |
| **Extreme angles** | 4–6 | Strong tilt (**45–60°**), board rotated around various axes, partial occlusion intentional |
| **Close / far range** | 3–4 | Minimum and maximum working distances for your application |

That totals roughly **20–25 usable images**. The edge regions get the largest share deliberately:
distortion coefficients are determined almost entirely by what happens away from the optical centre,
and a set shot only head-on in the middle of the frame will look excellent in the solver and be wrong
everywhere it matters.

**Adapting this to Northstar's auto-capture.** Northstar saves a frame roughly **once per second** for
as long as `active` is true — there is no per-image trigger. So translate the table into *dwell time*:
**hold each pose still for 2–3 seconds**, then move to the next one. Two consequences follow:

- **Motion blur is the main risk here**, more so than in a triggered workflow. Blurred frames still get
  saved and still get fed to the solver. Move between poses deliberately and pause before counting.
- **Expect to discard frames.** Budget for more wall-clock time than the image counts suggest, and cull
  the obviously blurred or partially-detected frames before importing into Calib.

Watch the port-7999 preview while you work — it draws detected markers and interpolated corners, so
you can confirm each pose actually resolved before moving on.

> **Auto exposure/gain is already off.** The guide's advice to disable automatic camera settings during
> calibration is satisfied by construction: our exposure and gain are fixed values pushed from the
> roboRIO over NetworkTables, and they stay fixed through a match. See [Future work](#future-work) for
> the separate idea of using Pylon's auto function profile **once during on-field setup** to choose
> those fixed values — a one-time measurement, not a running control loop.

### Step 2 — produce the intrinsics

Feed the folder of captured images into the **Calib Camera Calibration** app:

- *Optimize Cameras* with the **OpenCV model**: `f, cx, cy, k1, k2, k3, p1, p2`.
- Export and save the result as `cameras/calibrations/calibration<serial>.yml`.

> 📝 **To document:** step-by-step navigation of the Calib app — importing the image folder, setting
> the board definition to match the table above, which optimisation settings we use, how to read the
> reported error, and how to export in the format Northstar expects. This is currently tribal
> knowledge and is the most likely thing to block someone doing calibration for the first time.

### What gets stored

```
camera_matrix  A = ⎡ fx  0  cx ⎤
                   ⎢ 0   fy cy ⎥
                   ⎣ 0   0   1 ⎦

distortion_coefficients = (k1, k2, p1, p2, k3)
```

Loaded by [`config/ConfigSource.py`](config/ConfigSource.py) whenever the reported `camera_id`
changes.

### Cropped cameras

**The sensor is larger than the camera's default image.** A daA1920-160um's sensor is 1936×1216. It
powers up delivering 1920×1200 centred on it, at offset (8, 8). The calibrations made before cropping
describe that centred image.

**Calibrations are taken to be centred on the sensor.** A calibration file records its image size but
not where the image sat. Northstar assumes it was centred, which holds both for the power-on image and
for a cropped camera's calibration: `pylon-cropped` cameras switch to the full sensor while
calibration is active. Uncropped modes leave the ROI as the camera powered up.

**Northstar corrects the principal point for the crop.** The principal point stays at the same
physical spot on the sensor, so it moves by however far the current image's origin is from the
calibration image's origin. For an 1800×1200 crop centred at (68, 8) with a 1920×1200 calibration at
(8, 8), cx drops by 60 and cy is unchanged. Focal length and distortion do not change.
`update_camera_matrix()` in [`config/config.py`](config/config.py) applies this, using the offsets the
camera reports after the ROI is set, and logs the shift. Every pipeline uses the corrected matrix.
**Do not hand-edit cx or cy for a crop**: the correction would then be applied twice.

Before this correction existed, the three cropped daA1920s ran from 2026-07-29 with an 1800×1200 crop
at (60, 0) and no shift. Against the calibration image at (8, 8), that is 52 px of yaw error (about
2.4°) and 8 px of pitch error (about 0.4°) in each camera's pose. Publishing 1920×1200 to a
`pylon-cropped` camera put its image at (0, 0), still 8 px off in both axes.

---

## History

Superseded configurations, kept because calibration files and older branches still refer to them.

<details>
<summary><strong>Fall 2025 practice bot</strong></summary>

Config files were numbered (`config0.json`…) before being named by position.

| Position | Model | Serial | Old config | Port |
| --- | --- | --- | --- | --- |
| FR | daA1920-160um | 40686739 | `config0` | 0 (`0x01200000`) |
| FL | daA1920-160um | 40708556 | `config2` | 2 (`0x03200000`) |
| BR | daA1920-160um | 40708542 | `config3` | 3 (`0x02220000`) |
| center *(really BL)* | daA1280-54uc | 25249734 | `config4` | 4 (`0x02210000`) |
| not installed | daA1920-160um | 40708569 | `config1` | 1 (`0x00200000`) |

Note: BR's calibration was recorded as `calibration1.json` when it should have been
`calibration3.json`.

Later practice configuration moved BL to serial 40708569 on port 1 and kept BR on 40708542.
</details>

<details>
<summary><strong>northstar_launch.scpt</strong> — removed</summary>

Instances were once started by an AppleScript run by hand from the terminal
(`osascript northstar_launch.scpt`), which did the `reenumerate` call before launching Python.

**Permanently replaced** by launchd agents plus the `config<X>.sh` wrappers, which re-enumerate and
restart automatically and need no one logged in. The file is gone; older notes and branches may still
mention it.
</details>

---

## Future work

- **Explore Pylon auto-exposure and auto-gain.** Exposure and gain are currently fixed values pushed
  from the roboRIO over NT, which means tuning them by hand for each venue.

  Basler cameras support an *auto function profile* that can be biased toward **minimising exposure
  time** against a target brightness. The motivation is **on-field setup at a competition**: it could
  automate that tuning, make it faster, and plausibly produce results as good or better than manual
  values chosen under time pressure.

  Minimising exposure time is the right bias for us twice over — shorter exposure means less motion
  blur on a moving robot, *and* it allows higher frame rates.

  > **Scope: a one-time measurement, not a running control loop.** The intended use is to let auto
  > converge **once** during on-field calibration, read the values it settles on, and then write those
  > back as the fixed exposure and gain — auto off again before the first match. Exposure and gain
  > must **not** move during a match: brightness changes from lighting, alliance-station LEDs or other
  > robots would change detection behaviour mid-run, and a pipeline whose parameters drift is one you
  > cannot reason about from the logs afterwards.
  >
  > So the open work is the capture-and-freeze mechanism — how to run auto on demand, read back the
  > converged values, and hand them to the existing NT-tunable path — not making the runtime adaptive.

  ([auto function profile](https://docs.baslerweb.com/gain-auto),
  [auto exposure](https://docs.baslerweb.com/exposure-auto))
- **Document the Calib Camera Calibration workflow** — see the note in
  [Calibration](#step-2--produce-the-intrinsics). The board parameters are written down now; the app
  navigation is not.
- **Train our own CoreML models.** We currently use the models 6328 provides.
  [Core ML Tools quickstart](https://apple.github.io/coremltools/docs-guides/source/introductory-quickstart.html)
  is a reasonable starting point.
- **Per-camera rejection reasons in 3061-lib.** `RejectedPoseCount` says how many poses were
  rejected; four more counters would say *why* (ambiguity, reprojection error, off-field, rotation),
  turning "9% rejected" into something that points at a cause. See
  [`claude/webAppDesign.md` §7.5.1](claude/webAppDesign.md).
- **Log rotation.** `logs/*.log` grow without bound across an entire event. Lines are timestamped
  now, so age is at least *visible*; nothing yet trims the files.
- **Publish pipeline state to NetworkTables** rather than only printing it, which would remove most
  of the dashboard's dependence on log strings.
