"""Use the PCM sent to the G1 speaker as the reference for SpeexDSP."""
import ctypes as C
from threading import Lock


class EchoCanceller:
    def __init__(self):
        self.lib = C.CDLL("libspeexdsp.so.1")
        self.lib.speex_echo_state_init.argtypes = [C.c_int, C.c_int]
        self.lib.speex_echo_state_init.restype = C.c_void_p
        self.lib.speex_echo_ctl.argtypes = [C.c_void_p, C.c_int, C.c_void_p]
        self.lib.speex_echo_state_destroy.argtypes = [C.c_void_p]
        self.lib.speex_echo_state_destroy.restype = None
        self.lib.speex_echo_cancellation.argtypes = [C.c_void_p] * 4
        self.lib.speex_echo_cancellation.restype = None
        self.state = self.lib.speex_echo_state_init(320, 6400)
        if not self.state:
            raise RuntimeError("Не удалось открыть эхоподавление")
        rate = C.c_int(16000)
        self.lib.speex_echo_ctl(self.state, 24, C.byref(rate))
        self.playback = bytearray()
        self.lock = Lock()
        self.output = C.create_string_buffer(640)

    def rendered(self, pcm):
        with self.lock:
            self.playback.extend(pcm)

    def clean(self, mic):
        if len(mic) != 640:
            raise ValueError("Ожидалось 20 мс PCM16")
        with self.lock:
            reference = bytes(self.playback[:640]).ljust(640, b"\x00")
            del self.playback[:640]
        self.lib.speex_echo_cancellation(self.state, mic, reference, self.output)
        return self.output.raw

    def close(self):
        self.lib.speex_echo_state_destroy(self.state)
