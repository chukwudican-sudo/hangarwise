"""The clock must never skip a day, never do one twice, and always know where it was."""

import datetime as dt
import random

import pytest

from pipelines.clock import (
    Entry,
    Event,
    ModelStep,
    Next,
    Step,
    _quoted,
    next_model_step,
    next_plan_days,
    next_step,
)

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


# --- The model's own schedule -----------------------------------------------------------------


def done(last, *extra):
    """Days 0 to last processed, plus other entries."""
    return entries(*[(n, Event.PROCESSED) for n in range(last + 1)]) + entries(*extra)


def test_model_waits_until_a_day_is_finished():
    assert next_model_step([], START, 30) is None
    assert next_model_step(entries((0, Event.DELIVERED)), START, 30) is None


def test_first_model_is_trained_before_the_first_prediction():
    assert next_model_step(done(2), START, 30) == ModelStep(day(0), [day(0), day(1), day(2)])


def test_predictions_never_cross_a_training_day():
    """Day 7 is a training day. Days 0 to 6 must not get predictions from that newer model."""
    step = next_model_step(done(20, (0, Event.TRAINED)), START, 30)
    assert step == ModelStep(None, [day(n) for n in range(7)])
    scored = [(n, Event.SCORED) for n in range(7)]
    step = next_model_step(done(20, (0, Event.TRAINED), *scored), START, 30)
    assert step == ModelStep(day(7), [day(n) for n in range(7, 14)])


def test_catching_up_predicts_every_day_once_and_trains_every_week():
    logbook, trained, scored = done(29), [], []
    while (step := next_model_step(logbook, START, 30)) is not None:
        if step.train:
            trained.append(step.train)
            logbook.append(Entry(step.train, Event.TRAINED))
        scored += step.score
        logbook += [Entry(date, Event.SCORED) for date in step.score]
    assert trained == [day(n) for n in (0, 7, 14, 21, 28)]
    assert scored == [day(n) for n in range(30)]


def test_model_events_never_move_the_replay():
    plain = done(3, (4, Event.GATE_CLOSED))
    busy = plain + entries((0, Event.TRAINED), (0, Event.SCORED), (3, Event.SCORED))
    busy += entries((0, Event.PLANNED), (3, Event.PLANNED))
    assert next_step(busy, START, DAYS) == next_step(plain, START, DAYS)


# --- The plans' own schedule ------------------------------------------------------------------


def test_plans_follow_the_predictions_in_order_and_a_few_at_a_time():
    scored = [(n, Event.SCORED) for n in range(10)]
    assert next_plan_days([], START, 30) == []
    assert next_plan_days(done(9), START, 30) == []
    assert next_plan_days(done(9, *scored), START, 30) == [day(n) for n in range(7)]
    planned = [(n, Event.PLANNED) for n in range(7)]
    assert next_plan_days(done(9, *scored, *planned), START, 30) == [day(7), day(8), day(9)]


def test_plans_never_skip_an_evening():
    """Day 1 has no predictions yet. Day 2 must wait, because its plan may need the one before."""
    scored = [(0, Event.SCORED), (2, Event.SCORED)]
    assert next_plan_days(done(2, *scored), START, 30) == [day(0)]
    assert next_plan_days(done(2, *scored, (0, Event.PLANNED)), START, 30) == []


def test_catching_up_plans_every_evening_once():
    logbook, planned = done(29, *[(n, Event.SCORED) for n in range(30)]), []
    while todo := next_plan_days(logbook, START, 30):
        planned += todo
        logbook += [Entry(date, Event.PLANNED) for date in todo]
    assert planned == [day(n) for n in range(30)]
