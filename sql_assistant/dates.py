"""Relative business dates used by prompts and the evaluation anchor."""
from datetime import date, timedelta


def previous_month(as_of):
    """Return the previous calendar month as a half-open [start, end) range."""
    first_this_month = as_of.replace(day=1)
    last_day_prev = first_this_month - timedelta(days=1)
    return last_day_prev.replace(day=1), first_this_month


def previous_week(as_of):
    """Return the previous calendar week, Monday inclusive and next Monday exclusive."""
    this_monday = as_of - timedelta(days=as_of.weekday())
    return this_monday - timedelta(days=7), this_monday


def month_end(month_start):
    """Return the first day of the month after month_start."""
    if month_start.month == 12:
        return date(month_start.year + 1, 1, 1)
    return date(month_start.year, month_start.month + 1, 1)
