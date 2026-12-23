import io
import json
import sys
from pathlib import Path

from PIL import Image
import pytest
import torch

from kie import media, model_outputs


def _raster_bytes(mode, size, color):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _stub_storage(monkeypatch, tmp_path):
    def save(content, url, *, kind, fallback_suffix):
        path = tmp_path / f"result-{len(list(tmp_path.iterdir()))}{fallback_suffix}"
        path.write_bytes(content)
        return str(path)
    monkeypatch.setattr(media, "persist_result_bytes", save)
    monkeypatch.setattr(model_outputs, "persist_result_bytes", save)


def test_transparency_and_original_path(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    data = _raster_bytes("RGBA", (3, 2), (0, 128, 255, 64))
    client = type("Client", (), {"download_bytes": lambda self, url: data})()
    image, mask, durations, path = media.download_image_asset(client, "https://test.example/no-suffix")

    assert tuple(image.shape) == (1, 2, 3, 3)
    assert abs(float(mask[0, 0, 0]) - (1 - 64 / 255)) < 1e-6
    assert durations == []
    assert Path(path).suffix == ".png"
    assert Path(path).read_bytes() == data


def test_animated_gif_returns_all_frames_and_timing(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    buffer = io.BytesIO()
    frames = [Image.new("RGB", (2, 2), color) for color in ("red", "blue")]
    frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:], duration=[100, 250])
    client = type("Client", (), {"download_bytes": lambda self, url: buffer.getvalue()})()
    image, mask, durations, path = media.download_image_asset(client, "https://test.example/no-suffix")

    assert tuple(image.shape) == (2, 2, 2, 3)
    assert image[0, 0, 0].tolist() == [1, 0, 0]
    assert image[1, 0, 0].tolist() == [0, 0, 1]
    assert mask.max() == 0
    assert durations == [100, 250]
    assert Path(path).suffix == ".gif"
    _, (_, _, timing, fps) = model_outputs.model_image_result(
        client, "gpt-image-2-6/flare-text-to-image", {}, "https://test.example/result.gif", "test", "gif",
    )
    assert json.loads(timing) == [100, 250]
    assert fps == 0


def test_svg_is_preserved_as_file_with_no_raster(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    data = b'<svg xmlns="http://www.w3.org/2000/svg" />'
    client = type("Client", (), {"download_bytes": lambda self, url: data})()
    image, (mask, path, durations, fps) = model_outputs.model_image_result(
        client, "gpt-image-2-6/flare-text-to-image", {}, "https://test.example/no-suffix", "test", "svg",
    )

    assert image is None and mask is None
    assert json.loads(durations) == []
    assert fps == 0
    assert Path(path).suffix == ".svg"
    assert Path(path).read_bytes() == data


def test_seedream_layer_stack_preserves_bbox_order_and_alpha(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    base = "https://test.example/base"
    urls = [base, "https://test.example/one.png", "https://test.example/two.png"]
    pixels = {base: _raster_bytes("RGB", (8, 6), "black")}
    pixels.update({url: _raster_bytes("RGBA", (4, 3), (159, 255, 255, 0)) for url in urls[1:]})
    requested = []

    class Client:
        def download_bytes(self, url):
            requested.append(url)
            return pixels[url]

    layers = [
        {"z_index": 2, "url": urls[2], "name": "First in response", "bounding_box": {"absolute": [3, 1, 8, 4]}},
        {"z_index": 0, "url": base},
        {"z_index": 1, "url": urls[1], "bounding_box": {"absolute": [0, 0, 4, 3]}},
    ]
    record = {"resultJson": json.dumps({"resultUrls": urls, "resultObject": {"layers_data": layers}})}

    preferred = model_outputs.primary_result_url(record, urls[1:], kind="image")
    result, (mask, stack, metadata, images, masks) = model_outputs.model_image_result(
        Client(), "seedream/5-5-layer-decomposition", record, preferred, "test", "png",
    )

    assert requested.count(base) == 1
    assert result is stack["layers"][0]["image"]
    assert mask.max() == 0
    assert stack["canvas"] == (8, 6)
    assert [layer["z_index"] for layer in stack["layers"]] == [0, 1, 2]
    top = stack["layers"][-1]
    assert (top["x"], top["y"], top["w"], top["h"]) == (3, 1, 5, 3)
    assert top["mask"].min() == 1
    assert images[1] is top["image"]
    assert masks[1] is top["mask"]
    assert json.loads(metadata) == layers


def test_seedance_last_frame_is_separate_from_video(monkeypatch):
    monkeypatch.setattr(model_outputs, "download_video_object", lambda client, url: ("video", url))
    monkeypatch.setattr(model_outputs, "download_image_tensor", lambda client, url: ("image", url))
    video, frame = "https://test.example/video", "https://test.example/still.jpeg"
    record = {"response": {"resultUrls": [video]}, "resultJson": json.dumps({"lastFrameUrl": [frame]})}

    preferred = model_outputs.primary_result_url(record, [frame], kind="video")
    model = "bytedance/seedance-2-5-flash"
    assert model_outputs.model_video_result(None, model, record, preferred, "test") == (
        ("video", video), (("image", frame), frame),
    )
    assert model_outputs.primary_result_url({"response": {"lastFrameUrl": [frame]}}, [frame], kind="video") == ""
    assert model_outputs.model_video_result(None, model, {}, preferred, "test") == (("video", video), (None, ""))


def test_gemini_omni_stills_and_synchronous_asset_identifiers(monkeypatch):
    monkeypatch.setattr(model_outputs, "download_video_object", lambda client, url: ("video", url))
    monkeypatch.setattr(model_outputs, "download_image_tensor", lambda client, url: ("image", url))
    video, first, last = "https://test.example/video", "https://test.example/first", "https://test.example/last"
    record = {"response": {"resultUrls": [video], "firstFrameUrl": first, "lastFrameUrl": [last]}}
    assert model_outputs.model_video_result(None, "google/gemini-omni-flash-1-2", record, video, "test") == (
        ("video", video), (("image", first), first, ("image", last), last),
    )
    assert model_outputs.model_output_slots("google/gemini-omni-flash-1-2-extend", "video") == ()

    audio = {"data": {"audioId": "voice-1", "name": "Voice"}}
    assert model_outputs.direct_asset_result("/api/v1/omni/audio/create", audio) == ("voice-1", "Voice")
    character = {"data": {"characterId": "character-1", "characterName": "Jenny", "imageUrl": first}}
    assert model_outputs.direct_asset_result("/api/v1/omni/character/create", character) == ("character-1", "Jenny", first, "")


def test_kling_series_returns_ordered_urls_and_native_image_batch(monkeypatch):
    first, second = "https://test.example/first", "https://test.example/second"
    loaded = []
    frames = {first: torch.ones((1, 2, 3, 3)), second: torch.zeros((1, 2, 3, 3))}
    monkeypatch.setattr(model_outputs, "download_image_tensor", lambda client, url: loaded.append(url) or frames[url])
    image, (urls, batch, images) = model_outputs.model_image_result(
        None, "kling-4-0/image", {"response": {"resultUrls": [first, second, first]}}, first, "test", "png",
    )
    assert torch.equal(image, frames[first])
    assert urls == [first, second, first]
    assert batch.shape == (3, 2, 3, 3)
    assert batch[:, 0, 0, 0].tolist() == [1, 0, 1]
    assert image.untyped_storage().data_ptr() == batch.untyped_storage().data_ptr()
    assert torch.equal(images[1], frames[second])
    assert loaded == [first, second]


def test_nano_banana_layers_compose_on_the_original_canvas(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    base, layer = "https://test.example/background", "https://test.example/cutout"
    files = {
        base: _raster_bytes("RGB", (4, 3), "black"),
        layer: _raster_bytes("RGBA", (4, 3), (0, 128, 255, 64)),
    }
    client = type("Client", (), {"download_bytes": lambda self, url: files[url]})()
    image, (mask, stack, batch, images, batch_masks, masks) = model_outputs.model_image_result(
        client, "nano-banana-3-layer-decomposition", {"response": {"resultUrls": [base, layer]}}, base, "test", "png",
    )
    assert stack["canvas"] == (4, 3)
    assert stack["layers"][0]["image"] is image
    assert stack["layers"][0]["mask"] is mask
    assert stack["layers"][1]["image"] is images[0]
    assert stack["layers"][1]["mask"] is masks[0]
    assert (stack["layers"][1]["x"], stack["layers"][1]["y"]) == (0, 0)
    assert batch.shape == (1, 3, 4, 3)
    assert batch_masks.shape == (1, 3, 4)


def test_segment_keeps_mixed_size_cutouts_on_list_outputs(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    first, second = "https://test.example/object-a", "https://test.example/object-b"
    files = {
        first: _raster_bytes("RGBA", (4, 3), (255, 0, 0, 128)),
        second: _raster_bytes("RGBA", (3, 4), (0, 0, 255, 0)),
    }
    client = type("Client", (), {"download_bytes": lambda self, url: files[url]})()
    image, (mask, batch, images, batch_masks, masks) = model_outputs.model_image_result(
        client, "nano-banana-3-segment", {"response": {"resultUrls": [first, second]}}, first, "test", "png",
    )
    assert batch is None and batch_masks is None
    assert images[0] is image and masks[0] is mask
    assert [tuple(item.shape) for item in images] == [(1, 3, 4, 3), (1, 4, 3, 3)]
    assert torch.all(masks[1] == 1)


def test_seed_audio_separation_preserves_order_and_groups_multiple_speakers(monkeypatch):
    urls = [f"https://test.example/{track}" for track in ("line-1", "background", "line-2", "effect")]
    kinds = ["speaker", "bgm", "speaker", "sfx"]
    downloads = []

    def download(client, url, *, output_format=""):
        downloads.append((url, output_format))
        return ("audio", url)

    monkeypatch.setattr(model_outputs, "download_audio_object", download)
    record = {"resultJson": json.dumps({"resultUrls": urls, "resultObject": {"layers_data": kinds}})}
    primary, (tracks, speakers, effects, music, track_urls, track_types) = model_outputs.model_audio_result(
        None, record, urls[0], "test", "wav",
    )
    assert model_outputs.model_output_kind("bytedance/seed-audio-1-5-video-dubbing", "video") == "audio"
    assert primary == ("audio", urls[0])
    assert track_urls == urls
    assert json.loads(track_types) == kinds
    assert speakers == [tracks[0], tracks[2]]
    assert effects == [tracks[3]]
    assert music == [tracks[1]]
    assert downloads == [(url, "wav") for url in urls]


def test_wav_stem_fallback_preserves_channels_and_local_format(monkeypatch, tmp_path):
    pytest.importorskip("av")
    _stub_storage(monkeypatch, tmp_path)
    monkeypatch.setitem(sys.modules, "torchaudio", None)
    stereo = torch.tensor([[[0.5] * 64, [-0.25] * 64]])
    media_file = media.audio_to_wav_bytes({"waveform": stereo, "sample_rate": 16000})
    client = type("Client", (), {"download_bytes": lambda self, url: media_file})()

    stem = media.download_audio_object(client, "https://test.example/stem", output_format="wav")

    assert stem["sample_rate"] == 16000
    assert stem["waveform"].shape == (1, 2, 64)
    assert torch.allclose(stem["waveform"], stereo, atol=0.0001)
    assert next(tmp_path.iterdir()).suffix == ".wav"


def test_nemotron_keeps_transcript_and_documented_speaker_timestamps(monkeypatch, tmp_path):
    _stub_storage(monkeypatch, tmp_path)
    url = "https://test.example/transcript.json"
    record = {"resultJson": json.dumps({"resultObject": {"text": "Hello", "duration": 2.1, "url": url}})}
    detail = {
        "text_with_speakers": "<spk:0> Hello",
        "words": [{"word": "Hello", "start": 0.2, "end": 0.6, "speaker": "0"}],
        "diarization": [{"speaker": 0, "start": 0.2, "end": 0.6}],
    }
    client = type("Client", (), {"download_bytes": lambda self, url: json.dumps(detail).encode()})()
    transcript, (result_url, duration, speaker_text, words, turns, path) = model_outputs.nemotron_result(client, record, "test")

    assert (transcript, result_url, duration, speaker_text) == ("Hello", url, 2.1, "<spk:0> Hello")
    assert json.loads(words) == detail["words"]
    assert json.loads(turns) == detail["diarization"]
    assert json.loads(Path(path).read_bytes()) == detail
