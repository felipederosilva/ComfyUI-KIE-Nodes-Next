"""Request and result handling for Seed3D and KIE moderation."""

from __future__ import annotations

import io
import json
import struct
import tempfile
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from .client import KIEAPIError, pretty_json
from .media import persist_result_bytes


SEED3D_IMAGE = "bytedance/seed3d-3-0-image-to-3d"
SEED3D_TEXTURE = "bytedance/seed3d-3-0-mesh-to-texture"
SEED3D_MODELS = {SEED3D_IMAGE, SEED3D_TEXTURE}
MODERATION_MODEL = "kie/nsfw-moderation"

# The ZIP can contain textures and other files. Only the documented GLB
# member is opened. The original archive remains available intact.
_MAX_GLB_BYTES = 256 * 1024 * 1024
_FACE_RANGES = {
    "low": (10_000, 500_000),
    "medium": (30_000, 1_000_000),
    "high": (30_000, 2_000_000),
    "xhigh": (1_500_000, 2_500_000),
    "ultra": (2_000_000, 3_500_000),
}


def _glb_bytes(value) -> bytes:
    get_bytes = getattr(value, "get_bytes", None)
    if getattr(value, "format", None) != "glb" or not callable(get_bytes):
        raise ValueError("Connect a GLB file to the mesh input.")
    content = get_bytes()
    if not _valid_glb(content):
        raise ValueError("The connected file is not a complete GLB v2 model.")
    return content


def _valid_glb(content: bytes) -> bool:
    if not 12 < len(content) <= _MAX_GLB_BYTES:
        return False
    magic, version, length = struct.unpack_from("<4sII", content)
    return magic == b"glTF" and version == 2 and length == len(content)


def apply_special_inputs(client, model, payload, kwargs, *, dry_run):
    if model == SEED3D_TEXTURE:
        mesh = kwargs.get("mesh")
        url = payload.get("mesh_url")
        if mesh is not None and url:
            raise ValueError("Connect a GLB mesh or supply its direct URL.")
        if mesh is not None:
            # Validate before making a network request, including in preflight.
            content = _glb_bytes(mesh)
            payload["mesh_url"] = "https://preflight.invalid/model.glb" if dry_run else client.upload_bytes(
                content, filename="model.glb", mime_type="model/gltf-binary", upload_path="comfyui/3d",
            )
        elif url:
            parsed = urlsplit(str(url))
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path.lower().endswith(".zip"):
                raise ValueError("mesh_url needs a public direct GLB link.")
    elif model == SEED3D_IMAGE:
        quality = payload.get("geometry_quality") or "medium"
        count = payload.get("face_count")
        if count == 0:
            payload.pop("face_count", None)
        elif count is not None and quality in _FACE_RANGES:
            minimum, maximum = _FACE_RANGES[quality]
            if not isinstance(count, int) or not minimum <= count <= maximum:
                raise ValueError(f"face_count for {quality} must be {minimum:,}–{maximum:,} or 0 for automatic.")
        if quality in {"low", "medium"}:
            payload.pop("geometry_detail", None)
        if payload.get("texture") is False:
            payload.pop("texture_resolution", None)
        elif payload.get("file_format") == "stl":
            raise ValueError("Seed3D needs texture turned off for STL output.")


def _save_archive(content):
    path = persist_result_bytes(content, "", kind="3d", fallback_suffix=".zip")
    if path:
        return path
    import folder_paths

    with tempfile.NamedTemporaryFile(suffix=".zip", prefix="kie_seed3d_", dir=folder_paths.get_temp_directory(), delete=False) as fp:
        fp.write(content)
        return fp.name


def seed3d_result(client, url, file_format):
    content = client.download_bytes(url)
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            mesh = None
            if file_format == "glb":
                item = archive.getinfo("model.glb")
                if not 12 < item.file_size <= _MAX_GLB_BYTES:
                    raise ValueError("Unexpected GLB size in the returned ZIP.")
                raw_model = archive.read(item)
                if not _valid_glb(raw_model):
                    raise ValueError("KIE returned an invalid GLB.")
                from comfy_api.latest import Types

                mesh = Types.File3D(source=io.BytesIO(raw_model), file_format="glb")
    except (BadZipFile, KeyError, ValueError, RuntimeError) as exc:
        raise KIEAPIError(f"Seed3D could not read its {file_format.upper()} result archive: {exc}") from exc
    return mesh, _save_archive(content)


def moderation_result(record):
    for candidate in (record.get("response"), record.get("resultJson"), record):
        if isinstance(candidate, str):
            try:
                candidate = json.loads(candidate)
            except ValueError:
                continue
        result = candidate.get("resultObject") if isinstance(candidate, dict) else None
        if isinstance(result, dict) and result.get("suggestion") in {"pass", "block"}:
            suggestion = result["suggestion"]
            return suggestion == "pass", suggestion, str(result.get("nsfw_level") or ""), pretty_json(result)
    raise KIEAPIError("KIE moderation completed without a documented pass or block verdict.", payload=record)
