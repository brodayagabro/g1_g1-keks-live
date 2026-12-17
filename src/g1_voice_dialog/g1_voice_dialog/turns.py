"""Conversation instructions and timing of GPT Live transcript turns."""

END_PHRASE = "заканчиваем диалог"
END_INTENT = (
    "При явном прощании, просьбе закончить беседу или вернуться в ожидание сразу "
    "делегируй end_dialog без аргументов. Если просят прекратить только сопровождение, "
    "делегируй stop_tracking и продолжай разговор. Оценка результата не завершает беседу. "
    "Если неясно, что остановить, уточни голосом, выключить ли только слежение или "
    "закончить весь разговор. Сохрани текущее состояние до ответа. Учти свой вопрос "
    "при выборе действия по ответу собеседника."
)


class TranscriptTurns:
    """Identify a turn for duplicate suppression, never infer an action from text."""
    def __init__(self):
        self.text = ""
        self.start_ms = self.end_ms = None
        self.last_delta_at = 0.0
        self.turn = 0

    def input_delta(self, event, now):
        start, end = event.get("start_ms"), event.get("end_ms")
        delta = event["delta"]
        if not delta:
            return
        if not isinstance(start, int) or not isinstance(end, int) or end < start:
            start = end = None
        gap = now - self.last_delta_at
        if start is not None and self.end_ms is not None:
            gap = (start - self.end_ms) / 1000
        next_sentence = (self.text.rstrip().endswith((".", "!", "?"))
                         and (gap > 0.45 or delta.lstrip()[:1].isupper()))
        if not self.text or gap > 1.6 or next_sentence:
            self.text = ""
            self.start_ms = start
            self.turn += 1
        self.text = (self.text + delta)[-1024:]
        self.end_ms = end
        self.last_delta_at = now
