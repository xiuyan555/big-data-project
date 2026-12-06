from dataclasses import replace
from io import StringIO
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app import config as app_config
from app.models import EmailDelivery


INITIAL_REVISION = 'eb3c6cd25ea4'
EMAIL_REVISION = '710999d8b353'


def migration_config(monkeypatch, url, output_buffer=None):
    monkeypatch.setattr(app_config, 'settings', replace(app_config.settings, database_url=url))
    config = Config(output_buffer=output_buffer)
    config.set_main_option('script_location', str(Path(__file__).resolve().parents[1] / 'migrations'))
    return config


@pytest.fixture
def sqlite_database(tmp_path, monkeypatch):
    url = str(sa.URL.create('sqlite', database=str(tmp_path / 'campuscomp.db')))
    engine = sa.create_engine(url)
    try:
        yield migration_config(monkeypatch, url), engine
    finally:
        engine.dispose()


def add_existing_user(connection):
    connection.exec_driver_sql(
        "INSERT INTO users (id, username, password_hash, role, created_at) "
        "VALUES (1, 'existing', 'existing-hash', 'student', '2026-12-01T00:00:00')"
    )


@pytest.mark.parametrize('starting_state', ['populated', 'interrupted_table', 'interrupted_email'])
def test_upgrade_preserves_existing_user_records(sqlite_database, starting_state):
    config, engine = sqlite_database
    command.upgrade(config, INITIAL_REVISION)
    email_table = EmailDelivery.__table__
    preserved_email = 'existing@example.test' if starting_state == 'interrupted_email' else None

    with engine.begin() as connection:
        add_existing_user(connection)
        connection.exec_driver_sql(
            "INSERT INTO login_sessions (token_hash, user_id, expires_at) "
            "VALUES ('existing-session', 1, '2026-12-02T00:00:00')"
        )
    with engine.begin() as connection:
        # Reproduce DDL left behind before the original revision could be stamped.
        if starting_state == 'interrupted_table':
            connection.execute(sa.schema.CreateTable(email_table))
        if starting_state == 'interrupted_email':
            email_table.create(connection)
            connection.exec_driver_sql('ALTER TABLE users ADD COLUMN email VARCHAR(255)')
            connection.exec_driver_sql('UPDATE users SET email = ? WHERE id = 1', (preserved_email,))
            connection.execute(email_table.insert().values(user_id=1, idempotency_key='existing-delivery'))

    command.upgrade(config, EMAIL_REVISION)

    with engine.connect() as connection:
        user = connection.exec_driver_sql(
            'SELECT username, password_hash, email, email_verified, email_opt_in FROM users WHERE id = 1'
        ).one()
        assert user == ('existing', 'existing-hash', preserved_email, 0, 0)
        assert connection.exec_driver_sql('SELECT user_id FROM login_sessions').scalar_one() == 1
        assert connection.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one() == EMAIL_REVISION
        indexes = {index['name']: index['unique'] for index in sa.inspect(connection).get_indexes('email_deliveries')}
        assert indexes == {'ix_email_deliveries_idempotency_key': 1, 'ix_email_deliveries_user_id': 0}
        if preserved_email is not None:
            assert connection.execute(sa.select(email_table.c.idempotency_key)).scalar_one() == 'existing-delivery'


def test_clean_upgrade_defaults_email_preferences_to_false(sqlite_database):
    config, engine = sqlite_database
    command.upgrade(config, EMAIL_REVISION)

    with engine.begin() as connection:
        add_existing_user(connection)
        email_fields = connection.exec_driver_sql('SELECT email, email_verified, email_opt_in FROM users').one()
        assert email_fields == (None, 0, 0)


def test_postgresql_migration_sql_supports_populated_users(monkeypatch):
    output = StringIO()
    config = migration_config(monkeypatch, 'postgresql://localhost/campuscomp', output)
    command.upgrade(config, f'{INITIAL_REVISION}:{EMAIL_REVISION}', sql=True)
    command.downgrade(config, f'{EMAIL_REVISION}:{INITIAL_REVISION}', sql=True)

    sql = output.getvalue()
    assert 'CREATE TYPE emailstatus AS ENUM' in sql
    assert 'ADD COLUMN email_verified BOOLEAN DEFAULT false NOT NULL' in sql
    assert 'ADD COLUMN email_opt_in BOOLEAN DEFAULT false NOT NULL' in sql
    assert 'DROP TYPE emailstatus' in sql
