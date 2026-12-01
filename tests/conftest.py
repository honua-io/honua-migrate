from unittest.mock import Mock

import pytest

from honua_migrate.services import sdk_import


@pytest.fixture
def sdk_call(monkeypatch):
    """Stand in for the .NET process in Python orchestration tests."""
    invoke = Mock()
    monkeypatch.setattr(sdk_import, "invoke", invoke)
    return invoke
