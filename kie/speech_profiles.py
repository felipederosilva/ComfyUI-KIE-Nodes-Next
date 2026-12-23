"""Dedicated input controls for ElevenLabs' speech and dialogue modes on KIE."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any


_TTS_NAMES = {
    "elevenlabs/text-to-speech-v4": "ElevenLabs v4",
    "elevenlabs/text-to-speech-v4-turbo": "ElevenLabs v4 Turbo",
}
_SETTINGS = ("stability", "similarity_boost", "language_code", "audio_effects")
_TURNS = 6
_AUTO = "Auto (detect)"
_OFF = "Off"
_VOICE_PATTERN = re.compile(r"`[A-Za-z0-9]{20}` ([A-Za-z]+)(?=;|\. You can)")
_EFFECT_LABELS = {
    "filter_preset_id": "Voice filter", "background_noise_id": "Background noise",
    "environment_id": "Room or outdoor space", "distance": "Microphone distance",
    "send_level": "Reverb level", "pan": "Stereo pan",
}


@dataclass(frozen=True)
class SpeechProfile:
    model: str
    mode: str
    title: str
    description: str
    category: str
    effects: dict[str, dict] = field(default_factory=dict)
    voices: tuple[str, ...] = ()
    language_choices: dict[str, str] = field(default_factory=dict)
    character_limit: int = 10_000

    @property
    def node_id(self) -> str:
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", self.model).strip("_")
        return f"KIE_Next_Speech_{slug}_{self.mode}"

    @property
    def required(self) -> tuple[str, ...]:
        return ("dialogue",) if self.mode == "Dialogue" else ("text", "voice")

    def apply(self, op: dict[str, Any]) -> dict[str, Any]:
        source = op.get("parameter_hints") or {}
        hints = {
            name: {**source[name], "required": name in self.required}
            for name in (*self.required, *_SETTINGS) if name in source
        }
        if not set(self.required).issubset(hints):
            raise ValueError(f"{self.title} requires its documented KIE schema. Refresh the model catalog.")
        language = source.get("language_code") or {}
        language_names = dict(re.findall(r"\b([a-z]{2,3}) = ([^;\n]+)", language.get("description", "")))
        language_choices = {
            f"{language_names[code]} ({code})" if code in language_names else code: code
            for code in language.get("enum", [])
        }
        properties = (source.get("dialogue") or {}).get("items", {}).get("properties", {})
        text_schema = properties.get("text") if self.mode == "Dialogue" else source.get("text")
        profile = replace(
            self,
            effects=(source.get("audio_effects") or {}).get("properties") or {},
            voices=tuple(_VOICE_PATTERN.findall((source.get("voice") or {}).get("description", ""))),
            language_choices=language_choices,
            character_limit=(text_schema or {}).get("maxLength") or self.character_limit,
        )
        return {**op, "parameter_hints": hints, "example_body": {}, "input_schema": {}, "input_profile": profile}

    def present_inputs(self, inputs: dict[str, Any]) -> dict[str, Any]:
        required, optional = inputs["required"], inputs["optional"]
        text_options = {
            "default": "", "multiline": True, "dynamicPrompts": False,
            "tooltip": f"Use inline delivery tags such as [whispers]. The total limit is {self.character_limit:,} characters.",
        }
        if self.mode == "Dialogue":
            required.pop("dialogue", None)
            turns = {}
            for index in range(1, _TURNS + 1):
                group = required if index == 1 else turns
                group[f"turn_{index}_text"] = ("STRING", {
                    **text_options, "advanced": index > 2, "display_name": f"Turn {index} text",
                })
                group[f"turn_{index}_voice"] = ("STRING", {
                    "default": "Liam" if index % 2 else "Jessica",
                    "display_name": f"Turn {index} voice", "advanced": index > 2,
                    "tooltip": "KIE-supported voice name or voice ID. Leave the text blank to skip this turn.",
                })
            inputs["optional"] = optional = {**turns, **optional}
        else:
            required["text"] = ("STRING", {**text_options, "display_name": "Speech text"})
            if self.voices:
                default_voice = "Liam" if "Liam" in self.voices else self.voices[0]
                required["voice"] = (list(self.voices), {"display_name": "Voice", "default": default_voice})
                optional["voice_id"] = ("STRING", {
                    "default": "", "display_name": "Custom voice ID", "advanced": True,
                    "tooltip": "Optional KIE-compatible voice ID. When set, it replaces the selected voice.",
                })
            else:
                required["voice"] = ("STRING", {"default": "Liam", "tooltip": "KIE-supported voice name or voice ID."})

        if self.language_choices:
            optional["language_code"] = ([_AUTO, *self.language_choices], {
                "default": _AUTO, "display_name": "Language", "tooltip": "Auto lets ElevenLabs detect the spoken language.",
            })
        optional.pop("audio_effects", None)
        for name, hint in self.effects.items():
            label = _EFFECT_LABELS.get(name, name)
            tooltip = str(hint.get("description") or "")
            if hint.get("enum"):
                optional[name] = ([_OFF, *hint["enum"]], {
                    "default": _OFF, "advanced": True, "display_name": label, "tooltip": tooltip,
                })
            elif hint.get("type") == "number" and "minimum" in hint and "maximum" in hint:
                optional[name] = ("FLOAT", {
                    "default": hint.get("default", 0), "min": hint["minimum"], "max": hint["maximum"],
                    "step": 0.01, "advanced": True, "display_name": label, "tooltip": tooltip,
                })
        return inputs

    def prepare(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        return kwargs

    def provider_fields_for_links(self, deferred: set[str]) -> set[str]:
        fields: set[str] = set()
        if self.mode == "Dialogue" and any(name.startswith("turn_") for name in deferred):
            fields.add("dialogue")
        if "voice_id" in deferred:
            fields.add("voice")
        if self.effects.keys() & deferred:
            fields.add("audio_effects")
        return fields

    def apply_payload(self, client, payload: dict[str, Any], kwargs: dict[str, Any], *, dry_run: bool) -> None:
        unexpected = set(payload) - set(self.required) - set(_SETTINGS)
        if unexpected:
            raise ValueError(f"{self.title} does not accept {', '.join(sorted(unexpected))}.")
        language = payload.get("language_code")
        if language in (None, "", _AUTO):
            payload.pop("language_code", None)
        elif language in self.language_choices:
            payload["language_code"] = self.language_choices[language]

        deferred = set(kwargs.get("_deferred_input_fields") or ()) if dry_run else set()
        if self.mode == "Dialogue":
            payload.pop("dialogue", None)
            turns = []
            for index in range(1, _TURNS + 1):
                text_key, voice_key = f"turn_{index}_text", f"turn_{index}_voice"
                if {text_key, voice_key} & deferred:
                    continue
                text = kwargs.get(text_key) or ""
                voice = str(kwargs.get(voice_key) or "").strip()
                if not isinstance(text, str):
                    raise ValueError(f"Turn {index} text must be a string.")
                if index == 1 and not text.strip():
                    raise ValueError("Enter text for the first dialogue turn.")
                if text.strip():
                    if not voice:
                        raise ValueError(f"Choose a voice for dialogue turn {index}.")
                    turns.append({"text": text, "voice": voice})
            if sum(len(turn["text"]) for turn in turns) > self.character_limit:
                raise ValueError(f"The combined dialogue is limited to {self.character_limit:,} characters.")
            if turns:
                payload["dialogue"] = turns
        else:
            voice_id = str(kwargs.get("voice_id") or "").strip()
            if voice_id:
                payload["voice"] = voice_id

        effects = {}
        for name, hint in self.effects.items():
            value = kwargs.get(name)
            if value in (None, "", _OFF) or value == hint.get("default"):
                continue
            effects[name] = value
        if "send_level" in effects and not effects.get("environment_id") and "environment_id" not in deferred:
            raise ValueError("Choose a room or outdoor space to use the reverb level control.")
        payload.pop("audio_effects", None)
        if effects:
            payload["audio_effects"] = effects


def speech_profiles_for(op: dict[str, Any], model: str) -> list[SpeechProfile]:
    name = _TTS_NAMES.get(model)
    if not name or op.get("endpoint") != "/api/v1/jobs/createTask" or model in (op.get("model_aliases") or {}):
        return []
    profiles = [
        SpeechProfile(model, "SingleVoice", f"{name} · Single Voice",
                      "Read a script with one ElevenLabs voice and optional acoustic effects.", "Speech"),
        SpeechProfile(model, "Dialogue", f"{name} · Dialogue",
                      "Speak up to six ordered turns with individual voices. Open advanced inputs for turns 3–6 and effects.",
                      "Dialogue"),
    ]
    hints = op.get("parameter_hints") or {}
    return [profile for profile in profiles if set(profile.required).issubset(hints)]
