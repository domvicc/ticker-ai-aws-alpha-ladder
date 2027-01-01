"""Alpaca paper trading, through the shared package. There is deliberately no live option here."""

import os
from datetime import time, timedelta

QUEUE_OPENS = time(19)   # New York time. From then on Alpaca queues orders for the next session's open and close.
CUTOFF = {"open": timedelta(minutes=2), "close": timedelta(minutes=10)}   # before the auction
TIME_IN_FORCE = {"open": "opg", "close": "cls"}


def connect(profile, region):
    """`profile` is None in AWS, where the role of the container signs in."""
    from ticker_ai_alpaca import connect as alpaca

    os.environ["AWS_REGION"] = region   # where the shared package looks for its keys
    if profile:
        os.environ["AWS_PROFILE"] = profile
    else:
        os.environ.pop("AWS_PROFILE", None)
    return alpaca("paper")


def holidays(broker, today):
    """Weekdays near today on which the market is closed, as ISO dates, from Alpaca's calendar."""
    from alpaca.trading.requests import GetCalendarRequest

    days = [today + timedelta(days=i) for i in range(-10, 11)]
    trading = {day.date for day in broker.client.get_calendar(GetCalendarRequest(start=days[0], end=days[-1]))}
    if not trading:
        raise RuntimeError("Alpaca returned an empty market calendar")
    return {day.isoformat() for day in days if day.weekday() < 5 and day not in trading}


def session_for(clock, at):
    """Date of the next "open" or "close" that Alpaca accepts an order for now, or None if it would refuse one."""
    now, auction = clock.timestamp, clock.next_open if at == "open" else clock.next_close
    if now.time() >= QUEUE_OPENS or (now.date() == auction.date() and now < auction - CUTOFF[at]):
        return auction.date().isoformat()
    return None
