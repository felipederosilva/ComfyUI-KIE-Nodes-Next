from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from typing import Any

from ..kie.catalog import load_catalog, operation_by_label, resolve_operation
from ..kie.client import KIEAPIError, KIEClient, pretty_json
from ..kie.helpers import make_client, parse_object_json
from ..kie.model_outputs import (
    MODEL_LIST_OUTPUTS,
    NEMOTRON_TRANSCRIBE,
    direct_asset_output_names,
    direct_asset_result,
    model_audio_result,
    model_image_result,
    model_output_slots,
    model_output_kind,
    model_video_result,
    nemotron_result,
    primary_result_url,
)
from ..kie.settings import record_credit_usage, save_last_credits
from ..kie.capabilities import check_operation, operation_capabilities, require_valid
from ..kie.model_controls import GEMINI_OMNI_12, GPT_IMAGE_26, KIE_PROVIDER_DEFAULT, input_field_options, normalize_model_input
from ..kie.task_history import record_task
from ..kie.node_presentation import model_output_tooltips, present_model_inputs
from ..kie.image_profiles import image_profiles_for
from ..kie.speech_profiles import speech_profiles_for
from ..kie.video_profiles import video_profiles_for
from ..kie.special_results import (
    MODERATION_MODEL,
    SEED3D_IMAGE,
    SEED3D_MODELS,
    SEED3D_TEXTURE,
    apply_special_inputs,
    moderation_result,
    seed3d_result,
)

KIE_GENERATED_BUILD = "0.6.5"

from ..kie.media import (
    download_audio_object,
    download_image_tensor,
    download_video_object,
    upload_audio,
    upload_image_batch,
    video_to_temp_file,
)

# ---------------------------- presentation ---------------------------------

_VENDOR_NAMES = {
    "Bytedance": "ByteDance",
    "Google": "Google",
    "GPT Image": "OpenAI",
    "GPT": "OpenAI",
    "Codex": "OpenAI",
    "Claude": "Claude",
    "Flux-2": "Black Forest Labs",
    "Grok Imagine": "xAI",
    "Grok": "xAI",
    "MiniMax H3": "MiniMax",
}


def _clean_family(family: str) -> list[str]:
    return [re.sub(r"\s+", " ", p).strip() for p in str(family or "").split(">") if p.strip()]


def _series_bucket(root: str, vendor: str, op: dict[str, Any]) -> str:
    combined = " ".join([
        str(op.get("family") or ""), str(op.get("title") or ""),
        " ".join(str(x) for x in (op.get("models") or [])),
        str(op.get("default_model") or ""),
    ]).lower()

    if root == "Video" and vendor == "ByteDance":
        return "Seedance" if "seedance" in combined else "V1"
    if root == "Image" and vendor == "ByteDance":
        return "Seedream"
    if vendor == "Google":
        if "nano banana" in combined or "nano-banana" in combined: return "Nano Banana"
        if "imagen" in combined: return "Imagen"
        if root == "LLM" and "gemini" in combined: return "Gemini"
        if root == "Video" and "veo" in combined: return "Veo"
    if vendor == "OpenAI":
        if "gpt image" in combined or "gpt-image" in combined: return "GPT Image"
        if "4o image" in combined: return "4o Image"
        if "codex" in combined: return "Codex"
        if root == "LLM": return "GPT"
    if vendor == "Claude":
        for series in ("Opus", "Sonnet", "Haiku", "Fable"):
            if series.lower() in combined: return series
        return "Claude"
    if vendor == "xAI":
        return "Grok Imagine" if "imagine" in combined else "Grok"
    if vendor == "Black Forest Labs":
        return "Flux Kontext" if "kontext" in combined else "Flux 2"
    if root == "Audio" and vendor == "ElevenLabs":
        if "isolation" in combined: return "Audio Isolation"
        if "dialogue" in combined: return "Dialogue"
        if "speech" in combined or "tts" in combined: return "Text to Speech"
    if root == "Audio" and vendor == "Suno":
        if "generate music" in combined or "music generation" in combined: return "Music Generation"
        if "lyrics" in combined: return "Lyrics"
        if "stem" in combined or "separation" in combined: return "Stems"
    if root == "Audio" and vendor == "Google" and ("speech" in combined or "tts" in combined):
        return "Gemini TTS"
    if root == "Video" and vendor == "Google" and "gemini omni" in combined:
        return "Gemini Omni"
    if "kling" in combined: return "Kling"
    if "wan" in combined: return "Wan"
    if "qwen" in combined: return "Qwen"
    if "ideogram" in combined: return "Ideogram"
    if "recraft" in combined: return "Recraft"
    if "topaz" in combined: return "Topaz"
    if "hailuo" in combined: return "Hailuo"
    if "pixverse" in combined: return "PixVerse"
    if "minimax" in combined or "hailuo" in combined: return "MiniMax"
    return ""


def category_for(op: dict[str, Any]) -> str:
    family = str(op.get("family") or "")
    parts = _clean_family(family)
    if not parts:
        return "KIE Next/Utility"

    head = parts[0].lower()
    tail = parts[1:] if len(parts) > 1 else []
    combined = f"{family} {op.get('title','')} {' '.join(str(x) for x in (op.get('models') or []))}".lower()

    if head.startswith("suno"):
        title = str(op.get("title") or "").lower()
        subsection = tail[-1] if tail else ("Music Generation" if "generate music" in title else "Generation")
        return f"KIE Next/Audio/Suno/{subsection}"
    if head.startswith("veo") or "veo3" in head:
        return "KIE Next/Video/Google/Veo"
    if "runway" in combined:
        return "KIE Next/Video/Runway/Aleph" if "aleph" in combined else "KIE Next/Video/Runway"
    if "file" in head or "common" in head or "webhook" in head:
        return "KIE Next/Utility"

    if "image" in head:
        root = "Image"
    elif "video" in head:
        root = "Video"
    elif "music" in head or "audio" in head:
        root = "Audio"
    elif "chat" in head or "llm" in head:
        root = "LLM"
    else:
        root = "Utility"

    raw_vendor = tail[0] if tail else ""
    raw_vendor = re.sub(r"\s+API$", "", raw_vendor, flags=re.I).strip()
    vendor = _VENDOR_NAMES.get(raw_vendor, raw_vendor)

    # Product families whose public brand/provider is clearer than the docs heading.
    if root == "Image" and raw_vendor == "Seedream": vendor = "ByteDance"
    if raw_vendor in {"GPT Image", "4o Image"}: vendor = "OpenAI"
    if raw_vendor in {"Grok Imagine", "Grok"}: vendor = "xAI"
    if raw_vendor == "Flux-2" or "flux kontext" in combined: vendor = "Black Forest Labs"
    if root == "LLM" and raw_vendor.startswith("Gemini"): vendor = "Google"
    if raw_vendor == "Gemini Omni": vendor = "Google"
    if root == "Audio" and raw_vendor == "Gemini": vendor = "Google"
    if root == "LLM" and (raw_vendor.startswith("GPT") or raw_vendor.startswith("Codex")): vendor = "OpenAI"

    if not vendor:
        return f"KIE Next/{root}"
    series = _series_bucket(root, vendor, op)
    if series and series.lower() != vendor.lower():
        return f"KIE Next/{root}/{vendor}/{series}"
    return f"KIE Next/{root}/{vendor}"

def kind_for(op: dict[str, Any]) -> str:
    family = str(op.get("family") or "").lower()
    title = str(op.get("title") or "").lower()
    if "chat" in family:
        return "llm"
    if "lyrics" in family or "lyrics" in title:
        return "text"
    if "music video" in family or "music video" in title:
        return "video"
    if "image" in family or "4o image" in family or "flux kontext" in family:
        return "image"
    if "video" in family or "veo" in family or "runway" in family:
        return "video"
    if "music" in family or "suno" in family or "elevenlabs" in family or "speech" in title or "audio" in title:
        return "audio"
    return "utility"


def _slug(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return value[:90] or "KIE"


def display_name_for(op: dict[str, Any], model: str = "") -> str:
    title = re.sub(r"\s+", " ", str(op.get("title") or model or "KIE Model")).strip()
    # Folder hierarchy already communicates the provider; remove repetitive prefixes
    # so menus read "Seedance 2.5" instead of "Bytedance Seedance 2.5".
    for prefix in ("Bytedance ", "Google - ", "Google "):
        if title.lower().startswith(prefix.lower()) and len(title) > len(prefix):
            candidate = title[len(prefix):].strip()
            if candidate:
                title = candidate
                break
    title = re.sub(r"^bytedance[- ]", "", title, flags=re.I)
    seedance = re.fullmatch(r"seedance[- ](\d+)(?:[.-](\d+))?", title, flags=re.I)
    if seedance:
        major, minor = seedance.groups()
        title = f"Seedance {major}.{minor or '0'}"
    return title


def node_id_for(op: dict[str, Any], model: str = "") -> str:
    stable = str(op.get("docs_url") or op.get("label") or op.get("title") or "") + "|" + model
    digest = hashlib.sha1(stable.encode("utf-8")).hexdigest()[:8]
    label = model or str(op.get("title") or "KIE")
    return f"KIE_Next_{_slug(label)}_{digest}"


# ------------------------------ widget inference ----------------------------

_ASPECTS = ["auto", "16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3", "4:5", "5:4", "21:9"]
_RESOLUTIONS = ["480p", "540p", "720p", "1080p", "1K", "2K", "4K"]
_IMAGE_SIZES = ["square_hd", "square", "portrait_4_3", "portrait_16_9", "landscape_4_3", "landscape_16_9"]
_OUTPUT_FORMATS = ["png", "jpg", "jpeg", "webp"]
_SUNO_MODELS = ["V4", "V4_5", "V4_5PLUS", "V4_5ALL", "V5", "V5_5"]
_VEO_MODELS = ["veo3", "veo3_fast", "veo3_lite"]
_REASONING = ["low", "medium", "high", "xhigh"]


def _dedupe_default(default: str, values: list[str]) -> list[str]:
    result = []
    if default and default not in result:
        result.append(default)
    for v in values:
        if v not in result:
            result.append(v)
    return result


def _is_image_field(name: str) -> bool:
    n = name.lower()
    if n in {"first_frame_url", "last_frame_url", "keyframe_urls", "firstframeurl", "lastframeurl", "input_urls",
             "reference_image", "reference_images", "style_image", "subject_image"}:
        return True
    return "image" in n and ("url" in n or n in {"images", "image_input", "imageurls"})


def _is_video_field(name: str) -> bool:
    n = name.lower()
    return "video" in n and ("url" in n or n in {"video", "videos"})


def _is_audio_field(name: str) -> bool:
    n = name.lower()
    return ("audio" in n or "uploadurl" in n) and ("url" in n or n in {"audio", "audios", "uploadurllist"})


def _required_media(title: str, name: str) -> bool:
    t, n = title.lower(), name.lower()
    if "image to video" in t or "image-to-video" in t or "image to image" in t or "image-to-image" in t or " edit" in t:
        return _is_image_field(n) and "reference" not in n and "last" not in n
    if "from audio" in t or "speech to video" in t or "audio isolation" in t:
        return _is_audio_field(n)
    return False



def _is_plural_media_field(name: str, example: Any = None) -> bool:
    n = name.lower()
    return isinstance(example, list) or "urls" in n or n.endswith("list") or n.endswith("s")


def _media_aliases(name: str, example: Any = None, max_items: int | None = None, *, model: str = "") -> list[tuple[str, str, bool]]:
    """Friendly native sockets for plural VIDEO/AUDIO URL arrays.

    IMAGE already supports batches naturally in ComfyUI. VIDEO/AUDIO do not have a
    universal batch socket, so KIE Next exposes a few numbered native inputs rather
    than forcing users to paste URL JSON.
    """
    n = name.lower()
    if model == GEMINI_OMNI_12 and n == "video_list":
        return [("video_1", "VIDEO", False)]
    count = max(1, min(int(max_items), 16)) if isinstance(max_items, int) else 3
    if _is_video_field(name) and _is_plural_media_field(name, example):
        base = re.sub(r"_?urls?$|_?list$", "", name, flags=re.I).rstrip("_") or "video"
        return [(f"{base}_{i}", "VIDEO", False) for i in range(1, count + 1)]
    if _is_audio_field(name) and _is_plural_media_field(name, example):
        if n == "uploadurllist":
            return [("audio_1", "AUDIO", True), ("audio_2", "AUDIO", True)]
        base = re.sub(r"_?urls?$|_?list$", "", name, flags=re.I).rstrip("_") or "audio"
        return [(f"{base}_{i}", "AUDIO", False) for i in range(1, count + 1)]
    return []

def _hint_default(hint: dict[str, Any]) -> Any:
    if "default" in hint:
        return hint.get("default")
    typ = str(hint.get("type") or "").lower()
    if "bool" in typ: return False
    if any(x in typ for x in ("int", "number", "float", "double")): return 0
    if "array" in typ or "list" in typ: return []
    if "object" in typ or "json" in typ: return {}
    return ""


def _is_boolean_hint(hint: dict[str, Any]) -> bool:
    return str(hint.get("type") or "").lower() in {"boolean", "bool"}


def _coerce_boolean(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
    return bool(default)


def _enum_from_hint(hint: dict[str, Any]) -> list[str]:
    values = hint.get("enum") or hint.get("options") or []
    if isinstance(values, str): values = [x.strip() for x in values.split(",")]
    return [str(x) for x in values if str(x).strip()]


def _scalar_widget(name: str, value: Any, op: dict[str, Any], *, model: str = ""):
    n = name.lower()
    hint = (op.get("parameter_hints") or {}).get(name) or {}
    adjustments = input_field_options(model, name, hint)
    hint = {**hint, **adjustments}
    if "default" in adjustments:
        value = adjustments["default"]
    desc = str(hint.get("description") or "")
    hinted_enum = _enum_from_hint(hint)
    if value is None:
        value = _hint_default(hint)

    common = {"tooltip": desc} if desc else {}
    schema_type = str(hint.get("type") or "").lower()
    # Schema types take precedence over field names and enums. In particular,
    # providers often call an output-audio toggle simply ``audio``; it is not
    # an AUDIO upload socket when the OpenAPI schema declares a boolean.
    if schema_type in {"boolean", "bool"}:
        return ("BOOLEAN", {"default": _coerce_boolean(value, bool(hint.get("default", False))), **common})
    if hinted_enum:
        default = str(value) if value not in (None, "") else hinted_enum[0]
        if default not in hinted_enum:
            default = hinted_enum[0]
        return (_dedupe_default(default, hinted_enum), {"default": default, **common})
    if schema_type in {"integer", "int"}:
        default = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else int(hint.get("default") or 0)
        return ("INT", {
            "default": default,
            "min": int(hint.get("minimum", -2147483648)),
            "max": int(hint.get("maximum", 2147483647)),
            "step": hint.get("step", 1),
            **common,
        })
    if schema_type in {"number", "float", "double"}:
        default = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else float(hint.get("default") or 0.0)
        return ("FLOAT", {
            "default": default,
            "min": float(hint.get("minimum", -10000.0)),
            "max": float(hint.get("maximum", 10000.0)),
            "step": 0.01,
            **common,
        })
    if n in {"aspect_ratio", "aspectratio"} and isinstance(value, str) and not hint:
        return (_dedupe_default(value or "auto", _ASPECTS), {"default": value or "auto", **common})
    if n in {"resolution", "image_resolution", "resolution_type"} and isinstance(value, str) and not hint:
        return (_dedupe_default(value or "720p", _RESOLUTIONS), {"default": value or "720p", **common})
    if n in {"output_format", "outputformat"} and isinstance(value, str) and not hint:
        return (_dedupe_default(value or "png", _OUTPUT_FORMATS), {"default": value or "png", **common})
    if n == "image_size" and isinstance(value, str):
        return (_dedupe_default(value or "square_hd", _IMAGE_SIZES), {"default": value or "square_hd", **common})
    if n == "model" and isinstance(value, str):
        family = str(op.get("family") or "").lower()
        values = _SUNO_MODELS if "suno" in family else (_VEO_MODELS if "veo" in family else [value])
        return (_dedupe_default(value, values), {"default": value, **common})
    if n in {"generationtype", "generation_type"} and isinstance(value, str):
        vals = ["TEXT_2_VIDEO", "FIRST_AND_LAST_FRAMES_2_VIDEO", "REFERENCE_2_VIDEO"]
        return (_dedupe_default(value, vals), {"default": value, **common})
    if n in {"vocalgender", "vocal_gender"} and isinstance(value, str):
        return (_dedupe_default(value, ["m", "f"]), {"default": value, **common})
    if isinstance(value, bool):
        return ("BOOLEAN", {"default": value, **common})
    if isinstance(value, int) and not isinstance(value, bool):
        opts: dict[str, Any] = {"default": value, "step": 1, **common}
        if n == "seed": opts.update({"min": -1, "max": 2147483647})
        elif "duration" in n: opts.update({"min": 1, "max": 600})
        elif "token" in n: opts.update({"min": 1, "max": 131072})
        elif n in {"safetytolerance", "safety_tolerance"}: opts.update({"min": 0, "max": 6})
        else: opts.update({"min": -2147483648, "max": 2147483647})
        return ("INT", opts)
    if isinstance(value, float):
        opts = {"default": value, "step": 0.01 if any(k in n for k in ("weight", "constraint")) else 0.05, **common}
        if any(k in n for k in ("weight", "constraint")): opts.update({"min": 0.0, "max": 1.0})
        else: opts.update({"min": -10000.0, "max": 10000.0})
        return ("FLOAT", opts)
    if isinstance(value, (list, dict)):
        return ("STRING", {"default": json.dumps(value, ensure_ascii=False, indent=2), "multiline": True, **common})

    default = "" if value is None else str(value)
    multiline = n in {
        "prompt", "text", "lyrics", "style", "negativeprompt", "negative_prompt",
        "instructions", "system_prompt", "description",
    } or len(default) > 120 or int(hint.get("maxLength") or 0) > 240
    options = {"default": default, "multiline": multiline, **common}
    if hint.get("maxLength"):
        options["dynamicPrompts"] = False
    return ("STRING", options)


def _payload_template(op: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    body = op.get("example_body") if isinstance(op.get("example_body"), dict) else {}
    market = str(op.get("endpoint") or "") == "/api/v1/jobs/createTask"
    if market and isinstance(body.get("input"), dict):
        return dict(body.get("input") or {}), True
    return dict(body), market


def _request_templates(op: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], bool]:
    body, market = _payload_template(op)
    query = op.get("example_query") if isinstance(op.get("example_query"), dict) else {}
    return dict(body), dict(query), market


# Some KIE Market pages describe a provider-specific ``input.model`` version
# (such as Suno V6_WILD) rather than the KIE Market model accepted by
# ``/api/v1/jobs/createTask``. The request examples in those official pages
# show both values. Keep this mapping tied to the documentation URL, rather
# than guessing from a display label, so generated nodes retain their stable
# workflow IDs while the transport receives the documented envelope model.
_MARKET_ENVELOPE_MODELS_BY_DOC_PATH = {
    "suno-api/generate-music": "ai-music-api/generate",
    "suno-api/extend-music": "ai-music-api/extend",
    "suno-api/upload-and-cover-audio": "ai-music-api/upload-and-cover-audio",
    "suno-api/upload-and-extend-audio": "ai-music-api/upload-and-extend-audio",
    "suno-api/add-instrumental": "ai-music-api/add-instrumental",
    "suno-api/add-vocals": "ai-music-api/add-vocals",
    "suno-api/generate-mashup": "ai-music-api/mashup",
    "suno-api/generate-sounds": "ai-music-api/sounds",
    "suno-api/cover-suno": "ai-music-api/cover-generate",
}


def _market_envelope_model(op: dict[str, Any], fallback_model: str = "") -> str:
    """Return the documented Market transport model for an operation.

    ``fallback_model`` preserves existing behavior for every operation that
    does not need an adapter. A resolved Suno operation can intentionally
    have no input-model variant (for example, music-cover generation), so the
    adapter also lets those nodes use their official Market envelope.
    """
    docs_url = str(op.get("docs_url") or "").lower().split("?", 1)[0].rstrip("/")
    if op.get("market_model"):
        return str(op["market_model"])
    for doc_path, envelope_model in _MARKET_ENVELOPE_MODELS_BY_DOC_PATH.items():
        if docs_url.endswith("/" + doc_path) or docs_url.endswith("/" + doc_path + ".md"):
            return envelope_model
    return fallback_model


def _all_parameter_names(op: dict[str, Any], body: dict[str, Any], query: dict[str, Any]) -> list[str]:
    names = list(body.keys()) + [x for x in query.keys() if x not in body]
    for name in (op.get("path_params") or []):
        if name not in names: names.append(str(name))
    for name in (op.get("parameter_hints") or {}).keys():
        if name not in names: names.append(str(name))
    return names


def _input_variants(op: dict[str, Any]) -> list[dict[str, Any]]:
    schema = op.get("input_schema") or {}
    branches = schema.get("oneOf") or schema.get("anyOf") or []
    return branches if any(branch.get("properties") for branch in branches) else []


def _operation_for_variant(op: dict[str, Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    variants = _input_variants(op)
    if not variants:
        return op
    titles = [str(branch.get("title") or f"Option {index + 1}") for index, branch in enumerate(variants)]
    selected = str(kwargs.get("input_variant") or titles[0])
    if selected not in titles:
        raise ValueError("input_variant: choose one of " + ", ".join(titles))
    branch = variants[titles.index(selected)]
    from ..kie.catalog import _hint_from_schema
    properties = branch.get("properties") or {}
    required = set(branch.get("required") or [])
    hints = {name: _hint_from_schema(value, required=name in required) for name, value in properties.items()}
    body, _, _ = _request_templates(op)
    for name in (op.get("parameter_hints") or {}):
        if name not in properties and kwargs.get(name) is not None and (_is_image_field(name) or _is_video_field(name) or _is_audio_field(name)):
            raise ValueError(f"{name}: this reference is not used in input mode '{selected}'. Disconnect it or choose its input mode.")
    return {**op, "input_schema": branch, "parameter_hints": hints,
            "example_body": {name: value for name, value in body.items() if name in properties}}


def _friendly_input_types(op: dict[str, Any], *, model: str = "") -> dict[str, dict[str, Any]]:
    model = (op.get("model_aliases") or {}).get(model, model)
    title = str(op.get("title") or "")
    body, query, market = _request_templates(op)
    required: dict[str, Any] = {}
    optional: dict[str, Any] = {}
    hints = op.get("parameter_hints") or {}
    profile = op.get("video_profile")
    variants = _input_variants(op)
    if variants:
        titles = [str(branch.get("title") or f"Option {index + 1}") for index, branch in enumerate(variants)]
        required["input_variant"] = (titles, {"default": titles[0], "tooltip": "Choose the provider's input mode. Only fields documented for that mode are submitted; its required inputs are checked before upload."})

    callback_names = {"callBackUrl", "callbackUrl", "callback_url"}
    has_callback = bool(callback_names.intersection(body) or callback_names.intersection(hints)) or market
    for field in callback_names:
        body.pop(field, None)
        query.pop(field, None)
    if market:
        body.pop("model", None)

    names = _all_parameter_names(op, body, query)
    for name in names:
        if name in callback_names or (name == "model" and model):
            continue
        hint = hints.get(name) or {}
        if profile:
            if name in profile.constants or (profile.storyboard and name in {"duration", "multi_prompt"}):
                continue
            if name == "image_urls" and profile.image_slots:
                for index, slot in enumerate(profile.image_slots):
                    group = required if index < hint.get("minItems", 1) else optional
                    group[slot] = ("IMAGE", {"tooltip": "Connect one image for this frame."})
                continue
        if "default" in hint: value = hint["default"]
        elif name in body: value = body.get(name)
        elif name in query: value = query.get(name)
        else: value = _hint_default(hint)

        is_boolean = _is_boolean_hint(hint)
        aliases = [] if is_boolean else _media_aliases(name, value, hint.get("maxItems"), model=model)
        if aliases:
            for index, (alias, socket_type, force_required) in enumerate(aliases):
                needed = force_required or (index == 0 and bool(hint.get("required")))
                (required if needed else optional)[alias] = (socket_type, {"tooltip": str(hint.get("description") or "")})
            continue
        if name == "svg" and model.startswith(GPT_IMAGE_26):
            author = (hint.get("properties") or {}).get("model") or {}
            if author.get("enum"):
                options = _enum_from_hint(author)
                default = str(author.get("default") or options[0])
                optional["svg_model"] = (_dedupe_default(default, options), {
                    "default": default,
                    "tooltip": "SVG only. Choose the author model specified by KIE. " + str(author.get("description") or ""),
                })
                continue
        if is_boolean:
            widget = _scalar_widget(name, value, op, model=model)
        elif _is_image_field(name):
            widget = ("IMAGE",)
        elif _is_video_field(name):
            widget = ("VIDEO",)
        elif _is_audio_field(name):
            widget = ("AUDIO",)
        else:
            widget = _scalar_widget(name, value, op, model=model)
        if isinstance(widget[0], str) and widget[0] in {"IMAGE", "VIDEO", "AUDIO"} and hint.get("description"):
            widget = (widget[0], {"tooltip": hint["description"]})

        is_path = name in (op.get("path_params") or [])
        is_required = is_path or (bool(hint.get("required")) if hint else name in {"prompt", "text"} or _required_media(title, name))
        (required if is_required else optional)[name] = widget

    # Skeleton docs remain recognizable/useful while the automatic deep sync runs.
    if not names:
        lower = title.lower()
        if any(word in lower for word in ("generate", "text to", "text-to", "video", "image", "speech", "voice", "lyrics")):
            required["prompt"] = (
                "STRING",
                {"default": "", "multiline": True, "tooltip": "Prompt sent to this KIE model."},
            )

    # Polished model nodes wait for their result. Advanced submit/status nodes remain
    # available separately for users who intentionally want asynchronous workflows.
    if profile and profile.storyboard:
        for index in range(1, 7):
            group = required if index == 1 else optional
            prompt_tip = "Describe one shot, up to 512 characters. Leave unused shots blank."
            group[f"shot_{index}_prompt"] = ("STRING", {"default": "", "multiline": True, "tooltip": prompt_tip})
            group[f"shot_{index}_seconds"] = ("INT", {
                "default": 5 if index == 1 else 1, "min": 1, "max": 12, "step": 1,
                "tooltip": "Length of this shot. The active shots must add up to 3–15 seconds.",
            })
    if str(op.get("method") or "POST").upper() != "GET":
        optional["timeout_seconds"] = ("INT", {"default": 1200, "min": 30, "max": 7200, "step": 30})
    if has_callback:
        optional["callback_url"] = (
            "STRING",
            {"default": "", "multiline": False, "tooltip": "Optional KIE callback URL. Leave empty for normal ComfyUI use."},
        )
    if model == SEED3D_IMAGE:
        optional["face_count"] = ("INT", {"default": 0, "min": 0, "max": 3_500_000, "step": 1,
                                          "tooltip": "0 lets Seed3D select the count. Other values depend on geometry quality."})
    if model == SEED3D_TEXTURE:
        url_widget = required.pop("mesh_url", ("STRING", {"default": ""}))
        optional["mesh_url"] = ("STRING", {**url_widget[1], "default": ""})
        optional["mesh"] = ("FILE_3D_GLB", {"tooltip": "Direct GLB file input. Use one mesh or a direct URL."})
    if model == MODERATION_MODEL and "text" in optional:
        optional["text"] = ("STRING", {**optional["text"][1], "default": "", "multiline": True})
    if model == "wan/2-7-videoedit":
        optional["reference_image_url"] = (
            "STRING", {"default": "", "multiline": False,
                       "tooltip": "Legacy or remote reference URL. Leave empty when connecting the native reference_image IMAGE socket."},
        )
    # A complete OpenAPI schema is the normal product surface. Preserve a raw
    # escape hatch only for documentation pages that still lack a request schema.
    if not hints:
        optional["expert_override_json"] = (
            "STRING",
            {
                "default": "{}",
                "multiline": True,
                "tooltip": "Expert-only payload overrides for APIs whose documentation has no request schema yet.",
            },
        )
    inputs = {"required": required, "optional": optional}
    input_profile = op.get("input_profile") or op.get("image_profile")
    return input_profile.present_inputs(inputs) if input_profile else inputs


# ------------------------------ payload building ----------------------------


def _parse_json_widget(value: str, name: str) -> Any:
    text = str(value or "").strip()
    if not text:
        return []
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must contain valid JSON: {exc}") from exc


def _media_value(client: KIEClient, field: str, value: Any, *, dry_run: bool = False) -> Any:
    if value is None:
        return None
    n = field.lower()
    if dry_run:
        count = 1
        if _is_image_field(field) and hasattr(value, "shape") and len(value.shape) == 4:
            count = int(value.shape[0])
        plural = field.endswith("s") or "urls" in n or n in {"input_urls", "image_input"} or "list" in n
        if not plural and count > 1:
            raise ValueError(f"{field}: expects one image; received a batch of {count}. Select one frame first.")
        urls = [f"https://preflight.invalid/media/{index}" for index in range(count)]
        return urls if plural else (urls[0] if urls else "")
    if _is_image_field(field):
        urls = upload_image_batch(client, value, prefix=_slug(field).lower())
        # singular URL fields take the first image; plural/list fields take the whole batch.
        return urls if (field.endswith("s") or "urls" in n or n in {"input_urls", "image_input"}) else (urls[0] if urls else "")
    if _is_video_field(field):
        path = video_to_temp_file(value)
        url = client.upload_file(path, upload_path="comfyui/videos")
        return [url] if (field.endswith("s") or "urls" in n) else url
    if _is_audio_field(field):
        url = upload_audio(client, value, prefix=_slug(field).lower())
        return [url] if (field.endswith("s") or "urls" in n or "list" in n) else url
    return value


def _coerce_widget_value(name: str, example: Any, value: Any, client: KIEClient, *, dry_run: bool = False) -> Any:
    if _is_image_field(name) or _is_video_field(name) or _is_audio_field(name):
        return _media_value(client, name, value, dry_run=dry_run)
    if isinstance(example, (list, dict)) and isinstance(value, str):
        return _parse_json_widget(value, name)
    return value



def _collect_media_aliases(client: KIEClient, field: str, example: Any, kwargs: dict[str, Any], *, dry_run: bool = False, hint: dict | None = None, model: str = "") -> list[str] | None:
    aliases = _media_aliases(field, example, (hint or {}).get("maxItems"), model=model)
    if not aliases:
        return None
    urls: list[str] = []
    for alias, socket_type, _ in aliases:
        value = kwargs.get(alias)
        if value is None:
            continue
        if dry_run:
            urls.append(f"https://preflight.invalid/{alias}")
        elif socket_type == "VIDEO":
            path = video_to_temp_file(value)
            urls.append(client.upload_file(path, upload_path="comfyui/videos"))
        else:
            urls.append(upload_audio(client, value, prefix=_slug(alias).lower()))
    return urls


def _build_payload(client: KIEClient, op: dict[str, Any], kwargs: dict[str, Any], *, model: str = "", dry_run: bool = False) -> dict[str, Any]:
    model = (op.get("model_aliases") or {}).get(model, model)
    op = _operation_for_variant(op, kwargs)
    input_profile = op.get("input_profile") or op.get("image_profile")
    if input_profile:
        kwargs = input_profile.prepare(kwargs)
    body, query, market = _request_templates(op)
    hints = op.get("parameter_hints") or {}
    profile = op.get("video_profile")
    out: dict[str, Any] = dict(profile.constants) if profile else {}
    callback_names = {"callBackUrl", "callbackUrl", "callback_url"}
    path_names = set(str(x) for x in (op.get("path_params") or []))

    for name in _all_parameter_names(op, body, query):
        if name in callback_names or name in path_names:
            continue
        if name == "model" and model:
            continue
        hint = hints.get(name) or {}
        if profile:
            if name in profile.constants or (profile.storyboard and name in {"duration", "multi_prompt"}):
                continue
            if name == "image_urls" and profile.image_slots:
                frame_urls = [
                    _media_value(client, slot + "_url", kwargs[slot], dry_run=dry_run)
                    for slot in profile.image_slots if kwargs.get(slot) is not None
                ]
                if frame_urls:
                    out[name] = frame_urls
                continue
        is_boolean = _is_boolean_hint(hint)
        example = body.get(name, query.get(name, _hint_default(hint)))
        aliased_urls = None if is_boolean else _collect_media_aliases(client, name, example, kwargs, dry_run=dry_run, hint=hint, model=model)
        if aliased_urls is not None:
            if aliased_urls:
                out[name] = aliased_urls
            continue
        if name not in kwargs or kwargs[name] is None:
            continue
        value = kwargs[name]
        # Comfy combo widgets use strings even for numeric OpenAPI enums.
        # Restore the documented JSON value before validation and submission.
        choices = input_field_options(model, name, hint).get("enum", hint.get("enum"))
        if not is_boolean and isinstance(value, str) and isinstance(choices, list):
            if value == KIE_PROVIDER_DEFAULT and KIE_PROVIDER_DEFAULT in choices:
                continue
            value = next((candidate for candidate in choices if str(candidate) == value), value)
        # Empty optional strings are omitted instead of overriding provider defaults.
        if isinstance(value, str) and value == "" and not bool((hints.get(name) or {}).get("required")):
            continue
        if is_boolean:
            out[name] = _coerce_boolean(value, bool(hint.get("default", False)))
        elif not dry_run and _is_topaz_video_upscale(model) and _is_video_field(name):
            path = video_to_temp_file(value, canonical_h264_sdr=True)
            size_bytes = os.path.getsize(path)
            print(
                f"[KIE Next][Topaz] Prepared canonical H.264/SDR MP4 "
                f"({size_bytes / (1024 * 1024):.2f} MiB) before upload."
            )
            out[name] = client.upload_file(path, upload_path="comfyui/videos")
        else:
            out[name] = _coerce_widget_value(name, example, value, client, dry_run=dry_run)

    # Skeleton docs or a temporarily unresolved page still preserve the central prompt.
    if not out and str(kwargs.get("prompt") or "").strip():
        out["prompt"] = str(kwargs.get("prompt") or "")

    advanced = parse_object_json(
        str(kwargs.get("expert_override_json") or kwargs.get("advanced_json") or "{}"),
        "expert_override_json",
    )
    if profile and advanced:
        raise ValueError("Expert overrides are available on the full model node. Use the documented controls for this video mode.")
    out.update(advanced)
    if profile and profile.storyboard:
        shots = []
        for index in range(1, 7):
            prompt = str(kwargs.get(f"shot_{index}_prompt") or "").strip()
            if prompt:
                duration = kwargs.get(f"shot_{index}_seconds", 5 if index == 1 else 1)
                if not isinstance(duration, int) or isinstance(duration, bool):
                    raise ValueError(f"Shot {index} duration must be a whole number of seconds.")
                shots.append({"prompt": prompt, "duration": duration})
        if shots:
            out["multi_prompt"] = shots
            out["duration"] = sum(shot["duration"] for shot in shots)
            if not str(out.get("prompt") or "").strip():
                max_chars = int((hints.get("prompt") or {}).get("maxLength") or 3072)
                out["prompt"] = " ".join(shot["prompt"] for shot in shots)[:max_chars]
    if model.startswith(GPT_IMAGE_26) and out.get("output_format") == "svg" and "svg" not in out and kwargs.get("svg_model"):
        out["svg"] = {"model": kwargs["svg_model"]}
    if input_profile:
        input_profile.apply_payload(client, out, kwargs, dry_run=dry_run)
    normalize_model_input(model, out)
    apply_special_inputs(client, model, out, kwargs, dry_run=dry_run)
    if model == "wan/2-7-videoedit":
        legacy_url = str(kwargs.get("reference_image_url") or "").strip()
        if legacy_url and kwargs.get("reference_image") is not None:
            raise ValueError("Use either the reference_image IMAGE socket or reference_image_url, not both.")
        if legacy_url:
            if not legacy_url.startswith(("https://", "http://", "oss://")):
                raise ValueError("reference_image_url must be a public HTTP(S) or OSS URL.")
            out["reference_image"] = legacy_url
    # Ordinary Market models belong only in create_task's outer envelope.
    # Adapted provider versions (Suno) belong in input only when declared by
    # its schema; unversioned adapters such as cover generation have no model.
    nested_model = (
        _market_envelope_model(op, model) != model
        and ("model" in hints or "model" in body)
    )
    if model and (not market or nested_model):
        out["model"] = model
    return out


def preflight_model_inputs(op: dict[str, Any], model: str, kwargs: dict[str, Any], *, deferred_fields=()):
    """Use the same payload builder without uploading or creating an API client."""
    model = (op.get("model_aliases") or {}).get(model, model)
    op = _operation_for_variant(op, kwargs)
    deferred_fields = set(deferred_fields)
    input_profile = op.get("input_profile")
    if input_profile:
        kwargs = {**kwargs, "_deferred_input_fields": deferred_fields}
        deferred_fields |= input_profile.provider_fields_for_links(deferred_fields)
    payload = _build_payload(None, op, kwargs, model=model, dry_run=True)
    for name in op.get("path_params") or []:
        if name in kwargs:
            payload[name] = kwargs[name]
    # Apply the same existing provider adapters as actual submission.
    payload = _normalize_suno_music_payload(op, payload, announce=False)
    payload = _normalize_topaz_video_payload(model, payload)
    hints = op.get("parameter_hints") or {}
    media_fields = {
        name for name in payload if not _is_boolean_hint(hints.get(name) or {})
        and (_is_image_field(name) or _is_video_field(name) or _is_audio_field(name))
    }
    if "mesh" in deferred_fields and model == SEED3D_TEXTURE:
        deferred_fields.add("mesh_url")
    report = check_operation(op, payload, model=model, media_fields=media_fields, deferred_fields=deferred_fields)
    if (model == MODERATION_MODEL and not {"image_url", "text"} & deferred_fields
            and not payload.get("image_url") and not str(payload.get("text") or "").strip()):
        report["errors"].append("Moderation requires text, one image, or both.")
        report["valid"] = False
    profile = op.get("video_profile")
    if profile:
        errors = report["errors"]
        if profile.refs_required and not any(payload.get(name) or name in deferred_fields for name in profile.refs_required):
            errors.append("Connect at least one documented reference input for this video mode.")
        if profile.image_slots and kwargs.get("last_frame") is not None and kwargs.get("first_frame") is None and "first_frame" not in deferred_fields:
            errors.append("Connect the first frame as well as the last frame.")
        if profile.storyboard and "multi_prompt" not in deferred_fields:
            if not str(kwargs.get("shot_1_prompt") or "").strip():
                errors.append("Enter a prompt for the first storyboard shot.")
        report["valid"] = not errors
    return report


def _build_query(client: KIEClient, op: dict[str, Any], kwargs: dict[str, Any]) -> dict[str, Any]:
    body, query_template, _ = _request_templates(op)
    hints = op.get("parameter_hints") or {}
    query_names = list(query_template.keys())
    # GET documentation sometimes describes query parameters in the parameter table
    # without repeating them in the cURL example.
    if str(op.get("method") or "").upper() == "GET":
        for name in hints:
            if name not in query_names and name not in (op.get("path_params") or []):
                query_names.append(name)
    out: dict[str, Any] = {}
    for name in query_names:
        if name not in kwargs or kwargs[name] is None or kwargs[name] == "":
            continue
        hint = hints.get(name) or {}
        example = query_template.get(name, _hint_default(hint))
        if _is_boolean_hint(hint):
            out[name] = _coerce_boolean(kwargs[name], bool(hint.get("default", False)))
        else:
            out[name] = _coerce_widget_value(name, example, kwargs[name], client)
    advanced = parse_object_json(
        str(kwargs.get("expert_override_json") or "{}"), "expert_override_json"
    )
    # On GET nodes, expert overrides are query parameters.
    out.update(advanced)
    return out


def _substitute_path(endpoint: str, op: dict[str, Any], kwargs: dict[str, Any]) -> str:
    endpoint = str(endpoint)
    for name in (op.get("path_params") or []):
        value = str(kwargs.get(name) or "").strip()
        if not value:
            raise ValueError(f"{name} is required by this KIE endpoint path.")
        endpoint = endpoint.replace("{" + str(name) + "}", value)
        endpoint = endpoint.replace(":" + str(name), value)
    return endpoint


def _validate_special(model: str, payload: dict[str, Any]) -> None:
    if model in {"bytedance/seedance-2", "bytedance/seedance-2-fast", "bytedance/seedance-2-mini"}:
        has_frames = bool(payload.get("first_frame_url") or payload.get("last_frame_url"))
        has_refs = bool(payload.get("reference_image_urls") or payload.get("reference_video_urls") or payload.get("reference_audio_urls"))
        if has_frames and has_refs:
            raise ValueError(
                "Seedance 2.0: First/Last Frame mode and Multimodal Reference mode are mutually exclusive. "
                "Disconnect either the frame inputs or all reference inputs."
            )


def _extract_task_id(payload: Any) -> str:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            for key in ("taskId", "task_id", "id"):
                if data.get(key):
                    return str(data[key])
        for key in ("taskId", "task_id"):
            if payload.get(key):
                return str(payload[key])
    return ""


def _all_urls(payload: Any) -> list[str]:
    return KIEClient.extract_result_urls({"resultJson": payload})


def _credits_from(payload: Any) -> float:
    found = 0.0
    def walk(v: Any):
        nonlocal found
        if isinstance(v, dict):
            for k, x in v.items():
                if k in {"credits_consumed", "creditsConsumed"} and isinstance(x, (int, float)):
                    found = float(x)
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v: walk(x)
    walk(payload)
    return found


def _direct_status_endpoint(op: dict[str, Any]) -> tuple[str, str] | None:
    family = str(op.get("family") or "").lower()
    if "suno" in family:
        return "/api/v1/generate/record-info", "suno"
    if "veo" in family:
        return "/api/v1/veo/record-info", "flag"
    if "runway" in family:
        return "/api/v1/runway/record-detail", "state"
    if "4o image" in family:
        return "/api/v1/gpt4o-image/record-info", "flag"
    if "flux kontext" in family:
        return "/api/v1/flux/kontext/record-info", "flag"
    return None


def _wait_direct(client: KIEClient, op: dict[str, Any], task_id: str, timeout: int) -> Any:
    poll = _direct_status_endpoint(op)
    if not poll:
        return None
    endpoint, mode = poll
    deadline = time.monotonic() + float(timeout)
    interval = 2.5
    last: Any = None
    while time.monotonic() < deadline:
        last = client.raw_api_request("GET", endpoint, query={"taskId": task_id})
        data = last.get("data") if isinstance(last, dict) else None
        if not isinstance(data, dict):
            time.sleep(interval)
            continue
        if mode == "suno":
            status = str(data.get("status") or "").upper()
            if status == "SUCCESS": return last
            if status in {"CREATE_TASK_FAILED", "GENERATE_AUDIO_FAILED", "CALLBACK_EXCEPTION", "SENSITIVE_WORD_ERROR", "FAILED"}:
                raise KIEAPIError(f"KIE Suno task failed: {data.get('errorMessage') or status}", payload=last)
        elif mode == "state":
            state = str(data.get("state") or "").lower()
            if state == "success": return last
            if state in {"fail", "failed"}:
                raise KIEAPIError(f"KIE Runway task failed: {data.get('failMsg') or state}", payload=last)
        else:
            flag = data.get("successFlag")
            if flag == 1: return last
            if flag in {2, 3}:
                raise KIEAPIError(f"KIE task failed: {data.get('errorMessage') or data.get('failMsg') or flag}", payload=last)
        time.sleep(interval)
        interval = min(interval * 1.4, 12.0)
    raise KIEAPIError(f"Timed out waiting for KIE direct task {task_id}", payload=last)


# ------------------------------- output adapters ----------------------------


def _output_signature(kind: str):
    if kind == "mesh":
        return (
            ("FILE_3D_GLB", "STRING", "STRING", "STRING", "STRING", "FLOAT", "FLOAT"),
            ("mesh", "archive_path", "url", "task_id", "raw_json", "credits_consumed", "credits_left"),
        )
    if kind == "moderation":
        return (
            ("BOOLEAN", "STRING", "STRING", "STRING", "STRING", "STRING", "FLOAT", "FLOAT"),
            ("passed", "verdict", "nsfw_level", "details_json", "task_id", "raw_json", "credits_consumed", "credits_left"),
        )
    if kind == "image":
        return ("IMAGE", "STRING", "STRING", "STRING", "STRING", "FLOAT", "FLOAT"), ("image", "url", "all_urls_json", "task_id", "raw_json", "credits_consumed", "credits_left")
    if kind == "video":
        return ("VIDEO", "STRING", "STRING", "STRING", "STRING", "FLOAT", "FLOAT"), ("video", "url", "all_urls_json", "task_id", "raw_json", "credits_consumed", "credits_left")
    if kind == "audio":
        return ("AUDIO", "STRING", "STRING", "STRING", "STRING", "FLOAT", "FLOAT"), ("audio", "url", "all_urls_json", "task_id", "raw_json", "credits_consumed", "credits_left")
    if kind == "text":
        return ("STRING", "STRING", "STRING", "FLOAT", "FLOAT"), ("text", "task_id", "raw_json", "credits_consumed", "credits_left")
    return ("STRING", "STRING", "STRING"), ("raw_json", "first_url", "task_id")


def _preferred_urls(urls: list[str], kind: str) -> list[str]:
    suffixes = {
        "image": (".png", ".jpg", ".jpeg", ".webp", ".gif"),
        "video": (".mp4", ".mov", ".webm", ".mkv"),
        "audio": (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg"),
    }.get(kind, ())
    preferred = [u for u in urls if u.lower().split("?", 1)[0].endswith(suffixes)] if suffixes else []
    return preferred or urls


def _credit_balance(client: KIEClient) -> float | None:
    try:
        balance = float(client.get_remaining_credits())
        save_last_credits(balance)
        return balance
    except Exception as exc:
        print(f"[KIE Next] Could not refresh remaining credits: {exc}")
        return None


def _credit_receipt(client: KIEClient, outputs: tuple, credits: float, credits_before: float | None, consumed_index: int = -1, receipt_id: str = "", track_usage: bool = True):
    balance = _credit_balance(client)
    reported_spent = max(float(credits or 0.0), 0.0)
    spent = reported_spent
    estimated = False
    if track_usage and spent <= 0 and credits_before is not None and balance is not None:
        spent = max(float(credits_before) - balance, 0.0)
        estimated = spent > 0
    if track_usage:
        # A balance delta may include concurrent jobs on the same KIE account.
        # Keep it visible as an estimate, but never add it to confirmed spend.
        record_credit_usage(reported_spent, balance, receipt_id=receipt_id)
    remaining = float(balance) if balance is not None else -1.0
    # Keep every existing output position stable; append live account balance.
    mutable = list(outputs)
    if len(mutable) >= abs(consumed_index) and isinstance(mutable[consumed_index], (int, float)):
        mutable[consumed_index] = spent
    mutable.append(remaining)
    shown_spent = f"{spent:g}"
    shown_remaining = f"{remaining:g}" if remaining >= 0 else "unavailable"
    spent_label = "Estimated spent (balance change)" if estimated else "Credits spent"
    return {"ui": {"kie_credit_receipt": [f"{spent_label}: {shown_spent}  •  Credits left: {shown_remaining}"]}, "result": tuple(mutable)}


def _result_for_kind(
    client: KIEClient, kind: str, payload: Any, task_id: str, credits: float = 0.0,
    credits_before: float | None = None, *, model: str = "", output_format: str = "",
):
    all_urls = _all_urls(payload)
    urls = _preferred_urls(all_urls, kind)
    url = urls[0] if urls else ""
    all_urls_json = json.dumps(all_urls, ensure_ascii=False, indent=2)
    slots = model_output_slots(model, kind)
    if slots and kind in {"image", "video", "audio"}:
        url = primary_result_url(payload, urls, kind=kind)
        if not url:
            raise KIEAPIError(f"KIE task {task_id} completed but returned no {kind} URL.", payload=payload)
        if kind == "image":
            media, extra_outputs = model_image_result(client, model, payload, url, task_id, output_format)
        elif kind == "video":
            media, extra_outputs = model_video_result(client, model, payload, url, task_id)
        else:
            media, extra_outputs = model_audio_result(client, payload, url, task_id, output_format)
        outputs = (media, url, all_urls_json, task_id, pretty_json(payload), credits)
        receipt = _credit_receipt(client, outputs, credits, credits_before, receipt_id=task_id)
        receipt["result"] += extra_outputs
        return receipt
    if kind == "image":
        if not url: raise KIEAPIError("KIE task completed but returned no image URL.", payload=payload)
        outputs = (download_image_tensor(client, url), url, all_urls_json, task_id, pretty_json(payload), credits)
        return _credit_receipt(client, outputs, credits, credits_before, receipt_id=task_id)
    if kind == "video":
        if not url: raise KIEAPIError("KIE task completed but returned no video URL.", payload=payload)
        outputs = (download_video_object(client, url), url, all_urls_json, task_id, pretty_json(payload), credits)
        return _credit_receipt(client, outputs, credits, credits_before, receipt_id=task_id)
    if kind == "audio":
        if not url: raise KIEAPIError("KIE task completed but returned no audio URL.", payload=payload)
        audio = download_audio_object(client, url, output_format=output_format) if output_format else download_audio_object(client, url)
        outputs = (audio, url, all_urls_json, task_id, pretty_json(payload), credits)
        return _credit_receipt(client, outputs, credits, credits_before, receipt_id=task_id)
    if kind == "text":
        if model == NEMOTRON_TRANSCRIBE:
            text, extra_outputs = nemotron_result(client, payload, task_id)
        else:
            text, extra_outputs = _extract_text(payload), ()
        outputs = (text, task_id, pretty_json(payload), credits or _credits_from(payload))
        receipt = _credit_receipt(client, outputs, credits or _credits_from(payload), credits_before, receipt_id=task_id)
        receipt["result"] += extra_outputs
        return receipt
    return (pretty_json(payload), url, task_id)


def _extract_text(payload: Any) -> str:
    chunks: list[str] = []
    def walk(v: Any):
        if isinstance(v, dict):
            # Prefer explicit output text fields.
            for k in ("text", "output_text", "content", "lyrics"):
                x = v.get(k)
                if isinstance(x, str) and x.strip(): chunks.append(x)
            for x in v.values(): walk(x)
        elif isinstance(v, list):
            for x in v: walk(x)
    walk(payload)
    # Stable de-duplication while preserving order.
    return "\n".join(dict.fromkeys(x.strip() for x in chunks if x.strip()))


# ------------------------------- LLM adapter ---------------------------------


def _llm_properties(op: dict[str, Any]) -> dict[str, Any]:
    return (op.get("input_schema") or {}).get("properties") or {}


def _llm_effort_schema(op: dict[str, Any]) -> dict[str, Any]:
    properties = _llm_properties(op)
    generation = (properties.get("generationConfig") or {}).get("properties") or {}
    thinking = (generation.get("thinkingConfig") or {}).get("properties") or {}
    reasoning = (properties.get("reasoning") or {}).get("properties") or {}
    output_config = (properties.get("output_config") or {}).get("properties") or {}
    return thinking.get("thinkingLevel") or properties.get("reasoning_effort") or reasoning.get("effort") or output_config.get("effort") or {}


def _uses_adaptive_claude(op: dict[str, Any]) -> bool:
    return op.get("market_catalog_id") in {"claude-opus-5-6", "claude-sonnet-5-6"}


def _llm_choices(schema: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    choices = list(schema.get("enum") or _REASONING)
    default = schema.get("default")
    if default not in choices:
        default = "high" if "high" in choices else choices[0]
    return choices, {"default": default, "tooltip": schema.get("description") or "Amount of reasoning to use."}


def _llm_gemini_thoughts_schema(op: dict[str, Any]) -> dict[str, Any]:
    properties = _llm_properties(op)
    generation = (properties.get("generationConfig") or {}).get("properties") or {}
    thinking = (generation.get("thinkingConfig") or {}).get("properties") or {}
    return thinking.get("includeThoughts") or properties.get("include_thoughts") or {}


def _llm_gemini_native_image_files(op: dict[str, Any]) -> bool:
    contents = _llm_properties(op).get("contents") or {}
    message = (contents.get("items") or {}).get("properties") or {}
    parts = (message.get("parts") or {}).get("items") or {}
    return any("file_data" in (part.get("properties") or {}) for part in parts.get("oneOf") or [])


def _llm_text_format_schema(op: dict[str, Any]) -> dict[str, Any]:
    properties = (_llm_properties(op).get("text") or {}).get("properties") or {}
    fields = (properties.get("format") or {}).get("properties") or {}
    return fields if {"type", "name", "strict", "schema"}.issubset(fields) else {}


def _uses_documented_responses(op: dict[str, Any]) -> bool:
    return op.get("market_catalog_id") in {"gpt-6-2-sol", "gpt-6-2-astra", "gpt-6-3-astra"}


def _llm_input_types(op: dict[str, Any]) -> dict[str, dict[str, Any]]:
    family = str(op.get("family") or "").lower()
    endpoint = str(op.get("endpoint") or "").lower()
    summary = str(op.get("summary") or "").lower()
    is_claude = "claude" in family or endpoint.startswith("/claude/")
    is_gemini_native = endpoint.startswith("/gemini/v1/models/")
    is_openai_reasoning = any(x in family for x in ("gpt", "codex", "grok")) or endpoint.startswith("/codex/")
    is_responses_api = endpoint.endswith("/v1/responses")
    properties = _llm_properties(op)
    effort_schema = _llm_effort_schema(op)
    thoughts_schema = _llm_gemini_thoughts_schema(op)
    mentions_images = "image" in summary or any("image" in str(k).lower() for k in (op.get("parameter_hints") or {}))

    required = {
        "prompt": ("STRING", {"default": "", "multiline": True, "tooltip": "User prompt / message."}),
    }
    optional: dict[str, Any] = {
        "system_prompt": ("STRING", {"default": "", "multiline": True}),
        "stream": ("BOOLEAN", {"default": bool((properties.get("stream") or {}).get("default", True)) if _uses_documented_responses(op) else False}),
        "tools_json": ("STRING", {"default": "[]", "multiline": True, "tooltip": "Optional function/tool definitions supported by this model endpoint."}),
        "history_json": ("STRING", {"default": "[]", "multiline": True, "tooltip": "Optional prior message/input array as JSON."}),
    }
    if is_openai_reasoning or is_responses_api:
        optional["images"] = ("IMAGE",)
        optional["reasoning_effort"] = _llm_choices(effort_schema)
        if is_openai_reasoning:
            optional["web_search"] = ("BOOLEAN", {"default": False, "tooltip": "Use KIE's web-search tool where this endpoint supports it."})
        if is_responses_api and (not _uses_documented_responses(op) or "max_output_tokens" in properties):
            optional["max_output_tokens"] = ("INT", {"default": 4096, "min": 1, "max": 131072, "step": 1})
    elif is_gemini_native and _llm_gemini_native_image_files(op):
        optional["images"] = ("IMAGE", {"tooltip": "Optional images in a batch. At most 10 files total."})
    elif (mentions_images or (endpoint.startswith("/gemini-") and properties.get("messages"))) and not is_claude and not is_gemini_native:
        optional["images"] = ("IMAGE",)
    if is_claude:
        max_tokens = int((properties.get("max_tokens") or {}).get("maximum") or 131072)
        optional["max_tokens"] = ("INT", {"default": 4096, "min": 1, "max": max_tokens, "step": 1})
        if _uses_adaptive_claude(op):
            optional["images"] = ("IMAGE",)
        else:
            optional["thinking"] = ("BOOLEAN", {"default": False})
    elif any(str(k).lower() in {"max_tokens", "max_output_tokens"} for k in (op.get("parameter_hints") or {})):
        optional["max_tokens"] = ("INT", {"default": 4096, "min": 1, "max": 131072, "step": 1})
    optional["expert_override_json"] = (
        "STRING",
        {"default": "{}", "multiline": True, "tooltip": "Expert-only request overrides. Normal use does not require this."},
    )
    # Append new widgets after existing ones to keep saved values in place.
    if effort_schema.get("enum") and "reasoning_effort" not in optional:
        optional["reasoning_effort"] = _llm_choices(effort_schema)
    if thoughts_schema:
        optional["include_thoughts"] = ("BOOLEAN", {
            "default": bool(thoughts_schema.get("default", False)),
            "tooltip": "Request provider-returned thought metadata in raw_json, where available.",
        })
    if _llm_text_format_schema(op):
        optional["output_schema_json"] = ("STRING", {
            "default": "{}", "multiline": True,
            "tooltip": "Optional JSON Schema for a strict structured reply. An empty object keeps the normal text reply.",
        })
    return {"required": required, "optional": optional}


def _model_from_op(op: dict[str, Any], fallback: str = "") -> str:
    models = [str(x) for x in (op.get("models") or []) if str(x).strip()]
    if fallback: return fallback
    if len(models) == 1: return models[0]
    body = op.get("example_body") or {}
    if isinstance(body, dict) and isinstance(body.get("model"), str): return body["model"]
    return str(op.get("default_model") or "")


def preflight_llm_inputs(op: dict[str, Any], model: str, kwargs: dict[str, Any], *, deferred_fields=()) -> dict[str, Any]:
    """Check shared chat input structure before creating a client or uploading images."""
    deferred = set(deferred_fields)
    errors: list[str] = []
    warnings: list[str] = []
    if "prompt" not in deferred and not str(kwargs.get("prompt") or "").strip():
        errors.append("prompt: enter a user message.")
    for name in ("history_json", "tools_json", "expert_override_json"):
        if name in deferred:
            continue
        raw = kwargs.get(name, "{}" if name == "expert_override_json" else "[]")
        try:
            value = json.loads(str(raw or ("{}" if name == "expert_override_json" else "[]")))
        except json.JSONDecodeError:
            errors.append(f"{name}: enter valid JSON.")
            continue
        if name == "expert_override_json":
            if not isinstance(value, dict):
                errors.append(f"{name}: expected a JSON object.")
        elif not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            errors.append(f"{name}: expected a JSON array of objects.")
    for name in ("max_tokens", "max_output_tokens"):
        if name in kwargs and name not in deferred:
            value = kwargs[name]
            maximum = int((_llm_properties(op).get(name) or {}).get("maximum") or 131072)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                errors.append(f"{name}: choose an integer from 1 to {maximum}.")
    if "reasoning_effort" in kwargs and "reasoning_effort" not in deferred:
        choices, _ = _llm_choices(_llm_effort_schema(op))
        if kwargs["reasoning_effort"] not in choices:
            errors.append("reasoning_effort: choose " + ", ".join(choices) + ".")
    if "output_schema_json" in kwargs and "output_schema_json" not in deferred:
        try:
            value = json.loads(str(kwargs["output_schema_json"] or "{}"))
            if not isinstance(value, dict):
                errors.append("output_schema_json: expected a JSON Schema object.")
        except json.JSONDecodeError:
            errors.append("output_schema_json: enter valid JSON.")
    if "images" in deferred or kwargs.get("images") is not None:
        warnings.append("Connected image content and provider support are not checked until execution.")
    endpoint = str(op.get("endpoint") or "")
    images = kwargs.get("images")
    gemini_files = _llm_gemini_native_image_files(op) or (
        endpoint.startswith("/gemini-") and "messages" in _llm_properties(op)
    )
    if gemini_files and "images" not in deferred and getattr(images, "ndim", 0) == 4 and images.shape[0] > 10:
        errors.append("images: this Gemini endpoint accepts at most 10 files per request.")
    if deferred:
        warnings.append("Connected values need execution before final validation: " + ", ".join(sorted(deferred)))
    warnings.append("Provider-specific chat limits and tool schemas may require remote validation.")
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "capabilities": operation_capabilities(op, model),
            "scope": "Local chat structure only; no media uploaded and no generation submitted."}


def _llm_response_fields(payload: Any) -> tuple[str, dict, str]:
    """Return answer text, token usage and the response ID from KIE chat formats."""
    events = payload.get("stream_events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        events = payload if isinstance(payload, list) else [payload]
    answer: list[str] = []
    final_text = ""
    usage: dict = {}
    response_id = ""
    recognized = False
    for event in events:
        if not isinstance(event, dict):
            continue
        event_type = event.get("type") or ""
        response = event.get("response")
        if event_type in {"response.failed", "error"} or event.get("error"):
            nested_error = response.get("error") if isinstance(response, dict) else None
            error = event.get("error") or nested_error or event
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise KIEAPIError(message or "KIE chat request failed.")
        data = response if isinstance(response, dict) else event
        if isinstance(event.get("message"), dict) and event_type == "message_start":
            data = event["message"]
        response_id = str(data.get("id") or data.get("responseId") or response_id)
        token_usage = data.get("usage") or data.get("usageMetadata")
        if isinstance(token_usage, dict):
            usage.update(token_usage)
        if "output" in data or isinstance(data.get("output_text"), str):
            recognized = True
            if event_type and event_type != "response.completed":
                continue
            final_text = data.get("output_text") or "".join(
                part["text"]
                for item in data.get("output") or [] if item.get("type") == "message"
                for part in item.get("content") or [] if part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
            )
        elif event_type == "response.output_text.delta":
            recognized = True
            if isinstance(event.get("delta"), str):
                answer.append(event["delta"])
        elif "choices" in data:
            recognized = True
            choices = data["choices"] or []
            if choices:
                choice = choices[0]
                content = (choice.get("delta") or choice.get("message") or {}).get("content", choice.get("text"))
                if isinstance(content, str):
                    answer.append(content)
        elif "candidates" in data:
            recognized = True
            candidates = data["candidates"] or []
            if candidates:
                parts = (candidates[0].get("content") or {}).get("parts") or []
                answer.extend(part["text"] for part in parts
                              if not part.get("thought") and isinstance(part.get("text"), str))
        elif event_type == "content_block_delta":
            recognized = True
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                answer.append(delta["text"])
        elif isinstance(data.get("content"), list):
            recognized = True
            answer.extend(part["text"] for part in data["content"]
                          if part.get("type") == "text" and isinstance(part.get("text"), str))
    return (final_text or "".join(answer) if recognized else _extract_text(payload)), usage, response_id


def _execute_llm(op: dict[str, Any], model: str, kwargs: dict[str, Any]):
    model = (op.get("model_aliases") or {}).get(model, model)
    require_valid(preflight_llm_inputs(op, model, kwargs))
    client = make_client(None)
    credits_before = _credit_balance(client)
    endpoint = str(op.get("endpoint") or "")
    if not endpoint:
        resolved = resolve_operation(str(op.get("label") or ""), docs_url=str(op.get("docs_url") or "")) or op
        endpoint = str(resolved.get("endpoint") or "")
        op = resolved
    if not endpoint:
        raise KIEAPIError("This model's endpoint has not been resolved yet. Refresh KIE Next's live catalog once.")

    prompt = str(kwargs.get("prompt") or "")
    system_prompt = str(kwargs.get("system_prompt") or "").strip()
    tools = _parse_json_widget(str(kwargs.get("tools_json") or "[]"), "tools_json")
    history = _parse_json_widget(str(kwargs.get("history_json") or "[]"), "history_json")
    advanced = parse_object_json(str(kwargs.get("expert_override_json") or kwargs.get("advanced_json") or "{}"), "expert_override_json")
    image_urls = upload_image_batch(client, kwargs.get("images"), prefix="kie_llm") if kwargs.get("images") is not None else []
    family = str(op.get("family") or "").lower()
    properties = _llm_properties(op)
    effort_schema = _llm_effort_schema(op)
    _, effort_widget = _llm_choices(effort_schema)
    effort = str(kwargs.get("reasoning_effort") or effort_widget["default"])

    if endpoint.startswith("/gemini/v1/models/"):
        # KIE exposes Gemini's native contents/parts schema, not OpenAI chat
        # messages. Convert the common prompt/history UI into that contract.
        contents = []
        for item in history if isinstance(history, list) else []:
            if not isinstance(item, dict):
                continue
            role = "model" if str(item.get("role") or "").lower() in {"assistant", "model"} else "user"
            value = item.get("content", item.get("parts", ""))
            if isinstance(value, str):
                parts = [{"text": value}]
            elif isinstance(value, list):
                parts = value
            else:
                continue
            contents.append({"role": role, "parts": parts})
        parts = [{"text": prompt}]
        if _llm_gemini_native_image_files(op):
            parts.extend({"file_data": {"file_uri": url, "mime_type": "image/png"}} for url in image_urls)
        contents.append({"role": "user", "parts": parts})
        body = {"contents": contents, "stream": bool(kwargs.get("stream", True))}
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        if tools:
            body["tools"] = tools
        if effort_schema or _llm_gemini_thoughts_schema(op):
            thinking = {}
            if effort_schema:
                thinking["thinkingLevel"] = effort
            if "include_thoughts" in kwargs and _llm_gemini_thoughts_schema(op):
                thinking["includeThoughts"] = bool(kwargs["include_thoughts"])
            if thinking:
                body["generationConfig"] = {"thinkingConfig": thinking}
    elif "claude" in family or endpoint.startswith("/claude/"):
        messages = list(history) if isinstance(history, list) else []
        adaptive = _uses_adaptive_claude(op)
        content: Any = prompt
        if adaptive and image_urls:
            content = [{"type": "image", "source": {"type": "url", "url": url}} for url in image_urls]
            content.append({"type": "text", "text": prompt})
        messages.append({"role": "user", "content": content})
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": bool(kwargs.get("stream", False)),
            "max_tokens": int(kwargs.get("max_tokens", 4096)),
        }
        if system_prompt: body["system"] = system_prompt
        if tools: body["tools"] = tools
        if adaptive:
            effort = kwargs.get("reasoning_effort") or "medium"
            body["output_config"] = {"effort": effort}
        elif "thinking" in kwargs:
            body["thinkingFlag"] = bool(kwargs.get("thinking"))
    elif endpoint.endswith("/v1/responses") or "gpt" in family or "codex" in family:
        input_items = list(history) if isinstance(history, list) else []
        content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
        content.extend({"type": "input_image", "image_url": url} for url in image_urls)
        input_items.append({"role": "user", "content": content})
        body = {"model": model, "input": input_items, "reasoning": {"effort": effort}}
        if system_prompt:
            if _uses_documented_responses(op) and "instructions" not in properties:
                input_items.insert(0, {"role": "developer", "content": [{"type": "input_text", "text": system_prompt}]})
            else:
                body["instructions"] = system_prompt
        if endpoint.endswith("/v1/responses") and kwargs.get("max_output_tokens") and (
            not _uses_documented_responses(op) or "max_output_tokens" in properties
        ):
            body["max_output_tokens"] = int(kwargs["max_output_tokens"])
        if bool(kwargs.get("web_search")):
            body["tools"] = [{"type": "web_search"}]
        elif tools:
            body["tools"] = tools
        stream_default = (properties.get("stream") or {}).get("default", True) if _uses_documented_responses(op) else False
        if kwargs.get("stream", stream_default):
            body["stream"] = True
        elif _uses_documented_responses(op):
            body["stream"] = False
        if _llm_text_format_schema(op) and kwargs.get("output_schema_json"):
            schema = parse_object_json(str(kwargs["output_schema_json"]), "output_schema_json")
            if schema:
                body["text"] = {"format": {
                    "type": "json_schema", "name": "comfy_output", "strict": True, "schema": schema,
                }}
    else:
        messages = list(history) if isinstance(history, list) else []
        if system_prompt: messages.insert(0, {"role": "system", "content": system_prompt})
        user_content: Any = prompt
        if image_urls:
            user_content = [{"type": "text", "text": prompt}] + [
                {"type": "image_url", "image_url": {"url": url}} for url in image_urls
            ]
        messages.append({"role": "user", "content": user_content})
        body = {"model": model, "messages": messages, "stream": bool(kwargs.get("stream", False))}
        if endpoint.startswith("/gemini-") and "messages" in properties and "model" not in properties:
            body.pop("model")
        if "reasoning_effort" in properties:
            body["reasoning_effort"] = effort
        if "include_thoughts" in properties and "include_thoughts" in kwargs:
            body["include_thoughts"] = bool(kwargs["include_thoughts"])
        if tools: body["tools"] = tools
        if "max_tokens" in kwargs: body["max_tokens"] = int(kwargs.get("max_tokens") or 4096)

    body.update(advanced)
    payload = client.raw_api_request("POST", endpoint, body=body)
    answer, usage, response_id = _llm_response_fields(payload)
    outputs = (answer, pretty_json(payload), _credits_from(payload), pretty_json(usage))
    return _credit_receipt(client, outputs, outputs[2], credits_before, consumed_index=2, receipt_id=response_id)


# ----------------------------- class factories -------------------------------


def _is_topaz_video_upscale(model: str) -> bool:
    return str(model or "").strip().lower() == "topaz/video-upscale"


def _normalize_topaz_video_payload(model: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize Topaz's stricter Market payload before a paid task is submitted."""
    if not _is_topaz_video_upscale(model):
        return payload

    video_url = payload.get("video_url")
    if not isinstance(video_url, str) or not video_url.strip():
        raise KIEAPIError(
            "Topaz Video Upscale requires a valid video input. Connect a VIDEO to video_url before running the node."
        )

    raw_factor = payload.get("upscale_factor", "2")
    factor = str(raw_factor).strip().lower()
    if factor.endswith("x"):
        factor = factor[:-1].strip()
    if factor.endswith(".0"):
        factor = factor[:-2]
    if factor not in {"1", "2", "4"}:
        raise KIEAPIError(
            f"Topaz Video Upscale upscale_factor must be 1, 2, or 4 (received {raw_factor!r})."
        )

    normalized = dict(payload)
    normalized["video_url"] = video_url.strip()
    # KIE's current Topaz API documents this value as a string.
    normalized["upscale_factor"] = factor
    return normalized


def _normalize_suno_music_payload(op: dict[str, Any], payload: dict[str, Any], *, announce: bool = True) -> dict[str, Any]:
    """Apply documented Suno Generate Music input-mode constraints locally.

    KIE only accepts image references on this endpoint when Custom Mode is
    disabled. Generated ComfyUI workflows commonly connect an IMAGE socket but
    retain the catalog's historical ``custom_mode=True`` default, producing a
    provider-side rejection after the file has already been uploaded. Keep the
    image reference and make the compatible mode explicit before submission.
    """
    docs_url = str(op.get("docs_url") or "").lower().split("?", 1)[0].rstrip("/")
    is_generate_music = docs_url.endswith("/suno-api/generate-music") or docs_url.endswith("/suno-api/generate-music.md")
    has_image_refs = any(
        bool(value)
        for key, value in payload.items()
        if str(key).replace("_", "").lower() == "imageurls"
    )
    if not is_generate_music or not has_image_refs:
        return payload

    custom_mode_keys = [key for key in payload if str(key).replace("_", "").lower() == "custommode"]
    if custom_mode_keys:
        for key in custom_mode_keys:
            payload[key] = False
    else:
        payload["custom_mode"] = False
    # These controls are valid only in Custom Mode. ComfyUI sends values for
    # visible optional widgets even when the provider mode makes them invalid,
    # so remove the entire incompatible set instead of surfacing a sequence of
    # remote validation failures (duration first, then style/title/persona).
    custom_only_fields = {
        "duration",
        "style",
        "title",
        "negativetags",
        "vocalgender",
        "styleweight",
        "weirdnessconstraint",
        "audioweight",
        "variety",
        "personaid",
        "personamodel",
        "instrumental",
    }
    removed = []
    for key in list(payload):
        if str(key).replace("_", "").lower() in custom_only_fields:
            removed.append(str(key))
            payload.pop(key, None)
    if announce:
        print(
            "[KIE Next][Suno] Image references require Custom Mode off; "
            "submitting Generate Music with custom_mode=false"
            + (f" and omitting incompatible fields: {', '.join(sorted(removed))}." if removed else ".")
        )
    return payload


def _retryable_topaz_internal_error(exc: KIEAPIError) -> bool:
    message = str(exc).lower()
    return (
        "internal error" in message
        or "internal server error" in message
        or "please try again later" in message
    )


def _topaz_failure_message(task_ids: list[str], exc: KIEAPIError) -> str:
    ids = ", ".join(task_ids) if task_ids else "unknown"
    return (
        "Topaz Video Upscale was accepted by KIE but the remote Topaz provider failed during processing. "
        "KIE Next retried the provider once and the retry also failed. "
        f"Task ID(s): {ids}. Provider message: {exc}. "
        "This is a remote KIE/Topaz processing failure, not a local CUDA/VRAM error. "
        "Try a short H.264 MP4 at 2x to isolate source compatibility; if that succeeds, transcode the original "
        "video to H.264/MP4 before upscaling."
    )


def _validate_wan_video_edit_media(kwargs: dict[str, Any]) -> None:
    """Enforce the provider's documented source limits before upload/spend."""
    video = kwargs.get("video_url")
    if video is None or not all(callable(getattr(video, method, None)) for method in ("get_duration", "get_dimensions")):
        raise ValueError("Wan 2.7 Video Edit needs a connected ComfyUI VIDEO source.")
    duration = float(video.get_duration())
    width, height = video.get_dimensions()
    if not math.isfinite(duration) or not 2 <= duration <= 10:
        raise ValueError("Wan 2.7 Video Edit accepts a 2–10 second source. Trim the clip before this node.")
    if not 240 <= width <= 4096 or not 240 <= height <= 4096 or not 0.125 <= width / height <= 8:
        raise ValueError("Wan 2.7 Video Edit source must be 240–4096 px per side with aspect ratio from 1:8 to 8:1.")
    selected = int(kwargs.get("duration") or 0)
    if selected and not 2 <= selected <= 10:
        raise ValueError("Wan 2.7 Video Edit output duration must be 0 (full source) or 2–10 seconds.")
    image = kwargs.get("reference_image")
    if image is not None:
        shape = getattr(image, "shape", ())
        if len(shape) != 4 or shape[0] != 1 or shape[3] != 3:
            raise ValueError("Wan 2.7 Video Edit reference must be one RGB IMAGE without alpha.")
        if not 240 <= shape[1] <= 8000 or not 240 <= shape[2] <= 8000 or not 0.125 <= shape[2] / shape[1] <= 8:
            raise ValueError("Wan 2.7 Video Edit reference must be 240–8000 px per side with aspect ratio from 1:8 to 8:1.")


def _market_execute(op: dict[str, Any], model: str, kind: str, kwargs: dict[str, Any], payload_model: str | None = None):
    require_valid(preflight_model_inputs(op, payload_model or model, kwargs))
    if model == "wan/2-7-videoedit":
        _validate_wan_video_edit_media(kwargs)
    client = make_client(None)
    credits_before = _credit_balance(client)
    payload = _build_payload(client, op, kwargs, model=payload_model or model)
    payload = _normalize_suno_music_payload(op, payload)
    payload = _normalize_topaz_video_payload(model, payload)
    _validate_special(model, payload)
    callback = str(kwargs.get("callback_url") or "").strip()
    timeout_seconds = int(kwargs.get("timeout_seconds", 1200))

    # Topaz occasionally returns a terminal provider-side "internal error" only
    # seconds after accepting a task. Retry exactly once for that narrow failure
    # signature. Other models and all validation/auth/billing failures keep the
    # previous single-submit behavior.
    max_attempts = 2 if _is_topaz_video_upscale(model) else 1
    task_ids: list[str] = []
    result = None
    last_error: KIEAPIError | None = None

    for attempt in range(max_attempts):
        task_id = client.create_task(model, payload, callback_url=callback)
        task_ids.append(task_id)
        try:
            record_task(task_id, model, "submitted")
        except OSError as exc:
            print(f"[KIE Next] Could not save local task ID: {exc}")
        try:
            result = client.wait_for_task(task_id, timeout_seconds=timeout_seconds)
            try:
                record_task(task_id, model, getattr(result, "state", "success"), credits=result.credits_consumed)
            except OSError as exc:
                print(f"[KIE Next] Could not update local task ID: {exc}")
            break
        except KIEAPIError as exc:
            last_error = exc
            try:
                record_task(task_id, model, "needs_refresh")
            except OSError as write_exc:
                print(f"[KIE Next] Could not update local task ID: {write_exc}")
            if attempt + 1 < max_attempts and _retryable_topaz_internal_error(exc):
                time.sleep(2.0)
                continue
            if _is_topaz_video_upscale(model) and _retryable_topaz_internal_error(exc):
                raise KIEAPIError(_topaz_failure_message(task_ids, exc), payload=getattr(exc, "payload", None)) from exc
            raise

    if result is None:
        if last_error is not None:
            raise last_error
        raise KIEAPIError("KIE task ended without a result.")

    task_id = task_ids[-1]
    payload_out = result.raw
    if kind == "mesh":
        if not result.urls:
            raise KIEAPIError("Seed3D completed without a result ZIP.", payload=payload_out)
        url = result.urls[0]
        mesh, archive_path = seed3d_result(client, url, payload.get("file_format", "glb"))
        outputs = (mesh, archive_path, url, task_id, pretty_json(payload_out), result.credits_consumed)
        return _credit_receipt(client, outputs, result.credits_consumed, credits_before, receipt_id=task_id)
    if kind == "moderation":
        verdict = moderation_result(payload_out)
        outputs = (*verdict, task_id, pretty_json(payload_out), result.credits_consumed)
        return _credit_receipt(client, outputs, result.credits_consumed, credits_before, receipt_id=task_id)
    if kind in {"image", "video", "audio", "text"}:
        return _result_for_kind(
            client, kind, payload_out, task_id, result.credits_consumed, credits_before,
            model=payload_model or model, output_format=str(payload.get("output_format") or ""),
        )
    return (pretty_json(payload_out), result.urls[0] if result.urls else "", task_id)


def _direct_execute(op: dict[str, Any], model: str, kind: str, kwargs: dict[str, Any]):
    resolved = resolve_operation(str(op.get("label") or ""), docs_url=str(op.get("docs_url") or "")) or op
    require_valid(preflight_model_inputs(resolved, model, kwargs))
    client = make_client(None)
    credits_before = _credit_balance(client)
    method = str(resolved.get("method") or "POST").upper()
    endpoint = str(resolved.get("endpoint") or "")
    if not endpoint:
        raise KIEAPIError("This KIE API page has not been resolved yet. KIE Next will retry from the official docs; you can also run Refresh Live Catalog.")
    endpoint = _substitute_path(endpoint, resolved, kwargs)

    if method == "GET":
        query = _build_query(client, resolved, kwargs)
        payload = client.raw_api_request("GET", endpoint, query=query)
        # Status/detail/download operations return metadata, not an unexpected
        # media download. Generation nodes are the ones that return IMAGE/VIDEO/AUDIO.
        return _result_for_kind(client, kind if kind == "text" else "utility", payload, _extract_task_id(payload), _credits_from(payload), credits_before)

    body = _build_payload(client, resolved, kwargs, model=model)
    if direct_asset_output_names(endpoint):
        # These endpoints synchronously register a reusable asset ID.
        body.pop("model", None)
        payload = client.raw_api_request(method, endpoint, body=body)
        asset = direct_asset_result(endpoint, payload)
        if not asset[0]:
            raise KIEAPIError("KIE did not return an asset ID.", payload=payload)
        urls = [url for url in asset[2:] if url.startswith("https://")]
        credits = _credits_from(payload)
        # Retain the old socket positions for saved workflows. Creating an
        # asset returns its ID and metadata, so the legacy video slot is empty.
        outputs = (None, next(iter(urls), ""), pretty_json(urls), "", pretty_json(payload), credits)
        receipt = _credit_receipt(client, outputs, credits, credits_before, receipt_id=asset[0])
        receipt["result"] += asset
        return receipt
    callback = str(kwargs.get("callback_url") or "").strip()
    if callback:
        body.setdefault("callBackUrl", callback)
    payload = client.raw_api_request(method, endpoint, body=body)
    task_id = _extract_task_id(payload)
    if task_id:
        completed = _wait_direct(client, resolved, task_id, int(kwargs.get("timeout_seconds", 1200)))
        if completed is not None:
            payload = completed
    if kind in {"image", "video", "audio", "text"} and _all_urls(payload):
        return _result_for_kind(client, kind, payload, task_id, _credits_from(payload), credits_before)
    if kind == "text":
        return _result_for_kind(client, "text", payload, task_id, _credits_from(payload), credits_before)
    return (pretty_json(payload), (_all_urls(payload) or [""])[0], task_id)


def make_model_node(op: dict[str, Any], model: str = "", *, profile=None):
    title = profile.title if profile is not None else display_name_for(op, model)
    category = category_for(op)
    resolved_model = model or _model_from_op(op)
    kind = model_output_kind(resolved_model, kind_for(op))
    if resolved_model in SEED3D_MODELS:
        kind = "mesh"
        category = "KIE Next/3D/ByteDance/Seed3D"
    elif resolved_model == MODERATION_MODEL:
        kind = "moderation"
        category = "KIE Next/Utility/Moderation"
    is_llm = kind == "llm"
    endpoint = str(op.get("endpoint") or "")
    market = endpoint == "/api/v1/jobs/createTask"
    return_types, return_names = (("STRING", "STRING", "FLOAT", "STRING", "FLOAT"), ("text", "raw_json", "credits_consumed", "usage_json", "credits_left")) if is_llm else _output_signature(kind)
    asset_names = direct_asset_output_names(endpoint)
    if asset_names:
        return_types += ("STRING",) * len(asset_names)
        return_names += asset_names
    for output_type, output_name in model_output_slots(resolved_model, kind) if market else ():
        return_types += (output_type,)
        return_names += (output_name,)

    class GeneratedKIEModelNode:
        OP = op
        MODEL = resolved_model
        OPERATION_PROFILE = profile

        @classmethod
        def INPUT_TYPES(cls):
            # Node metadata must be local: resolving missing docs here blocks
            # ComfyUI's whole /object_info request on network timeouts.
            current = operation_by_label(str(cls.OP.get("label") or ""), docs_url=str(cls.OP.get("docs_url") or "")) or cls.OP
            if profile is not None:
                current = profile.apply(current)
            inputs = _llm_input_types(current) if is_llm else _friendly_input_types(current, model=cls.MODEL)
            return present_model_inputs(inputs, structured=bool(current.get("parameter_hints") or current.get("input_schema")))

        RETURN_TYPES = return_types
        RETURN_NAMES = return_names
        OUTPUT_TOOLTIPS = model_output_tooltips(return_names)
        OUTPUT_IS_LIST = tuple(name in MODEL_LIST_OUTPUTS for name in return_names)
        FUNCTION = "execute"
        CATEGORY = category
        DESCRIPTION = str(profile.description if profile is not None else op.get("summary") or f"KIE.ai • {title}")[:700]

        def execute(self, **kwargs):
            current = resolve_operation(str(self.OP.get("label") or ""), docs_url=str(self.OP.get("docs_url") or "")) or self.OP
            fixed_model = self.MODEL or _model_from_op(current)
            if profile is not None:
                current = profile.apply(current)
            if is_llm:
                return _execute_llm(current, fixed_model, kwargs)
            current_market = str(current.get("endpoint") or "") == "/api/v1/jobs/createTask" or market
            if current_market:
                envelope_model = _market_envelope_model(current, fixed_model)
                if not envelope_model:
                    raise KIEAPIError("KIE model ID has not been resolved yet. Refresh the live catalog once.")
                return _market_execute(current, envelope_model, kind, kwargs, payload_model=fixed_model)
            return _direct_execute(current, fixed_model, kind, kwargs)

    GeneratedKIEModelNode.__name__ = f"Generated_{_slug(title)}_{hashlib.sha1((resolved_model or title).encode()).hexdigest()[:6]}"
    return GeneratedKIEModelNode


def _pretty_model_variant(model: str) -> str:
    text = str(model or "").strip()
    if not text:
        return ""
    # Keep official identifiers recognizable while making common version labels
    # pleasant in ComfyUI's add-node menu.
    if re.fullmatch(r"V\d+(?:_\d+)*(?:PLUS|ALL)?", text, re.I):
        text = text.replace("_", ".")
    elif text.lower().startswith("veo"):
        text = re.sub(r"^veo", "Veo ", text, flags=re.I).replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def _model_variants_for(op: dict[str, Any]) -> list[str]:
    """Return fixed model IDs/versions that deserve individual nodes.

    KIE Market pages usually expose explicit model IDs. Some direct APIs (notably
    Suno/Veo and a few chat-style endpoints) expose a `model` enum instead. Those
    should still become one node per model/version rather than a generic node with
    a model dropdown.
    """
    variants = [str(m).strip() for m in (op.get("models") or []) if str(m).strip()]
    hint = (op.get("parameter_hints") or {}).get("model") or {}
    for value in _enum_from_hint(hint):
        value = str(value).strip()
        if value and value not in variants:
            variants.append(value)

    body = op.get("example_body") if isinstance(op.get("example_body"), dict) else {}
    body_model = str(body.get("model") or "").strip()
    if body_model and body_model not in variants:
        variants.append(body_model)
    return variants


def generated_node_mappings() -> tuple[dict[str, type], dict[str, str]]:
    catalog = load_catalog()
    classes: dict[str, type] = {}
    names: dict[str, str] = {}
    for op in catalog.get("operations") or []:
        # One official documentation page may publish multiple model IDs/versions.
        # Split every explicit model variant into its own ComfyUI node, regardless
        # of whether KIE transports it through Market createTask or a direct API.
        variants = _model_variants_for(op)
        if variants:
            for model in variants:
                node_id = node_id_for(op) if op.get("legacy_unversioned") and len(variants) == 1 else node_id_for(op, model)
                classes[node_id] = make_model_node(op, model)
                base = display_name_for(op, model)
                names[node_id] = base if len(variants) == 1 else f"{base} · {_pretty_model_variant(model)}"
                for profile in (*video_profiles_for(op, model), *image_profiles_for(op, model)):
                    classes[profile.node_id] = make_model_node(op, model, profile=profile)
                    names[profile.node_id] = profile.title
                for profile in speech_profiles_for(op, model):
                    node = make_model_node(op, model, profile=profile)
                    node.CATEGORY = f"KIE Next/Audio/ElevenLabs/{profile.category}"
                    classes[profile.node_id] = node
                    names[profile.node_id] = profile.title
                if model in (op.get("model_aliases") or {}):
                    classes[node_id].CATEGORY = "KIE Next/Advanced/Compatibility"
                    names[node_id] = base + " (legacy)"
            if op.get("legacy_unversioned") and len(variants) > 1:
                legacy_id = node_id_for(op)
                legacy = make_model_node(op, variants[0])
                legacy.CATEGORY = "KIE Next/Advanced/Compatibility"
                classes[legacy_id] = legacy
                names[legacy_id] = display_name_for(op) + " (legacy)"
        else:
            # Operations that are not model-versioned (upload, task detail, stems,
            # lyrics utilities, etc.) are still represented by one dedicated node.
            node_id = node_id_for(op)
            classes[node_id] = make_model_node(op)
            names[node_id] = display_name_for(op)
    return classes, names

