from zou.app import db
from zou.app.models.base import BaseMixin
from zou.app.models.serializer import SerializerMixin


class Closure(db.Model, BaseMixin, SerializerMixin):
    """
    Tells that everyone is off from date to end_date, both included: a
    public holiday or a summer closure. These days are not working days
    for anyone, as the days off of the week of the organisation.
    """

    date = db.Column(db.Date, nullable=False, index=True)
    end_date = db.Column(db.Date, nullable=False)
    description = db.Column(db.Text)
    __table_args__ = (
        db.CheckConstraint("date <= end_date", name="closure_date_check"),
    )
