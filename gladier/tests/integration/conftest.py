"""
Integration tests talk to the live Globus services, so none of the mocks applied to every test
by the parent conftest.py are wanted here. The autouse fixtures are overridden by name below.
"""

from unittest import mock as unittest_mock

import globus_sdk
import pytest

from gladier import GladierBaseClient
from gladier.managers import ComputeManager
from gladier.tests.integration.common import FLOW_DEFINITION


@pytest.fixture(autouse=True)
def storage():
    pass


@pytest.fixture(autouse=True)
def mock_secrets_config():
    pass


@pytest.fixture(autouse=True)
def mock_flows_client():
    pass


@pytest.fixture(autouse=True)
def mock_specific_flow_client():
    pass


@pytest.fixture(autouse=True)
def mock_compute_client():
    pass


@pytest.fixture(autouse=True)
def no_mocks_in_use():
    """
    Fail loudly if a new autouse mock is added to the parent conftest.py and not overridden
    above, rather than silently running against a mock.
    """
    for obj, name in (
        (globus_sdk.FlowsClient, "create_flow"),
        (globus_sdk.SpecificFlowClient, "run_flow"),
        (ComputeManager, "compute_client"),
    ):
        value = obj.__dict__.get(name)
        assert not isinstance(
            value, (unittest_mock.Mock, unittest_mock.PropertyMock)
        ), f"{obj.__name__}.{name} is mocked, override the fixture in integration/conftest.py"


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    """
    Create Gladier clients which share only a secrets config and token database, like separate
    processes. All flows deployed are deleted afterwards.

    Without ``client_cls`` a client is created for ``collections`` and ``definition``. With one,
    that client class is used as-is, only moving its secrets config into a temporary directory.
    """
    clients = []
    secrets = str(tmp_path / "gladier-secrets.cfg")

    def _make(collections=(), definition=FLOW_DEFINITION, client_cls=None):
        if client_cls is None:

            class TutorialTransferClient(GladierBaseClient):
                secret_config_filename = secrets
                flow_definition = definition
                mapped_collections = collections

            client_cls = TutorialTransferClient
        else:
            # Classes made by @generate_flow_definition can't be subclassed
            monkeypatch.setattr(GladierBaseClient, "secret_config_filename", secrets)

        clients.append(client_cls())
        return clients[-1]

    yield _make

    for client in clients[:1]:
        flow_id = client.get_flow_id()
        if flow_id:
            client.flows_manager.flows_client.delete_flow(flow_id)
        client.logout()
