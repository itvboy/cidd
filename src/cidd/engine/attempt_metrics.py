"""Provider-neutral attempt telemetry; never used as worker input."""
from cidd.providers.base import LLMProviderError


def failure_kind(error, diagnostic):
    if error is None:
        return None
    if diagnostic is not None:
        return 'validation'
    if isinstance(error, LLMProviderError):
        return 'provider'
    return 'internal'


def summarize_attempts(results):
    """Summarize recorded attempts only; missing token counts stay explicit."""
    histories = [r['attempts'] for r in results if r.get('attempts')]
    attempts = [a for h in histories for a in h]
    retried = [r for r in results if len(r.get('attempts', [])) > 1]
    recovered = sum(r['status'] == 'GENERATED' for r in retried)
    summary = {
        'recorded_contracts': len(histories),
        'attempt_count': len(attempts),
        'first_attempt_successes': sum(h[0]['status'] == 'GENERATED' for h in histories),
        'retried_contracts': len(retried),
        'recovered_contracts': recovered,
        'unrecovered_retried_contracts': len(retried) - recovered,
        'elapsed_seconds': round(sum(a['elapsed_seconds'] for a in attempts), 4),
    }
    for key in ('input_tokens', 'output_tokens'):
        summary[key] = sum(a[key] for a in attempts if a[key] is not None)
        summary[key + '_complete'] = all(a[key] is not None for a in attempts)
    return summary
