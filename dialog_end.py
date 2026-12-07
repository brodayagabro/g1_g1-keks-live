"""Recognize a standalone stop command in GPT Live's incremental input transcript."""
import re

END_PHRASE = "заканчиваем диалог"
END_INTENT = (
    "Распознавай по смыслу просьбу закончить текущий разговор с роботом, включая "
    "перефразирование, вежливый вопрос-просьбу, просьбу вернуться в ожидание или явное "
    "прощание. Примеры: «закончи диалог», «можешь завершить нашу беседу?», «на сегодня "
    "всё», «ладно, давай закончим разговор», «возвращайся в режим ожидания». "
    "Формулировку выбирает человек. Как только понятна просьба попрощаться, действие — "
    "немедленный вызов end_dialog. Одно словесное прощание оставляет микрофон открытым. "
    "Просьбу продолжить беседу, цитирование и обсуждение функции обрабатывай как обычную речь."
)
PREFIX = r"(?:(?:ну|все|кекс|давай(?:те)?|ладно|спасибо|пожалуйста) )*"
SUFFIX = r"(?: (?:кекс|пожалуйста|спасибо|на этом))*"
OBJECT = r"(?:(?:этот|эту|наш|нашу|текущий|текущую) )?(?:диалог|разговор|беседу|общение|сеанс)"
COMMAND = re.compile(PREFIX + r"(?:(?:заканчиваем|закончим|закончи(?:те)?|заканчивай(?:те)?|"
                     r"завершаем|заверши(?:те)?|завершай(?:те)?|завершим|прекрати(?:те)?) "
                     + OBJECT + r"|на этом (?:закончим|остановимся)|на сегодня (?:все|хватит)|"
                     r"(?:перейди|вернись|возвращайся) в (?:режим ожидания|ожидание))" + SUFFIX)
POLITE_REQUEST = re.compile(PREFIX + r"(?:(?:ты |вы )?(?:можешь|можете)|можно|"
                            r"(?:ты |вы )?(?:не )?мог(?:ли)? бы(?: ты| вы)?) "
                            r"(?:пожалуйста )?(?:закончить|завершить|прекратить) " + OBJECT + SUFFIX)
FAREWELL = re.compile(r"(?:^|[,;.!]\s*)(?:(?:ну|ладно|давай(?:те)?|тогда|на этом)\s+)*"
                      r"(?:попрощаемся|закруглимся|до свидания|до встречи)\s*[.!]*$", re.I)

# Only an explicit request to keep talking can override a semantic end_dialog.
# A negation such as "мне больше ничего не нужно" is a perfectly valid goodbye.
KEEP_TALKING = re.compile(
    r"\b(?:не\s+(?:надо\s+|нужно\s+|стоит\s+|будем\s+)?(?:заканчива|закончи|заверша|заверши|"
    r"прекраща|отключа)\w*|(?:передумал[аи]?|погоди|подожди)[,\s]+(?:давай\s+)?продолж\w*|"
    r"продолжа(?:й|йте|ем)\s+(?:наш\s+)?(?:разговор|диалог)|или\s+продолж\w*)\b", re.I)


class DialogEndCommand:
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

    def matches(self, now):
        if not self.text or not 0.65 <= now - self.last_delta_at <= 15:
            return False
        if FAREWELL.search(self.text.strip()) and not self.mentions_command() and not KEEP_TALKING.search(self.text):
            return True
        if self.contradicts_end():
            return False
        words = self.words()
        return COMMAND.fullmatch(words) is not None or POLITE_REQUEST.fullmatch(words) is not None

    def words(self):
        return " ".join(re.findall(r"\w+", self.text.casefold().replace("ё", "е")))

    def contradicts_end(self):
        if any(mark in self.text for mark in '"«»“”'):
            return True
        if POLITE_REQUEST.fullmatch(self.words()):
            return False
        return ("?" in self.text
                or re.search(r"\b(?:не|нет|или|фраз[ауые]|цитат\w*|скажи|повтори|произнеси)\b",
                             self.text, re.IGNORECASE) is not None)

    def mentions_command(self):
        return (any(mark in self.text for mark in '"«»“”')
                or re.search(r"\b(?:фраз\w*|цитат\w*|скажи|повтори|произнеси|переведи|"
                             r"сказать|повторить|перевести|произнести)\b", self.text, re.I) is not None)
