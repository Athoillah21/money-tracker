"""The DATABASE_URL parser.

A hand-rolled parser is only worth having if it is actually right about the
cases a real connection string throws at it, so those are the cases here: a
password with URL-unsafe characters in it, a Neon URL with its query string
attached, and one pasted without it.
"""

from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase

from config.settings import database_from_url

NEON = (
    'postgresql://tracker_owner:npg_S3cr3t@'
    'ep-cool-name-123456-pooler.ap-southeast-1.aws.neon.tech/tracker'
    '?sslmode=require&channel_binding=require'
)


class DatabaseFromUrlTests(TestCase):
    def test_parses_a_neon_connection_string(self):
        config = database_from_url(NEON)
        self.assertEqual(config['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(config['NAME'], 'tracker')
        self.assertEqual(config['USER'], 'tracker_owner')
        self.assertEqual(config['PASSWORD'], 'npg_S3cr3t')
        self.assertEqual(
            config['HOST'],
            'ep-cool-name-123456-pooler.ap-southeast-1.aws.neon.tech',
        )
        self.assertEqual(config['OPTIONS']['sslmode'], 'require')
        self.assertEqual(config['OPTIONS']['channel_binding'], 'require')

    def test_ssl_is_required_even_if_the_url_omits_it(self):
        # Neon refuses a plaintext connection, so a URL pasted without its
        # query string has to still produce a working one.
        config = database_from_url('postgres://u:p@db.example.com/tracker')
        self.assertEqual(config['OPTIONS']['sslmode'], 'require')

    def test_a_password_with_url_special_characters_survives(self):
        config = database_from_url(
            'postgresql://user:p%40ss%2Fword%3A1@db.example.com:5433/tracker'
        )
        self.assertEqual(config['PASSWORD'], 'p@ss/word:1')
        self.assertEqual(config['PORT'], '5433')

    def test_unknown_query_parameters_are_not_passed_to_the_driver(self):
        # psycopg rejects connection keywords it does not know, so a stray
        # parameter must be dropped rather than forwarded.
        config = database_from_url(f'{NEON}&pool_timeout=30&foo=bar')
        self.assertNotIn('pool_timeout', config['OPTIONS'])
        self.assertNotIn('foo', config['OPTIONS'])

    def test_pooled_host_disables_server_side_cursors(self):
        # PgBouncer in transaction mode cannot hold one between statements,
        # and the CSV export streams with .iterator().
        self.assertTrue(database_from_url(NEON)['DISABLE_SERVER_SIDE_CURSORS'])

    def test_direct_host_keeps_server_side_cursors(self):
        direct = NEON.replace('-pooler.', '.')
        self.assertFalse(database_from_url(direct)['DISABLE_SERVER_SIDE_CURSORS'])

    def test_connections_are_not_held_open_by_default(self):
        # A serverless function is frozen between invocations; a pooled
        # connection it thinks it still owns is a connection Neon is counting.
        self.assertEqual(database_from_url(NEON)['CONN_MAX_AGE'], 0)

    def test_rejects_a_non_postgres_url(self):
        for url in ('mysql://u:p@host/db', 'sqlite:///db.sqlite3', 'nonsense'):
            with self.subTest(url=url):
                with self.assertRaises(ImproperlyConfigured):
                    database_from_url(url)

    def test_rejects_a_url_missing_the_database_name(self):
        with self.assertRaises(ImproperlyConfigured):
            database_from_url('postgresql://u:p@db.example.com/')

    def test_rejects_a_url_missing_the_host(self):
        with self.assertRaises(ImproperlyConfigured):
            database_from_url('postgresql:///tracker')
