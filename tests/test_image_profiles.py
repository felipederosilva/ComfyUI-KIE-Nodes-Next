from copy import deepcopy
from io import BytesIO
import unittest
from unittest.mock import Mock

import torch
from PIL import Image

from kie.image_profiles import image_profiles_for


def operation(*fields, **options):
    return {
        "endpoint": "/api/v1/jobs/createTask",
        "docs_url": "https://docs.kie.ai/market/example",
        "parameter_hints": {name: options.get(name, {}) for name in fields},
    }


class TestImageProfiles(unittest.TestCase):
    def nano_profiles(self):
        op = operation("prompt", "image_input", "video_url", "mask_url", "resolution", "aspect_ratio", "background", "output_format")
        return op, {profile.mode: profile for profile in image_profiles_for(op, "nano-banana-3")}

    def test_nano_banana_has_mode_specific_required_inputs(self):
        op, profiles = self.nano_profiles()
        original = deepcopy(op)
        text = profiles["Text"].apply(op)["parameter_hints"]
        edit = profiles["Edit"].apply(op)["parameter_hints"]
        video = profiles["VideoReference"].apply(op)["parameter_hints"]
        self.assertNotIn("image_input", text)
        self.assertNotIn("video_url", text)
        self.assertTrue(edit["image_input"]["required"])
        self.assertNotIn("video_url", edit)
        self.assertTrue(video["video_url"]["required"])
        self.assertIn("image_input", video)
        self.assertNotIn("mask_url", video)
        self.assertEqual(op, original)

    def test_nano_edit_mask_is_a_grayscale_png_with_provider_polarity(self):
        _, profiles = self.nano_profiles()
        client = Mock()
        client.upload_bytes.return_value = "https://tempfile.redpandaai.co/mask.png"
        tensor = torch.tensor([[[0.0, 1.0], [1.0, 0.0]]])
        image = torch.zeros((1, 2, 2, 3))
        payload = {"image_input": ["https://tempfile.redpandaai.co/source.png"]}
        profiles["Edit"].apply_payload(client, payload, {"image_input": image, "edit_mask": tensor}, dry_run=False)
        self.assertEqual(payload["mask_url"], client.upload_bytes.return_value)
        call = client.upload_bytes.call_args
        self.assertEqual(call.kwargs["mime_type"], "image/png")
        with Image.open(BytesIO(call.args[0])) as mask:
            self.assertEqual(mask.mode, "L")
            self.assertEqual(mask.getpixel((0, 0)), 0)
            self.assertEqual(mask.getpixel((1, 0)), 255)

    def test_nano_mask_rejects_unsupported_dimensions_before_upload(self):
        _, profiles = self.nano_profiles()
        client = Mock()
        payload = {"image_input": ["https://tempfile.redpandaai.co/source.png"]}
        with self.assertRaisesRegex(ValueError, "dimensions must match"):
            profiles["Edit"].apply_payload(client, payload, {
                "image_input": torch.zeros((1, 2, 2, 3)),
                "edit_mask": torch.zeros((1, 3, 3)),
            }, dry_run=True)
        client.upload_bytes.assert_not_called()

    def test_nano_video_accepts_documented_public_url_or_native_video(self):
        _, profiles = self.nano_profiles()
        profile = profiles["VideoReference"]
        inputs = profile.present_inputs({
            "required": {"video_url": ("VIDEO", {})},
            "optional": {},
        })
        self.assertIn("video_url", inputs["optional"])
        self.assertIn("video_link", inputs["optional"])
        payload = {}
        link = "https://youtu.be/example"
        profile.apply_payload(None, payload, {"video_link": link}, dry_run=True)
        self.assertEqual(payload["video_url"], link)
        with self.assertRaisesRegex(ValueError, "Connect a source VIDEO"):
            profile.apply_payload(None, payload, {"video_link": link}, dry_run=True)

    def test_nano_segment_lists_one_description_per_line(self):
        op = operation("prompt", "image_url", "marked_image_url", "objects", "resolution", "placement")
        by_description, by_mark = image_profiles_for(op, "nano-banana-3-segment")
        self.assertTrue(by_description.apply(op)["parameter_hints"]["objects"]["required"])
        self.assertTrue(by_mark.apply(op)["parameter_hints"]["marked_image_url"]["required"])
        self.assertEqual(by_description.prepare({"objects": " red bag\n\n blue vase "})["objects"], ["red bag", "blue vase"])

    def test_gpt_animation_has_fixed_format_and_only_gif_fields(self):
        op = operation("prompt", "output_format", "size", "resolution", "aspect_ratio", "frame_count", "frame_duration_ms",
                       output_format={"enum": ["png", "gif"]})
        profile, = image_profiles_for(op, "gpt-image-2-6/flare-text-to-image")
        self.assertIn("size", profile.apply(op)["parameter_hints"])
        self.assertNotIn("resolution", profile.apply(op)["parameter_hints"])
        payload = {"prompt": "A rotating moon", "output_format": "png"}
        profile.apply_payload(None, payload, {}, dry_run=True)
        self.assertEqual(payload["output_format"], "gif")
        self.assertFalse(image_profiles_for(op, "gpt-image-2-6/economy-image-to-image"))

    def test_kling_long_image_modes_omit_fields_for_other_skills(self):
        op = operation("skill", "prompt", "image_urls", "style_image", "subject_image", "length", "resolution")
        ecommerce, webpage = image_profiles_for(op, "kling-4-0/long-image")
        product = ecommerce.apply(op)["parameter_hints"]
        web = webpage.apply(op)["parameter_hints"]
        self.assertTrue(product["image_urls"]["required"])
        self.assertNotIn("style_image", product)
        self.assertNotIn("length", web)
        self.assertNotIn("image_urls", web)
        payload = {"prompt": "A product web page"}
        webpage.apply_payload(None, payload, {}, dry_run=True)
        self.assertEqual(payload["skill"], "webpage")
