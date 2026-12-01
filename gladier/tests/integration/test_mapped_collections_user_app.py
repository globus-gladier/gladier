"""
Integration test for mapped collections with a UserApp, against the live Globus services and
the Globus Tutorial Endpoints 1 and 2. Uses Gladier's built-in native client id.

Interactive: logs in as you, so it needs pytest's ``-s`` flag. See README.md.
"""

import globus_sdk
import pytest

from gladier.tests.integration.common import TUTORIAL_1, TUTORIAL_2, run_transfer

pytestmark = pytest.mark.integration


def test_user_app_transfer_with_mapped_collections(make_client, monkeypatch, request):
    """
    A user logs in interactively with data_access consents for both collections, and new
    Gladier clients reuse the saved tokens without another login.
    """
    if request.config.getoption("capture") != "no":
        pytest.skip("Login prompts for input, run pytest with -s")
    # Confidential client credentials would take precedence over the UserApp
    monkeypatch.delenv("GLADIER_CLIENT_ID", raising=False)
    monkeypatch.delenv("GLADIER_CLIENT_SECRET", raising=False)

    logins = []
    original_login = globus_sdk.UserApp.login

    def counted_login(self, *args, **kwargs):
        logins.append(1)
        return original_login(self, *args, **kwargs)

    monkeypatch.setattr(globus_sdk.UserApp, "login", counted_login)

    collections = [TUTORIAL_1, TUTORIAL_2]
    client = make_client(collections)
    assert type(client.login_manager).__name__ == "UserAppLoginManager"
    assert run_transfer(client, "user-app") == "SUCCEEDED"
    logins_after_first_run = len(logins)
    assert logins_after_first_run >= 1

    for i in range(2):
        status = run_transfer(make_client(collections), f"user-reuse-{i}")
        assert status == "SUCCEEDED"
    assert (
        len(logins) == logins_after_first_run
    ), "saved tokens should avoid any new logins"
