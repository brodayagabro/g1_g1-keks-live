"""Real headless PPTX rendering, when the optional converter is installed."""
import shutil

import pytest

from g1_voice_dialog.slides import render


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
