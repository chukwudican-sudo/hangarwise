"""The clock must never skip a day, never do one twice, and always know where it was."""

import datetime as dt
import random

import pytest

from pipelines.clock import Entry, Event, Next, Step, _quoted, next_step

START = dt.date(2026, 1, 1)
DAYS = 10


def day(number):
    return START + dt.timedelta(days=number)


def entries(*items):
    return [Entry(day(number), event) for number, event in items]


def test_an_empty_logbook_starts_with_the_first_day():
    assert next_step([], START, DAYS) == Next(Step.DELIVER, day(0))


@pytest.mark.parametrize(
    ("newest", "step"),
    [
        (Event.DELIVERED, Step.PROCESS),
        (Event.FAILED, Step.PROCESS),
        (Event.CORRECTED, Step.PROCESS),
        (Event.GATE_CLOSED, Step.WAIT),
    ],
)
def test_the_newest_event_of_the_first_open_day_decides(newest, step):
    logbook = entries((0, Event.DELIVERED), (0, Event.PROCESSED), (1, Event.DELIVERED))
    assert next_step([*logbook, Entry(day(1), newest)], START, DAYS) == Next(step, day(1))


def test_a_gap_is_filled_before_going_on():
    """Day 3 was somehow done before day 2. Day 2 still has to happen."""
    logbook = entries((0, Event.PROCESSED), (1, Event.PROCESSED), (3, Event.PROCESSED))
    assert next_step(logbook, START, DAYS) == Next(Step.DELIVER, day(2))


def test_a_processed_day_stays_processed():
    logbook = entries((0, Event.PROCESSED), (0, Event.FAILED))
    assert next_step(logbook, START, DAYS).date == day(1)


def test_all_days_done_means_finished():
    logbook = entries(*[(n, Event.PROCESSED) for n in range(DAYS)])
    assert next_step(logbook, START, DAYS) == Next(Step.FINISHED, None)


class Crash(Exception):
    pass


@pytest.mark.parametrize("seed", range(20))
def test_interruptions_anywhere_never_skip_or_repeat_a_finished_day(seed):
    """Play the whole period with a crash before or after any write, again and again."""
    rng = random.Random(seed)
    logbook: list[Entry] = []
    finished: list[dt.date] = []
    bad_day, corrected = day(4), False

    def write(date, event):
        if rng.random() < 0.2:
            raise Crash
        logbook.append(Entry(date, event))
        if event is Event.PROCESSED:
            finished.append(date)
        if rng.random() < 0.2:
            raise Crash

    for _ in range(500):
        # Every turn starts from nothing but the logbook, like a freshly wiped Airflow.
        todo = next_step(logbook, START, DAYS)
        try:
            match todo.step:
                case Step.FINISHED:
                    break
                case Step.DELIVER:
                    write(todo.date, Event.DELIVERED)
                case Step.PROCESS:
                    closed = todo.date == bad_day and not corrected
                    write(todo.date, Event.GATE_CLOSED if closed else Event.PROCESSED)
                case Step.WAIT:
                    assert todo.date == bad_day
                    corrected = True
                    write(todo.date, Event.CORRECTED)
        except Crash:
            continue
    assert finished == [day(n) for n in range(DAYS)]


def test_error_messages_are_safe_to_store():
    assert _quoted(None) == "NULL"
    assert _quoted("it's 70% \\ of 'YVR'") == "'it\\'s 70% \\\\ of \\'YVR\\''"
