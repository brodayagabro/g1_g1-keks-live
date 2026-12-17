"""G1 output. Only this module imports the Unitree SDK."""
import audioop
import queue
import sys
import time
import uuid
import wave
from pathlib import Path

HERE = Path(__file__).parent / "sounds"
RATE = 16000
PCM_PER_SEC = RATE * 2
APP = "g1_voice_dialog"


def open_speaker():
    from unitree_sdk2py.core.channel import ChannelFactoryInitialize
    from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

    ChannelFactoryInitialize(0, "eth0")
    audio = AudioClient()
    audio.SetTimeout(5)
    audio.Init()
    set_code = audio.SetVolume(100)
    code, volume = audio.GetVolume()
    if code != 0:
        raise RuntimeError(f"Аудиосервис G1 недоступен через eth0, код {code}")
    if isinstance(volume, dict):
        volume = volume.get("volume")
    if volume == 100:
        print("[READY] Громкость динамиков G1 — 100%.")
    else:
        print(f"[WARN] Громкость G1 после SetVolume(100): {volume}, код {set_code}.",
              file=sys.stderr)
    return audio


def play_block(audio, stream_id, pcm):
    code, _ = audio.PlayStream(APP, stream_id, pcm)
    if code != 0:
        raise RuntimeError(f"Динамик G1 вернул код {code}")
    time.sleep(len(pcm) / PCM_PER_SEC)


def play_ack(audio, pcm):
    stream_id = uuid.uuid4().hex
    try:
        for offset in range(0, len(pcm), 6400):
            play_block(audio, stream_id, pcm[offset:offset + 6400])
        time.sleep(0.15)
    finally:
        audio.PlayStop(APP)


def load_prompt_audio(name):
    with wave.open(str(HERE / name), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f"{name} должен быть моно PCM16, 16 кГц")
        return wav.readframes(wav.getnframes())


def play_live(audio, echo, output, stop, speech, errors):
    quiet = PCM_PER_SEC
    play_until = 0.0
    stream_id = uuid.uuid4().hex
    try:
        while not stop.is_set():
            try:
                pcm = output.get(timeout=0.1)
            except queue.Empty:
                continue
            if audioop.rms(pcm, 2) >= 55:
                if quiet >= PCM_PER_SEC:
                    stream_id = uuid.uuid4().hex
                    print("[SPEAKER] Ответ GPT Live.")
                quiet = 0
            else:
                quiet += len(pcm)
            if quiet > PCM_PER_SEC // 2:
                continue
            if stop.wait(max(0, play_until - time.monotonic())):
                break
            echo.rendered(pcm)
            play_until = time.monotonic() + len(pcm) / PCM_PER_SEC
            code, _ = audio.PlayStream(APP, stream_id, pcm)
            if code != 0:
                raise RuntimeError(f"Динамик G1 вернул код {code}")
            if quiet == 0:
                speech.set()
    except Exception as exc:
        errors.append(exc)
        stop.set()
