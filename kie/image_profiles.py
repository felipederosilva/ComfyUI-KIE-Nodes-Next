"""Dedicated image nodes for modes documented by KIE's model endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4


_MARKET = "/api/v1/jobs/createTask"
_NANO_BANANA = "nano-banana-3"
_NANO_SEGMENT = "nano-banana-3-segment"
_KLING_LONG_IMAGE = "kling-4-0/long-image"
_GPT_IMAGE_26 = "gpt-image-2-6/"
_IMAGE_SETTINGS = ("prompt", "aspect_ratio", "resolution", "background", "output_format")


@dataclass(frozen=True)
class ImageProfile:
    model: str
    mode: str
    title: str
    description: str
    fields: tuple[str, ...]
    required: tuple[str, ...] = ("prompt",)
    constants: dict[str, Any] = field(default_factory=dict)
    needs: tuple[str, ...] = ()
    native_mask: bool = False
    object_descriptions: bool = False

    @property
    def node_id(self) -> str:
        model_slug = re.sub(r"[^a-zA-Z0-9]+", "_", self.model).strip("_")
        return f"KIE_Next_Image_{model_slug}_{self.mode}"

    def supports(self, op: dict[str, Any]) -> bool:
        hints = op.get("parameter_hints") or {}
        needed = {*self.required, *self.constants, *self.needs}
        if not needed.issubset(hints):
            return False
        return all(
            not hints[name].get("enum") or value in hints[name]["enum"]
            for name, value in self.constants.items()
        )

    def apply(self, op: dict[str, Any]) -> dict[str, Any]:
        if not self.supports(op):
            raise ValueError(f"{self.title} needs its documented KIE schema. Refresh the model catalog.")
        source = op.get("parameter_hints") or {}
        hints = {}
        for name in self.fields:
            if name not in source:
                continue
            hint = dict(source[name])
            hint["required"] = name in self.required or bool(hint.get("required"))
            if name in {"prompt", "mask_url", "markup"}:
                hint["default"] = ""
            hints[name] = hint
        return {
            **op,
            "parameter_hints": hints,
            "example_body": {},
            "input_schema": {},
            "image_profile": self,
        }

    def present_inputs(self, inputs: dict[str, Any]) -> dict[str, Any]:
        if self.mode == "VideoReference":
            inputs["optional"]["video_url"] = inputs["required"].pop("video_url")
            inputs["optional"]["video_link"] = ("STRING", {
                "default": "",
                "display_name": "Video URL",
                "tooltip": "Use the source VIDEO socket or a public YouTube, MP4, MOV, or WebM URL.",
            })
        if self.native_mask:
            inputs["optional"]["edit_mask"] = ("MASK", {
                "display_name": "Edit mask",
                "tooltip": "White edits, black preserves. Match the first reference image's dimensions.",
            })
            if "mask_url" in inputs["optional"]:
                _kind, options = inputs["optional"]["mask_url"]
                inputs["optional"]["mask_url"] = ("STRING", {**options, "advanced": True})
        if self.object_descriptions:
            section = "required" if "objects" in self.required else "optional"
            if "objects" in inputs[section]:
                inputs[section]["objects"] = ("STRING", {
                    "default": "", "multiline": True, "dynamicPrompts": False,
                    "display_name": "Objects to cut out",
                    "tooltip": "Enter 1–6 objects, one description per line, up to 200 characters each.",
                })
        return inputs

    def prepare(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        descriptions = kwargs.get("objects")
        if self.object_descriptions and isinstance(descriptions, str):
            objects = [line.strip() for line in descriptions.splitlines() if line.strip()]
            return {**kwargs, "objects": objects or None}
        return kwargs

    def apply_payload(self, client, payload: dict[str, Any], kwargs: dict[str, Any], *, dry_run: bool) -> None:
        # Restrict expert/API overrides to the documented fields of this mode.
        unexpected = set(payload).difference(self.fields, self.constants)
        if unexpected:
            fields = ", ".join(sorted(unexpected))
            raise ValueError(f"{self.title} does not accept: {fields}.")
        payload.update(self.constants)
        if self.mode == "VideoReference":
            _apply_nano_video_link(payload, kwargs)
        if self.model == _NANO_BANANA and payload.get("background") == "transparent" and (
            payload.get("output_format") not in (None, "auto", "png", "webp")
        ):
            raise ValueError("Transparent Nano Banana 3 output needs Auto, PNG, or WebP format.")
        if self.native_mask and (kwargs.get("edit_mask") is not None or payload.get("mask_url")):
            _apply_nano_mask(client, payload, kwargs, dry_run=dry_run)


def _apply_nano_video_link(payload: dict[str, Any], kwargs: dict[str, Any]) -> None:
    link = str(kwargs.get("video_link") or "").strip()
    if not link:
        return
    if payload.get("video_url"):
        raise ValueError("Connect a source VIDEO or provide a Video URL.")
    parsed = urlsplit(link)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Video URL requires a public HTTP(S) link.")
    payload["video_url"] = link


def _apply_nano_mask(client, payload: dict[str, Any], kwargs: dict[str, Any], *, dry_run: bool) -> None:
    """Validate the local mask conditions before encoding its grayscale PNG."""
    mask = kwargs.get("edit_mask")
    if mask is not None and payload.get("mask_url"):
        raise ValueError("Connect Edit mask or provide Mask image URL.")
    if payload.get("aspect_ratio") not in (None, "auto"):
        raise ValueError("Nano Banana 3 mask edits require Aspect ratio set to auto.")
    if payload.get("background") not in (None, "auto"):
        raise ValueError("Nano Banana 3 mask edits require Background set to auto.")
    references = payload.get("image_input")
    if isinstance(references, list) and len(references) > 13:
        raise ValueError("Nano Banana 3 mask edits accept up to 13 reference images.")
    if mask is None:
        return

    if dry_run and not hasattr(mask, "shape"):
        # Comfy provides a placeholder for links whose values are evaluated later.
        payload["mask_url"] = "https://preflight.invalid/nano-banana-mask.png"
        return
    shape = tuple(getattr(mask, "shape", ()))
    if len(shape) == 3 and shape[0] == 1:
        shape = shape[1:]
    if len(shape) != 2:
        raise ValueError("Edit mask requires one ComfyUI MASK with shape [H,W] or [1,H,W].")
    image_shape = tuple(getattr(kwargs.get("image_input"), "shape", ()))
    if len(image_shape) in (3, 4) and shape != image_shape[-3:-1]:
        raise ValueError("Edit mask dimensions must match the first reference image.")
    if dry_run:
        payload["mask_url"] = "https://preflight.invalid/nano-banana-mask.png"
        return

    from .media import image_tensor_to_png_bytes

    payload["mask_url"] = client.upload_bytes(
        image_tensor_to_png_bytes(mask.unsqueeze(-1)),
        filename=f"nano_banana_mask_{uuid4().hex[:10]}.png",
        mime_type="image/png",
        upload_path="comfyui/images",
    )


def _gpt_gif_profile(model: str) -> ImageProfile | None:
    variant = model.removeprefix(_GPT_IMAGE_26)
    tier, _, operation = variant.partition("-")
    if tier not in {"flare", "sunburst", "economy"} or operation not in {"text-to-image", "image-to-image"}:
        return None
    is_edit = operation == "image-to-image"
    if tier == "economy" and is_edit:
        return None
    fields = ("prompt", "background", "quality", "complexity", "moderation", "frame_count", "frame_duration_ms")
    if is_edit:
        fields = ("input_urls", *fields)
    elif tier == "economy":
        fields = (*fields, "aspect_ratio")
    else:
        fields = (*fields, "size")
    label = "Image to GIF" if is_edit else "Text to GIF"
    return ImageProfile(
        model, "GIF", f"GPT Image 2.6 {tier.capitalize()} · {label}",
        "Create an animated GIF. The frame count and duration apply to this output.",
        fields, required=("prompt", "input_urls") if is_edit else ("prompt",),
        constants={"output_format": "gif"}, needs=("frame_count", "frame_duration_ms"),
    )


def image_profiles_for(op: dict[str, Any], model: str) -> list[ImageProfile]:
    """Return modes whose required controls exist in this provider schema."""
    if op.get("endpoint") != _MARKET or model in (op.get("model_aliases") or {}):
        return []
    if model == _NANO_BANANA:
        profiles = [
            ImageProfile(model, "Text", "Nano Banana 3 · Text to Image",
                         "Generate an image from a prompt at up to 8K.", _IMAGE_SETTINGS),
            ImageProfile(model, "Edit", "Nano Banana 3 · Image Edit",
                         "Edit or combine reference images. Use an optional mask to restrict the edit.",
                         (*_IMAGE_SETTINGS, "image_input", "mask_url"), required=("prompt", "image_input"),
                         native_mask=True),
            ImageProfile(model, "VideoReference", "Nano Banana 3 · Video to Image",
                         "Generate a still image using a source video and optional image references.",
                         (*_IMAGE_SETTINGS, "video_url", "image_input"), required=("prompt", "video_url")),
        ]
    elif model == _NANO_SEGMENT:
        settings = ("image_url", "placement", "resolution", "prompt")
        profiles = [
            ImageProfile(model, "ByDescription", "Nano Banana 3 · Segment by Description",
                         "Describe one object per line. KIE returns transparent cutouts in that order.",
                         (*settings, "objects"), required=("image_url", "objects"), object_descriptions=True),
            ImageProfile(model, "ByMark", "Nano Banana 3 · Segment Marked Image",
                         "Upload a marked copy of the source image with the object outlined in red.",
                         (*settings, "marked_image_url", "objects"),
                         required=("image_url", "marked_image_url"), object_descriptions=True),
        ]
    elif model == _KLING_LONG_IMAGE:
        profiles = [
            ImageProfile(model, "Ecommerce", "Kling 4.0 Long Image · Product Detail Page",
                         "Design one long product detail page from 1–3 product images.",
                         ("prompt", "image_urls", "length", "resolution"), required=("prompt", "image_urls"),
                         constants={"skill": "ecommerce"}),
            ImageProfile(model, "Webpage", "Kling 4.0 Long Image · Webpage",
                         "Design one long webpage image with optional style and subject references.",
                         ("prompt", "style_image", "subject_image", "resolution"),
                         constants={"skill": "webpage"}),
        ]
    elif model.startswith(_GPT_IMAGE_26):
        profile = _gpt_gif_profile(model)
        profiles = [profile] if profile else []
    else:
        profiles = []
    return [profile for profile in profiles if profile.supports(op)]
