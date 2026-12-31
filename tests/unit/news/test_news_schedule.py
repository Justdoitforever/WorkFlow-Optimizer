"""When the check runs: daily or weekly, at once after downtime, and sooner after a failure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from erw.services import news, news_schedule

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def iso(dt):
    return dt.isoformat()


def ran(ago: timedelta, ok: bool = True, failed=()):
    return {"finished": iso(NOW - ago), "ok": ok, "failed": list(failed)}


def test_a_check_is_due_when_none_has_ever_succeeded():
    assert news.plan(news.DAILY, {}, "", NOW) == "all"


def test_daily_and_weekly():
    hour = timedelta(hours=1)
    assert news.plan(news.DAILY, ran(2 * hour), iso(NOW - 2 * hour), NOW) == ""
    assert news.plan(news.DAILY, ran(23 * hour), iso(NOW - 23 * hour), NOW) == "all"
    assert news.plan(news.WEEKLY, ran(23 * hour), iso(NOW - 23 * hour), NOW) == ""
    assert news.plan(news.WEEKLY, ran(6 * 24 * hour), iso(NOW - 6 * 24 * hour), NOW) == ""
    assert news.plan(news.WEEKLY, ran(7 * 24 * hour), iso(NOW - 7 * 24 * hour), NOW) == "all"
    assert news.plan("nonsense", ran(23 * hour), iso(NOW - 23 * hour), NOW) == "all"  # read as daily


def test_the_app_starting_after_days_off_checks_at_once():
    nine_days = timedelta(days=9)
    assert news.plan(news.DAILY, ran(nine_days), iso(NOW - nine_days), NOW) == "all"
    assert news.plan(news.WEEKLY, ran(nine_days), iso(NOW - nine_days), NOW) == "all"


def test_a_failed_run_is_retried_after_a_short_wait_not_a_day():
    last_ok = iso(NOW - timedelta(days=2))
    assert news.plan(news.DAILY, ran(timedelta(minutes=5), ok=False), last_ok, NOW) == ""
    assert news.plan(news.DAILY, ran(timedelta(minutes=16), ok=False), last_ok, NOW) == "all"
    # never succeeded and just failed (offline at start-up): the same short wait
    assert news.plan(news.DAILY, ran(timedelta(minutes=5), ok=False), "", NOW) == ""
    assert news.plan(news.DAILY, ran(timedelta(minutes=16), ok=False), "", NOW) == "all"


def test_companies_that_failed_are_retried_alone_after_an_hour():
    recent = iso(NOW - timedelta(hours=2))
    assert news.plan(news.DAILY, ran(timedelta(minutes=30), failed=["XYZ"]), recent, NOW) == ""
    assert news.plan(news.DAILY, ran(timedelta(hours=2), failed=["XYZ"]), recent, NOW) == "failed"
    assert news.plan(news.DAILY, ran(timedelta(hours=2)), recent, NOW) == ""


def test_a_running_check_is_left_alone_until_it_has_shown_no_life_for_ten_minutes():
    alive = {"pid": 1, "started": iso(NOW - timedelta(minutes=20)), "beat": iso(NOW - timedelta(minutes=1))}
    dead = {"pid": 1, "started": iso(NOW - timedelta(minutes=40)), "beat": iso(NOW - timedelta(minutes=11))}
    assert news.plan(news.DAILY, {}, "", NOW, alive) == ""
    assert news.plan(news.DAILY, {}, "", NOW, dead) == "all"


def test_since_for():
    assert news.since_for(None, NOW) == "2026-09-06"  # the first look: a quarter back
    assert news.since_for(NOW - timedelta(days=9), NOW) == "2026-11-30"  # one day before the last good check
    assert (
        news.since_for((NOW - timedelta(days=9)).replace(tzinfo=None), NOW) == "2026-11-30"
    )  # as SQLite returns it


def test_the_schedule_runs_on_its_own_only_in_the_real_app():
    assert news_schedule.enabled(8050, {})
    assert not news_schedule.enabled(8061, {})  # a throwaway test server
    assert news_schedule.enabled(8061, {"ERW_HOME": "C:/somewhere"})  # the live server's apps
    assert news_schedule.enabled(8061, {"ERW_NEWS_SCHEDULE": "1"})
    assert not news_schedule.enabled(8050, {"ERW_NEWS_SCHEDULE": "0"})


def test_tick_runs_what_is_due_and_nothing_otherwise(session_factory):
    calls = []
    clock = [NOW]

    def run(factory, *, only, trigger):
        calls.append((only, trigger))
        news.set_state(factory, "last_run", {"finished": iso(clock[0]), "ok": True, "failed": []})
        news.set_state(factory, "last_ok", iso(clock[0]))
        return {"ok": True}

    sched = news_schedule.Scheduler(lambda: session_factory, run=run, clock=lambda: clock[0])
    assert sched.tick() == {"ok": True} and calls == [("all", "schedule")]  # never run: due at once
    clock[0] = NOW + timedelta(hours=3)
    assert sched.tick() is None and len(calls) == 1
    clock[0] = NOW + timedelta(hours=21)
    assert sched.tick() is not None and len(calls) == 2
    news.set_frequency(session_factory, news.WEEKLY)
    clock[0] = NOW + timedelta(hours=21 + 48)
    assert sched.tick() is None and len(calls) == 2
    clock[0] = NOW + timedelta(days=9)  # the laptop was off
    assert sched.tick() is not None and calls[-1] == ("all", "schedule")


def test_a_tick_that_breaks_is_kept_as_the_error_and_the_loop_survives(session_factory):
    def run(factory, *, only, trigger):
        raise RuntimeError("database is locked")

    sched = news_schedule.Scheduler(lambda: session_factory, run=run, clock=lambda: NOW)
    sched._safe_tick()
    assert "database is locked" in sched.error


def test_frequency_is_stored(session_factory):
    assert news.frequency(session_factory) == news.DAILY
    assert news.set_frequency(session_factory, news.WEEKLY) == news.WEEKLY
    assert news.frequency(session_factory) == news.WEEKLY
    assert news.set_frequency(session_factory, "hourly") == news.DAILY
