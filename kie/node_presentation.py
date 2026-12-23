"""Presentation metadata shared by the schema-backed ComfyUI nodes."""

from __future__ import annotations

import re


_ADVANCED_INPUTS = {
    "advanced_json", "callback_url", "expert_override_json", "history_json",
    "stream", "timeout_seconds", "tools_json",
}
_INPUT_NAMES = {
    "audio_url": "Source audio",
    "callback_url": "Callback URL",
    "first_frame_url": "First frame",
    "front_image_url": "Front view",
    "back_image_url": "Back view",
    "left_image_url": "Left view",
    "right_image_url": "Right view",
    "top_image_url": "Top view",
    "bottom_image_url": "Bottom view",
    "image_input": "Reference images",
    "input_variant": "Input mode",
    "input_urls": "Source images",
    "keyframe_urls": "Middle keyframes",
    "last_frame_url": "Last frame",
    "marked_image_url": "Marked image",
    "mask_url": "Mask image",
    "mesh_url": "Direct GLB URL",
    "reference_audio_urls": "Reference audio",
    "reference_image_url": "Reference image",
    "reference_video_urls": "Reference videos",
    "source_image_url": "Source image",
    "video_list": "Source videos",
    "video_url": "Source video",
}
_OUTPUT_TOOLTIPS = {
    "all_urls_json": "Result URLs as a JSON array.",
    "archive_path": "Local path of the original Seed3D ZIP, including any texture sidecars.",
    "credits_consumed": "Reported KIE credits used, or an estimate when only a balance change is available.",
    "credits_left": "Latest KIE account balance, or -1 when unavailable.",
    "fps": "Frame rate for a uniform GIF. 0 indicates variable timing or a still image. Use the frame duration list for variable timing.",
    "image_list": "Images in provider order at their original dimensions. Each list item is an IMAGE.",
    "images": "Batch of same-size images in provider order.",
    "mask_list": "Masks in provider order at their original dimensions.",
    "masks": "Batch of same-size masks. A value of 1 marks transparency.",
    "mesh": "Connect the GLB result to a compatible ComfyUI 3D preview, save, or mesh input.",
    "raw_json": "Original KIE response for diagnostics and metadata.",
    "task_id": "KIE task ID for retrieving the existing result.",
    "tracks": "Audio stems in provider order. Each list item is an AUDIO.",
    "usage_json": "Token usage returned by the chat endpoint.",
}


def present_model_inputs(inputs: dict, *, structured: bool) -> dict:
    """Apply the native advanced panel without changing names or widget order."""
    result = {}
    for section, values in inputs.items():
        result[section] = {}
        for key, widget in values.items():
            if section == "hidden":
                result[section][key] = widget
                continue
            options = dict(widget[1]) if len(widget) > 1 else {}
            if structured:
                label = _INPUT_NAMES.get(key, re.sub(r"([a-z])([A-Z])", r"\1 \2", key).replace("_", " "))
                options.setdefault("display_name", label[:1].upper() + label[1:])
            if key in _ADVANCED_INPUTS:
                options.setdefault("advanced", True)
            result[section][key] = (widget[0], options)
    return result


def model_output_tooltips(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_OUTPUT_TOOLTIPS.get(name, "") for name in names)
