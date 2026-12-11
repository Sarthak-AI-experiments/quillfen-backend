"""Nova Sonic credentials (app.services.screening_live._fresh_credentials_resolver).

Regression for the 2026-09-07 outage: credentials were snapshotted into
os.environ, boto3's chain then read that snapshot back (environment beats the
instance role), and every interview for 17 hours died with
ExpiredTokenException. Pure logic — boto3 is faked, no network.
"""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import screening_live as sl  # noqa: E402

_ENV = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")


class _RoleCreds:
    """What botocore hands back for an instance role: frozen snapshot + expiry."""

    def __init__(self, key, token):
        self.key, self.token, self._expiry_time = key, token, None

    def get_frozen_credentials(self):
        return SimpleNamespace(access_key=self.key, secret_key="secret-" + self.key, token=self.token)


def _fake_boto3_chain(role_sequence, monkeypatch):
    """Mimics boto3's resolution order: environment variables win over the role."""
    import boto3
    it = iter(role_sequence)

    class _Session:
        def get_credentials(self):
            if os.environ.get("AWS_ACCESS_KEY_ID"):
                return _RoleCreds(os.environ["AWS_ACCESS_KEY_ID"], os.environ.get("AWS_SESSION_TOKEN"))
            return next(it)

    monkeypatch.setattr(boto3, "Session", lambda: _Session())


def _identity(resolver):
    async def go():
        try:
            return await resolver.get_identity(properties={})
        except TypeError:
            return await resolver.get_identity({})
    return asyncio.run(go())


@pytest.fixture
def clean_env(monkeypatch):
    for k in _ENV:
        monkeypatch.delenv(k, raising=False)


def test_each_stream_sees_the_role_token_current_at_that_moment(clean_env, monkeypatch):
    _fake_boto3_chain([_RoleCreds("AKIA-HOUR-1", "tok-1"), _RoleCreds("AKIA-HOUR-7", "tok-7")], monkeypatch)
    first = _identity(sl._fresh_credentials_resolver())
    second = _identity(sl._fresh_credentials_resolver())
    assert first.access_key_id == "AKIA-HOUR-1" and first.session_token == "tok-1"
    # the old code returned tok-1 here forever: the rotated role token must win
    assert second.access_key_id == "AKIA-HOUR-7" and second.session_token == "tok-7"


def test_never_writes_credentials_into_the_process_environment(clean_env, monkeypatch):
    _fake_boto3_chain([_RoleCreds("AKIA-X", "tok-x")], monkeypatch)
    sl._fresh_credentials_resolver()
    assert not any(k in os.environ for k in _ENV)


def test_static_keys_without_session_token_are_passed_through(clean_env, monkeypatch):
    _fake_boto3_chain([_RoleCreds("AKIA-STATIC", None)], monkeypatch)
    ident = _identity(sl._fresh_credentials_resolver())
    assert ident.access_key_id == "AKIA-STATIC" and ident.session_token is None


def test_no_credentials_is_a_clear_error(clean_env, monkeypatch):
    import boto3
    monkeypatch.setattr(boto3, "Session", lambda: SimpleNamespace(get_credentials=lambda: None))
    with pytest.raises(RuntimeError, match="No AWS credentials"):
        sl._fresh_credentials_resolver()
