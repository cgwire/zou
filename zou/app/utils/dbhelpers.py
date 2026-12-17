from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import close_all_sessions
from sqlalchemy_utils import create_database, database_exists

UNIQUE_VIOLATION_MESSAGE = (
    "A record with the same unique values already exists."
)


def create_all():
    """
    Create the database if it does not exist, then create all the tables
    of db.metadata.
    """
    from zou.app import config, db

    engine = create_engine(config.SQLALCHEMY_DATABASE_URI)
    if not database_exists(engine.url):
        create_database(engine.url)
    return db.create_all()


def drop_all():
    """
    Drop the public schema with all its contents, then create it again
    empty. CASCADE also removes the plugin tables that db.metadata does not
    track.
    """
    from zou.app import db

    db.session.flush()
    close_all_sessions()
    with db.engine.connect() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.commit()


def is_init():
    """
    Tell whether the person table exists and the database stores at least
    one project status.
    """
    from zou.app import db
    from zou.app.models.project_status import ProjectStatus

    return (
        inspect(db.engine).has_table("person")
        and db.session.query(ProjectStatus).count() > 0
    )


def release_connection():
    """
    Give the connection of the current session back to the pool before a
    long operation that does not use the database. The next query takes
    another one.
    """
    from zou.app import db

    db.session.commit()


def ping():
    """
    Run a query that reads nothing, to check that the database answers.
    """
    from zou.app import db

    db.session.execute(text("SELECT 1"))


def build_db_error_message(exception):
    """
    Return a message about the database error that is safe for the client.
    The raw text of the exception contains SQL statements and bound
    parameter values. These must stay in the server logs and never reach
    the client.
    """
    if isinstance(exception, IntegrityError):
        origin = str(getattr(exception, "orig", exception)).lower()
        if "duplicate key" in origin or "unique constraint" in origin:
            return UNIQUE_VIOLATION_MESSAGE
        if "foreign key" in origin:
            return "The change conflicts with records referencing this one."
        if "not-null" in origin or "null value" in origin:
            return "A required field is missing."
        return "The data conflicts with database integrity rules."
    if isinstance(exception, StatementError):
        return "One of the provided values has an invalid format."
    return str(exception)
