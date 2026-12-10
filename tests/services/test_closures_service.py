import datetime

from tests.base import ApiDBTestCase
from zou.app.models.closure import Closure
from zou.app.services import closures_service


class ClosuresServiceTestCase(ApiDBTestCase):
    def test_no_day_is_closed_without_closure(self):
        self.assertEqual(closures_service.get_closed_dates(), frozenset())

    def test_the_closed_dates_are_every_day_of_each_closure(self):
        """
        Both bounds are closed days, and a day covered by two closures
        counts once.
        """
        Closure.create(
            date=datetime.date(2026, 12, 21),
            end_date=datetime.date(2026, 12, 23),
            description="Winter closure",
        )
        Closure.create(
            date=datetime.date(2026, 12, 22),
            end_date=datetime.date(2026, 12, 22),
            description="Overlap",
        )
        Closure.create(
            date=datetime.date(2026, 5, 1), end_date=datetime.date(2026, 5, 1)
        )
        self.assertEqual(
            closures_service.get_closed_dates(),
            frozenset(
                {
                    datetime.date(2026, 5, 1),
                    datetime.date(2026, 12, 21),
                    datetime.date(2026, 12, 22),
                    datetime.date(2026, 12, 23),
                }
            ),
        )

    def test_a_closure_on_the_last_day_that_python_knows(self):
        """
        The day after December 31, 9999 does not exist in Python.
        """
        Closure.create(
            date=datetime.date(9999, 12, 30),
            end_date=datetime.date(9999, 12, 31),
        )
        self.assertEqual(
            closures_service.get_closed_dates(),
            frozenset(
                {datetime.date(9999, 12, 30), datetime.date(9999, 12, 31)}
            ),
        )
