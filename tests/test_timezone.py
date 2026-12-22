"""Run a site in a different timezone from the test runner."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

from test_storage import server


class Timezone(unittest.TestCase):
    def test_dst(self):
        with tempfile.TemporaryDirectory() as d, server(
            Path(d), NOTEBOOK_TIMEZONE="America/New_York", NOTEBOOK_ALLDAY_TIME="07:45"
        ) as (me, _):
            def todo(**opts):
                status, item, _ = me.call("POST", "/api/todos", {"text": "sample", **opts})
                self.assertEqual(status, 200)
                return item

            a = todo(due_date="2026-03-08", due_time="03:15", alert_minutes=30)
            self.assertEqual(a["remind_at"], "2026-03-08T01:45:00-05:00")
            self.assertEqual(a["due_at"], "2026-03-08T03:15:00-04:00")
            b = todo(due_date="2026-03-08", due_time="02:30")
            self.assertEqual(b["due_at"], "2026-03-08T03:30:00-04:00")
            c = todo(due_date="2026-03-08", alert_minutes=1440)
            self.assertEqual(c["remind_at"], "2026-03-07T07:45:00-05:00")
            f = todo(due_date="2026-11-01", due_time="01:30", rrule="FREQ=DAILY;UNTIL=20261102")
            self.assertEqual(f["due_at"], "2026-11-01T01:30:00-04:00")
            self.assertEqual(todo(due="2026-11-01T02:00:00Z")["due_date"], "2026-10-31")
            q = "/api/todos/due?from=2026-11-01T05:15:00Z&to=2026-11-01T06:10:00Z"
            status, result, _ = me.call("GET", q)
            self.assertEqual(status, 200)
            self.assertEqual([e["todo_id"] for e in result["items"]], [f["id"]])
            self.assertEqual(result["timezone"], "America/New_York")
            _, share, _ = me.call("POST", "/api/shares", {"doc_ids": ["todos"]})
            self.assertIn("America/New_York", share["text"])
            guide = me.call("GET", "/agent.md")[1].decode()
            self.assertIn("07:45", guide)
            self.assertIn("America/New_York", guide)
            _, ci, _ = me.call("POST", "/api/todos/calendar")
            content = me.call("GET", ci["url"][len(me.base):])[1]
            text = content.decode().replace("\r\n ", "")
            for line in ("TZID:America/New_York", "TZOFFSETTO:-0400", "TZOFFSETTO:-0500", "BEGIN:DAYLIGHT",
                         "20260308T020000", "20261101T020000", "UNTIL=20261103T045959Z"):
                self.assertIn(line, text)
            if importlib.util.find_spec("icalendar"):
                from icalendar import Calendar
                events = Calendar.from_ical(content).walk("VEVENT")
                self.assertEqual(len(events), 5)
                self.assertFalse(any(x.errors for x in events))

    def test_fractional_offset(self):
        with tempfile.TemporaryDirectory() as d, server(Path(d), NOTEBOOK_TIMEZONE="Asia/Kathmandu") as (me, _):
            item = me.call("POST", "/api/todos", {"text": "sample", "due": "2026-01-01T19:00:00Z"})[1]
            self.assertEqual(item["due_at"], "2026-01-02T00:45:00+05:45")


if __name__ == "__main__":
    unittest.main()
