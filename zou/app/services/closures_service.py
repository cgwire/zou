import datetime

from zou.app.models.closure import Closure
from zou.app.utils import cache, fields


@cache.memoize_function(120)
def get_closures():
    """
    Return all the closures, sorted by start date.
    """
    closures = Closure.query.order_by(
        Closure.date, Closure.end_date, Closure.id
    ).all()
    return fields.serialize_models(closures)


def get_closed_dates():
    """
    Return the days of the closures, as a frozenset of datetime.date. A
    day covered by two closures counts once. The count of days never goes
    past the end date: the day after December 31, 9999 does not exist in
    Python.
    """
    closed_dates = set()
    for closure in get_closures():
        day = datetime.date.fromisoformat(closure["date"])
        end_day = datetime.date.fromisoformat(closure["end_date"])
        closed_dates.update(
            day + datetime.timedelta(days=offset)
            for offset in range((end_day - day).days + 1)
        )
    return frozenset(closed_dates)


def clear_closure_cache():
    """
    Drop the memoized list of the closures.
    """
    cache.cache.delete_memoized(get_closures)
