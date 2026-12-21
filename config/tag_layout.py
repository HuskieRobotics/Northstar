"""Parse the AprilTag layout the robot publishes as tag_layout."""

import json
from typing import Dict

from wpimath.geometry import Pose3d, Quaternion, Rotation3d, Translation3d

# WPILib 2027's field format renamed the tag list from "tags" to "field-tags".
# Robots on older 3061-lib still send the old name, so both are accepted.
TAG_LIST_KEYS = ("field-tags", "tags")


def parse_tag_layout(layout_json: str) -> Dict[int, Pose3d]:
    """Return each tag's field pose, keyed by tag ID.

    Poses are in whatever field frame the layout uses: a corner origin through
    2026, the center of the field from 2027. Raises ValueError, with a message
    saying what is wrong, for a layout that cannot be used.
    """
    try:
        layout = json.loads(layout_json)
    except json.JSONDecodeError as e:
        raise ValueError(f"tag_layout is not valid JSON ({e})") from None
    if not isinstance(layout, dict):
        raise ValueError("tag_layout is not a JSON object")

    key = next((k for k in TAG_LIST_KEYS if k in layout), None)
    if key is None:
        raise ValueError(
            "tag_layout has neither a 'field-tags' nor a 'tags' list (its keys are: " + ", ".join(layout) + ")"
        )
    tags = layout[key]
    if not isinstance(tags, list):
        raise ValueError(f"tag_layout's '{key}' is not a list")

    poses: Dict[int, Pose3d] = {}
    for index, tag in enumerate(tags):
        try:
            translation = tag["pose"]["translation"]
            quaternion = tag["pose"]["rotation"]["quaternion"]
            poses[int(tag["ID"])] = Pose3d(
                Translation3d(float(translation["x"]), float(translation["y"]), float(translation["z"])),
                Rotation3d(
                    Quaternion(
                        float(quaternion["W"]), float(quaternion["X"]), float(quaternion["Y"]), float(quaternion["Z"])
                    )
                ),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"tag_layout's '{key}' entry {index} is malformed ({type(e).__name__}: {e})") from None
    return poses
