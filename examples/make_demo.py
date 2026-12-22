"""Build a three-slide local fixture for testing the speaker and screen."""
import sys
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

PAGES = [
    ("Голос Кекса", "Как робот ведёт презентацию",
     "Здравствуйте! Я Кекс, робот-помощник МФТИ.\nСейчас я покажу, как устроена моя презентация."),
    ("Сначала слайд", "Затем рассказ",
     "Я жду, пока на экране появится новый слайд.\nЗатем читаю заметки докладчика по одному абзацу."),
    ("До встречи!", "Кекс возвращается к диалогу",
     "Спасибо за внимание! Через несколько секунд снова можно будет позвать меня по имени."),
]


def build(path):
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    for index, (headline, subtitle, notes) in enumerate(PAGES, 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor.from_string("102D32")
        for y, size, color, text in [
            (0.65, 17, "8BF6CD", f"МФТИ    /    UNITREE G1                                        0{index}   /   03"),
            (2.5, 65, "FFFFFF", headline),
            (4.1, 31, "BCE6DF", subtitle),
        ]:
            box = slide.shapes.add_textbox(Inches(0.9), Inches(y), Inches(11.9), Inches(1.35))
            line = box.text_frame.paragraphs[0]
            line.text = text
            line.font.name = "Liberation Sans"
            line.font.size = Pt(size)
            line.font.bold = size == 65
            line.font.color.rgb = RGBColor.from_string(color)
        slide.notes_slide.notes_text_frame.text = notes
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        deck.save(stream)
    print(path)


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else "local/demo.pptx"))
