"""Purpose-built Comfy nodes for documented KIE video modes.

Partner nodes are the UI reference. Every request field, enum, mode, and
restriction here comes from the KIE operation that the profile wraps.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .catalog import _hint_from_schema


MARKET = "/api/v1/jobs/createTask"
PROMPT = ("prompt",)
FRAMES = ("first_frame_url", "last_frame_url")
REFERENCES = ("reference_image_urls", "reference_video_urls", "reference_audio_urls")
VIDEO_CONTROLS = (
    "resolution", "aspect_ratio", "duration", "generate_audio", "audio", "output_format",
    "return_last_frame", "web_search", "nsfw_checker", "seed", "seeds", "dynamic_range",
)
SEEDANCE_TIERS = {
    "bytedance/seedance-2": ("Seedance 2.0", 15),
    "bytedance/seedance-2-fast": ("Seedance 2.0 Fast", 15),
    "bytedance/seedance-2-mini": ("Seedance 2.0 Mini", 15),
    "bytedance/seedance-2-5": ("Seedance 2.5", 30),
    "bytedance/seedance-2-5-flash": ("Seedance 2.5 Flash", 30),
    "bytedance/seedance-2-6": ("Seedance 2.6", 30),
    "bytedance/seedance-2-6-flash": ("Seedance 2.6 Flash", 30),
}
WAN_TIERS = {
    "wan/3-0-video": ("Wan 3.0", 30),
    "wan/3-0-video-prime": ("Wan 3.0 Prime", 30),
    "happywan/video": ("HappyWan", 45),
    "happywan/video-prime": ("HappyWan Prime", 45),
}
SEEDANCE_EDIT_FIELD = "omni_reference_task_type"
HAPPYWAN_EDIT_FIELD = "reference_task_type"


@dataclass(frozen=True)
class VideoProfile:
    model: str
    mode: str
    title: str
    description: str
    fields: tuple[str, ...]
    required: tuple[str, ...] = PROMPT
    constants: dict[str, Any] = field(default_factory=dict)
    limits: dict[str, dict[str, Any]] = field(default_factory=dict)
    source_branch: str = ""
    refs_required: tuple[str, ...] = ()
    image_slots: tuple[str, ...] = ()
    storyboard: bool = False

    @property
    def node_id(self) -> str:
        model_slug = re.sub(r"[^a-zA-Z0-9]+", "_", self.model).strip("_")
        return f"KIE_Next_Video_{model_slug}_{self.mode}"

    def _source_hints(self, op: dict[str, Any]) -> dict[str, Any]:
        if not self.source_branch:
            return op.get("parameter_hints") or {}
        schema = op.get("input_schema") or {}
        for branch in schema.get("oneOf") or schema.get("anyOf") or []:
            if branch.get("title") == self.source_branch:
                return {
                    name: _hint_from_schema(value, required=name in branch.get("required", []))
                    for name, value in (branch.get("properties") or {}).items()
                }
        return {}

    def supports(self, op: dict[str, Any]) -> bool:
        source = self._source_hints(op)
        required = {*self.required, *self.constants, *self.refs_required}
        if self.image_slots:
            required.add("image_urls")
        if self.storyboard:
            required.update({"multi_prompt", "duration", "aspect_ratio"})
        if not required.issubset(source):
            return False
        return all(not source[name].get("enum") or value in source[name]["enum"]
                   for name, value in self.constants.items())

    def apply(self, op: dict[str, Any]) -> dict[str, Any]:
        source = self._source_hints(op)
        if not self.supports(op):
            raise ValueError(f"{self.title} needs its documented KIE schema. Refresh the model catalog.")
        hints = {}
        for name in dict.fromkeys((*self.fields, *self.constants)):
            if name not in source:
                continue
            hint = {**source[name], **self.limits.get(name, {})}
            hint["required"] = name in self.required or bool(hint.get("required"))
            if self.storyboard and name == "prompt":
                hint["required"] = False
            if name in {"prompt", "watermark"}:
                hint["default"] = ""
            if name in {"character_ids", "elements", "multi_prompt"}:
                hint["default"] = []
            hints[name] = hint
        return {
            **op,
            "parameter_hints": hints,
            "example_body": {},
            "input_schema": {},
            "video_profile": self,
        }


def _profile(model, family, mode, title, description, fields, **options):
    return VideoProfile(model, mode, f"{family} · {title}", description, fields, **options)


def _duration_choices(minimum, maximum):
    return {"duration": {"enum": [-1, *range(minimum, maximum + 1)], "default": 5}}


def _multimodal_profiles(model, family, duration_limits, *, task_field=None, adaptive_frames=False,
                         edits=False, last_frame_only=False, text_search_only=False):
    fields = (*PROMPT, *VIDEO_CONTROLS)
    media_controls = tuple(name for name in VIDEO_CONTROLS if not text_search_only or name != "web_search")
    frame_constants = {"aspect_ratio": "adaptive"} if adaptive_frames else {}
    common = {"limits": duration_limits}
    result = [
        _profile(model, family, "Text", "Text to Video", "Generate from a prompt.", fields, **common),
        _profile(
            model, family, "Frames", "Image to Video", "Use one opening frame and an optional closing frame.",
            (*PROMPT, *FRAMES, *media_controls), required=("first_frame_url",), constants=frame_constants, **common,
        ),
        _profile(
            model, family, "References", "References to Video", "Connect at least one image, video, or audio reference.",
            (*PROMPT, *REFERENCES, *media_controls), required=(), refs_required=REFERENCES,
            constants={task_field: "reference"} if task_field else {}, **common,
        ),
    ]
    if last_frame_only:
        result.append(_profile(
            model, family, "ClosingFrame", "Last Frame to Video", "Generate a video that finishes on this image.",
            (*PROMPT, "last_frame_url", *VIDEO_CONTROLS), required=("last_frame_url",), **common,
        ))
    if edits and task_field:
        for mode in ("edit", "extend"):
            constants = {task_field: mode, "aspect_ratio": "adaptive"}
            if mode == "edit":
                constants["duration"] = -1
            result.append(_profile(
                model, family, mode.title(), f"{mode.title()} Video",
                "Use a source video. Additional reference images, videos, and audio are optional.",
                (*PROMPT, *REFERENCES, *VIDEO_CONTROLS), required=("reference_video_urls",),
                constants=constants, **common,
            ))
    return result


def _kling_omni_profiles(model):
    family = "Kling 3.0 Omni"
    controls = (*PROMPT, "duration", "resolution", "aspect_ratio", "audio", "elements")
    single_shot = {"customize_multi_shots": False}
    storyboard = {"customize_multi_shots": True, "prefer_multi_shots": False}
    if model.endswith("/text-to-video"):
        return [_profile(
            model, family, "TextStoryboard", "Text Storyboard",
            "Write up to six timed shots. The node calculates the video duration from the active shots.",
            (*controls, "multi_prompt"), required=(), constants=storyboard, storyboard=True,
        )]
    if model.endswith("/image-to-video"):
        return [
            _profile(
                model, family, "FirstFrame", "First Frame",
                "Animate a single opening image. Output follows its aspect ratio.",
                (*controls, "image_urls", "prefer_multi_shots"), required=("prompt", "image_urls"),
                source_branch="Single First Frame",
                constants={**single_shot, "aspect_ratio": "auto"}, image_slots=("first_frame",),
            ),
            _profile(
                model, family, "FirstLastFrames", "First and Last Frames",
                "Set the opening and closing image with separate inputs. Output follows the first frame.",
                (*controls, "image_urls", "prefer_multi_shots"), required=("prompt", "image_urls"),
                source_branch="First and Last Frames",
                constants={**single_shot, "aspect_ratio": "auto"}, image_slots=("first_frame", "last_frame"),
            ),
            _profile(
                model, family, "FrameStoryboard", "First Frame Storyboard",
                "Set an opening frame, then write up to six timed shots. The shot durations set the clip length.",
                (*controls, "image_urls", "multi_prompt"), required=("image_urls",),
                source_branch="Single First Frame", image_slots=("first_frame",), storyboard=True,
                constants=storyboard, limits={"aspect_ratio": {"enum": ["16:9", "9:16", "1:1"], "default": "16:9"}},
            ),
        ]
    result = []
    for branch, mode, title, required in (
        ("No Video Input", "Images", "Image References", ("prompt", "image_urls")),
        ("Video Input Only", "ReferenceVideo", "Video Reference", ("prompt", "video_urls")),
        ("Video with Images", "MixedMedia", "Video and Image References", ("prompt", "video_urls", "image_urls")),
    ):
        if branch == "No Video Input" and model.endswith("/transformation"):
            continue
        fixed = {"aspect_ratio": "auto"} if branch == "Video Input Only" else {}
        result.append(_profile(
            model, family, mode, title if "/transformation" not in model else "Transform · " + title,
            "Supply the reference media required by this mode.",
            (*controls, "video_urls", "image_urls", "prefer_multi_shots"),
            required=required, constants=fixed, source_branch=branch,
        ))
    return result


def video_profiles_for(op: dict[str, Any], model: str) -> list[VideoProfile]:
    """Return only profiles whose required controls exist in the current provider schema."""
    if op.get("endpoint") != MARKET or model in (op.get("model_aliases") or {}):
        return []
    profiles = []
    if model in SEEDANCE_TIERS:
        family, maximum = SEEDANCE_TIERS[model]
        has_task_type = SEEDANCE_EDIT_FIELD in (op.get("parameter_hints") or {})
        profiles = _multimodal_profiles(
            model, family, _duration_choices(4, maximum),
            task_field=SEEDANCE_EDIT_FIELD if has_task_type else None,
            edits=has_task_type, adaptive_frames=model == "bytedance/seedance-2-5-flash",
            text_search_only=maximum == 15,
        )
    elif model in WAN_TIERS:
        family, maximum = WAN_TIERS[model]
        happywan = model.startswith("happywan/")
        profiles = _multimodal_profiles(
            model, family, _duration_choices(2, maximum),
            task_field=HAPPYWAN_EDIT_FIELD if happywan else None, edits=happywan, last_frame_only=happywan,
        )
    elif model.startswith("kling-3.0-omni/"):
        profiles = _kling_omni_profiles(model)
    elif model in {"kling-4.5-preview/text-to-video", "kling-4.5-preview/image-to-video"}:
        image_mode = model.endswith("/image-to-video")
        profiles = [_profile(
            model, "Kling 4.5 Preview", "Draft", "Image to Draft" if image_mode else "Text to Draft",
            "Create a 480p draft and connect its task ID to Kling 4.5 Preview Draft to Video to render it at 1080p.",
            (*PROMPT, *FRAMES, "duration", "aspect_ratio", "resolution", "draft"),
            required=("first_frame_url",) if image_mode else PROMPT,
            constants={"draft": True, "resolution": "480p"}, limits={"duration": {"default": 5}},
        )]
    elif model == "google/gemini-omni-flash-1-2":
        family = "Gemini Omni 1.2 Flash"
        fields = (*PROMPT, "duration", "aspect_ratio", "resolution", "seeds")
        profiles = [
            _profile(model, family, "Text", "Text to Video", "Generate a video from a prompt.", fields),
            _profile(model, family, "FirstFrame", "First Frame", "Animate an opening image.", (*fields, "first_frame_url"),
                     required=("prompt", "first_frame_url")),
            _profile(model, family, "FirstLastFrames", "First and Last Frames", "Set both endpoints of a 3–10 second clip.",
                     (*fields, *FRAMES), required=("prompt", *FRAMES), limits={"duration": {"maximum": 10, "default": 8}}),
            _profile(model, family, "References", "References to Video", "Guide generation with images, saved character IDs, or both.",
                     (*fields, "image_urls", "character_ids"), refs_required=("image_urls", "character_ids")),
            _profile(model, family, "Edit", "Edit Video", "Use one source video. Output keeps its duration.",
                     (*PROMPT, "video_list", "image_urls", "character_ids", "aspect_ratio", "resolution", "seeds"),
                     required=("prompt", "video_list")),
        ]
    elif op.get("market_model") == "veo-3-1" and model in {"veo3", "veo3_fast", "veo3_lite"}:
        family = {"veo3": "Veo 3.1 Quality", "veo3_fast": "Veo 3.1 Fast", "veo3_lite": "Veo 3.1 Lite"}[model]
        fields = (*PROMPT, "resolution", "aspect_ratio", "duration", "seeds", "enable_translation", "watermark", "model")
        profiles = [
            _profile(model, family, "Text", "Text to Video", "Generate a clip from a text prompt.", fields,
                     constants={"generation_type": "TEXT_2_VIDEO"}),
            _profile(model, family, "Frames", "Image to Video", "Connect an opening image and optionally a closing image.",
                     (*fields, "image_urls"), required=("prompt", "image_urls"), image_slots=("first_frame", "last_frame"),
                     constants={"generation_type": "FIRST_AND_LAST_FRAMES_2_VIDEO"},
                     limits={"image_urls": {"minItems": 1, "maxItems": 2}}),
        ]
        if model != "veo3":
            profiles.append(_profile(
                model, family, "References", "Image References", "Use one to three images for an eight-second clip.",
                (*fields, "image_urls"), required=("prompt", "image_urls"),
                constants={"generation_type": "REFERENCE_2_VIDEO", "duration": 8},
                limits={"image_urls": {"minItems": 1, "maxItems": 3}},
            ))
    elif model in {"ltx/2-5-fast-text-to-video", "ltx/2-5-fast-image-to-video", "ltx/2-5-fast-audio-to-video"}:
        image_mode = model.endswith("/image-to-video")
        audio_mode = model.endswith("/audio-to-video")
        media = ("audio_url", "image_url") if audio_mode else ("image_url",) if image_mode else ()
        label = "Audio" if audio_mode else "Image" if image_mode else "Text"
        limits = {"duration": {"maximum": 10}} if audio_mode else {"duration": {"enum": [6, 8, 10], "default": 10}}
        profiles = [_profile(
            model, "LTX 2.5 Fast", "HighResolution", f"{label} to 1440p Video",
            "Generate at 1440p with a maximum duration of ten seconds.",
            (*PROMPT, *media, "duration", "fps", "aspect_ratio", "seed", "resolution"),
            required=("prompt", *media[:1]), constants={"resolution": "1440p"}, limits=limits,
        )]
    return [profile for profile in profiles if profile.supports(op)]
