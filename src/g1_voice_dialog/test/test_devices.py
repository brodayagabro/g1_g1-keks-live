"""Device and transport boundary checks. No access to real microphones or credentials."""
from unittest.mock import Mock, patch

import pytest

from g1_voice_dialog import microphone, transport, wake


def test_jieli_survives_alsa_renumbering(tmp_path):
    for number, name, usb_id in [(0, "Device", "32e6:9221"), (3, "Device_1", "4c4a:4155")]:
        card = tmp_path / f"card{number}"
        card.mkdir()
        (card / "usbid").write_text(usb_id + "\n")
        (card / "id").write_text(name + "\n")
    assert microphone.jieli_card(tmp_path) == "Device_1"
    (tmp_path / "card3").rename(tmp_path / "card5")
    assert microphone.jieli_card(tmp_path) == "Device_1"
    (tmp_path / "card5" / "id").unlink()
    assert microphone.jieli_card(tmp_path) is None


def test_filter_belongs_only_to_the_jieli_input(monkeypatch):
    monkeypatch.delenv("G1_MIC", raising=False)
    monkeypatch.setattr(microphone, "jieli_card", Mock(side_effect=[None, "Device", "Device_1", "Device"]))
    with patch.object(microphone.subprocess, "run") as mixer:
        mic = microphone.Microphone()
        assert mic._capture_command() is None
        for card in ("Device", "Device_1"):
            command = mic._capture_command()
            assert command[0] == "ffmpeg"
            assert f"plughw:CARD={card},DEV=0" in command
            assert card in mixer.call_args.args[0]
            assert b"Auto Gain Control' off" in mixer.call_args.kwargs["input"]
            assert "highpass=f=80,lowpass=f=6800,alimiter=level_in=10:" in command[command.index("-af")+1]
        monkeypatch.setenv("G1_MIC", "UC02")
        other = microphone.Microphone()._capture_command()
        assert other[:4] == ["arecord", "-q", "-D", "plughw:CARD=UC02,DEV=0"]
        assert mixer.call_count == 2


def test_wake_requires_a_confident_isolated_word():
    rec = Mock()
    rec.AcceptWaveform.return_value = True
    rec.Result.side_effect = ['{"text":"кекс","result":[{"conf":0.59}]}',
                              '{"text":"кекс и","result":[{"conf":1},{"conf":1}]}',
                              '{"text":"кекс","result":[{"conf":0.85}]}']
    assert [wake.matches_phrase(rec, b"", "кекс") for _ in range(3)] == [False, False, True]


def test_transport_closes_rejected_session_and_uses_private_profile(monkeypatch, tmp_path):
    profile = tmp_path / "profile"
    profile.write_text("G1_PROXY_ADDR=localhost:1\nG1_PROXY_USER=u\n"
                       "G1_PROXY_PASSWORD=p #=w\nOPENAI_API_KEY=test\n")
    monkeypatch.setenv("G1_DIALOG_ENV", str(profile))
    settings = transport.load_settings()
    ws = Mock()
    ws.recv.return_value = '{"type":"session.started","session":{"model":"wrong"}}'
    with patch.object(transport.websocket, "create_connection", return_value=ws) as connect:
        with pytest.raises(RuntimeError):
            transport.open_live(settings, [])
    assert connect.call_args.kwargs["http_proxy_auth"] == ("u", "p #=w")
    ws.close.assert_called_once()
