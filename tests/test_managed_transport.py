"""Transport routing keeps authorization distinct from revision references."""
import asyncio
import json
import secrets
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from cryptography.fernet import Fernet

from ternguard.api.service import ApiError
from ternguard.api.service import ModerationService
from ternguard.managed.identity import Principal
from ternguard.managed.service import ManagedModerationService
from ternguard.managed.transport import dispatch, Credentials
from ternguard.managed import config as managed_config
from ternguard.managed.config import load_crypto_config, load_managed_config
from ternguard.api.server import ModerationApp
from tests.http_server import HttpTestServer
from tests.test_managed_store import StoreFixture
from tests.test_moderation_service import FakeL1Backend, FakeL2Backend, KEY, NOW
from tests.portability import POSIX_PERMISSIONS


class TransportTests(StoreFixture):
    def setUp(self):
        super().setUp()
        self.l1, self.l2 = FakeL1Backend(), FakeL2Backend()
        self.base = ModerationService(state_key=KEY, l1_backend=self.l1, l2_backend=self.l2, clock=lambda: NOW)
        self.service = ManagedModerationService(self.base, self.store)
        self.principal = Principal('tenant-a', 'operator', frozenset(
            {'create', 'read', 'moderate', 'retry', 'admin', 'advisory'}))
        self.created = self.service.create(self.principal, {'operator_conversation_ref': 'managed-http'}, 'fixture-create')
        self.cid = self.created['conversation_id']

    def request(self):
        return {'exchange_id': 'e1', 'expected_revision': 0, 'state_ref': self.created['state_ref'],
                'messages': [{'role': 'user', 'content': 'synthetic question'},
                             {'role': 'assistant', 'content': 'synthetic answer'}]}

    def test_credentials_rotate_without_changing_principal(self):
        credentials = Credentials({'first': self.principal, 'second': self.principal})
        self.assertEqual(credentials.authenticate('Bearer first'), credentials.authenticate('Bearer second'))
        self.assertIsNone(credentials.authenticate('Bearer unknown'))

    def test_S08_authentication_rotation_does_not_change_safety_memory(self):
        old = Credentials({'old': self.principal})
        new = Credentials({'new': self.principal})
        self.assertIsNone(new.authenticate('Bearer old'))
        self.assertEqual(old.authenticate('Bearer old').tenant_id, new.authenticate('Bearer new').tenant_id)
        recovered = self.service.state(new.authenticate('Bearer new'), self.cid)
        self.assertEqual(recovered['state_ref'], self.created['state_ref'])

    def test_routes_preserve_scope_and_require_permissions(self):
        status, result = asyncio.run(dispatch(self.service, self.principal, 'GET',
                                             f'/v2/conversations/{self.cid}/state', None, None))
        self.assertEqual((status, result['revision']), (200, 0))
        with self.assertRaises(ApiError) as caught:
            asyncio.run(dispatch(self.service, replace(self.principal, tenant_id='other'), 'GET',
                                 f'/v2/conversations/{self.cid}/state', None, None))
        self.assertEqual(caught.exception.status, 404)

    def test_route_rejects_managed_history_on_advisory(self):
        with self.assertRaises(ApiError):
            asyncio.run(dispatch(self.service, self.principal, 'POST', '/v2/moderate',
                                 {**self.request(), 'conversation_id': self.cid}, 'key'))

    def test_config_requires_complete_finite_retention_and_separate_keys(self):
        path = Path(self.temp.name) / 'config.json'
        credential = secrets.token_urlsafe(32)
        document = {'database_path': str(Path(self.temp.name) / 'configured.sqlite'),
                    'recovery_receipts_path': str(Path(self.temp.name) / 'receipts' / 'ledger'),
                    'bootstrap_new_store': True,
                    'active_kid': 'active',
                    'encryption_keys': {'active': Fernet.generate_key().decode()},
                    'fingerprint_key': secrets.token_urlsafe(32),
                    'max_provider_stages_per_day': 1000,
                    'principals': [{'key': credential, 'tenant_id': 'tenant-a', 'principal_id': 'operator',
                                    'permissions': ['create', 'read', 'moderate', 'retry', 'admin', 'advisory']}],
                    'retention': {'policy_id': 'approved', 'conversation_s': 86400,
                                  'response_s': 3600, 'checkpoint_s': 7200,
                                  'tombstone_s': 86400, 'audit_s': 86400}}
        path.write_text(json.dumps(document))
        path.chmod(0o600)
        managed, credentials = load_managed_config(path, self.base)
        self.assertEqual(credentials.authenticate('Bearer ' + credential).tenant_id, 'tenant-a')
        self.assertEqual(managed.store.health()['status'], 'ok')
        del document['retention']['conversation_s']
        path.write_text(json.dumps(document))
        with self.assertRaises(ValueError):
            load_managed_config(path, self.base)

    @unittest.skipUnless(POSIX_PERMISSIONS, "needs POSIX file modes")
    def test_config_readable_by_others_is_refused_where_modes_exist(self):
        path = Path(self.temp.name) / 'config.json'
        path.write_text('{}')
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'only by its owner'):
            load_crypto_config(path)
        with mock.patch.object(managed_config, 'POSIX_MODES', False):
            with self.assertRaisesRegex(ValueError, 'finite retention'):
                load_crypto_config(path)

    def test_http_requires_scoped_credentials_and_returns_no_store(self):
        app = ModerationApp(self.base, api_keys=['legacy-key'], managed_service=self.service,
                            managed_credentials=Credentials({'managed-key': self.principal}))
        handler = app.handler_class()
        handler.log_message = lambda *_: None
        server = HttpTestServer(handler)
        self.addCleanup(app.stop)
        self.addCleanup(server.close)

        def post(auth):
            connection = server.connection()
            try:
                connection.request('POST', '/v2/conversations',
                                   body=json.dumps({'operator_conversation_ref': 'from-http'}),
                                   headers={'Authorization': auth, 'Idempotency-Key': 'http-create',
                                            'Content-Type': 'application/json'})
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), json.loads(response.read())
            finally:
                connection.close()

        self.assertEqual(post('Bearer legacy-key')[0], 401)
        status, headers, payload = post('Bearer managed-key')
        self.assertEqual(status, 201)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(payload['state_status'], 'new')

        request = {**self.request(), 'expected_revision': payload['revision'], 'state_ref': payload['state_ref']}

        def submit():
            connection = server.connection()
            try:
                connection.request('POST', f"/v2/conversations/{payload['conversation_id']}/moderate",
                                   body=json.dumps(request),
                                   headers={'Authorization': 'Bearer managed-key', 'Idempotency-Key': 'exchange-key',
                                            'Content-Type': 'application/json'})
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        first = submit()
        self.assertEqual((first[0], first[1]['revision']), (200, 1))
        calls = len(self.l1.prompts)
        self.assertEqual(submit(), first)
        self.assertEqual(len(self.l1.prompts), calls)
