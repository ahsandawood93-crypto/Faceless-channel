"""The free engines: manual claude.ai script, Kokoro voice, still pictures. No network, no cost."""

import json
import sys

import numpy as np
import pytest
import yaml
from PIL import Image

import run
from pipeline import assemble, script_writer as sw, stills, voiceover
from pipeline.config import ConfigError, check_channel, engine
from pipeline.util import StageError, duration
from tests.conftest import ROOT, make_tone
from tests.test_script_writer import good_result


@pytest.fixture
def free(channel):
    channel["engines"] = {"script": "manual", "voice": "kokoro", "video": "images"}
    return channel


# ---- config ---------------------------------------------------------------------------------

def test_shipped_channel_yaml_is_free():
    with open(ROOT / "channel.yaml", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    assert data["engines"] == {"script": "manual", "voice": "kokoro", "video": "images"}


def test_engine_defaults_to_paid_without_engines_block():
    assert [engine({}, j) for j in ("script", "voice", "video")] == ["claude", "elevenlabs", "veo"]


def test_unknown_engine_is_a_problem(free):
    free["engines"]["voice"] = "robot"
    assert any("engines.voice must be one of" in p for p in check_channel(free))


# ---- script: paste into claude.ai -------------------------------------------------------

def test_first_run_writes_the_prompt_and_explains(free, drafted, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    drafted.set_status("new")
    with pytest.raises(StageError, match="claude.ai") as err:
        sw.run_stage(drafted, free)
    prompt = (drafted.dir / sw.PROMPT_FILE).read_text(encoding="utf-8")
    assert "Letter A is for Apple" in prompt and '"veo_prompt"' in prompt
    assert "ONE JSON object" in prompt and "write_episode tool" not in prompt
    assert sw.REPLY_FILE in str(err.value)


def test_pasted_reply_with_fences_is_accepted(free, drafted):
    drafted.set_status("new")
    reply = "Here is the episode:\n```json\n" + json.dumps(good_result(free)) + "\n```\nEnjoy!"
    (drafted.dir / sw.REPLY_FILE).write_text(reply, encoding="utf-8")
    sw.run_stage(drafted, free)
    assert drafted.status == "drafted" and len(drafted.data["scenes"]) == 23
    assert (drafted.dir / "episode.md").exists()


def test_reply_with_problems_stops_with_a_fix_prompt_unless_accepted(free, drafted):
    drafted.set_status("new")
    bad = good_result(free)
    bad["seo"]["title"] = "x" * 80
    (drafted.dir / sw.REPLY_FILE).write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(StageError, match="--accept"):
        sw.run_stage(drafted, free)
    assert "seo.title" in (drafted.dir / sw.FIX_FILE).read_text(encoding="utf-8")
    assert drafted.status == "new"

    sw.run_stage(drafted, free, accept=True)
    assert drafted.status == "drafted"
    assert any("seo.title" in n["message"] for n in drafted.data["review_notes"])


@pytest.mark.parametrize("text, message", [
    ("Sorry, I can't.", "No JSON"),
    ("{not json}", "not valid JSON"),
    ('{"title": "x"}', "missing"),
])
def test_parse_reply_errors(text, message):
    with pytest.raises(StageError, match=message):
        sw.parse_reply(text)


def test_force_keeps_the_old_reply(free, drafted):
    (drafted.dir / sw.REPLY_FILE).write_text(json.dumps(good_result(free)), encoding="utf-8")
    with pytest.raises(StageError, match="prompt is ready"):
        sw.run_stage(drafted, free, force=True)
    assert (drafted.dir / "script_reply.old.json").exists()


# ---- voice: Kokoro --------------------------------------------------------------------------

class FakeKPipeline:
    """Yields (graphemes, phonemes, audio) like kokoro.KPipeline: 1 s of tone per sentence."""

    def __init__(self):
        self.calls = []

    def __call__(self, text, voice=None, speed=1):
        self.calls.append((text, voice, speed))
        t = np.arange(24000) / 24000
        for sentence in [s for s in text.split(".") if s.strip()]:
            yield sentence, "phonemes", (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def test_kokoro_voice_needs_no_keys(free, drafted, monkeypatch):
    for key in ("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID"):
        monkeypatch.delenv(key)
    fake = FakeKPipeline()
    voice = voiceover.KokoroVoice("af_heart", 0.9, pipeline=fake)
    voiceover.run_stage(drafted, free, client=voice)
    assert drafted.status == "voiced"
    assert fake.calls[0][1:] == ("af_heart", 0.9)
    scene2 = drafted.data["scenes"][1]  # "This is the letter A. A is for apple!" -> 2 sentences
    assert scene2["audio_seconds"] == pytest.approx(2.0, abs=0.15)
    assert (drafted.dir / "full_narration.mp3").exists()


def test_kokoro_settings_come_from_channel_yaml(free):
    voice = voiceover.make_kokoro(free)
    assert (voice.voice, voice.speed) == (free["kokoro"]["voice"], free["kokoro"]["speed"])


def test_missing_kokoro_explains_how_to_install(free, drafted, monkeypatch):
    monkeypatch.setitem(sys.modules, "kokoro", None)  # makes `import kokoro` fail
    with pytest.raises(ConfigError, match="requirements-free.txt"):
        voiceover.run_stage(drafted, free)


# ---- video: still pictures -------------------------------------------------------------------

@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(stills, "W", 320)  # small frames keep the tests fast
    monkeypatch.setattr(stills, "H", 180)


@pytest.fixture
def voiced(drafted, monkeypatch):
    for scene, seconds in zip(drafted.data["scenes"], (2.0, 5.5)):
        scene["audio_file"] = f"audio/scene_{scene['n']:02d}.mp3"
        make_tone(drafted.path(scene["audio_file"]), seconds)
        scene["audio_seconds"] = seconds
    drafted.set_status("voiced")
    return drafted


def test_pictures_become_clips_as_long_as_the_narration(free, voiced, small, tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT")
    stills.run_stage(voiced, free, backgrounds_dir=tmp_path / "none")
    assert voiced.status == "clips_ready"
    s1, s2 = voiced.data["scenes"]
    assert duration(voiced.dir / s1["clip_file"]) == pytest.approx(4.0, abs=0.1)        # clip_seconds wins
    assert duration(voiced.dir / s2["clip_file"]) == pytest.approx(5.8, abs=0.1)        # voice 5.5 + pad
    assert (voiced.dir / "images" / "auto_scene_01.png").exists()
    assert "scene_02.png" in (voiced.dir / "image_prompts.md").read_text(encoding="utf-8")


def test_your_own_image_replaces_the_built_one(free, voiced, small, tmp_path, capsys):
    stills.run_stage(voiced, free, backgrounds_dir=tmp_path / "none")
    capsys.readouterr()
    stills.run_stage(voiced, free, backgrounds_dir=tmp_path / "none")
    assert "2 clip(s) already up to date" in capsys.readouterr().out

    Image.new("RGB", (640, 360), "red").save(voiced.path("images", "scene_02.png"))
    stills.run_stage(voiced, free, backgrounds_dir=tmp_path / "none")
    out = capsys.readouterr().out
    assert "Scene 02: your image" in out and "1 clip(s) already up to date" in out
    assert voiced.data["scenes"][1]["clip_from"] == "images/scene_02.png"


def test_compose_puts_characters_on_a_background(free, tmp_path):
    bgs = tmp_path / "bgs"
    bgs.mkdir()
    Image.new("RGB", (100, 100), (0, 200, 0)).save(bgs / "grass.png")
    out = tmp_path / "pic.png"
    scene = {"n": 1, "characters": ["minsa"]}
    assert stills.compose(scene, free, out, size=(320, 180), backgrounds_dir=bgs) == []
    img = Image.open(out).convert("RGB")
    assert img.size == (320, 180)
    assert img.getpixel((5, 5)) == (0, 200, 0)                  # background
    assert img.getpixel((150, 110))[:2] == (255, 255)           # yellow test "Minsa" in the middle


def test_missing_character_image_is_a_review_note(free, voiced, small, tmp_path):
    free["characters"]["mana"]["reference_image"] = str(tmp_path / "gone.png")
    stills.run_stage(voiced, free, backgrounds_dir=tmp_path / "none")
    assert any("Character image missing" in n["message"] for n in voiced.data["review_notes"])


# ---- whole free pipeline ----------------------------------------------------------------------

def test_free_pipeline_end_to_end(free, small, tmp_path, monkeypatch, episodes_dir):
    """topic -> paste reply -> Kokoro -> pictures -> assembly -> (mocked) upload + Telegram."""
    for key in ("ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.delenv(key)
    free["channel"]["target_minutes"] = 0.25  # 2 scenes x 8 s
    monkeypatch.setattr(run, "load_channel", lambda: free)
    monkeypatch.setattr(voiceover, "make_kokoro", lambda ch: voiceover.KokoroVoice(pipeline=FakeKPipeline()))
    monkeypatch.setattr(stills, "BACKGROUNDS", tmp_path / "none")
    monkeypatch.setattr(assemble, "ASSETS", tmp_path / "assets")
    monkeypatch.setattr(assemble, "W", 320)
    monkeypatch.setattr(assemble, "H", 180)
    sent = []
    monkeypatch.setattr(run.upload, "upload_private", lambda ep: sent.append("upload"))
    monkeypatch.setattr(run.approve, "send_for_approval", lambda ep: sent.append("telegram"))
    monkeypatch.setattr(run.approve.Telegram, "from_env", classmethod(lambda cls: (_ for _ in ()).throw(OSError)))

    assert run.main(["all", "Letter A is for Apple"]) == 1           # stops: paste the prompt
    ep_dir = episodes_dir / "letter-a-is-for-apple"
    assert (ep_dir / sw.PROMPT_FILE).exists()
    (ep_dir / sw.REPLY_FILE).write_text(json.dumps(good_result(free, scenes=2)), encoding="utf-8")

    assert run.main(["all", "letter-a-is-for-apple"]) == 0
    data = json.loads((ep_dir / "episode.json").read_text(encoding="utf-8"))
    assert data["status"] == "rendered" and sent == ["upload", "telegram"]
    assert data["final"]["placeholder"] is False
    assert (ep_dir / "final" / "episode.mp4").exists()
