import time
import types
import uuid
import globus_sdk
import globus_compute_sdk
import pytest
from gladier.managers import CallbackLoginManager
from gladier.managers.login_manager import (
    ConfidentialClientLoginManager,
    GlobusAppLoginManager,
    UserAppLoginManager,
    is_flow_scope,
)
from gladier.storage.tokens import GladierSecretsConfig
from gladier.tests.test_data.gladier_mocks import MockGladierClient
from globus_sdk.scopes.consents import ConsentForest
from globus_sdk.token_storage import SQLiteTokenStorage, TokenStorageData

COLLECTION_ID = "e0c45a2b-6a9c-4f1c-8c21-4d3b0e9a1f77"
OTHER_COLLECTION_ID = "5a3d7c10-8e41-4b6f-9b7a-2c1f0d6e8a99"
FLOW_ID = "a1b2c3d4-0000-4000-8000-000000000001"
FLOW_SCOPE = str(globus_sdk.SpecificFlowClient(FLOW_ID).scopes.user)


def make_user_app_manager(tmp_path):
    storage = types.SimpleNamespace(filename=str(tmp_path / "gladier-secrets.cfg"))
    return UserAppLoginManager("f1631610-d9e4-4db2-81ba-7f93ad4414e3", storage=storage)


def _bare_user_app_manager():
    # apply_mapped_collections uses no app state; skip __init__ to avoid token storage setup
    login_manager = UserAppLoginManager.__new__(UserAppLoginManager)
    login_manager.mapped_collections = []
    return login_manager


def test_apply_mapped_collections():
    login_manager = _bare_user_app_manager()
    assert str(login_manager.apply_mapped_collections(FLOW_SCOPE)) == FLOW_SCOPE

    login_manager.add_mapped_collection(COLLECTION_ID)
    login_manager.add_mapped_collection(OTHER_COLLECTION_ID)
    assert str(login_manager.apply_mapped_collections(FLOW_SCOPE)) == (
        f"{FLOW_SCOPE}[*urn:globus:auth:scope:transfer.api.globus.org:all["
        f"*https://auth.globus.org/scopes/{COLLECTION_ID}/data_access "
        f"*https://auth.globus.org/scopes/{OTHER_COLLECTION_ID}/data_access]]"
    )
    assert is_flow_scope(login_manager.apply_mapped_collections(FLOW_SCOPE))
    # Only flow scopes get dependencies
    for scope in (
        globus_sdk.FlowsClient.scopes.all,
        globus_sdk.AuthClient.scopes.openid,
        globus_compute_sdk.Client.FUNCX_SCOPE,
    ):
        assert str(login_manager.apply_mapped_collections(scope)) == str(scope)


def test_add_mapped_collection_validates_and_dedupes():
    login_manager = _bare_user_app_manager()
    login_manager.add_mapped_collection(COLLECTION_ID.upper())
    login_manager.add_mapped_collection(uuid.UUID(COLLECTION_ID))
    assert login_manager.mapped_collections == [COLLECTION_ID]
    with pytest.raises(ValueError):
        login_manager.add_mapped_collection("not-a-uuid")


def test_add_mapped_collection_unsupported_login_manager(caplog):
    clm = CallbackLoginManager({}, callback=None)
    clm.add_mapped_collection(COLLECTION_ID)
    assert "does not support" in caplog.text


def test_user_app_registers_mapped_collection_scope_once(tmp_path, monkeypatch):
    login_manager = make_user_app_manager(tmp_path)
    login_manager.add_requirements([FLOW_SCOPE])
    login_manager.add_mapped_collection(COLLECTION_ID)
    added = []
    monkeypatch.setattr(
        login_manager.globus_app,
        "add_scope_requirements",
        lambda reqs: added.append({rs: [str(s) for s in v] for rs, v in reqs.items()}),
    )
    monkeypatch.setattr(globus_sdk.UserApp, "login", lambda *a, **kw: None)

    login_manager.get_authorizers()
    login_manager.login([FLOW_SCOPE])
    login_manager.get_authorizers()

    expected = str(login_manager.apply_mapped_collections(FLOW_SCOPE))
    assert "data_access" in expected
    assert added == [{FLOW_ID: [expected]}]


def store_flow_token(login_manager):
    login_manager.token_storage.store_token_data_by_resource_server(
        {
            FLOW_ID: TokenStorageData(
                resource_server=FLOW_ID,
                identity_id="d4b2c0aa-0000-4000-8000-0000000000ff",
                scope=FLOW_SCOPE,
                access_token="access",
                refresh_token="refresh",
                expires_at_seconds=int(time.time()) + 3600,
                token_type="Bearer",
            )
        }
    )


def consent(consent_id, scope_name, path):
    stamp = "2026-01-01T00:00:00+00:00"
    return {
        "id": consent_id,
        "client": "f1631610-d9e4-4db2-81ba-7f93ad4414e3",
        "scope": f"00000000-0000-4000-8000-{consent_id:012d}",
        "scope_name": scope_name,
        "effective_identity": "d4b2c0aa-0000-4000-8000-0000000000ff",
        "dependency_path": path,
        "created": stamp,
        "updated": stamp,
        "last_used": stamp,
        "status": "approved",
        "allows_refresh": True,
        "auto_approved": False,
        "atomically_revocable": False,
    }


def mock_consents(monkeypatch, consents):
    forest = ConsentForest(consents)
    monkeypatch.setattr(
        globus_sdk.AuthClient,
        "get_consents",
        lambda self, identity_id, **kw: types.SimpleNamespace(to_forest=lambda: forest),
    )


def test_user_app_missing_data_access_consent_triggers_login(tmp_path, monkeypatch):
    login_manager = make_user_app_manager(tmp_path)
    login_manager.add_requirements([FLOW_SCOPE])
    login_manager.add_mapped_collection(COLLECTION_ID)
    store_flow_token(login_manager)
    # The flow consent exists, but nothing was ever consented to for the collection
    mock_consents(monkeypatch, [consent(1, FLOW_SCOPE, [1])])
    logins = []
    monkeypatch.setattr(globus_sdk.UserApp, "login", lambda *a, **kw: logins.append(1))

    with pytest.raises(Exception, match="Unmet dependent scope requirements"):
        login_manager.get_authorizers()
    assert logins == [1]


def test_user_app_present_data_access_consent_does_not_login(tmp_path, monkeypatch):
    login_manager = make_user_app_manager(tmp_path)
    login_manager.add_requirements([FLOW_SCOPE])
    login_manager.add_mapped_collection(COLLECTION_ID)
    store_flow_token(login_manager)
    mock_consents(
        monkeypatch,
        [
            consent(1, FLOW_SCOPE, [1]),
            consent(2, "urn:globus:auth:scope:transfer.api.globus.org:all", [1, 2]),
            consent(
                3,
                f"https://auth.globus.org/scopes/{COLLECTION_ID}/data_access",
                [1, 2, 3],
            ),
        ],
    )
    logins = []
    monkeypatch.setattr(globus_sdk.UserApp, "login", lambda *a, **kw: logins.append(1))

    assert FLOW_SCOPE in login_manager.get_authorizers()
    assert logins == []


CLIENT_ID = "c0ffee00-0000-4000-8000-000000000001"


class FakeTokenResponse(dict):
    @property
    def by_resource_server(self):
        return self["by_resource_server"]


class FakeAuth:
    """
    Stands in for Globus Auth. Records client credentials grants, and creates consents for
    the scopes requested by each grant, like Globus Auth does for confidential clients.
    """

    def __init__(self, monkeypatch, with_identity=True):
        self.grants, self.consents, self.revoked = [], [], []
        self.consent_calls = 0
        self.with_identity = with_identity
        monkeypatch.setattr(
            globus_sdk.ConfidentialAppAuthClient,
            "oauth2_client_credentials_tokens",
            self.client_credentials_tokens,
        )
        monkeypatch.setattr(
            globus_sdk.ConfidentialAppAuthClient,
            "oauth2_revoke_token",
            lambda client, token, **kwargs: self.revoked.append(token),
        )
        monkeypatch.setattr(globus_sdk.AuthClient, "get_consents", self.get_consents)
        # The real id_token would be decoded and verified, use the identity id directly
        monkeypatch.setattr(
            SQLiteTokenStorage,
            "_extract_identity_id",
            lambda storage, response: response.get("identity_id"),
        )

    def client_credentials_tokens(self, requested_scopes):
        if isinstance(requested_scopes, str):
            requested = globus_sdk.scopes.ScopeParser.parse(requested_scopes)
        elif isinstance(requested_scopes, globus_sdk.scopes.Scope):
            requested = [requested_scopes]
        else:
            requested = [
                (
                    s
                    if isinstance(s, globus_sdk.scopes.Scope)
                    else globus_sdk.scopes.Scope.parse(s)
                )
                for s in requested_scopes
            ]
        self.grants.append(sorted(str(s) for s in requested))
        scopes_by_rs = {}
        for scope in requested:
            self.add_consent(scope, [])
            rs = GlobusAppLoginManager.get_resource_server(None, scope.scope_string)
            scopes_by_rs.setdefault(rs, []).append(scope.scope_string)
        return FakeTokenResponse(
            identity_id=CLIENT_ID if self.with_identity else None,
            by_resource_server={
                rs: {
                    "resource_server": rs,
                    "scope": " ".join(scopes),
                    "access_token": f"access-{len(self.grants)}-{rs}",
                    "refresh_token": None,
                    "expires_at_seconds": int(time.time()) + 3600,
                    "token_type": "Bearer",
                }
                for rs, scopes in scopes_by_rs.items()
            },
        )

    def add_consent(self, scope, path):
        consent_id = len(self.consents) + 1
        path = path + [consent_id]
        self.consents.append(consent(consent_id, scope.scope_string, path))
        for dependency in scope.dependencies:
            self.add_consent(dependency, path)

    def get_consents(self, identity_id, **kwargs):
        self.consent_calls += 1
        return types.SimpleNamespace(to_forest=lambda: ConsentForest(self.consents))


def granted_data_access(grant):
    """Collections with data_access under the flow scope in a grant. Order is not preserved."""
    (flow_scope,) = [
        s for s in grant if is_flow_scope(globus_sdk.scopes.Scope.parse(s))
    ]
    collections = set()
    for transfer in globus_sdk.scopes.Scope.parse(flow_scope).dependencies:
        for data_access in transfer.dependencies:
            collections.add(data_access.scope_string.split("/")[-2])
    return collections


def confidential_process(tmp_path, collections=()):
    """A new Gladier process: a new login manager, using tokens saved by earlier ones"""
    storage = GladierSecretsConfig(
        str(tmp_path / f"{CLIENT_ID}.cfg"),
        "client",
        tokens_section=f"tokens_{CLIENT_ID}",
    )
    login_manager = ConfidentialClientLoginManager(CLIENT_ID, "secret", storage=storage)
    login_manager.add_requirements([FLOW_SCOPE, globus_sdk.FlowsClient.scopes.all])
    for collection_id in collections:
        login_manager.add_mapped_collection(collection_id)
    login_manager.get_manager_authorizers()
    return login_manager


def test_confidential_client_requests_data_access_scope(tmp_path, monkeypatch):
    auth = FakeAuth(monkeypatch)
    login_manager = confidential_process(tmp_path, [COLLECTION_ID])
    login_manager.get_manager_authorizers()

    assert len(auth.grants) == 1
    assert granted_data_access(auth.grants[0]) == {COLLECTION_ID}
    # openid is required for an identity id, needed to check consents for dependent scopes
    assert "openid" in auth.grants[0]
    flow_token = login_manager.token_storage.get_token_data(FLOW_ID)
    assert flow_token.identity_id == CLIENT_ID


def test_confidential_client_new_process_reuses_tokens(tmp_path, monkeypatch):
    auth = FakeAuth(monkeypatch)
    confidential_process(tmp_path, [COLLECTION_ID])
    for _ in range(3):
        confidential_process(tmp_path, [COLLECTION_ID])
    assert len(auth.grants) == 1
    # Each process checks the consents once
    assert auth.consent_calls == 4


def test_confidential_client_new_collection_in_new_process(tmp_path, monkeypatch):
    auth = FakeAuth(monkeypatch)
    confidential_process(tmp_path, [COLLECTION_ID])
    confidential_process(tmp_path, [COLLECTION_ID, OTHER_COLLECTION_ID])
    assert len(auth.grants) == 2
    assert granted_data_access(auth.grants[1]) == {COLLECTION_ID, OTHER_COLLECTION_ID}

    confidential_process(tmp_path, [COLLECTION_ID, OTHER_COLLECTION_ID])
    assert len(auth.grants) == 2


def test_confidential_client_removed_collection_does_not_grant(tmp_path, monkeypatch):
    auth = FakeAuth(monkeypatch)
    confidential_process(tmp_path, [COLLECTION_ID, OTHER_COLLECTION_ID])
    confidential_process(tmp_path, [COLLECTION_ID])
    assert len(auth.grants) == 1


def test_confidential_client_no_identity_does_not_grant_per_process(
    tmp_path, monkeypatch
):
    # Tokens without an identity id never trigger extra grants, however many processes run
    auth = FakeAuth(monkeypatch, with_identity=False)
    for _ in range(5):
        confidential_process(tmp_path, [COLLECTION_ID])
    assert len(auth.grants) == 1


def test_confidential_client_saved_tokens_without_record_grants_once(
    tmp_path, monkeypatch
):
    # Tokens saved before collections were recorded, such as by an earlier Gladier version
    auth = FakeAuth(monkeypatch)
    confidential_process(tmp_path)
    storage = GladierSecretsConfig(
        str(tmp_path / f"{CLIENT_ID}.cfg"),
        "client",
        tokens_section=f"tokens_{CLIENT_ID}",
    )
    storage.clear_granted_mapped_collections()
    confidential_process(tmp_path, [COLLECTION_ID])
    confidential_process(tmp_path, [COLLECTION_ID])
    assert len(auth.grants) == 2


def test_confidential_client_logout(tmp_path, monkeypatch):
    auth = FakeAuth(monkeypatch)
    login_manager = confidential_process(tmp_path, [COLLECTION_ID])
    stored = login_manager.token_storage.get_token_data_by_resource_server()
    assert stored

    login_manager.logout()
    assert sorted(auth.revoked) == sorted(t.access_token for t in stored.values())
    assert login_manager.token_storage.get_token_data_by_resource_server() == {}
    assert login_manager.storage.read_granted_mapped_collections() == set()


def test_client_mapped_collections_class_variable(logged_in):
    class MappedCollectionsClient(MockGladierClient):
        mapped_collections = [COLLECTION_ID, OTHER_COLLECTION_ID.upper()]

    cli = MappedCollectionsClient(login_manager=logged_in)
    assert cli.login_manager.mapped_collections == [COLLECTION_ID, OTHER_COLLECTION_ID]
    # The default adds nothing
    default_cli = MockGladierClient(login_manager=CallbackLoginManager({}))
    assert default_cli.login_manager.mapped_collections == []


def test_client_mapped_collections_class_variable_invalid(logged_in):
    class BadMappedCollectionsClient(MockGladierClient):
        mapped_collections = ["not-a-uuid"]

    with pytest.raises(ValueError):
        BadMappedCollectionsClient(login_manager=logged_in)
