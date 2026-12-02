"""Run existing function bodies without importing production startup or I/O."""
import ast
import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock


def load_functions(path, names, env):
    tree = ast.parse(Path(__file__).with_name(path).read_text())
    selected = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert {node.name for node in selected} == set(names)
    for node in selected:
        node.decorator_list = []
    exec(compile(ast.Module(body=selected, type_ignores=[]), path, 'exec'), env)
    return env


class SyncRegression(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sheet = Mock()
        self.post = Mock(return_value=NS(ok=True, json=lambda: {'customers_synced': 4}))
        def member(uid, name, bot=False):
            return NS(id=uid, name=name, display_name=name, global_name=None, bot=bot)
        self.sheet.get_all_values.return_value = [
            ['name', 'phone', 'discord', 'email', 'discord id'],
            ['Fixture A', '00123', 'unique', 'a@example.invalid', ''],
            ['Fixture B', '', 'same', '', ''],
            ['Fixture C', '', 'unique', '', '123456789012345699'],
            ['Fixture D', '', 'robot', '', ''],
        ]
        self.env = load_functions('main.py', ['normalize_discord_match', 'discord_aliases', 'sync_master_customer_list_once'], dict(
            re=re, client=NS(open_by_key=lambda _: NS(worksheet=lambda _: self.sheet)),
            MASTER_CUSTOMER_SHEET_ID='fixture', MASTER_CUSTOMER_TAB='fixture',
            CUSTOMER_SYNC_API_URL='https://example.invalid', CUSTOMER_SYNC_ADMIN_KEY='fixture',
            bot=NS(guilds=[NS(members=[member(123456789012345678, 'unique'), member(123456789012345679, 'same'), member(123456789012345680, 'same'), member(123456789012345681, 'robot', True)])]),
            gspread=NS(Cell=lambda *args: args), requests=NS(post=self.post)))

    async def test_legacy_staging_and_exact_ids(self):
        await self.env['sync_master_customer_list_once']()
        self.sheet.update_cells.assert_called_once_with([(2, 5, '123456789012345678')], value_input_option='RAW')
        payload = self.post.call_args.kwargs['json']['customers']
        self.assertEqual([x['discord_user_id'] for x in payload], ['123456789012345678', '', '123456789012345699', ''])
        self.assertEqual(payload[0]['phone'], '00123')
        self.assertEqual(payload[2]['row_number'], 4)
        self.assertTrue(all('verified' not in x for x in payload))

    async def test_missing_headers_no_write(self):
        self.sheet.get_all_values.return_value = [['name']]
        await self.env['sync_master_customer_list_once']()
        self.post.assert_not_called()
        self.sheet.update_cells.assert_not_called()

    async def test_missing_config_no_io(self):
        self.env['CUSTOMER_SYNC_ADMIN_KEY'] = ''
        await self.env['sync_master_customer_list_once']()
        self.sheet.get_all_values.assert_not_called()
        self.post.assert_not_called()

    async def test_failed_staging_post_not_retried(self):
        self.post.return_value = NS(ok=False, status_code=503, text='fixture error')
        with self.assertRaises(RuntimeError):
            await self.env['sync_master_customer_list_once']()
        self.post.assert_called_once()


class StagingRegression(unittest.TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.conn.__enter__.return_value = self.conn
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.admin = Mock()
        self.db = Mock(return_value=self.conn)
        self.env = load_functions('rewards_service.py', ['sync_discord_customers'], dict(
            DiscordCustomerSyncBody=object, Header=lambda **kw: None,
            admin=self.admin, db=self.db, Jsonb=lambda value: value))

    def test_staging_only_transaction(self):
        data = NS(customers=[dict(row_number=2, discord_user_id='123456789012345678', email='A@EXAMPLE.INVALID'), dict(row_number=None)])
        self.assertEqual(self.env['sync_discord_customers'](data, 'fixture'), {'ok': True, 'customers_synced': 1})
        self.admin.assert_called_once_with('fixture')
        calls = self.cur.execute.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[0], 'update discord_customer_staging set active=false')
        self.assertIn('on conflict(source_ref)', calls[1].args[0])
        self.assertNotIn('customer_identity_map', calls[1].args[0])
        self.assertEqual(calls[1].args[1][:5], ('MASTER_CUSTOMER:2', '123456789012345678', None, None, 'a@example.invalid'))
        self.conn.commit.assert_called_once()

    def test_denial_before_db(self):
        self.admin.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.env['sync_discord_customers'](NS(customers=[]), 'denied')
        self.db.assert_not_called()

    def test_write_failure_no_explicit_commit(self):
        self.cur.execute.side_effect = [None, RuntimeError('fixture')]
        with self.assertRaises(RuntimeError):
            self.env['sync_discord_customers'](NS(customers=[dict(row_number=2)]), 'fixture')
        self.conn.commit.assert_not_called()
