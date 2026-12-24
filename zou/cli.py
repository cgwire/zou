#!/usr/bin/env python

import warnings

warnings.filterwarnings("ignore")
import os

import click

from zou.app.services import (
    organisation_service,
)
from zou.app.utils import cli_output as output
from zou.app.utils.cli_output import fail


def _get_app():
    import zou.app

    # Plugins only add HTTP routes, which no CLI command serves.
    return zou.app.__dict__.get("app") or zou.app.create_app(
        with_plugins=False
    )


def _get_db_uri():
    from sqlalchemy.engine.url import URL

    return URL.create(
        drivername=os.getenv("DB_DRIVER", "postgresql+psycopg"),
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        username=os.getenv("DB_USERNAME", "postgres"),
        password=os.getenv("DB_PASSWORD", "mysecretpassword"),
        database=os.getenv("DB_DATABASE", "zoudb"),
    ).render_as_string(hide_password=False)


def _get_sync_credentials():
    return os.getenv("SYNC_LOGIN"), os.getenv("SYNC_PASSWORD")


def _get_alembic_config():
    """
    Build an Alembic config that connects directly to the database.

    This config does not use Flask, Flask-SQLAlchemy or Flask-Migrate. It
    needs only Alembic and the database driver. If env.py finds no Flask
    app context, it reads the URL from the Alembic config.
    """
    from alembic.config import Config

    cfg = Config(os.path.join(_get_migrations_path(), "alembic.ini"))
    cfg.set_main_option("script_location", _get_migrations_path())
    # Alembic uses configparser, which reads the percent-encoded characters
    # of the URI as interpolation tokens. For example, a "=" in the database
    # password becomes "%3D". Thus, escape each %.
    cfg.set_main_option("sqlalchemy.url", _get_db_uri().replace("%", "%%"))
    return cfg


def _get_alembic_config_legacy():
    """
    Build an Alembic config that includes the current and the legacy
    migrations.

    If an instance is on a pre-squash revision, use this config as a
    fallback.
    """
    from alembic.config import Config

    migrations_path = _get_migrations_path()
    versions_path = os.path.join(migrations_path, "versions")
    legacy_path = os.path.join(versions_path, "legacy")

    cfg = Config(os.path.join(migrations_path, "alembic.ini"))
    cfg.set_main_option("script_location", migrations_path)
    cfg.set_main_option("sqlalchemy.url", _get_db_uri().replace("%", "%%"))
    cfg.set_main_option("version_locations", f"{versions_path} {legacy_path}")
    return cfg


def _get_migrations_path():
    from zou import __file__ as root_path

    return os.path.join(os.path.dirname(root_path), "migrations")


@click.group(cls=output.Group)
def cli():
    """
    Zou command line. Messages go to stderr and data goes to stdout. Exit
    codes: 0 for success, 1 for a failure, 2 for incorrect arguments. Set
    LOGLEVEL=DEBUG to show more logs and the traceback of an error.
    """
    # The services report their progress with logging. Without a handler,
    # no message below WARNING gets to the terminal.
    output.configure_logging()


@cli.command()
def version():
    """
    Return the version of the current installation.
    """
    from zou import __version__

    click.echo(f"Zou version: {__version__}")


@cli.command()
@click.argument("shell", type=click.Choice(["bash", "zsh", "fish"]))
def shell_completion(shell):
    """
    Print the shell completion script.

    To enable the autocompletion, add the output to your shell config:

    \b
      zou shell-completion bash >> ~/.bashrc
      zou shell-completion zsh >> ~/.zshrc
      zou shell-completion fish > ~/.config/fish/completions/zou.fish
    """
    from click.shell_completion import get_completion_class

    comp_cls = get_completion_class(shell)
    comp = comp_cls(cli, {}, "zou", "_ZOU_COMPLETE")
    click.echo(comp.source())


@cli.command()
def init_db():
    """
    Create the database tables. Create the database with a PostgreSQL
    client first.
    """
    from alembic import command

    output.info("Zou creates the database tables...")
    command.upgrade(_get_alembic_config(), "head")
    output.success("The database tables are created.")


@cli.command()
def is_db_ready():
    """
    Tell whether the database is initialized. Exit with code 1 when it is
    not.
    """
    from zou.app.utils import dbhelpers

    with _get_app().app_context():
        if not dbhelpers.is_init():
            fail(
                "The database is not initialized. "
                "Run 'zou init-db', then 'zou init-data'."
            )
        output.success("The database is initialized.")


@cli.command()
@click.option("--message", default="")
def migrate_db(message):
    """
    Generate migration files to describe a new revision of the database schema
    (for development only).
    """
    import flask_migrate

    with _get_app().app_context():
        flask_migrate.migrate(
            directory=_get_migrations_path(), message=message
        )


@cli.command()
@click.option("--revision", default="-1")
def downgrade_db(revision):
    """
    Downgrade the database schema to the previous revision
    (for development only). For --revision, use a hash or a relative
    migration identifier.
    """
    from alembic import command

    command.downgrade(_get_alembic_config(), revision)


@cli.command()
def clear_db():
    """
    Drop all the tables from the database.
    """

    import flask_migrate

    from zou.app.utils import dbhelpers

    with _get_app().app_context():
        output.info("Zou deletes the database tables...")
        dbhelpers.drop_all()
        output.success("The database tables are deleted.")
        flask_migrate.stamp(directory=_get_migrations_path(), revision="base")


@cli.command()
def reset_db():
    """
    Drop all tables, then recreate them.
    """
    import flask_migrate

    from zou.app.utils import dbhelpers

    migrations_path = _get_migrations_path()
    with _get_app().app_context():
        output.info("Zou deletes the database tables...")
        dbhelpers.drop_all()
        output.success("The database tables are deleted.")
        flask_migrate.stamp(directory=migrations_path, revision="base")
        flask_migrate.upgrade(directory=migrations_path)
        output.success("The database tables are created.")


@cli.command()
@click.option("--no-telemetry", is_flag=True, default=False)
def upgrade_db(no_telemetry=False):
    """
    Upgrade the database schema.

    If the schema revision changes on a self-hosted instance
    (IS_SELF_HOSTED) and --no-telemetry is not set, send usage statistics
    to our telemetry service. The statistics are the organisation ID and
    name, the active user, preview and comment counts, and the Zou and
    Python versions. They help us to know the size of the Kitsu community.
    """
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, pool, text

    cfg = _get_alembic_config()

    # If the instance is on a pre-squash revision, the legacy migrations
    # must run first.
    db_uri = cfg.get_main_option("sqlalchemy.url")
    engine = create_engine(db_uri, poolclass=pool.NullPool)
    with engine.connect() as conn:
        try:
            row = conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).first()
            current_rev = row[0] if row else None
        except Exception:
            current_rev = None
    engine.dispose()

    script = ScriptDirectory.from_config(cfg)
    head_rev = script.get_current_head()

    if current_rev is not None:
        known = {r.revision for r in script.walk_revisions()}
        if current_rev not in known:
            output.info(
                f"Revision {current_rev} is not in the current migrations. "
                "Zou applies the legacy migrations first..."
            )
            command.upgrade(_get_alembic_config_legacy(), "a1b2c3d4e5f6")

    command.upgrade(cfg, "head")
    output.success("The database schema is up to date.")

    is_self_hosted = os.getenv("IS_SELF_HOSTED", "true").lower() in (
        "y",
        "yes",
        "t",
        "true",
        "on",
        "1",
    )
    # Deployments run upgrade-db at each boot (Docker entrypoint, k8s init
    # container, systemd unit). If each run sent telemetry, each restart
    # would send a telemetry POST. Only a schema change is a new install or
    # a version upgrade, thus only a schema change sends telemetry.
    if not no_telemetry and is_self_hosted and current_rev != head_rev:
        with _get_app().app_context():
            from zou.app.commands import telemetry_service

            try:
                telemetry_service.send_main_infos()
            except Exception as exception:
                # The schema is upgraded: the telemetry must not fail the
                # deployment.
                output.warning(
                    "Zou did not send the telemetry: "
                    f"{output.describe_exception(exception)}"
                )


@cli.command()
@click.option("--revision", default="head", show_default=True)
def stamp_db(revision):
    """
    Set the database schema revision to --revision.
    """
    from alembic import command

    command.stamp(_get_alembic_config(), revision)


@cli.command()
def clear_memory_cache():
    """
    Clear Redis memory cache.
    """
    from zou.app import cache

    with _get_app().app_context():
        cache.clear()
    output.success("The memory cache is clear.")


@cli.command()
def reset_migrations():
    """
    Set the database schema revision to the first one.
    """
    from alembic import command

    command.stamp(_get_alembic_config(), "base")


@cli.command()
@click.argument("email")
@click.option("--password", default=None)
def create_admin(email, password):
    """
    Create an admin user, so that you can use the API when the database
    is empty. If a user with this email exists, give it the admin role and
    ignore --password.
    """
    import logging

    from sqlalchemy.exc import IntegrityError

    from zou.app.exceptions import (
        IsUserLimitReachedException,
        PersonNotFoundException,
    )
    from zou.app.services import persons_service
    from zou.app.utils import auth

    # The service logs have a structured format for production. The
    # messages below give the same data in a format that is easy to read.
    logging.getLogger(persons_service.__name__).setLevel(logging.WARNING)

    with _get_app().app_context():
        try:
            person = persons_service.get_person_by_email(email)
            if person["role"] == "admin":
                output.info(f"The admin {email} exists already.")
            else:
                persons_service.update_person(
                    person["id"],
                    {"role": "admin"},
                    bypass_protected_accounts=True,
                )
                output.success(f"The user {email} is now an admin.")
        except PersonNotFoundException:
            try:
                if password is None:
                    raise click.MissingParameter(
                        param_type="option", param_hint="--password"
                    )
                auth.validate_password(password)
                # Allow "admin@example.com" to be invalid.
                if email != "admin@example.com":
                    auth.validate_email(email)
                if persons_service.is_user_limit_reached():
                    raise IsUserLimitReachedException
                password = auth.encrypt_password(password)
                persons_service.create_person(
                    email, password, "Super", "Admin", role="admin"
                )
                output.success(f"The admin {email} is created.")
            except IntegrityError:
                fail(f"A user with the email {email} exists already.")
            except auth.PasswordTooShortException:
                fail("The password is too short.")
            except auth.EmailNotValidException as e:
                fail(f"The email is not valid: {e}")
            except IsUserLimitReachedException:
                limit = organisation_service.get_user_limit()
                fail(f"The user limit ({limit}) is reached.")


@cli.command()
def clean_auth_tokens():
    """
    Do nothing. Revoked tokens leave the store when they expire.
    """
    from zou.app.commands import commands_service as commands

    commands.clean_auth_tokens()
    output.success("The revoked tokens are removed.")


@cli.command()
def clear_all_auth_tokens():
    """
    Remove all authentication data: the revoked tokens (logged-out
    sessions become valid again until they expire), the reset links, the
    email OTP counts and the login codes.
    """
    from zou.app.commands import commands_service as commands

    commands.clear_all_auth_tokens()
    output.success("All the authentication tokens are removed.")


@cli.command()
@click.option(
    "--domain",
    "-d",
    type=click.Choice(["2d", "3d", "vfx", "games"], case_sensitive=False),
    default="3d",
    help=(
        "Domain preset: 2d (2D production), 3d (3D animation), vfx (VFX), "
        "games (video games)."
    ),
)
def init_data(domain):
    """
    Generate the minimum data set that Kitsu needs to run.
    """
    from zou.app.commands import commands_service as commands

    commands.init_data(domain=domain.lower())


@cli.command()
@click.argument("email-or-desktop-login")
def disable_two_factor_authentication(email_or_desktop_login):
    """
    Disable the two-factor authentication for the given user.
    """
    from zou.app.exceptions import (
        PersonNotFoundException,
        TwoFactorAuthenticationNotEnabledException,
    )
    from zou.app.services import auth_service, persons_service

    with _get_app().app_context():
        try:
            person = persons_service.get_person_by_email_desktop_login(
                email_or_desktop_login
            )
            auth_service.disable_two_factor_authentication_for_person(
                person["id"]
            )
            output.success(
                "Two-factor authentication is disabled for "
                f"{email_or_desktop_login}."
            )
        except PersonNotFoundException:
            fail(
                "No user has the email or the desktop login "
                f"{email_or_desktop_login}."
            )
        except TwoFactorAuthenticationNotEnabledException:
            fail(
                "Two-factor authentication is not enabled for "
                f"{email_or_desktop_login}."
            )


@cli.command()
@click.argument("email")
@click.option("--password", required=True)
def change_password(email, password):
    """
    Change the password of the given user.
    """
    from zou.app.exceptions import PersonNotFoundException
    from zou.app.services import persons_service
    from zou.app.utils import auth

    with _get_app().app_context():
        try:
            auth.validate_password(password)
            password = auth.encrypt_password(password)
            persons_service.update_password(email, password)
            output.success(f"The password of {email} is changed.")
        except auth.PasswordTooShortException:
            fail("The password is too short.")
        except PersonNotFoundException:
            fail(f"No user has the email {email}.")


@cli.command()
@click.argument("email")
@click.option("--unactive", is_flag=True, default=False)
def set_person_as_active(email, unactive):
    """
    Set a person as active, or as inactive with --unactive.
    """
    from zou.app.exceptions import (
        IsUserLimitReachedException,
        PersonNotFoundException,
    )
    from zou.app.services import persons_service

    with _get_app().app_context():
        try:
            person = persons_service.get_person_by_email_raw(email)
            if (
                not unactive
                and not person.active
                and not person.is_bot
                and persons_service.is_user_limit_reached()
            ):
                raise IsUserLimitReachedException
            persons_service.update_person(
                person.id,
                {"active": not unactive},
                bypass_protected_accounts=True,
            )
            state = "inactive" if unactive else "active"
            output.success(f"The user {email} is {state}.")
        except IsUserLimitReachedException:
            limit = organisation_service.get_user_limit()
            fail(f"The user limit ({limit}) is reached.")
        except PersonNotFoundException:
            fail(f"No user has the email {email}.")


@cli.command()
def sync_with_ldap_server():
    """
    Align the users with the LDAP server accounts: create the missing
    ones, update the existing ones and deactivate the ones that are gone.
    Exit with code 1 when Zou cannot create or update a user.
    """
    from zou.app.commands import commands_service as commands

    with _get_app().app_context():
        failures = commands.sync_with_ldap_server()
    if failures:
        fail(f"{failures} LDAP users are not synced. See the errors above.")
    output.success("The LDAP users are synced.")


@cli.command()
def reload_config():
    """
    Read USER_LIMIT, DEFAULT_TIMEZONE, DEFAULT_LOCALE,
    JOB_QUEUE_NOMAD_HOST, JOB_QUEUE_NOMAD_NORMALIZE_JOB,
    JOB_QUEUE_NOMAD_PLAYLIST_JOB and JOB_QUEUE_NOMAD_TILE_JOB from
    environment variables and push them to Redis, so that all the workers
    get the new values immediately.
    """
    from zou.app.stores import config_store, redis_client

    with _get_app().app_context():
        # sync_config ignores a Redis failure, because it must not stop the
        # app startup.
        try:
            config_store.config_store.ping()
        except redis_client.UNAVAILABLE_ERRORS:
            fail("Zou cannot connect to Redis. The configuration is not sent.")
        values = config_store.sync_config()
        for key, value in values.items():
            click.echo(f"{key} = {value}")
        output.success("The configuration is sent to Redis.")


if os.getenv("ADMIN_TOKEN"):

    @cli.command()
    @click.option(
        "--host",
        default="http://localhost:5000",
        help="Zou API host URL.",
    )
    def get_current_config(host):
        """
        Get the current config from the API and show the env-cli, redis
        and env-api values side by side.

        Check that env-cli is equal to redis for each key. If one key has
        different values, exit with code 1.
        """
        import requests

        from zou.app import config

        ENV_VAR_MAP = {
            "user_limit": "USER_LIMIT",
            "default_timezone": "DEFAULT_TIMEZONE",
            "default_locale": "DEFAULT_LOCALE",
            "nomad_host": "JOB_QUEUE_NOMAD_HOST",
            "nomad_normalize_job": "JOB_QUEUE_NOMAD_NORMALIZE_JOB",
            "nomad_playlist_job": "JOB_QUEUE_NOMAD_PLAYLIST_JOB",
            "nomad_tile_job": "JOB_QUEUE_NOMAD_TILE_JOB",
        }

        token = os.getenv("ADMIN_TOKEN")
        url = f"{host}/admin/config/check"
        try:
            response = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )
            response.raise_for_status()
        except requests.ConnectionError:
            fail(f"Zou cannot connect to {host}.")
        except requests.HTTPError:
            fail(
                f"The API returned the status {response.status_code}: "
                f"{response.text}"
            )

        data = response.json()
        active_users = data.pop("active_users", None)

        click.secho("Config check", fg="cyan", bold=True)
        click.echo()

        col = 22
        name_width = max(len(k) for k in data)
        header = (
            f"  {'Key':<{name_width}}"
            f"  {'Env (CLI)':<{col}}"
            f"  {'Redis':<{col}}"
            f"  {'Env (API)':<{col}}"
            f"  Status"
        )
        click.secho(header, bold=True)
        click.echo(f"  {'─' * (name_width + 3 * col + 10)}")

        has_error = False
        for key, values in data.items():
            env_var = ENV_VAR_MAP.get(key, "")
            # An unset variable means the config default, which is what
            # the API pushed to Redis.
            env_cli = os.getenv(env_var, str(getattr(config, env_var, "")))
            redis_val = values.get("redis")
            redis_str = str(redis_val) if redis_val is not None else "∅"
            env_api = str(values.get("env", ""))

            match = env_cli == redis_str
            if not match:
                has_error = True
            symbol = "✓" if match else "✗"
            color = "green" if match else "red"

            click.echo(
                f"  {key:<{name_width}}"
                f"  {env_cli:<{col}}"
                f"  {redis_str:<{col}}"
                f"  {env_api:<{col}}  ",
                nl=False,
            )
            click.secho(symbol, fg=color)

        if active_users is not None:
            click.echo()
            click.secho(f"  Active users: {active_users}", fg="cyan")

        if has_error:
            click.echo()
            fail("The values of the CLI environment and Redis are different.")


@cli.command()
@click.option("--source", default="http://localhost:5000")
@click.option("--project")
@click.option("--no-projects", is_flag=True)
@click.option("--with-events", is_flag=True)
@click.option("--only-projects", is_flag=True)
def sync_full(
    source,
    project=None,
    with_events=False,
    no_projects=False,
    only_projects=False,
):
    """
    Get all the data from the source instance. Give the credentials of the
    source instance in the SYNC_LOGIN and SYNC_PASSWORD environment
    variables.
    """
    from zou.app.commands import commands_service as commands

    output.info("The sync starts.")
    login, password = _get_sync_credentials()
    commands.import_data_from_another_instance(
        source,
        login,
        password,
        project=project,
        with_events=with_events,
        no_projects=no_projects,
        only_projects=only_projects,
    )
    output.success("The sync is complete.")


@cli.command()
@click.option("--source", default="http://localhost:5000", show_default=True)
@click.option("--project", required=True)
def sync_verify(source, project):
    """
    Compare the row counts of a project between the source instance and
    the current instance. Run it after
    `sync-full --only-projects --project ...` to find the batches that the
    sync dropped silently and the tables that the sync does not include.
    The command reads SYNC_LOGIN and SYNC_PASSWORD from the environment.
    Exit with code 1 when the counts are different.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    if not commands.verify_project_against_source(
        source, login, password, project
    ):
        fail("The project is not fully synced.")


@cli.command()
@click.option("--target", required=True)
@click.option("--project", required=True)
@click.option("--batch-size", default=200, show_default=True, type=int)
@click.option(
    "--throttle",
    default=0.0,
    show_default=True,
    type=float,
    help="Time in seconds to wait between two batch POSTs (for example 0.5).",
)
@click.option(
    "--broadcast",
    is_flag=True,
    default=False,
    help=(
        "Let the target emit events for each imported row "
        "(api_event and Redis publish). Off by default: bulk imports "
        "do not need a large flow of live events on the target."
    ),
)
def sync_push(target, project, batch_size, throttle, broadcast):
    """
    Push a project from the current instance to a target zou instance
    through the /import/kitsu/* routes. The reference data (persons,
    departments, task types/statuses, asset types, studios) must already
    exist on the target, with the same UUIDs. The command reads SYNC_LOGIN
    and SYNC_PASSWORD from the environment.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    failed = commands.push_project_to_target(
        target,
        login,
        password,
        project,
        batch_size=batch_size,
        throttle=throttle,
        silent=not broadcast,
    )
    if failed:
        fail(f"{failed} rows are not pushed, see the log above.")


@cli.command()
@click.option("--target", required=True)
@click.option("--project", required=True)
def sync_push_verify(target, project):
    """
    Compare the row counts of a project between the current instance and a
    target instance. Run it after ``sync-push --target ... --project ...``
    to find the rows that did not get to the target. The command reads
    SYNC_LOGIN and SYNC_PASSWORD from the environment. Exit with code 1
    when the counts are different.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    if not commands.verify_project_against_target(
        target, login, password, project
    ):
        fail("The project is not fully pushed.")


@cli.command()
@click.option("--source", default="http://localhost:5000", show_default=True)
@click.option("--project", default=None, show_default=True)
@click.option(
    "--multithreaded", is_flag=True, show_default=True, default=False
)
@click.option("--number-workers", default=30, show_default=True, type=int)
@click.option(
    "--number-attempts",
    "--number-attemps",
    "number_attemps",
    default=3,
    show_default=True,
    type=int,
)
@click.option("--force-resync", is_flag=True, show_default=True, default=False)
@click.option(
    "--skip-broken",
    is_flag=True,
    show_default=True,
    default=False,
    help="Skip the preview files with the 'broken' status (default: sync).",
)
@click.option(
    "--skip-missing",
    is_flag=True,
    show_default=True,
    default=False,
    help="Skip the preview files with the 'missing' status (default: sync).",
)
def sync_full_files(
    source,
    project,
    multithreaded,
    number_workers,
    number_attemps,
    force_resync,
    skip_broken,
    skip_missing,
):
    """
    Get all the files from the source instance. Give the credentials of the
    source instance in the SYNC_LOGIN and SYNC_PASSWORD environment
    variables.
    """
    from zou.app.commands import commands_service as commands

    output.info("The sync starts.")
    login, password = _get_sync_credentials()
    dict_errors = commands.import_files_from_another_instance(
        source,
        login,
        password,
        project=project,
        multithreaded=multithreaded,
        number_workers=number_workers,
        number_attemps=number_attemps,
        force_resync=force_resync,
        include_broken=not skip_broken,
        include_missing=not skip_missing,
    )
    if dict_errors:
        for prefix, value in dict_errors.items():
            for id, error in value.items():
                output.error(f"{prefix} {id}: {error}")
        fail("Some files are not synced. See the errors above.")
    output.success("The sync is complete.")


@cli.command()
@click.option("--event-source", default="http://localhost:8080")
@click.option("--source", default="http://localhost:8080/api")
@click.option("--logs-directory", default=None)
def sync_changes(event_source, source, logs_directory):
    """
    Run a daemon that imports the data of each change on the source
    instance. Give the credentials of the source instance in the SYNC_LOGIN
    and SYNC_PASSWORD environment variables.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    commands.run_sync_change_daemon(
        event_source, source, login, password, logs_directory
    )


@cli.command()
@click.option("--event-source", default="http://localhost:8080")
@click.option("--source", default="http://localhost:8080/api")
@click.option("--logs-directory", default=None)
def sync_file_changes(event_source, source, logs_directory):
    """
    Run a daemon that downloads the files of each change on the source
    instance. Give the credentials of the source instance in the SYNC_LOGIN
    and SYNC_PASSWORD environment variables.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    commands.run_sync_file_change_daemon(
        event_source, source, login, password, logs_directory
    )


@cli.command()
@click.option("--source", default="http://localhost:8080/api")
@click.option("--minutes", default=0)
@click.option("--page-size", default=300)
def sync_last_events(source, minutes, page_size):
    """
    Get the last events of the source instance and import the data of these
    events. Give the credentials of the source instance in the SYNC_LOGIN
    and SYNC_PASSWORD environment variables.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    commands.import_last_changes_from_another_instance(
        source, login, password, minutes=minutes, limit=page_size
    )


@cli.command()
@click.option("--source", default="http://localhost:8080/api")
@click.option("--minutes", default=20)
@click.option("--page-size", default=50)
def sync_last_files(source, minutes, page_size):
    """
    Get the last preview files and thumbnails uploaded to the source
    instance. Give the credentials of the source instance in the SYNC_LOGIN
    and SYNC_PASSWORD environment variables.
    """
    from zou.app.commands import commands_service as commands

    login, password = _get_sync_credentials()
    commands.import_last_file_changes_from_another_instance(
        source, login, password, minutes=minutes, limit=page_size
    )


@cli.command()
def download_storage_files():
    """
    Download all files from the configured object storage and store them in
    a local storage.
    """
    from zou.app.commands import commands_service as commands

    commands.download_file_from_storage()


@cli.command()
@click.option("--store", is_flag=True)
def dump_database(store=False):
    """
    Dump the database that the Zou environment variables describe to a
    gzipped SQL file in the current directory. If --store is set, save the
    dump to the configured object storage instead.
    """
    from zou.app.commands import commands_service as commands

    commands.dump_database(store)


@cli.command()
@click.option("--days", default=None)
def upload_files_to_cloud_storage(days):
    """
    Upload all the preview files and the project, organisation and person
    thumbnails to the configured object storage. If --days is set, upload
    only the files updated in the last --days days.
    """
    from zou.app.commands import commands_service as commands

    commands.upload_files_to_cloud_storage(days)


@cli.command()
@click.option("--project-id", required=True)
def clean_tasks_data(project_id):
    """
    For the tasks of the given project, compute again the fields that come
    from the comment history and the time spents. These fields are the
    status, the retake count, the duration, and the start, end, done and
    last comment dates.
    """
    from zou.app.commands import commands_service as commands

    commands.reset_tasks_data(project_id)
    output.success("The task data is reset.")


@cli.command()
@click.option("--days", default=90)
def remove_old_data(days):
    """
    Remove the events, notifications and login logs older than 90 days
    (by default).
    """
    from zou.app.commands import commands_service as commands

    commands.remove_old_data(days)


@cli.command()
@click.option("--days", default=30, type=click.IntRange(min=1))
def remove_old_cache_files(days):
    """
    Remove the local copies of the files of the object storage that nobody
    read for 30 days (by default). Run it on each host that serves the
    files.
    """
    from zou.app.commands import commands_service as commands

    commands.remove_old_cache_files(days)


@cli.command()
def reset_search_index():
    """
    Reset the search index.
    """
    from zou.app.commands import commands_service as commands

    commands.reset_search_index()


@cli.command()
@click.option("--query", default="")
def search_asset(query):
    """
    Search the assets that match the query in the search index and print
    their names and IDs.
    """
    from zou.app.commands import commands_service as commands

    commands.search_asset(query)


@cli.command()
@click.option("--project", default=None, show_default=True)
@click.option("--entity-id", default=None, show_default=True)
@click.option("--episode", default=None, show_default=True, multiple=True)
@click.option("--only-shots", is_flag=True, default=False, show_default=True)
@click.option("--only-assets", is_flag=True, default=False, show_default=True)
@click.option("--with-tiles", is_flag=True, default=False, show_default=True)
@click.option(
    "--with-metadata", is_flag=True, default=False, show_default=True
)
@click.option(
    "--with-thumbnails", is_flag=True, default=False, show_default=True
)
@click.option(
    "--force-regenerate-tiles", is_flag=True, default=False, show_default=True
)
@click.option(
    "--only-missing-tiles", is_flag=True, default=False, show_default=True
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    show_default=True,
    help="Used only with --only-missing-tiles.",
)
@click.option(
    "--limit",
    type=int,
    default=None,
    show_default=True,
    help="Used only with --only-missing-tiles.",
)
@click.option("--progress", is_flag=True, default=False, show_default=True)
def generate_preview_extra(
    project,
    entity_id,
    episode,
    only_shots,
    only_assets,
    with_tiles,
    with_metadata,
    with_thumbnails,
    force_regenerate_tiles,
    only_missing_tiles,
    force,
    limit,
    progress,
):
    """
    Generate the tiles, thumbnails or metadata (--with-tiles,
    --with-thumbnails, --with-metadata) for the previews of the open
    projects.

    With --only-missing-tiles, the command decodes nothing. It queues one
    background job for each movie that has no tile. If a tile job is
    configured, the jobs run on Nomad. --limit sets the maximum number of
    queued jobs, newest movies first. --force also queues the movies that
    a job tried in the last hour.
    """
    from zou.app.commands import commands_service as commands
    from zou.app.exceptions import JobQueueDisabledException

    if only_missing_tiles:
        if with_tiles or with_metadata or with_thumbnails:
            raise click.UsageError(
                "--only-missing-tiles builds nothing else: drop "
                "--with-tiles, --with-metadata and --with-thumbnails."
            )
        if force_regenerate_tiles:
            raise click.UsageError(
                "--only-missing-tiles skips the movies that have a tile: "
                "--force-regenerate-tiles belongs to --with-tiles."
            )
        try:
            commands.queue_missing_tiles(
                project=project,
                entity_id=entity_id,
                episodes=episode,
                only_shots=only_shots,
                only_assets=only_assets,
                limit=limit,
                force=force,
                progress=progress,
            )
        except JobQueueDisabledException as exception:
            fail(str(exception))
        return

    commands.generate_preview_extra(
        project=project,
        entity_id=entity_id,
        episodes=episode,
        only_shots=only_shots,
        only_assets=only_assets,
        force_regenerate_tiles=force_regenerate_tiles,
        with_tiles=with_tiles,
        with_metadata=with_metadata,
        with_thumbnails=with_thumbnails,
        progress=progress,
    )


@cli.command()
def reset_movie_files_metadata():
    """
    Store the height and width metadata of all the movie previews in the
    database.
    """
    from zou.app.commands import commands_service as commands

    commands.reset_movie_files_metadata()


@cli.command()
def reset_picture_files_metadata():
    """
    Store the height and width metadata of all the picture previews in the
    database.
    """
    from zou.app.commands import commands_service as commands

    commands.reset_picture_files_metadata()


@cli.command()
@click.option("--project-id", default=None, show_default=True)
@click.option("--only-unknown", is_flag=True, default=False, show_default=True)
@click.option("--limit", type=int, default=None, show_default=True)
@click.option("--dry-run", is_flag=True, default=False, show_default=True)
@click.option("--progress", is_flag=True, default=False, show_default=True)
def probe_preview_files(project_id, only_unknown, limit, dry_run, progress):
    """
    Ask the storage which files of the ready previews exist. Record their
    states and print the missing files for each kind. --only-unknown skips
    each preview that already has one or more recorded states. After a
    deployment, run one full probe.
    """
    from zou.app.commands import commands_service as commands

    commands.probe_preview_files(
        project_id=project_id,
        only_unknown=only_unknown,
        limit=limit,
        dry_run=dry_run,
        progress=progress,
    )


@cli.command()
def reset_breakdown_data():
    """
    Reset the breakdown statistics of all the open projects.
    """
    from zou.app.commands import commands_service as commands

    commands.reset_breakdown_data()


@cli.command()
@click.option("--email", required=True)
@click.option("--name", required=True)
@click.option(
    "--expiration-date",
    required=False,
    default=None,
    show_default=True,
    help="Format: YYYY-MM-DD",
)
@click.option("--role", required=False, default="user", show_default=True)
def create_bot(
    email,
    name,
    expiration_date,
    role,
):
    """
    Create a bot.
    """
    from zou.app.commands import commands_service as commands

    commands.create_bot(
        email,
        name,
        expiration_date,
        role,
    )


@cli.command()
@click.option(
    "--preview-file-id",
    required=False,
    default=None,
    show_default=True,
    multiple=True,
)
@click.option(
    "--project-id",
    required=False,
    default=None,
    show_default=True,
)
@click.option("--all-broken", is_flag=True, default=False, show_default=True)
@click.option("--all-missing", is_flag=True, default=False, show_default=True)
@click.option(
    "--all-processing", is_flag=True, default=False, show_default=True
)
@click.option("--days", type=int, default=None, show_default=True)
@click.option("--hours", type=int, default=None, show_default=True)
@click.option("--minutes", type=int, default=None, show_default=True)
def renormalize_movie_preview_files(
    preview_file_id,
    project_id,
    all_broken,
    all_missing,
    all_processing,
    days=None,
    hours=None,
    minutes=None,
):
    """
    Normalize again the movie preview files that --preview-file-id,
    --all-broken, --all-missing or --all-processing select. One or more of
    these options is necessary. Exit with code 1 when a preview file
    fails.
    """
    from zou.app.commands import commands_service as commands

    if not (preview_file_id or all_broken or all_missing or all_processing):
        raise click.UsageError(
            "Give at least one of --preview-file-id, --all-broken, "
            "--all-missing or --all-processing."
        )
    failures = commands.renormalize_movie_preview_files(
        preview_file_id,
        project_id,
        all_broken,
        all_processing,
        all_missing=all_missing,
        days=days,
        hours=hours,
        minutes=minutes,
    )
    if failures:
        fail(f"{failures} preview files failed. See the errors above.")


@cli.command()
@click.option(
    "--project-id",
    required=False,
    default=None,
    show_default=True,
)
@click.option("--dry-run", is_flag=True, default=False, show_default=True)
def normalize_annotation_times(project_id, dry_run):
    """
    In the preview files, merge the annotation entries that are duplicated
    on the same frame. Then round their times to the frame grid of the
    player. Older Kitsu versions stored times that were not rounded, so
    the player cannot show these entries. Exit with code 1 when a preview
    file fails.
    """
    from zou.app.commands import commands_service as commands

    failures = commands.normalize_annotation_times(
        project_id=project_id, dry_run=dry_run
    )
    if failures:
        fail(f"{failures} preview files failed. See the errors above.")


@cli.command()
@click.option(
    "--path",
    required=True,
    help="Plugin path: local directory, zip file, or git repository URL",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    show_default=True,
)
def install_plugin(path, force=False):
    """
    Install a plugin and apply its migrations. The plugin can be a local
    directory, a zip file or a git repository URL.
    """
    from zou.app.services import plugins_service

    with _get_app().app_context():
        result = plugins_service.install_plugin(path, force)
    output.success(
        f"The plugin {result['plugin_id']} is installed. "
        "Restart the server to apply the changes."
    )


@cli.command()
@click.option(
    "--id",
    required=True,
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    show_default=True,
    help="Uninstall the plugin even if its migrations cannot be downgraded. "
    "Its tables stay in the database.",
)
def uninstall_plugin(id, force=False):
    """
    Uninstall a plugin: downgrade its migrations (this drops its tables),
    then remove its files and its database entry.
    """
    from zou.app.services import plugins_service

    with _get_app().app_context():
        plugins_service.uninstall_plugin(id, force)
    output.success(
        f"The plugin {id} is uninstalled. "
        "Restart the server to apply the changes."
    )


@cli.command()
@click.option(
    "--path",
    required=True,
)
@click.option(
    "--id",
    help="Plugin ID (must be unique).",
    required=True,
)
@click.option(
    "--name", help="Plugin name.", default="MyPlugin", show_default=True
)
@click.option(
    "--description",
    help="Plugin description.",
    default="My plugin description.",
    show_default=True,
)
@click.option(
    "--version", help="Plugin version.", default="0.1.0", show_default=True
)
@click.option(
    "--maintainer",
    help="Plugin maintainer.",
    default="Author <author@author.com>",
    show_default=True,
)
@click.option(
    "--website",
    help="Plugin website.",
    default="mywebsite.com",
    show_default=True,
)
@click.option(
    "--license",
    help="Plugin license.",
    default="GPL-3.0-only",
    show_default=True,
)
@click.option(
    "--icon",
    help="Plugin icon (lucide-vue icon name).",
    default=None,
    show_default=True,
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    show_default=True,
)
def create_plugin_skeleton(
    path,
    id,
    name,
    description,
    version,
    maintainer,
    website,
    license,
    icon,
    force=False,
):
    """
    Create a plugin template in the given path.
    """
    from zou.app.utils import plugins as plugin_utils

    plugin_path = plugin_utils.create_plugin_skeleton(
        path,
        id,
        name,
        description,
        version,
        maintainer,
        website,
        license,
        icon,
        force,
    )
    output.success(f"The plugin skeleton is created in '{plugin_path}'.")


@cli.command()
@click.option(
    "--path",
    required=True,
)
@click.option(
    "--output-path",
    required=True,
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    show_default=True,
)
def create_plugin_package(
    path,
    output_path,
    force=False,
):
    """
    Create a plugin package.
    """
    from zou.app.utils import plugins as plugin_utils

    plugin_path = plugin_utils.create_plugin_package(path, output_path, force)
    output.success(f"The plugin package is created in '{plugin_path}'.")


@cli.command()
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "json"], case_sensitive=False),
    default="table",
    show_default=True,
    help="Output format: table or json.",
)
@click.option(
    "--verbose",
    is_flag=True,
    default=False,
    help="Show more plugin information.",
)
@click.option(
    "--filter-field",
    type=click.Choice(
        ["plugin_id", "name", "maintainer", "license"],
        case_sensitive=False,
    ),
    help="Field to filter by.",
)
@click.option("--filter-value", type=str, help="Value to search in the field.")
def list_plugins(output_format, verbose, filter_field, filter_value):
    """
    List installed plugins.
    """
    from zou.app.commands import commands_service as commands

    commands.list_plugins(output_format, verbose, filter_field, filter_value)


@cli.command()
@click.option(
    "--path",
    required=True,
)
@click.option("--message", default="")
def migrate_plugin_db(path, message):
    """
    Generate the migration files of a plugin from its models.py
    (for development only).
    """
    from zou.app.utils import plugins as plugin_utils

    with _get_app().app_context():
        plugin_utils.migrate_plugin_db(path, message)
    output.success(f"The migration files of the plugin {path} are created.")


if __name__ == "__main__":
    cli()
