import unittest
from unittest.mock import patch

from test_generated import load_plugin


class TestVideoProfiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin = load_plugin()
        cls.generated = cls.plugin.nodes.generated
        cls.catalog = cls.generated.load_catalog()

    def find(self, model, mode):
        for op in self.catalog["operations"]:
            if model not in self.generated._model_variants_for(op):
                continue
            for profile in self.generated.video_profiles_for(op, model):
                if profile.mode == mode:
                    return op, profile
        self.fail(f"Profile {model}/{mode} is missing.")

    def test_seedance_profiles_separate_frames_from_references(self):
        model = "bytedance/seedance-2-5-flash"
        op, profile = self.find(model, "Frames")
        current = profile.apply(op)
        inputs = self.generated._friendly_input_types(current, model=model)
        self.assertEqual(inputs["required"]["first_frame_url"][0], "IMAGE")
        self.assertEqual(inputs["optional"]["last_frame_url"][0], "IMAGE")
        self.assertNotIn("reference_image_urls", inputs["optional"])
        self.assertNotIn("aspect_ratio", inputs["optional"])
        payload = self.generated._build_payload(None, current, {
            "first_frame_url": object(), "last_frame_url": object(), "duration": "8",
        }, model=model, dry_run=True)
        self.assertEqual(payload["aspect_ratio"], "adaptive")
        self.assertEqual(payload["duration"], 8)
        self.assertNotIn("omni_reference_task_type", payload)

    def test_seedance_edit_uses_source_duration_and_native_video(self):
        model = "bytedance/seedance-2-5-flash"
        op, profile = self.find(model, "Edit")
        current = profile.apply(op)
        inputs = self.generated._friendly_input_types(current, model=model)
        self.assertEqual(inputs["required"]["reference_video_1"][0], "VIDEO")
        self.assertNotIn("duration", inputs["optional"])
        self.assertNotIn("omni_reference_task_type", inputs["optional"])
        payload = self.generated._build_payload(None, current, {"reference_video_1": object()}, model=model, dry_run=True)
        self.assertEqual(payload["omni_reference_task_type"], "edit")
        self.assertEqual(payload["duration"], -1)
        self.assertFalse(self.generated.preflight_model_inputs(current, model, {})["valid"])
        self.assertTrue(self.generated.preflight_model_inputs(current, model, {"reference_video_1": object()})["valid"])

    def test_kling_fixes_image_order_and_required_frame_slots(self):
        model = "kling-3.0-omni/image-to-video"
        op, profile = self.find(model, "FirstLastFrames")
        current = profile.apply(op)
        inputs = self.generated._friendly_input_types(current, model=model)
        self.assertEqual(inputs["required"]["first_frame"][0], "IMAGE")
        self.assertEqual(inputs["required"]["last_frame"][0], "IMAGE")
        self.assertNotIn("input_variant", inputs["required"])
        with patch.object(self.generated, "upload_image_batch", side_effect=lambda client, image, prefix: [image]):
            built = self.generated._build_payload(object(), current, {
                "first_frame": "https://example.test/open.png", "last_frame": "https://example.test/close.png",
                "prompt": "A crane move rises through the trees",
            }, model=model)
        self.assertEqual(built["image_urls"], ["https://example.test/open.png", "https://example.test/close.png"])
        self.assertEqual(built["aspect_ratio"], "auto")
        self.assertIs(built["customize_multi_shots"], False)
        self.assertFalse(self.generated.preflight_model_inputs(current, model, {
            "first_frame": object(), "prompt": "Opening shot.",
        })["valid"])

    def test_kling_storyboard_builds_native_timed_rows(self):
        model = "kling-3.0-omni/text-to-video"
        op, profile = self.find(model, "TextStoryboard")
        current = profile.apply(op)
        inputs = self.generated._friendly_input_types(current, model=model)
        self.assertIn("shot_1_prompt", inputs["required"])
        self.assertIn("shot_6_prompt", inputs["optional"])
        self.assertNotIn("multi_prompt", inputs["optional"])
        values = {"shot_1_prompt": "Wide shot", "shot_1_seconds": 4,
                  "shot_2_prompt": "Close up", "shot_2_seconds": 6}
        payload = self.generated._build_payload(None, current, values, model=model, dry_run=True)
        self.assertEqual(payload["multi_prompt"], [{"prompt": "Wide shot", "duration": 4},
                                                    {"prompt": "Close up", "duration": 6}])
        self.assertEqual(payload["duration"], 10)
        self.assertTrue(self.generated.preflight_model_inputs(current, model, values)["valid"])
        self.assertFalse(self.generated.preflight_model_inputs(current, model, {**values, "shot_2_seconds": 12})["valid"])
        self.assertFalse(self.generated.preflight_model_inputs(current, model, {"shot_2_prompt": "Opening"})["valid"])

    def test_veo_reference_profile_uses_market_model_and_fixed_timing(self):
        model = "veo3_fast"
        op, profile = self.find(model, "References")
        current = profile.apply(op)
        inputs = self.generated._friendly_input_types(current, model=model)
        self.assertEqual(inputs["required"]["image_urls"][0], "IMAGE")
        self.assertNotIn("duration", inputs["optional"])
        self.assertEqual(self.generated._market_envelope_model(current, model), "veo-3-1")
        payload = self.generated._build_payload(None, current, {
            "image_urls": object(), "prompt": "Animate these references", "duration": 4,
        }, model=model, dry_run=True)
        self.assertEqual(payload["generation_type"], "REFERENCE_2_VIDEO")
        self.assertEqual(payload["duration"], 8)
        self.assertEqual(payload["model"], "veo3_fast")
        self.assertFalse(any(p.mode == "References" for p in self.generated.video_profiles_for(op, "veo3")))

    def test_mode_registrations_leave_original_node_available(self):
        model = "wan/3-0-video"
        op, profile = self.find(model, "Frames")
        classes = self.plugin.NODE_CLASS_MAPPINGS
        original = classes[self.generated.node_id_for(op, model)]
        self.assertIn("reference_video_1", original.INPUT_TYPES()["optional"])
        focused = classes[profile.node_id]
        self.assertNotIn("reference_video_1", focused.INPUT_TYPES()["optional"])
        self.assertEqual(focused.RETURN_NAMES, original.RETURN_NAMES)


if __name__ == "__main__":
    unittest.main()
