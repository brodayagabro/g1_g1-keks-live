"""Render one trusted deck once. The audience sees only the current frame."""
# Adapted from neurohumanoid_ROS, soarm101-ros2. See docs/LICENSE-soarm.txt.

import hashlib
import json
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

PAGE = """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Кекс · Презентация</title>
<style>
body{margin:0;background:#111}img{display:block;width:100vw;height:100dvh;object-fit:contain}
button{position:fixed;right:1em;bottom:1em;background:white;border:1px solid;padding:.65em;font:16px sans-serif}
:fullscreen button,:fullscreen img{cursor:none} :fullscreen button{display:none}
button{opacity:0;transition:opacity .2s}button:hover,button:focus,body.active button{opacity:1}
</style>
<img id="slide" alt=""><button>На весь экран</button>
<script>
const slide=document.querySelector('img'), button=document.querySelector('button');
let timer;
function showControls(){
  document.body.classList.add('active');
  clearTimeout(timer);
  timer=setTimeout(()=>document.body.classList.remove('active'),2500);
}
document.onpointermove=showControls;
showControls();
button.onclick=()=>document.documentElement.requestFullscreen().catch(()=>button.textContent='Нажмите F11');
let seen='';
async function poll(){
  try {
    const r=await fetch('/state?seen='+(document.hidden?'':seen),{signal:AbortSignal.timeout(3000)});
    const rev=await r.text();
    if(r.ok && seen!==rev){
      const next=new Image();
      next.src='/slide/'+rev;
      await next.decode();
      slide.src=next.src;
      await slide.decode();
      seen=rev;
    }
  } catch {seen=''}
  setTimeout(poll,300);
}
poll();
</script></html>"""


def _narration(path, count):
    """Use only the script paired with these exact slides. Never mix in old notes."""
    script = path.with_suffix('.keks.json')
    if not script.exists():
        return None
    data = json.loads(script.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or data.get('sha256') != hashlib.sha256(path.read_bytes()).hexdigest():
        raise ValueError(f'{script.name} относится к другой версии PPTX. Проверьте слайды и текст доклада.')
    entries = data.get('slides')
    if not isinstance(entries, list) or len(entries) != count:
        raise ValueError(f'{script.name} должен содержать текст для каждого из {count} слайдов.')
    result = []
    for number, entry in enumerate(entries, 1):
        title = entry.get('title') if isinstance(entry, dict) else None
        parts = entry.get('paragraphs') if isinstance(entry, dict) else None
        if not (isinstance(title, str) and title.strip() and isinstance(parts, list) and parts
                and all(isinstance(p, str) and p.strip() for p in parts)):
            raise ValueError(f'{script.name}, слайд {number}. Укажите заголовок и непустые абзацы.')
        result.append(dict(title=title.strip(), notes='\n'.join(' '.join(p.split()) for p in parts)))
    return result


def render(path):
    if not path.is_file() or path.suffix.lower() != '.pptx':
        raise ValueError('Укажите существующий файл .pptx через параметр deck')
    for program in ('libreoffice', 'pdftoppm'):
        if not shutil.which(program):
            raise RuntimeError(f'Не найден {program}. Проверьте зависимости показа слайдов.')
    from pptx import Presentation
    from pptx.enum.shapes import PP_PLACEHOLDER

    deck = Presentation(str(path))
    narration = _narration(path, len(deck.slides))
    if narration is not None:
        print(f'Текст доклада для Кекса загружен из {path.with_suffix(".keks.json").name}', flush=True)
    slides = []
    for index, slide in enumerate(deck.slides):
        lines = [
            sh.text.strip()
            for sh in slide.shapes
            if sh.has_text_frame
            and sh.text.strip()
            and not (sh.is_placeholder and sh.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER)
        ]
        if narration is not None:
            slides.append(dict(text='\n'.join(lines), **narration[index]))
            continue
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        script = notes.text.strip() if notes else ''
        if not (script or lines):
            raise ValueError(f'Слайд {len(slides) + 1} без текста. Добавьте заметки докладчика.')
        slides.append(dict(title=lines[0] if lines else '', text='\n'.join(lines), notes=script))
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        subprocess.run(
            [
                'nice',
                '-n',
                '12',
                'libreoffice',
                '-env:UserInstallation=' + (base / 'profile').as_uri(),
                '--headless',
                '--convert-to',
                'pdf',
                '--outdir',
                tmp,
                str(path),
            ],
            check=True,
            timeout=60,
        )
        subprocess.run(
            [
                'nice',
                '-n',
                '12',
                'pdftoppm',
                '-scale-to',
                '1920',
                '-png',
                str(base / (path.stem + '.pdf')),
                str(base / 'page'),
            ],
            check=True,
            timeout=60,
        )
        pages = sorted(base.glob('page-*.png'), key=lambda p: int(p.stem.split('-')[-1]))
        frames = [p.read_bytes() for p in pages]
    if not slides or len(frames) != len(slides):
        raise ValueError('Число страниц не совпало. Проверьте скрытые слайды.')
    return slides, frames


class Screen(ThreadingHTTPServer):
    frame = ('', b'')
    seen = ('', 0.0)

    def __init__(self, address):
        super().__init__(address, Viewer)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def visible(self):
        revision, last = self.seen
        return revision == self.frame[0] and time.monotonic() - last < 4


class Viewer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        revision, frame = self.server.frame
        if self.path == '/':
            mime, data = 'text/html; charset=utf-8', PAGE.encode()
        elif self.path.startswith('/state?seen='):
            if self.path == '/state?seen=' + revision:
                self.server.seen = (revision, time.monotonic())
            mime, data = 'text/plain', revision.encode()
        elif self.path == '/slide/' + revision:
            mime, data = 'image/png', frame
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        self.wfile.write(data)
