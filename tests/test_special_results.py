import io
import json
import struct
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from kie import special_results
from test_generated import load_plugin


def test_seed3d_native_sockets_and_payload():
    generated = load_plugin().nodes.generated
    cls = next(node for node in generated.generated_node_mappings()[0].values()
               if node.MODEL == special_results.SEED3D_TEXTURE)
    assert cls.RETURN_TYPES[:2] == ("FILE_3D_GLB", "STRING")
    assert cls.INPUT_TYPES()["optional"]["mesh"][0] == "FILE_3D_GLB"
    glb = struct.pack("<4sII", b"glTF", 2, 16) + b"data"
    source = SimpleNamespace(format="glb", get_bytes=lambda: glb)
    data = {}
    special_results.apply_special_inputs(None, special_results.SEED3D_TEXTURE, data, {"mesh": source}, dry_run=True)
    assert data == {"mesh_url": "https://preflight.invalid/model.glb"}
    with pytest.raises(ValueError, match="direct GLB"):
        special_results.apply_special_inputs(
            None, special_results.SEED3D_TEXTURE, {"mesh_url": "https://example.com/a.zip"}, {}, dry_run=True,
        )


def test_seed3d_reads_documented_glb_member(monkeypatch):
    import sys

    glb = struct.pack("<4sII", b"glTF", 2, 16) + b"data"
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("model.glb", glb)
    client = SimpleNamespace(download_bytes=lambda _: buffer.getvalue())
    objects = SimpleNamespace(File3D=lambda *, source, file_format: (source.read(), file_format))
    monkeypatch.setitem(sys.modules, "comfy_api.latest", SimpleNamespace(Types=objects))
    monkeypatch.setattr(special_results, "persist_result_bytes", lambda *args, **kwargs: "archive.zip")
    mesh, archive = special_results.seed3d_result(client, "https://example.com/result.zip", "glb")
    assert mesh == (glb, "glb")
    assert archive == "archive.zip"


def test_moderation_exposes_a_verdict_without_a_media_url():
    payload = {"suggestion": "block", "nsfw_level": "high"}
    passed, verdict, level, metadata = special_results.moderation_result(
        {"resultJson": json.dumps({"resultObject": payload})}
    )
    assert (passed, verdict, level, json.loads(metadata)) == (False, "block", "high", payload)
    with pytest.raises(special_results.KIEAPIError, match="verdict"):
        special_results.moderation_result({"resultJson": "{}"})
