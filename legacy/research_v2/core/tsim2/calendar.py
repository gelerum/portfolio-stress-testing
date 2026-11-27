"""Trading calendars: when model prices are re-evaluated."""

from datetime import date


class WeekdayCalendar:
    """MVP convention: Mon–Fri are sessions. Kept for backward compatibility."""
    name = "weekday"

    def is_session(self, day: date) -> bool:
        return day.weekday() < 5

    def describe(self):
        return {"name": self.name}


class SessionCalendar:
    """Sessions observed in data (MOEX trades on weekends since 2025).

    A day is a session if at least `min_share` of the given instruments have a
    close on it. Beyond the last observed day, falls back to `future` calendar.
    """
    name = "sessions"

    def __init__(self, view, series_ids, min_share=0.5, future=None, source="point_in_time"):
        """source: "point_in_time" if `view` is the model's view; "realized" if built from the
        evaluation view (leaks the realized session schedule — not prices — and is recorded as such)."""
        self.source = source
        counts = {}
        last = date.min
        for sid in series_ids:
            for day in view.history(sid):
                counts[day] = counts.get(day, 0) + 1
                last = max(last, day)
        need = min_share * len(series_ids)
        self.sessions = {d for d, c in counts.items() if c >= need}
        self.last_observed = last
        self.future = future or WeekdayCalendar()

    def is_session(self, day: date) -> bool:
        if day > self.last_observed:
            return self.future.is_session(day)
        return day in self.sessions

    def describe(self):
        return {"name": self.name, "source": self.source,
                "known_leak": "realized session schedule" if self.source == "realized" else None,
                "sessions_observed": len(self.sessions),
                "last_observed": self.last_observed.isoformat(), "future": self.future.describe()}
