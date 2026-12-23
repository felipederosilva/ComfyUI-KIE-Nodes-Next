import pytest

from test_generated import load_plugin


@pytest.fixture(params=["elevenlabs/text-to-speech-v4", "elevenlabs/text-to-speech-v4-turbo"])
def speech(request):
    plugin = load_plugin()
    generated = plugin.nodes.generated
    model = request.param
    operation = next(op for op in generated.load_catalog()["operations"] if model in op.get("models", []))
    profiles = {profile.mode: profile for profile in generated.speech_profiles_for(operation, model)}
    assert set(profiles) == {"SingleVoice", "Dialogue"}
    return plugin, generated, model, operation, profiles


def test_single_voice_has_audio_and_serializes_documented_effects(speech):
    plugin, generated, model, base, profiles = speech
    profile = profiles["SingleVoice"]
    operation = profile.apply(base)
    node = plugin.NODE_CLASS_MAPPINGS[profile.node_id]
    widgets = node.INPUT_TYPES()
    assert node.CATEGORY == "KIE Next/Audio/ElevenLabs/Speech"
    assert node.RETURN_TYPES[0] == "AUDIO"
    assert "Liam" in widgets["required"]["voice"][0]
    assert widgets["optional"]["language_code"][1]["default"] == "Auto (detect)"
    assert "dialogue" not in widgets["required"] | widgets["optional"]
    assert "old_radio" in widgets["optional"]["filter_preset_id"][0]
    assert widgets["optional"]["pan"][1]["min"] == -1

    values = {"text": "[whispers] Olá.", "voice": "Liam", "language_code": "Auto (detect)",
              "filter_preset_id": "Off", "distance": 0, "send_level": 1, "pan": 0}
    defaults = generated._build_payload(None, operation, values, model=model, dry_run=True)
    assert defaults == {"text": "[whispers] Olá.", "voice": "Liam"}

    values.update(voice_id="TX3LPaxmHKxFdv7VOQHJ", language_code="Portuguese (pt)",
                  filter_preset_id="old_radio", environment_id="small_room", send_level=0.3, pan=-0.2)
    payload = generated._build_payload(None, operation, values, model=model, dry_run=True)
    assert payload == {"text": "[whispers] Olá.", "voice": "TX3LPaxmHKxFdv7VOQHJ", "language_code": "pt",
                       "audio_effects": {"filter_preset_id": "old_radio", "environment_id": "small_room",
                                         "send_level": 0.3, "pan": -0.2}}
    report = generated.preflight_model_inputs(operation, model, values)
    assert report["valid"], report["errors"]


def test_dialogue_builds_ordered_turns_and_accepts_linked_text(speech):
    plugin, generated, model, base, profiles = speech
    profile = profiles["Dialogue"]
    operation = profile.apply(base)
    node = plugin.NODE_CLASS_MAPPINGS[profile.node_id]
    widgets = node.INPUT_TYPES()
    assert node.RETURN_TYPES[0] == "AUDIO"
    assert node.CATEGORY == "KIE Next/Audio/ElevenLabs/Dialogue"
    assert set(widgets["required"]) == {"turn_1_text", "turn_1_voice"}
    assert widgets["optional"]["turn_6_text"][1]["advanced"] is True
    assert "dialogue" not in widgets["optional"]
    values = {"turn_1_text": "Hello.", "turn_1_voice": "Liam", "turn_2_text": "  ",
              "turn_2_voice": "Jessica", "turn_3_text": "[laughs] Hello!", "turn_3_voice": "Jessica"}
    payload = generated._build_payload(None, operation, values, model=model, dry_run=True)
    assert payload == {"dialogue": [{"text": "Hello.", "voice": "Liam"},
                                    {"text": "[laughs] Hello!", "voice": "Jessica"}]}
    report = generated.preflight_model_inputs(operation, model, values)
    assert report["valid"], report["errors"]

    linked_report = generated.preflight_model_inputs(
        operation, model, {"turn_1_voice": "Liam"}, deferred_fields={"turn_1_text"}
    )
    assert linked_report["valid"], linked_report["errors"]
    with pytest.raises(ValueError, match="first dialogue turn"):
        generated._build_payload(None, operation, {"turn_1_voice": "Liam"}, model=model, dry_run=True)
    values.update(turn_1_text="a" * 9999, turn_2_text="aa")
    with pytest.raises(ValueError, match="10,000 characters"):
        generated._build_payload(None, operation, values, model=model, dry_run=True)


def test_reverb_level_requires_an_environment(speech):
    _, generated, model, base, profiles = speech
    operation = profiles["SingleVoice"].apply(base)
    values = {"text": "Hello.", "voice": "Liam", "send_level": 0.3}
    with pytest.raises(ValueError, match="Choose a room"):
        generated._build_payload(None, operation, values, model=model, dry_run=True)
