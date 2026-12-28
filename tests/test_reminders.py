import asyncio
import unittest
from datetime import datetime, timedelta

from core import when
from core.memory.store import Store
from core.reminders import Reminders

# A Tuesday afternoon.
NOW = datetime(2026, 12, 22, 14, 0)


class WhenTests(unittest.TestCase):
    def check(self, text, expected, **options):
        due, _ = when.find(text, NOW, **options)
        self.assertEqual(due and due.strftime("%a %d %H:%M"), expected, text)

    def test_durations(self):
        for text, secs in {
            "ten minutes": 600, "10 minutes": 600, "an hour": 3600,
            "half an hour": 1800, "an hour and a half": 5400,
            "two and a half hours": 9000, "twenty-five minutes": 1500,
            "1 hour and 15 minutes": 4500, "a couple of minutes": 120,
            "three quarters of an hour": 2700, "90 seconds": 90,
            "a ten-minute timer": 600, "two hours thirty minutes": 9000,
        }.items():
            self.assertEqual(when.seconds(text), secs, text)
        self.assertIsNone(when.seconds("a while"))

    def test_times(self):
        for text, expected in {
            "in ten minutes": "Tue 22 14:10",
            "in two days": "Thu 24 14:00",
            "at five": "Tue 22 17:00",
            "at 5 pm": "Tue 22 17:00",
            "at 5 p.m.": "Tue 22 17:00",
            "at 17:30": "Tue 22 17:30",
            "at 9": "Tue 22 21:00",
            "at 9 am": "Wed 23 09:00",
            "at one": "Wed 23 13:00",
            "at half past six": "Tue 22 18:30",
            "at quarter to six": "Tue 22 17:45",
            "at ten past four": "Tue 22 16:10",
            "at six thirty": "Tue 22 18:30",
            "at noon": "Wed 23 12:00",
            "at midnight": "Wed 23 00:00",
            "tonight": "Tue 22 20:00",
            "tonight at ten": "Tue 22 22:00",
            "this evening": "Tue 22 19:00",
            "tomorrow": "Wed 23 09:00",
            "tomorrow at three": "Wed 23 15:00",
            "tomorrow at 8": "Wed 23 08:00",
            "tomorrow evening at 8": "Wed 23 20:00",
            "tomorrow morning at half past nine": "Wed 23 09:30",
            "at 7 o'clock tomorrow morning": "Wed 23 07:00",
            "on Friday": "Fri 25 09:00",
            "on Friday at noon": "Fri 25 12:00",
            "on Tuesday at 9 am": "Tue 29 09:00",
            "at eight in the morning": "Wed 23 08:00",
            "today at 9 am": None,
            "today": None,
            "soon": None,
            "at 25:00": None,
        }.items():
            self.check(text, expected)
        self.check("at seven", "Wed 23 07:00", morning=True)


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.r = Reminders(Store())

    def one(self):
        found = self.r.store.reminders()
        self.assertEqual(len(found), 1)
        return found[0], datetime.fromtimestamp(found[0].due_at)

    def test_sets_them(self):
        for text, kind, label, due in [
            ("Set a timer for ten minutes.", "timer", "", "14:10"),
            ("Hey Patch, set a 5 minute timer for the pasta", "timer", "pasta", "14:05"),
            ("Timer for half an hour please", "timer", "", "14:30"),
            ("Remind me in an hour to call my mum.", "reminder", "to call my mum", "15:00"),
            ("Can you remind me to take the bread out in 20 minutes?", "reminder", "to take the bread out", "14:20"),
            ("Remind me at five about the meeting", "reminder", "about the meeting", "17:00"),
            ("In ten minutes, remind me to stretch.", "reminder", "to stretch", "14:10"),
            ("Please remind me tomorrow at 9 that I have a dentist appointment", "reminder", "that I have a dentist appointment", "09:00"),
            ("Set a reminder for 6 pm to feed the cat", "reminder", "to feed the cat", "18:00"),
            ("Don't let me forget to lock the door at ten pm", "reminder", "to lock the door", "22:00"),
            ("Make sure I don't forget my keys in an hour", "reminder", "about my keys", "15:00"),
            ("Give me a nudge about the laundry in half an hour", "reminder", "about the laundry", "14:30"),
            ("Wake me up at seven.", "alarm", "", "07:00"),
            ("Set an alarm for 6:30 am", "alarm", "", "06:30"),
        ]:
            self.setUp()
            reply = self.r.handle(text, NOW)
            self.assertIn("Okay", reply or "", text)
            r, at = self.one()
            self.assertEqual((r.kind, r.text, f"{at:%H:%M}"), (kind, label, due), text)

    def test_leaves_conversation_alone(self):
        self.r.handle("Set a timer for ten minutes", NOW)
        for text in ["My flatmate set a timer for ten minutes and forgot it.",
                     "Remind me what we talked about yesterday.",
                     "That song reminds me of my grandmother.",
                     "She had to remind me to eat in the evening.",
                     "I waited for an hour.", "How long is a marathon?",
                     "What time is it?", "The alarm at work went off at five."]:
            self.assertIsNone(self.r.handle(text, NOW), text)
        self.one()

    def test_says_it_back_correctly(self):
        self.assertEqual(self.r.handle("remind me tomorrow at three to call my mum", NOW),
                         "Okay, I'll remind you tomorrow at 3 PM to call your mum.")

    def test_asks_when_and_takes_the_answer(self):
        for answer, due in [("at five", "17:00"), ("five", "17:00"),
                            ("ten minutes", "14:10"), ("tomorrow", "09:00")]:
            self.setUp()
            self.assertIn("When", self.r.handle("Remind me to water the plants", NOW))
            self.assertIn("to water the plants", self.r.handle(answer, NOW), answer)
            self.assertEqual(f"{self.one()[1]:%H:%M}", due)
        self.setUp()
        self.r.handle("Remind me to water the plants", NOW)
        self.assertIsNone(self.r.handle("What a nice day it is outside", NOW))
        self.assertIsNone(self.r.handle("five", NOW))  # the question is over

    def test_vague_requests_are_asked_back_not_promised(self):
        for text in ["Can you make sure I do not forget my keys later?",
                     "Could you give me a nudge about the laundry at some point?",
                     "Remind me about it sometime"]:
            self.assertIn("When should", self.r.handle(text, NOW) or "", text)
        self.r.handle("Can you make sure I do not forget my keys later?", NOW)
        self.assertEqual(self.r.handle("At six.", NOW),
                         "Okay, I'll remind you at 6 PM about your keys.")

    def test_list_and_cancel(self):
        self.assertEqual(self.r.handle("Do I have any reminders?", NOW), "Nothing is set right now.")
        self.r.handle("Remind me at five to call Lena", NOW)
        self.r.handle("Remind me at six to feed the cat", NOW)
        self.r.handle("Set a timer for ten minutes", NOW)
        later = NOW + timedelta(minutes=4)
        self.assertIn("6 minutes left", self.r.handle("How long is left on the timer?", later))
        self.assertIn("call Lena", self.r.handle("Cancel the reminder to call Lena", NOW))
        self.assertIn("timer", self.r.handle("Stop the timer", NOW))
        self.assertIn("feed the cat", self.one()[0].text)
        self.r.handle("Cancel all reminders", NOW)
        self.assertEqual(self.r.store.reminders(), [])

    def test_late_announcement_says_so(self):
        self.r.handle("remind me at 3 pm to call Lena", NOW)
        text = self.r.announcement(self.one()[0], NOW + timedelta(days=1))
        self.assertIn("late", text)
        self.assertIn("Tuesday at 3 PM", text)
        self.assertIn("remind you to call Lena", text)


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_waits_until_someone_can_hear_it(self):
        r = Reminders(Store())
        ready, said = False, []

        async def speak(text):
            said.append(text)
        import core.reminders as module
        module.RETRY_S, before = 0.02, module.RETRY_S
        job = asyncio.create_task(r.run(lambda: ready, speak))
        try:
            r._add("reminder", "to stretch", datetime.now().timestamp())
            await asyncio.sleep(0.1)
            self.assertEqual(said, [])
            ready = True
            await asyncio.sleep(0.1)
            self.assertEqual(said, ["Hey, you wanted me to remind you to stretch."])
            self.assertEqual(len(r.store.reminders()), 1)  # to be repeated
            r.acknowledge()
            self.assertEqual(r.store.reminders(), [])
        finally:
            module.RETRY_S = before
            job.cancel()


if __name__ == "__main__":
    unittest.main()
