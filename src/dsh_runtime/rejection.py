"""Classify an explicit subscription HTTP 400 before any model event.

Only public categories and counters leave this module, never error text.
Recovery uses the normal verified native checkpoint, not a transport retry.
"""
import json
import re


_GENERIC = {'', 'error', 'unknown', 'unknown_error', 'unsupported', 'invalid_request',
            'invalid_request_error', 'bad_request', 'bad_request_error', '400', 'http_400'}
_TRANSIENT = {'server_error', 'service_unavailable_error', 'server_is_overloaded',
              'temporarily_unavailable', 'overloaded', 'request_timeout', 'timeout'}
_GENERIC_TEXT = re.compile(
    r'(?:(?:http\s+)?400[:\s-]*)?(?:bad request|invalid request(?: error)?|unknown(?: error)?'
    r'|unsupported|request rejected|an error occurred)?[.!]?', re.I)
_TRANSIENT_TEXT = re.compile(
    r'(?:server error|service (?:temporarily )?unavailable|temporarily unavailable|request timed out|'
    r'(?:the )?server (?:is )?overloaded|please try again(?: later)?)[.!]?', re.I)


def _category(document):
    if isinstance(document, str):
        document = {'message': document}
    if not isinstance(document, dict):
        return 'unrecognized_body'
    error = document.get('error')
    if error is None:
        error = {}
    if isinstance(error, str):
        error = {'message': error}
    if not isinstance(error, dict):
        return 'unrecognized_body'
    parts = [document, error]
    if any(k in d for d in parts for k in ('output', 'usage', 'response', 'choices', 'tool_calls')):
        return 'possible_output'
    labels = [v for d in parts for k in ('type', 'code') if (v := d.get(k)) is not None]
    messages = [v for d in parts for k in ('message', 'detail', 'reason', 'description')
                if (v := d.get(k)) is not None]
    if not all(isinstance(v, str) for v in labels + messages):
        return 'structured_error'
    labels = {v.strip().lower() for v in labels}
    messages = [v.strip() for v in messages if v.strip()]
    if any(re.search(r'policy|moderation|content.filter|safety|permission|unauthori[sz]ed|forbidden',
                     v, re.I) for v in [*labels, *messages]):
        return 'policy_or_access'
    params = [d.get('param') for d in parts if d.get('param')]
    if params:
        return 'explicit_parameter'
    if not labels <= _GENERIC | _TRANSIENT:
        return 'specific_error'
    if any(not (_GENERIC_TEXT.fullmatch(v) or _TRANSIENT_TEXT.fullmatch(v)) for v in messages):
        return 'specific_message'
    # Do not mistake an alternate structured validation envelope for an empty rejection.
    known = {'error', 'type', 'code', 'param', 'message', 'detail', 'reason', 'description',
             'status', 'status_code', 'headers', 'request_id', 'event_id', 'sequence_number'}
    if any(d.keys() - known for d in parts):
        return 'unrecognized_body'
    if labels & _TRANSIENT or any(_TRANSIENT_TEXT.fullmatch(v) for v in messages):
        return 'transient_rejection'
    return 'unspecified_rejection'


def _prior_recovery(journal, body_sha256):
    """Durable, per exact projected request, including after host restart."""
    try:
        with journal.open('rb') as stream:
            for line in stream:
                event = json.loads(line)
                if event.get('event') != 'provider_error' or event.get('status') != 400:
                    continue
                diagnostic = (event.get('failure') or {}).get('diagnostic') or {}
                if diagnostic.get('body_sha256') == body_sha256:
                    return True
    except (OSError, ValueError, AttributeError):
        return None
    return False


def rejected_request(raw, journal, body_sha256):
    try:
        document = json.loads(raw)
        form = 'json'
    except (ValueError, RecursionError):
        document = raw.decode('utf-8', errors='replace').strip()
        form = 'text' if document else 'empty'
    category = _category(document)
    recovery = 'not_eligible'
    if category in {'unspecified_rejection', 'transient_rejection'}:
        prior = _prior_recovery(journal, body_sha256)
        recovery = {None: 'unverified_journal', True: 'already_attempted',
                    False: 'retry_full_request_once'}[prior]
    return {'rejection': category, 'response_bytes': len(raw), 'format': form,
            'body_sha256': body_sha256, 'recovery': recovery}
