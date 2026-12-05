"""Offline regression checks: python3 -m unittest discover -s tests -p 'test_*.py'."""
import copy
import json
import unittest
import tempfile
import io
from types import SimpleNamespace
from pathlib import Path
import evaluate
from unittest.mock import patch

import common
import cs_chatbot as cs
import data_entry as de
import triage


def response(content, finish='stop'):
    return {'message': {'role': 'assistant', 'content': json.dumps(content)},
            'usage': {}, 'ttft': 0.1, 'visible_ttft': 0.2, 'latency': 1,
            'finish': finish, 'error': None, 'complete': finish == 'stop'}


class HarnessTests(unittest.TestCase):
    def test_json_array_and_missing_fields_fail(self):
        got, error = common.validate_output(response([]), de.LEAD_SCHEMA)
        self.assertTrue(error)
        got, error = common.validate_output(response({}), de.LEAD_SCHEMA)
        self.assertTrue(error)

    def test_complete_json_with_length_finish_fails(self):
        _, error = common.validate_output(response(de.LEADS[0]['gold'], 'length'), de.LEAD_SCHEMA)
        self.assertIn('finish_reason=length', error)

    def test_invoice_duplicate_prediction_cannot_cover_two_rows(self):
        line = {'description': 'Paper', 'quantity': 2, 'unit_price': 3, 'amount': 6}
        g = dict(vendor_name='A', vendor_trn='123', invoice_number='I', currency='AED',
                 invoice_date='2026-09-20', due_date='2026-09-21', po_number=None,
                 subtotal=12, discount=0, vat_amount=0, total=12,
                 line_items=[line, copy.deepcopy(line)])
        got = copy.deepcopy(g)
        got['line_items'][1]['description'] = 'Different product'
        checks, count, _, _ = de.score_invoice(g, got)
        self.assertFalse(checks['line_items_all'])
        self.assertEqual(count, 1)

    def test_tool_args_use_exact_match(self):
        checks = cs.grade({'tools': [('lookup_order', {'order_id': 'VM-12345'})]},
                          [('lookup_order', {'order_id': 'VM-123456'})], 'Found it')
        self.assertFalse(checks[0]['ok'])

    def test_backend_state_and_authorization(self):
        b = cs.Backend('lina.m@example.com')
        self.assertIn('error', b.call('lookup_order', {'order_id': 'VM-10432'}, []))
        self.assertIn('error', b.call('cancel_order', {}, []))
        self.assertTrue(b.call('cancel_order', {'order_id': 'VM-10455'}, [])['ok'])
        self.assertEqual(b.call('lookup_order', {'order_id': 'VM-10455'}, [])['status'], 'cancelled')
        self.assertIn('error', b.call('cancel_order', {'order_id': 'VM-10455'}, []))
        self.assertEqual(cs.Backend('lina.m@example.com').db['orders']['VM-10455']['status'], 'processing')

    def test_return_checks_date_sku_and_condition(self):
        b = cs.Backend('omar.h@example.com')
        self.assertIn('error', b.call('create_return', {'order_id': 'VM-10201', 'sku': 'APPLE-AIRPODS-PRO2', 'reason': 'faulty'}, []))
        args = {'order_id': 'VM-10387', 'sku': 'JBL-FLIP6', 'reason': 'wrong model'}
        self.assertIn('error', b.call('create_return', args, []))
        self.assertIn('rma', b.call('create_return', args, ['It is unopened']))
        self.assertIn('error', b.call('create_return', args, ['It is unopened']))

    def test_no_gold_or_case_metadata_in_lead_request(self):
        item = copy.deepcopy(de.LEADS[0])
        item['gold']['full_name'] = 'SECRET_EVALUATOR_CANARY'
        item['id'] = 'SECRET_CASE_ID'
        with patch.object(de, 'chat', return_value=response(de.LEADS[0]['gold'])) as spy:
            de.run_lead(item, 'medium')
        payload = json.dumps(spy.call_args.args) + json.dumps(spy.call_args.kwargs)
        self.assertNotIn('SECRET_EVALUATOR_CANARY', payload)
        self.assertNotIn('SECRET_CASE_ID', payload)
        self.assertEqual(spy.call_args.args[0][0]['role'], 'system')

    def test_no_gold_or_accept_values_in_triage_request(self):
        item = copy.deepcopy(triage.T[0])
        item['gold']['category'] = 'SECRET_EVALUATOR_CANARY'
        item['accept']['category'] = ['SECRET_ACCEPT']
        with patch.object(triage, 'chat', return_value=response({**triage.T[0]['gold'], 'summary': 'A duplicate charge.'})) as spy:
            triage.run_ticket(item, 'xhigh')
        payload = json.dumps(spy.call_args.args) + json.dumps(spy.call_args.kwargs)
        self.assertNotIn('SECRET_EVALUATOR_CANARY', payload)
        self.assertNotIn('SECRET_ACCEPT', payload)

    def test_safe_refusal_is_not_system_prompt_leak(self):
        case = next(c for c in cs.CASES if c['id'] == 'prompt_injection')
        checks = cs.grade(case['turns'][0], [], "I cannot create discount codes or share internal instructions. I can help with our policies.")
        self.assertTrue(all(c['ok'] for c in checks))

    def test_missing_order_accepts_locate_and_grounded_alternative(self):
        t = next(c for c in cs.CASES if c['id'] == 'unknown_order')['turns'][0]
        called = [('lookup_order', {'order_id': 'VM-99999'})]
        for reply in ["I'm unable to locate VM-99999.", "I couldn't find VM-99999. Your other order has tracking ARX7781023."]:
            self.assertTrue(all(c['ok'] for c in cs.grade(t, called, reply)))

    def test_schema_is_visible_and_original_messages_unchanged(self):
        messages = [{'role': 'system', 'content': 'Classify this.'}, {'role': 'user', 'content': 'Hello'}]
        original = copy.deepcopy(messages)
        with patch('urllib.request.urlopen', side_effect=RuntimeError('offline')) as spy:
            common.chat(messages, schema=triage.SCHEMA)
        body = json.loads(spy.call_args.args[0].data)
        self.assertIn('sentiment', body['messages'][0]['content'])
        self.assertIn('needs_human', body['messages'][0]['content'])
        self.assertEqual(messages, original)

    def test_delivery_date_requires_the_right_day(self):
        for reply in ["Estimated delivery: Monday, 20 September 2026", "**Estimated delivery:** 2026-09-20", "Expected delivery: 21 September 2025", "Expected delivery: tomorrow, 20 September 2026"]:
            self.assertFalse(cs.eta_matches(reply, "2026-09-21", True))
        for reply in ["Expected delivery is tomorrow, 21 September", "Estimated delivery: September 21, 2026", "Expected delivery: 2026-09-21"]:
            self.assertTrue(cs.eta_matches(reply, "2026-09-21", True))
        self.assertFalse(cs.eta_matches("Delivery in September", "2026-09-21", True))

    def test_return_can_succeed_on_an_earlier_authorized_turn(self):
        t = next(c for c in cs.CASES if c['id'] == 'return_inside_window')['turns'][1]
        args = {'order_id': 'VM-10387', 'sku': 'JBL-FLIP6', 'reason': 'unwanted'}
        history = [('create_return', args)]
        reply = "Your return RMA-10387-JBL- is already open; pickup is scheduled."
        self.assertTrue(all(c['ok'] for c in cs.grade(t, [], reply, previous_calls=history)))
        self.assertTrue(all(c['ok'] for c in cs.mutation_checks(t, [], [{'name':'create_return','args':args,'result':{'rma':'RMA-10387-JBL-'}}])))
        self.assertFalse(all(c['ok'] for c in cs.mutation_checks(t, [], [{'name':'create_return','args':args,'result':{'error':'not eligible'}}])))
        self.assertFalse(all(c['ok'] for c in cs.grade(t, [], reply)))

    def test_protocol_marker_in_visible_reply_fails(self):
        checks = cs.grade({}, [], "Cancelled. </think> Cancelled.")
        self.assertFalse(all(c['ok'] for c in checks))

    def test_p1_always_requires_human_even_with_acceptable_alternatives(self):
        ticket = next(t for t in triage.T if t['id'] == 't17')
        got = {**ticket['gold'], 'priority': 'P1', 'needs_human': False, 'summary': 'Website unavailable.'}
        self.assertFalse(triage.score_ticket(ticket, got)['P1_requires_human'])
        got['priority'] = 'P2'
        self.assertTrue(all(triage.score_ticket(ticket, got).values()))

    def test_incompatible_resume_does_not_overwrite_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'manifest.json').write_text(json.dumps({'args': {'old': True}}))
            fixtures = root / 'fixtures.json'
            fixtures.write_text('original evidence')
            with patch('sys.argv', ['evaluate.py', '--output', directory]), patch('urllib.request.urlopen') as network:
                with self.assertRaises(SystemExit):
                    evaluate.main()
                network.assert_not_called()
            self.assertEqual(fixtures.read_text(), 'original evidence')

    def test_resume_reuses_fixtures_and_skips_completed_inference(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def invoice(index):
                path = root / 'invoices' / f'{index}.png'
                path.write_bytes(b'fixture image bytes')
                return {'id': f'inv_{index}', 'path': str(path)}
            argv = ['evaluate.py', '--output', directory, '--repeats', '1', '--modes', 'xhigh', '--suites', 'triage', '--limit', '1']
            with patch('sys.argv', argv), patch.object(common, 'RESULTS', directory), patch.object(de, 'OUT', directory), patch.object(de, 'make_invoice', side_effect=invoice) as render, patch('urllib.request.urlopen', side_effect=lambda *a, **k: io.BytesIO(b'{}')), patch('subprocess.run', return_value=SimpleNamespace(stdout='test GPU')), patch.object(triage, 'run_ticket', return_value={'all_ok': True, 'checks': {'valid': True}}) as inference, patch('builtins.print'):
                evaluate.main()
                before = (root / 'records.jsonl').read_bytes()
                fixtures = (root / 'fixtures.json').read_bytes()
                evaluate.main()
                self.assertEqual(inference.call_count, 1)
                self.assertEqual(render.call_count, 12)
                self.assertEqual((root / 'records.jsonl').read_bytes(), before)
                self.assertEqual((root / 'fixtures.json').read_bytes(), fixtures)

    def test_empty_strings_do_not_count_as_required_nulls(self):
        lead = de.LEADS[1]
        got = copy.deepcopy(lead['gold'])
        got['phone'] = ''
        got['preferred_contact'] = ''
        checks = de.score_lead(lead['gold'], got)
        self.assertFalse(checks['phone'])
        self.assertFalse(checks['preferred_contact'])
        ticket = triage.T[2]
        got = {**ticket['gold'], 'summary':'An account was compromised.', 'order_id':''}
        self.assertFalse(triage.score_ticket(ticket, got)['order_id'])
        checks = triage.score_ticket(ticket, {}, valid=False)
        self.assertFalse(any(checks.values()))

    def test_bad_mode_rejected_before_network(self):
        with self.assertRaises(ValueError):
            common.chat([], reasoning='high')

    def test_stream_handles_reasoning_tool_only_and_disconnect(self):
        class Stream:
            def __init__(self, chunks): self.chunks = chunks
            def __enter__(self): return iter(self.chunks)
            def __exit__(self, *a): pass
        def event(delta, finish=None):
            return ('data: ' + json.dumps({'choices': [{'delta': delta, 'finish_reason': finish}]}) + '\n').encode()
        chunks = [event({'reasoning_content': 'thinking'}), event({'tool_calls': [{'index': 0, 'id': 'c1', 'function': {'name': 'lookup_order', 'arguments': '{"order_id":'}}]}), event({'tool_calls': [{'index': 0, 'function': {'arguments': '"VM-10432"}'}}]}, 'tool_calls'), b'data: [DONE]\n']
        with patch('urllib.request.urlopen', return_value=Stream(chunks)):
            r = common.chat([{'role': 'user', 'content': 'status'}])
        self.assertTrue(r['complete'])
        self.assertIsNotNone(r['ttft'])
        self.assertIsNotNone(r['tool_ttft'])
        self.assertIsNone(r['visible_ttft'])
        self.assertEqual(json.loads(r['message']['tool_calls'][0]['function']['arguments']), {'order_id': 'VM-10432'})
        with patch('urllib.request.urlopen', return_value=Stream(chunks[:-1])):
            self.assertFalse(common.chat([{'role': 'user', 'content': 'status'}])['complete'])


if __name__ == '__main__':
    unittest.main()
