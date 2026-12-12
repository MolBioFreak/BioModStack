"""Known helper codes survive transport and preload; untrusted prose does not."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from services.remote_execution import transport as codes
from services.remote_execution import preloading, transport


def test_known_code_has_safe_actionable_message():
    assert codes.HELPER_FAILURE_MESSAGES
    for code in sorted(codes.HELPER_FAILURE_MESSAGES):
        envelope = json.dumps({'state': 'failed', 'error': code})
        assert codes.helper_failure_code(envelope) == code
        error = transport.RemoteHelperError(code)
        assert isinstance(error, transport.RemoteTransportError)
        assert error.code == code
        message = preloading.failure_message(error, 'verifying')
        assert code in message
        assert 'Preload failed during' not in message


def test_only_bounded_exact_final_envelope_is_accepted():
    for value in [
        '', 'SECRET worker log /private/file', 'null', '[]',
        '{"state":"failed","error":"not_a_known_code"}',
        '{"state":"success","error":"request_too_large"}',
        '{"state":"failed","error":"request_too_large","path":"SECRET"}',
        '{"state":"failed","error":["request_too_large"]}',
        '{"state":"failed","error":"bad","error":"request_too_large"}',
        '{"state":"failed","error":"request_too_large"}\nUNTRUSTED',
        '{"state":"failed","error":"request_too_large"}' + ' ' * 600 + 'x',
    ]:
        assert codes.helper_failure_code(value) is None


@pytest.mark.asyncio
async def test_transport_to_persisted_message_discards_stderr_secrets(monkeypatch):
    async def run(*args, **kwargs):
        return transport.CommandResult(1, '', 'SECRET/path?token=private\n' + json.dumps(
            {'state': 'failed', 'error': 'document_identity_mismatch'}))
    monkeypatch.setattr(transport, '_run', run)
    monkeypatch.setattr(transport, '_ssh_base', lambda _: ['ssh', 'fixture'])
    connection = SimpleNamespace(provision_operation_id=None)
    with pytest.raises(transport.RemoteHelperError) as caught:
        await transport.run_remote(connection, ['python3', 'fixture-helper'])
    assert caught.value.code == 'document_identity_mismatch'
    assert 'SECRET' not in str(caught.value)
    assert 'SECRET' not in preloading.failure_message(caught.value, 'verifying')


@pytest.mark.asyncio
async def test_authentication_failure_wins_over_a_fake_helper_envelope(monkeypatch):
    async def run(*args, **kwargs):
        return transport.CommandResult(255, '', json.dumps({'state': 'failed', 'error': 'request_too_large'}))
    monkeypatch.setattr(transport, '_run', run)
    monkeypatch.setattr(transport, '_ssh_base', lambda _: ['ssh', 'fixture'])
    with pytest.raises(transport.RemoteConnectionError):
        await transport.run_remote(SimpleNamespace(provision_operation_id=None), ['true'])


def test_cancellation_and_unknown_errors_keep_existing_behavior():
    cancelled = preloading.failure_message(asyncio.CancelledError(), 'verifying')
    assert 'interrupted' in cancelled.lower() and 'retry' in cancelled.lower()
    message = preloading.failure_message(transport.RemoteTransportError('SECRET/path'), 'verifying')
    assert 'verifying' in message.lower() and 'retry' in message.lower()
    assert 'SECRET' not in message
    with pytest.raises(ValueError):
        transport.RemoteHelperError('unknown')


def test_request_diagnostics_match_both_producing_helpers():
    from tools.bms_artifact_cache import REQUEST_CODES as cache_codes
    from tools.bms_hf_transfer import SAFE_ERROR_CODES as hf_codes
    from tools.bms_managed_runtime import REQUEST_CODES as managed_codes
    declared = set(cache_codes) | set(managed_codes) | set(hf_codes)
    assert set(transport.HELPER_FAILURE_MESSAGES) == declared
    assert set(transport._HELPER_FAILURE_ADVICE) == declared
    assert all(isinstance(message, str) and message.strip()
               for message in transport.HELPER_FAILURE_MESSAGES.values())
    # Shared declarations must not silently disagree across the two helpers.
    assert all(cache_codes[code] == managed_codes[code]
               for code in set(cache_codes) & set(managed_codes))
