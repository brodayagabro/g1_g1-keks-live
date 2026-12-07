import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_tools import LiveTools, WaveHand


class DialogEndTests(unittest.TestCase):
    def setUp(self):
        self.wave = Mock(spec=WaveHand)
        self.requests = LiveTools(self.wave)
        self.ws = Mock()
        self.stop = threading.Event()

    def transcript(self, text, start=1000, end=1600, now=1.6):
        self.requests.event({"type": "session.input_transcript.delta", "delta": text,
                             "start_ms": start, "end_ms": end}, now)

    def delegate(self, offset=1750, now=1.75, name="end_dialog", arguments=None,
                 request="request1", status="completed"):
        if arguments is None:
            arguments = '{"intent":"requested"}' if name == "wave_hand" else '{}'
        self.requests.event({"type": "session.delegation.created", "offset_ms": offset,
                             "delegation": {"id": request, "target": "responses"}}, now)
        response = {"id": "response_" + request}
        for event in [
                {"type": "response.created", "response": response},
                {"type": "response.output_item.done", "item": {
                    "type": "function_call", "name": name, "call_id": "call_" + request,
                    "arguments": arguments, "status": "completed"}},
                {"type": "response." + status, "response": response}]:
            self.requests.event({"type": "response.event", "delegation_id": request,
                                 "event": event}, now)

    def poll(self, now):
        self.requests.dispatch(self.ws, self.stop, now)

    def test_phrase_alone_closes_after_a_pause(self):
        self.transcript("Заканчиваем диалог.")
        self.poll(2.5)
        self.assertTrue(self.stop.is_set())
        self.ws.send.assert_not_called()

    def test_requests_to_end_the_conversation_use_natural_wording(self):
        for phrase in ("Закончи диалог.", "Кекс, заканчивай разговор, пожалуйста.",
                       "Можешь завершить нашу беседу?", "Не мог бы ты закончить этот диалог?",
                       "На сегодня всё.", "Вернись в режим ожидания."):
            with self.subTest(phrase=phrase):
                self.setUp()
                self.transcript(phrase)
                self.poll(2.5)
                self.assertTrue(self.stop.is_set())
                self.assertTrue(self.requests.ended_by_user)

    def test_previous_question_cannot_mask_next_direct_request(self):
        self.transcript("Что ты видишь?", start=1000, end=1600, now=1.6)
        self.transcript(" Закончи диалог.", start=1800, end=2400, now=2.4)
        self.poll(3.2)
        self.assertTrue(self.stop.is_set())

    def test_split_transcript_and_function_call_close(self):
        self.transcript("Заканчиваем", end=1200, now=1.2)
        self.transcript(" диалог.", start=1300)
        self.delegate()
        self.poll(1.9)
        self.assertFalse(self.stop.is_set())
        self.poll(2.3)
        self.assertTrue(self.stop.is_set())
        self.assertEqual(self.result()["status"], "closing")

    def test_request_can_arrive_before_transcript(self):
        self.delegate()
        self.transcript("Заканчиваем диалог!", now=2.2)
        self.poll(2.9)
        self.assertTrue(self.stop.is_set())

    def test_request_without_command_is_declined_once(self):
        self.transcript("Сколько времени?")
        self.delegate()
        self.delegate()
        self.poll(5)
        self.poll(6)
        self.assertFalse(self.stop.is_set())
        self.assertEqual(self.ws.send.call_count, 2)
        self.assertEqual(self.result()["status"], "command_not_confirmed")

    def result(self):
        events = [json.loads(c.args[0]) for c in self.ws.send.call_args_list]
        results = [e["item"] for e in events if e["type"] == "response.item.create"]
        return json.loads(results[-1]["output"])

    def test_quotation_negation_and_question_do_not_close(self):
        for text in ('Как сказать «заканчиваем диалог»?', 'Не заканчиваем диалог.',
                     'Заканчиваем диалог?', 'Можешь не заканчивать диалог?',
                     'Можешь закончить отчёт?', 'Как сказать «можешь завершить разговор»?'):
            with self.subTest(text=text):
                self.setUp()
                self.transcript(text)
                self.delegate()
                self.poll(5)
                self.assertFalse(self.stop.is_set())
                self.assertEqual(self.result()["status"], "command_not_confirmed")

    def test_continuation_changes_initial_command(self):
        self.transcript("Заканчиваем диалог")
        self.delegate()
        self.transcript(" или продолжаем?", start=1700, end=2000, now=2.0)
        self.poll(2.8)
        self.assertFalse(self.stop.is_set())

    def test_late_call_does_not_end_new_turn(self):
        self.transcript("Давай на этом остановимся.")
        self.delegate()
        self.transcript("Я передумал, продолжай.", start=9500, end=10200, now=10.2)
        self.poll(12)
        self.assertFalse(self.stop.is_set())

    def test_delegation_alone_does_not_close_or_wave(self):
        self.transcript("Ты кто?")
        self.requests.event({"type": "session.delegation.created", "offset_ms": 1750,
                             "delegation": {"id": "d", "target": "responses"}}, 1.75)
        self.poll(2.5)
        self.assertFalse(self.stop.is_set())
        self.wave.start.assert_not_called()

    def test_missing_transcript_timestamp_does_not_close_or_crash(self):
        self.transcript("Заканчиваем диалог")
        self.requests.event({"type": "session.input_transcript.delta", "delta": "или нет"}, 1.8)
        self.delegate()
        self.poll(2.8)
        self.assertFalse(self.stop.is_set())

    def test_split_command_with_missing_offsets_and_polite_prefix(self):
        self.requests.event({"type": "session.input_transcript.delta", "delta": "Всё, Кекс, "}, 1)
        self.requests.event({"type": "session.input_transcript.delta", "delta": "закан"}, 1.5)
        self.requests.event({"type": "session.input_transcript.delta", "delta": "чиваем диалог!"}, 2)
        self.poll(2.8)
        self.assertTrue(self.stop.is_set())

    def test_named_end_accepts_a_paraphrase_or_late_delegation_offset(self):
        self.transcript("На сегодня хватит.")
        self.delegate(offset=None)
        self.poll(3)
        self.assertTrue(self.stop.is_set())
        self.assertEqual(self.result()["status"], "closing")

    def test_semantic_end_after_another_question_before_transcript_arrives(self):
        self.transcript("А что ты видишь с передней камеры?")
        self.delegate(now=9, arguments=json.dumps({"user_request": "Ладно, давай закончим разговор"}))
        self.poll(9.1)
        self.assertTrue(self.stop.is_set())
        self.assertEqual(self.result()["status"], "closing")

    def test_semantic_end_accepts_a_new_transcript_turn_and_negative_wording(self):
        self.transcript("Что ты видишь?")
        self.delegate(now=8, arguments=json.dumps({"user_request": "Мне больше ничего не нужно, пока."}))
        self.transcript("Мне больше ничего не нужно, пока.", start=9500, end=10200, now=10.2)
        self.poll(10.3)
        self.assertTrue(self.stop.is_set())

    def test_semantic_end_honors_a_new_request_to_keep_talking(self):
        self.delegate(now=2, arguments=json.dumps({"user_request": "Ладно, давай закончим разговор"}))
        self.transcript("Подожди, продолжай.", start=4200, end=5400, now=5.4)
        self.poll(5.5)
        self.assertFalse(self.stop.is_set())
        self.assertEqual(self.result()["status"], "continue_conversation")

    def test_farewell_as_last_clause_without_delegation(self):
        self.transcript("Мне больше ничего не нужно, давай на этом попрощаемся.")
        self.poll(3)
        self.assertTrue(self.stop.is_set())

    def test_quoting_or_translating_farewell_does_not_close(self):
        for text in ("Вот фраза, до свидания.", "Переведи на японский, до встречи.",
                     "Не заканчивай разговор, давай на этом попрощаемся."):
            with self.subTest(text=text):
                self.setUp()
                self.transcript(text)
                self.poll(3)
                self.assertFalse(self.stop.is_set())

    def test_negative_request_and_image_cannot_trigger_semantic_end(self):
        self.delegate(arguments=json.dumps({"user_request": "Не завершай диалог."}))
        self.poll(3)
        self.assertFalse(self.stop.is_set())
        self.assertEqual(self.result()["status"], "continue_conversation")
        self.requests.photographed.add("photo")
        self.delegate(request="photo", arguments=json.dumps({"user_request": "Закончи разговор."}))
        self.poll(4)
        self.assertFalse(self.stop.is_set())
        self.assertEqual(self.result()["status"], "visual_question_only")

    def test_incidental_rejection_is_logged_but_not_announced_as_a_failed_request(self):
        self.wave.start.return_value = {"status": "rejected", "code": 7404}
        self.delegate(name="wave_hand", arguments='{"intent":"greeting"}')
        self.poll(2)
        self.assertEqual(self.result(), {"handled": True, "spoken_followup": False})

    def test_explicit_rejection_reaches_the_model(self):
        self.wave.start.return_value = {"status": "rejected", "code": 7404}
        self.delegate(name="wave_hand")
        self.poll(2)
        self.assertEqual(self.result(), {"status": "rejected", "code": 7404})

    def test_wave_is_async_and_a_duplicate_does_not_move_the_arm(self):
        self.transcript("Кто ты?")
        self.wave.start.return_value = None
        self.wave.poll.side_effect = [None, {"status": "accepted", "code": 0}]
        self.delegate(name="wave_hand")
        self.poll(1.8)
        self.poll(1.9)
        self.ws.send.assert_not_called()
        self.assertFalse(self.stop.is_set())
        self.poll(2.0)
        self.delegate(name="wave_hand")
        self.poll(2.1)
        self.assertEqual(self.result(), {"status": "accepted", "code": 0})
        events = [json.loads(c.args[0]) for c in self.ws.send.call_args_list]
        self.assertEqual([e["type"] for e in events], ["response.item.create", "response.create"])
        self.assertEqual(events[0]["item"]["call_id"], "call_request1")
        self.wave.start.assert_called_once()
        self.delegate(name="wave_hand", request="again", now=13.0)
        self.poll(13.1)
        self.wave.start.assert_called_once()
        self.assertEqual(self.result()["status"], "already_requested")
        self.transcript("Поздоровайся с Аней.", start=14000, end=14600, now=14.6)
        self.delegate(name="wave_hand", request="new", now=15.0)
        self.poll(15.1)
        self.assertEqual(self.wave.start.call_count, 2)

    def test_refused_or_unknown_calls_cannot_trigger_motion(self):
        self.delegate(name="wave_hand", arguments='{"id":26}', request="invalid")
        self.poll(2)
        self.assertEqual(self.result()["status"], "invalid_arguments")
        self.delegate(name="wave_above_head", request="unknown")
        self.poll(2)
        self.assertEqual(self.result()["status"], "unknown_function")
        self.delegate(name="wave_hand", request="incomplete", status="incomplete")
        self.poll(2)
        self.wave.start.assert_not_called()

    @patch("live_tools.SceneCapture")
    def test_one_image_per_visual_question_and_no_motion_from_image(self, camera):
        image = "data:image/jpeg;base64,dGVzdA=="
        camera.return_value.poll.side_effect = [
            None, {"status": "ok", "views": ["front", "down"], "size": [1280, 520], "image_url": image}]
        self.delegate(name="inspect_scene", arguments='{"view":"both"}')
        self.poll(1.8)
        self.poll(1.9)
        self.ws.send.assert_not_called()
        self.poll(2)
        events = [json.loads(c.args[0]) for c in self.ws.send.call_args_list]
        self.assertEqual([e["type"] for e in events], ["response.item.create", "response.create"])
        self.assertEqual(events[0]["item"]["call_id"], "call_request1")
        payload = events[0]["item"]["output"]
        self.assertEqual([part["type"] for part in payload], ["input_text", "input_image"])
        self.assertEqual(payload[1]["image_url"], image)
        self.assertNotIn("image_url", json.loads(payload[0]["text"]))
        self.delegate(name="inspect_scene", arguments='{"view":"both"}')
        self.poll(2.2)
        camera.assert_called_once_with("both")
        camera.return_value.close.assert_called_once()
        action = {"name": "wave_hand", "arguments": '{"intent":"requested"}', "call_id": "extra"}
        self.assertEqual(self.requests._result(action, "request1", 2, 2), {"status": "visual_question_only"})
        self.wave.start.assert_not_called()

    @patch("live_tools.SceneCapture")
    def test_invalid_camera_is_rejected_without_capture(self, camera):
        self.delegate(name="inspect_scene", arguments='{"view":"/dev/video0"}')
        self.poll(2)
        self.assertEqual(self.result()["status"], "invalid_arguments")
        camera.assert_not_called()

    @patch("live_tools.SceneCapture")
    def test_close_releases_pending_capture(self, camera):
        self.delegate(name="inspect_scene", arguments='{"view":"down"}')
        self.poll(2)
        self.requests.close()
        camera.return_value.close.assert_called_once()
