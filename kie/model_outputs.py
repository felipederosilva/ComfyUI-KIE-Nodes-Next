"""Typed outputs for models with documented result formats beyond the first URL."""
from __future__ import annotations

import json
import math
from typing import Any

import torch

from .client import KIEClient, pretty_json
from .media import download_audio_object, download_image_asset, download_image_tensor, download_video_object, persist_result_bytes

_SEEDREAM_LAYER_MODELS = {
    "seedream/5-pro-layer-decomposition",
    "seedream/5-flash-layer-decomposition",
    "seedream/5-5-layer-decomposition",
}
_NANO_BANANA_LAYERS = "nano-banana-3-layer-decomposition"
_NANO_BANANA_SEGMENT = "nano-banana-3-segment"
_IMAGE_SERIES_MODELS = {
    "bytedance/seedream-v4-edit",
    "bytedance/seedream-v4-text-to-image",
    "flux-3/klein-edit-image",
    "flux-3/klein-text-to-image",
    "grok-imagine/text-to-image",
    "ideogram/character",
    "ideogram/character-edit",
    "ideogram/character-remix",
    "ideogram/v3-remix",
    "kling-4-0/image",
    "qwen/image-edit",
    "wan/2-7-image",
    "wan/2-7-image-pro",
}
_SEED_AUDIO_SEPARATION = "bytedance/seed-audio-1-5-audio-separation"
_SEED_AUDIO_MODELS = {
    _SEED_AUDIO_SEPARATION,
    "bytedance/seed-audio-1-5-text-to-audio",
    "bytedance/seed-audio-1-5-video-to-audio",
    "bytedance/seed-audio-1-5-video-dubbing",
}
_IMAGE_BATCH_SLOTS = (("IMAGE", "images"), ("IMAGE", "image_list"))
_MASK_BATCH_SLOTS = (("MASK", "masks"), ("MASK", "mask_list"))
MODEL_LIST_OUTPUTS = {
    "result_urls", "image_list", "mask_list", "tracks", "track_urls",
    "speaker_tracks", "sound_effect_tracks", "background_music_tracks",
}
NEMOTRON_TRANSCRIBE = "nvidia/nemotron-3-5-transcribe"
_SEEDANCE_LAST_FRAME_MODELS = {
    "bytedance/seedance-2", "bytedance/seedance-2-fast", "bytedance/seedance-2-mini",
    "bytedance/seedance-2-5", "bytedance/seedance-2-5-flash", "bytedance/seedance-2-5-draft",
    "bytedance/seedance-2-6", "bytedance/seedance-2-6-flash",
}
_GEMINI_OMNI_STILL_MODELS = {"google/gemini-omni-flash-1-1", "google/gemini-omni-flash-1-2", "gemini-omni-video"}
_OMNI_ASSET_FIELDS = {
    "/api/v1/omni/audio/create": ("audioId", "name"),
    "/api/v1/omni/character/create": ("characterId", "characterName", "imageUrl", "bodyImageUrl"),
}
_OMNI_ASSET_OUTPUTS = {
    "/api/v1/omni/audio/create": ("audio_id", "name"),
    "/api/v1/omni/character/create": ("character_id", "character_name", "image_url", "body_image_url"),
}


def model_output_kind(model: str, inferred_kind: str) -> str:
    if model == NEMOTRON_TRANSCRIBE:
        return "text"
    if model in _SEED_AUDIO_MODELS:
        return "audio"
    return inferred_kind


def model_output_slots(model: str, kind: str) -> tuple[tuple[str, str], ...]:
    if kind == "image":
        if model in _SEEDREAM_LAYER_MODELS:
            return (("MASK", "base_mask"), ("LAYERS", "layer_stack"), ("STRING", "layers_json"), ("IMAGE", "image_list"), ("MASK", "mask_list"))
        if model == _NANO_BANANA_LAYERS:
            return (("MASK", "base_mask"), ("LAYERS", "layer_stack"), *_IMAGE_BATCH_SLOTS, *_MASK_BATCH_SLOTS)
        if model == _NANO_BANANA_SEGMENT:
            return (("MASK", "mask"), *_IMAGE_BATCH_SLOTS, *_MASK_BATCH_SLOTS)
        if model == "kling-4-0/image":
            return (("STRING", "result_urls"), *_IMAGE_BATCH_SLOTS)
        if model in _IMAGE_SERIES_MODELS:
            return _IMAGE_BATCH_SLOTS
        if model.startswith("gpt-image-2-6/"):
            slots = (("MASK", "mask"), ("STRING", "image_file_path"))
            if model != "gpt-image-2-6/economy-image-to-image":
                slots += (("STRING", "frame_durations_ms_json"), ("FLOAT", "fps"))
            return slots
        if model in {"nano-banana-3", "seedream/5-5-text-to-image", "seedream/5-5-image-to-image"}:
            return (("MASK", "mask"), ("STRING", "image_file_path"))
    if kind == "video" and model in _SEEDANCE_LAST_FRAME_MODELS:
        return (("IMAGE", "last_frame"), ("STRING", "last_frame_url"))
    if kind == "video" and model in _GEMINI_OMNI_STILL_MODELS:
        return (("IMAGE", "first_frame"), ("STRING", "first_frame_url"), ("IMAGE", "last_frame"), ("STRING", "last_frame_url"))
    if kind == "audio" and model == _SEED_AUDIO_SEPARATION:
        return (
            ("AUDIO", "tracks"), ("AUDIO", "speaker_tracks"), ("AUDIO", "sound_effect_tracks"),
            ("AUDIO", "background_music_tracks"), ("STRING", "track_urls"), ("STRING", "track_types_json"),
        )
    if kind == "text" and model == NEMOTRON_TRANSCRIBE:
        return (
            ("STRING", "transcript_url"), ("FLOAT", "duration_seconds"),
            ("STRING", "text_with_speakers"), ("STRING", "words_json"),
            ("STRING", "diarization_json"), ("STRING", "transcript_file_path"),
        )
    return ()


def direct_asset_output_names(endpoint: str) -> tuple[str, ...]:
    return _OMNI_ASSET_OUTPUTS.get(endpoint, ())


def direct_asset_result(endpoint: str, payload: Any) -> tuple[str, ...]:
    data = _json_object(_json_object(payload).get("data"))
    return tuple(str(data.get(field) or "") for field in _OMNI_ASSET_FIELDS[endpoint])


def _json_object(value: Any) -> dict[str, Any]:
    for _ in range(3):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _result_field(payload: Any, name: str) -> Any:
    """Inspect documented result fields without traversing request parameters."""
    record = _json_object(payload)
    record = _json_object(record.get("data")) or record
    for candidate in (record.get("response"), record.get("resultJson"), record):
        value = _json_object(candidate).get(name)
        if value:
            return value
    return None


def _result_urls(payload: Any, field: str) -> list[str]:
    value = _result_field(payload, field)
    candidates = value if isinstance(value, list) else [value]
    return [
        url for url in candidates
        if isinstance(url, str) and url.startswith(("http://", "https://"))
    ]


def primary_result_url(payload: Any, urls: list[str], *, kind: str) -> str:
    # KIE orders the base image before the layers and lists Seedance stills
    # separately, even when a CDN link has no identifiable file extension.
    result_urls = _result_urls(payload, "resultUrls")
    if result_urls:
        return result_urls[0]
    auxiliary = set(_result_urls(payload, "firstFrameUrl") + _result_urls(payload, "lastFrameUrl")) if kind == "video" else set()
    return next((url for url in urls if url not in auxiliary), "")


def _layer_stack(client: KIEClient, base_image, base_mask, layers: list, task_id: str):
    height, width = base_image.shape[1:3]
    items = [{
        "type": "raster", "image": base_image, "mask": base_mask,
        "x": 0, "y": 0, "z_index": 0, "name": "Background",
    }]
    seen = {0}
    for layer in layers:
        if not isinstance(layer, dict):
            return None
        z_index = layer.get("z_index")
        if z_index == 0:
            continue
        if type(z_index) is not int or z_index < 1 or z_index in seen:
            return None
        box = _json_object(layer.get("bounding_box")).get("absolute")
        url = layer.get("url")
        if (
            not isinstance(box, list) or len(box) != 4
            or any(type(value) is not int for value in box)
            or not isinstance(url, str) or not url.startswith(("https://", "http://"))
        ):
            return None
        left, top, right, bottom = box
        if right <= left or bottom <= top:
            return None
        try:
            layer_image, layer_mask, _, _ = download_image_asset(client, url)
        except Exception as exc:
            print(f"[KIE Next] Task {task_id}: could not prepare layer {z_index}. The layer URLs are in layers_json. {type(exc).__name__}")
            return None
        if layer_image is None:
            return None
        seen.add(z_index)
        items.append({
            "type": "raster", "image": layer_image, "mask": layer_mask, "x": left, "y": top,
            "w": right - left, "h": bottom - top, "z_index": z_index,
            "name": layer.get("name") or f"Layer {z_index}",
        })
    return {"version": 1, "canvas": (width, height), "layers": sorted(items, key=lambda item: item["z_index"])}


def _ordered_assets(
    client: KIEClient, urls: list[str], url: str, first_image, first_mask, task_id: str,
) -> tuple[torch.Tensor | None, list[torch.Tensor], torch.Tensor | None, list[torch.Tensor]]:
    """Decode each asset once and share batch storage with the individual outputs."""
    if not urls or first_image is None:
        return None, [], None, []
    assets = {url: (first_image, first_mask)}
    image_batch = mask_batch = None
    if len(urls) > 1 and first_image.shape[0] == 1:
        try:
            image_batch = first_image.new_empty((len(urls), *first_image.shape[1:]))
            if first_mask is not None:
                mask_batch = first_mask.new_empty((len(urls), *first_mask.shape[1:]))
        except (RuntimeError, MemoryError):
            image_batch = mask_batch = None
            print(f"[KIE Next] Task {task_id}: batch allocation failed. Returning individual images if they decode.")
    images, masks = [], []
    for index, item_url in enumerate(urls):
        asset = assets.get(item_url)
        if asset is None:
            try:
                if first_mask is None:
                    asset = (download_image_tensor(client, item_url), None)
                else:
                    decoded, alpha, _, _ = download_image_asset(client, item_url)
                    if decoded is None:
                        raise ValueError("Expected a raster image")
                    asset = (decoded, alpha)
            except Exception as exc:
                print(f"[KIE Next] Task {task_id}: image collection is incomplete. Result URLs remain available. {type(exc).__name__}")
                return None, [], None, []
        image, mask = asset
        if image.shape != first_image.shape:
            image_batch = mask_batch = None
        if image_batch is not None:
            batch_image = image_batch[index:index + 1]
            batch_image.copy_(image)
            image = batch_image
        if mask_batch is not None:
            batch_mask = mask_batch[index:index + 1]
            batch_mask.copy_(mask)
            mask = batch_mask
        assets[item_url] = (image, mask)
        images.append(image)
        if mask is not None:
            masks.append(mask)
    if len(images) == 1:
        image_batch, mask_batch = images[0], masks[0] if masks else None
    return image_batch, images, mask_batch, masks


def model_image_result(
    client: KIEClient, model: str, payload: Any, url: str, task_id: str, output_format: str,
) -> tuple[Any, tuple]:
    if model in _IMAGE_SERIES_MODELS:
        result_urls = _result_urls(payload, "resultUrls") or [url]
        image = download_image_tensor(client, url)
        batch, images, _, _ = _ordered_assets(client, result_urls, url, image, None, task_id)
        batch_outputs = (batch, images)
        extras = (result_urls, *batch_outputs) if model == "kling-4-0/image" else batch_outputs
        return images[0] if images else image, extras
    image, mask, durations, path = download_image_asset(client, url, output_format=output_format)
    if model in _SEEDREAM_LAYER_MODELS:
        layers = _json_object(_result_field(payload, "resultObject")).get("layers_data")
        layers = layers if isinstance(layers, list) else []
        stack = _layer_stack(client, image, mask, layers, task_id) if image is not None and layers else None
        elements = stack["layers"][1:] if stack else []
        return image, (mask, stack, pretty_json(layers), [layer["image"] for layer in elements], [layer["mask"] for layer in elements])
    if model in {_NANO_BANANA_LAYERS, _NANO_BANANA_SEGMENT}:
        is_layer_model = model == _NANO_BANANA_LAYERS
        result_urls = _result_urls(payload, "resultUrls") or [url]
        element_urls = result_urls[1:] if is_layer_model else result_urls
        images_batch, images, masks_batch, masks = _ordered_assets(client, element_urls, url, image, mask, task_id)
        batch_outputs = (images_batch, images, masks_batch, masks)
        if is_layer_model:
            stack = None
            if images and all(layer.shape == image.shape for layer in images):
                height, width = image.shape[1:3]
                stack_items = [
                    {
                        "image": raster, "mask": inverse_alpha, "type": "raster", "x": 0, "y": 0, "z_index": index,
                        "name": "Background" if index == 0 else f"Layer {index}",
                    }
                    for index, (raster, inverse_alpha) in enumerate([(image, mask), *zip(images, masks)])
                ]
                stack = {"version": 1, "canvas": (width, height), "layers": stack_items}
            return image, (mask, stack, *batch_outputs)
        return images[0] if images else image, (masks[0] if masks else mask, *batch_outputs)
    if model.startswith("gpt-image-2-6/") and model != "gpt-image-2-6/economy-image-to-image":
        fps = 1000.0 / durations[0] if durations and durations[0] > 0 and len(set(durations)) == 1 else 0.0
        return image, (mask, path, pretty_json(durations), fps)
    return image, (mask, path)


def model_audio_result(client: KIEClient, payload: Any, url: str, task_id: str, output_format: str) -> tuple[Any, tuple]:
    urls = _result_urls(payload, "resultUrls") or [url]
    layers = _json_object(_result_field(payload, "resultObject")).get("layers_data")
    layer_types = layers if isinstance(layers, list) and len(layers) == len(urls) else []
    audio = download_audio_object(client, url, output_format=output_format)
    downloaded = {url: audio}
    for item_url in urls:
        if item_url in downloaded:
            continue
        try:
            downloaded[item_url] = download_audio_object(client, item_url, output_format=output_format)
        except Exception as exc:
            print(f"[KIE Next] Task {task_id}: audio track collection is incomplete. Track URLs remain available. {type(exc).__name__}")
            break
    complete = len(downloaded) == len(set(urls))
    outputs = [downloaded[item_url] for item_url in urls] if complete else []
    tracks = {
        kind: [track for track, label in zip(outputs, layer_types) if label == kind]
        for kind in ("speaker", "sfx", "bgm")
    }
    return audio, (outputs, tracks["speaker"], tracks["sfx"], tracks["bgm"], urls, pretty_json(layer_types))


def _video_frame(client: KIEClient, payload: Any, task_id: str, field: str) -> tuple[Any, str]:
    frame_urls = _result_urls(payload, field)
    frame_url = frame_urls[0] if frame_urls else ""
    frame = None
    if frame_url:
        try:
            frame = download_image_tensor(client, frame_url)
        except Exception as exc:
            print(f"[KIE Next] Task {task_id}: could not download {field}. The frame URL is available. {type(exc).__name__}")
    return frame, frame_url


def model_video_result(client: KIEClient, model: str, payload: Any, url: str, task_id: str) -> tuple[Any, tuple]:
    video = download_video_object(client, url)
    first = _video_frame(client, payload, task_id, "firstFrameUrl") if model in _GEMINI_OMNI_STILL_MODELS else ()
    return video, (*first, *_video_frame(client, payload, task_id, "lastFrameUrl"))


def nemotron_result(client: KIEClient, payload: Any, task_id: str) -> tuple[str, tuple]:
    summary = _json_object(_result_field(payload, "resultObject"))
    text = summary.get("text")
    text = text if isinstance(text, str) else ""
    duration = summary.get("duration")
    duration = float(duration) if type(duration) in (int, float) and math.isfinite(duration) and duration >= 0 else -1.0
    url = summary.get("url")
    url = url if isinstance(url, str) and url.startswith(("https://", "http://")) else ""
    details: dict[str, Any] = {}
    file_path = ""
    if url:
        try:
            content = client.download_bytes(url)
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("Expected an object in the transcript file")
            details = parsed
            file_path = persist_result_bytes(content, "", kind="files", fallback_suffix=".json") or ""
        except Exception as exc:
            print(f"[KIE Next] Task {task_id}: detailed transcript download failed. Transcript and URL are still available. {type(exc).__name__}")
    return text, (
        url, duration, str(details.get("text_with_speakers") or ""),
        pretty_json(details.get("words") or []), pretty_json(details.get("diarization") or []), file_path,
    )
