"""Real headless PPTX rendering, when the optional converter is installed."""
import hashlib
import json
import shutil

import pytest

from g1_voice_dialog.slides import _narration, render


def test_invalid_deck(tmp_path):
    with pytest.raises(ValueError):
        render(tmp_path / "missing.pptx")


@pytest.mark.skipif(not all(map(shutil.which, ("libreoffice", "pdftoppm"))),
                    reason="optional presentation tools")
def test_render_notes_and_text_fallback(tmp_path):
    pptx = pytest.importorskip("pptx")
    deck = pptx.Presentation()
    for title, notes in [("Один", "Первый абзац.\nВторой абзац."), ("Два", "")]:
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = title
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
    path = tmp_path / "Тест показа.pptx"
    deck.save(path)
    slides, frames = render(path)
    assert len(slides) == len(frames) == 2
    assert slides[0]["notes"].splitlines() == ["Первый абзац.", "Второй абзац."]
    assert slides[1]["text"] == "Два" and not slides[1]["notes"]
    assert frames[0] != frames[1] and all(image.startswith(b"\x89PNG") for image in frames)


def test_script_requires_matching_deck(tmp_path):
    deck = tmp_path / "talk.pptx"
    deck.write_bytes(b'v1')
    assert _narration(deck, 1) is None
    data = {"sha256": hashlib.sha256(deck.read_bytes()).hexdigest(),
            "slides": [{"title": "Вступление", "paragraphs": ["Первая фраза.", "Вторая\nфраза."]}]}
    script = deck.with_suffix(".keks.json")
    script.write_text(json.dumps(data))
    assert _narration(deck, 1) == [{"title": "Вступление", "notes": "Первая фраза.\nВторая фраза."}]
    with pytest.raises(ValueError, match="каждого"):
        _narration(deck, 2)
    deck.write_bytes(b'v2')
    with pytest.raises(ValueError, match="другой версии"):
        _narration(deck, 1)


@pytest.mark.parametrize("paragraphs", [[], "не список", [""], ["Первый абзац.", 7]])
def test_incomplete_script_never_falls_back_to_old_notes(tmp_path, paragraphs):
    deck = tmp_path / "talk.pptx"
    deck.write_bytes(b'v1')
    data = {"sha256": hashlib.sha256(deck.read_bytes()).hexdigest(),
            "slides": [{"title": "Слайд", "paragraphs": paragraphs}]}
    deck.with_suffix(".keks.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="слайд 1"):
        _narration(deck, 1)
