"""
Integration tests for mapped collections with a confidential client, against the live Globus
services and the Globus Tutorial Endpoints 1 and 2. These deploy and run real flows.

Skipped unless GLADIER_CLIENT_ID and GLADIER_CLIENT_SECRET are set. See README.md.
"""

import os

import globus_sdk
import pytest

from gladier.tests.integration.common import TUTORIAL_1, TUTORIAL_2, run_transfer

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.getenv("GLADIER_CLIENT_ID") and os.getenv("GLADIER_CLIENT_SECRET")),
        reason="GLADIER_CLIENT_ID and GLADIER_CLIENT_SECRET are required",
    ),
]


@pytest.fixture
def grants(monkeypatch):
    """Client credentials grants made in this test"""
    made = []
    original = globus_sdk.ConfidentialAppAuthClient.oauth2_client_credentials_tokens

    def counted(self, requested_scopes):
        made.append(requested_scopes)
        return original(self, requested_scopes)

    monkeypatch.setattr(
        globus_sdk.ConfidentialAppAuthClient,
        "oauth2_client_credentials_tokens",
        counted,
    )
    return made


# The first run of a new flow needs two grants: one for the Flows and Compute scopes to deploy
# the flow, and one for the flow's own scope, which can't be requested until it exists.
FIRST_RUN_GRANTS = 2


def test_transfer_with_mapped_collections(make_client, grants):
    """Both collections listed: grants happen on first use only, then tokens are reused"""
    client = make_client([TUTORIAL_1, TUTORIAL_2])
    assert type(client.login_manager).__name__ == "ConfidentialClientLoginManager"
    assert run_transfer(client, "both") == "SUCCEEDED"
    assert len(grants) == FIRST_RUN_GRANTS

    for i in range(2):
        status = run_transfer(make_client([TUTORIAL_1, TUTORIAL_2]), f"reuse-{i}")
        assert status == "SUCCEEDED"
    assert (
        len(grants) == FIRST_RUN_GRANTS
    ), "saved tokens should be reused without new grants"


def test_new_mapped_collection_triggers_one_grant(make_client, grants):
    """A flow lacking consent for the destination can't run, adding it grants once"""
    assert run_transfer(make_client([TUTORIAL_1]), "only-source") == "INACTIVE"
    assert len(grants) == FIRST_RUN_GRANTS

    assert run_transfer(make_client([TUTORIAL_1, TUTORIAL_2]), "added") == "SUCCEEDED"
    assert len(grants) == FIRST_RUN_GRANTS + 1

    assert run_transfer(make_client([TUTORIAL_1, TUTORIAL_2]), "reuse") == "SUCCEEDED"
    assert len(grants) == FIRST_RUN_GRANTS + 1
