"""Exercise the production undo methods without importing unavailable Pydantic.

Only the surrounding stores/transport are injected. No socket or model is opened.
Full RuntimeContainer integration still requires Phase B's dependencies.
"""
import ast
import itertools
from pathlib import Path
import types
from typing import Optional
import unittest
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
source = ast.parse((ROOT / 'src/assistant_runtime/runtime_container.py').read_text())
original = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == 'RuntimeContainer')
methods = [node for node in original.body if isinstance(node, ast.FunctionDef)
           and node.name in ('_undo_last', '_handle_undo_result', '_handle_action_result')]
namespace = {'Optional': Optional}
ast_module = ast.Module(body=[ast.ClassDef(name='RuntimeMethods', bases=[], keywords=[], body=methods, decorator_list=[])], type_ignores=[])
exec(compile(ast.fix_missing_locations(ast_module), str(ROOT / 'src/assistant_runtime/runtime_container.py'), 'exec'), namespace)


class UndoTests(unittest.TestCase):
    def setUp(self):
        self.runtime = namespace['RuntimeMethods']()
        self.record = types.SimpleNamespace(undo_token='token-1', task_id='task-1', client_id='terminal',
            conversation_id='conversation', root_task_id='root', parent_task_id=None,
            revision=1, action_name='ui.openPanel')
        self.runtime.undo_manager = MagicMock()
        self.runtime.undo_manager.get_undo.return_value = self.record
        self.runtime.task_manager = MagicMock()
        self.runtime._pending_undo = {}
        self.runtime._undo_providers_by_task = {'task-1': 'provider'}
        self.runtime._resolve_action_provider = MagicMock(return_value=('provider', ''))
        self.runtime._error = lambda code, text, task_id, **kwargs: {'type': 'task.error', 'payload': {'errorCode': code}}
        sequence = itertools.count()
        self.runtime._new_request_id = lambda prefix: prefix + str(next(sequence))
        self.runtime._record_lifecycle = MagicMock()

    def request(self):
        return self.runtime._undo_last('terminal', 'task-1', 'user-undo-1')

    def result(self, invoke, success=True, provider='provider', **payload):
        return self.runtime._handle_action_result({'correlationId': invoke['requestId'],
            'payload': {'taskId': 'task-1', 'actionName': 'undo.ui.openPanel', 'success': success, **payload}}, provider)

    def test_undo_routes_to_original_provider_and_waits_for_actual_result(self):
        invoke = self.request()
        self.assertEqual(invoke['_targetClientId'], 'provider')
        self.assertEqual(invoke['type'], 'action.invoke')
        self.assertEqual(invoke['payload']['actionName'], 'undo.ui.openPanel')
        self.runtime.task_manager.record_undo.assert_not_called()
        self.runtime.undo_manager.consume_undo.assert_not_called()
        response = self.result(invoke)
        self.assertEqual(response['type'], 'task.undo.ack')
        self.assertEqual(response['_targetClientId'], 'terminal')
        self.assertEqual(response['correlationId'], 'user-undo-1')
        self.runtime.task_manager.record_undo.assert_called_once_with('task-1')

    def test_provider_failure_cannot_report_undone_or_consume_record(self):
        response = self.result(self.request(), success=False)
        self.assertEqual(response['type'], 'task.error')
        self.runtime.task_manager.record_undo.assert_not_called()
        self.runtime.undo_manager.consume_undo.assert_not_called()

    def test_pending_undo_and_duplicate_result_do_not_repeat_execution(self):
        invoke = self.request()
        self.assertEqual(self.request()['type'], 'task.error')
        self.result(invoke)
        self.assertIsNone(self.result(invoke))
        self.runtime.task_manager.record_undo.assert_called_once()

    def test_other_provider_and_mismatched_task_cannot_complete_undo(self):
        invoke = self.request()
        self.assertIsNone(self.result(invoke, provider='attacker'))
        self.assertIsNone(self.result(invoke, taskId='other-task'))
        self.runtime.task_manager.record_undo.assert_not_called()
        self.assertTrue(self.runtime._pending_undo)

    def test_newer_record_is_not_consumed_by_older_undo_result(self):
        invoke = self.request()
        self.runtime.undo_manager.get_undo.return_value = types.SimpleNamespace(undo_token='token-2')
        self.result(invoke)
        self.runtime.undo_manager.consume_undo.assert_not_called()

    def test_replaced_or_missing_provider_is_rejected(self):
        self.runtime._resolve_action_provider.return_value = ('other-provider', '')
        self.assertEqual(self.request()['type'], 'task.error')
        self.assertEqual(self.runtime._pending_undo, {})


if __name__ == '__main__':
    unittest.main()
