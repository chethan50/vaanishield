"""Offline latency probe: real temporary SQLite, a provider with fixed simulated delay.

Run with the project's virtualenv: python -m reports.benchmark_assistant_latency
No real provider or speech API is called. No application database is opened.
"""
import json
import logging
import statistics
import time
from contextlib import closing
from backend.test_llm_integration import LLMOrchestrationTests, make_request
from services import database
from services.assistant_service import AssistantOrchestrator
from services.llm_adapters import MockLLMProvider
from services.llm_interfaces import LLMResponse, LLMToolCall


def measure():
    fixture = LLMOrchestrationTests()
    fixture.setUp()
    durations, counts, stage_totals = [], [], {}
    logger = logging.getLogger('services.assistant_service')
    old_level = logger.level
    class Capture(logging.Handler):
        def emit(self, record):
            message = record.getMessage()
            if 'assistant_execution_trace ' not in message:
                return
            event = json.loads(message.split('assistant_execution_trace ',1)[1])
            if event.get('event') == 'assistant_stage_timing':
                by_turn = stage_totals.setdefault(event['correlation_id'], {})
                stage = event['stage']
                by_turn[stage] = by_turn.get(stage,0) + event['duration_ms']
    handler = Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        with closing(database.get_connection()) as conn:
            customer = conn.execute('SELECT customer_id FROM customers WHERE customer_key=?',('demo-arjun',)).fetchone()[0]
            conn.execute('INSERT INTO accounts(customer_id,account_number,account_type,balance) VALUES (?,?,?,?)',
                         (customer,'OFFLINE-BENCHMARK','SAVINGS',100))
            account = conn.execute('SELECT account_id FROM accounts WHERE customer_id=?',(customer,)).fetchone()[0]
            conn.executemany('INSERT INTO transactions(account_id,transaction_type,amount,merchant,status,transaction_date) VALUES (?,?,?,?,?,?)',
                             [(account,'DEBIT',index+1,'Synthetic merchant','SUCCESS',f'2026-10-{index%28+1:02d}') for index in range(100)])
            conn.commit()
        class DelayedProvider(MockLLMProvider):
            def generate(self, *args, **kwargs):
                time.sleep(0.04)
                return super().generate(*args, **kwargs)
        for _ in range(7):
            provider = DelayedProvider([
                LLMResponse(tool_calls=(LLMToolCall('get_recent_transactions', {'limit':5}, 'recent-1'),)),
                LLMResponse(text='Retrieved the requested records.'),
            ])
            orchestrator = AssistantOrchestrator(llm_provider=provider)
            started = time.perf_counter()
            response = orchestrator.process_turn(fixture.principal, make_request('List my last 5 transactions.'))
            durations.append(round((time.perf_counter()-started)*1000, 2))
            counts.append(len(provider.requests))
            assert len(response.tool_results[0].data['result']) == 5
        stages = {stage for values in stage_totals.values() for stage in values}
        medians = {stage:round(statistics.median([values.get(stage,0) for values in stage_totals.values()]),2) for stage in sorted(stages)}
        return {'samples_ms':durations, 'median_ms':round(statistics.median(durations),2),
                'provider_calls_per_turn':counts, 'simulated_provider_delay_ms':40,
                'median_stage_totals_ms':medians, 'live_provider':False,
                'tool_result':'real_customer_scoped_temporary_SQLite', 'transaction_rows':100, 'samples':7}
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        fixture.tearDown()

if __name__ == '__main__':
    print(json.dumps(measure(), indent=2))
