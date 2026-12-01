import logging
import pathlib
from typing import Callable, List, Set, Iterable, Union, Any, Mapping
import typing as t
from collections import defaultdict
from typing_extensions import TypeAlias
import abc
import urllib
import uuid

import globus_sdk
from globus_sdk import (
    AccessTokenAuthorizer,
    RefreshTokenAuthorizer,
)
from globus_sdk.login_flows import CommandLineLoginFlowManager
from gladier.exc import AuthException
from gladier.storage.tokens import GladierSecretsConfig
import globus_compute_sdk

log = logging.getLogger(__name__)

AUTHORIZER_MAP: TypeAlias = Mapping[
    str, Union[AccessTokenAuthorizer, RefreshTokenAuthorizer]
]


def is_flow_scope(scope: t.Union[str, globus_sdk.scopes.Scope]) -> bool:
    """Check whether a scope is the user scope for a deployed flow."""
    if isinstance(scope, globus_sdk.scopes.Scope):
        # Ignore any dependencies, i.e. "<flow scope>[<dependent scope>]"
        scope = scope.scope_string
    path = urllib.parse.urlparse(scope).path.removeprefix("/scopes/")
    return path.count("/") == 1 and path.split("/")[1].startswith("flow_")


class BaseLoginManager(abc.ABC):
    # Whether this login manager can request ``data_access`` consent for mapped collections
    supports_mapped_collections = False

    def __init__(self, *args, **kwargs):
        self.required_scopes = set()
        self.mapped_collections: t.List[str] = []
        self.scope_changes = set()
        self.globus_app = None

    @property
    def missing_authorizers(self) -> Set[str]:
        return self.get_missing_authorizers(self.get_authorizers())

    def normalize_scope_strs_to_globus_scopes(self, scopes: Iterable[str]) -> Set[str]:
        """
        Normalize scopes to a standard format for comparison. This is necessary because scopes can be represented in multiple ways (e.g. as strings or as Scope objects) and we want to ensure that we can accurately determine if the required scopes are present.

        :param scopes: An iterable of scopes to normalize.
        :return: A set of normalized scope strings.
        """
        normalized = set()
        for scope in scopes:
            if isinstance(scope, globus_sdk.scopes.Scope):
                normalized.add(scope)
            else:
                normalized.add(globus_sdk.scopes.Scope(scope))
        return normalized

    def get_missing_authorizers(
        self,
        authorizers: AUTHORIZER_MAP,
    ) -> Set[str]:
        # Disregard any scopes not in the 'required' list. This allows implementers to return
        # unrelated scopes.
        normalized_authorizers = self.normalize_scope_strs_to_globus_scopes(
            authorizers.keys()
        )
        absent = self.required_scopes.difference(normalized_authorizers)
        log.info(
            f"Scopes Absent: {absent or None}, Need Update: {self.scope_changes or None}"
        )
        return absent | self.scope_changes

    def get_manager_authorizers(self) -> AUTHORIZER_MAP:
        """
        Method to be called by any service manager that needs authorizers. Method will guarantee
        live authorizers to the best ability of the current login manager. If missing authorizers
        exist, either because of a scope change or no login has taken place, an exception will be
        raised.
        :returns: a dictionary of authorizers keyed by scope
        :raises gladier.exc.AuthException: If any required scope could not be obtained
        """
        authorizers = self.get_authorizers()
        missing = self.get_missing_authorizers(authorizers)

        if missing:
            log.info("Attempting login to fetch missing authorizers.")
            self.login(missing)
            self.clear_scope_changes()
            authorizers = self.get_authorizers()
            missing = self.get_missing_authorizers(authorizers)

        if missing:
            raise AuthException(
                "Manager Failed to produce "
                f"authorizers for missing scopes: {missing}"
            )
        return authorizers

    @abc.abstractmethod
    def get_authorizers(
        self,
    ) -> Mapping[str, Union[AccessTokenAuthorizer, RefreshTokenAuthorizer]]:
        """
        This method MUST be implemented by the implementing class.

        Load any existing authorizers and return them to the client. A login *should not* be
        attempted. The Login Manager will determine if the scopes provided are sufficient, and
        automatically call login() they are not.

        Must return a dict where keys are scope strings and values are globus authorizors
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement .get_authorizers()"
        )

    @abc.abstractmethod
    def login(self, scopes: List[str]):
        """
        This method MUST be implemented by the implementing class.

        If this method is called, get_authorizers() has insufficient scopes and requires more
        scopes to continue operations. ``scopes`` MAY reference scopes already saved, which can
        happen if dependent scopes have been added to the scope since last login. For this reason,
        previously saved scopes in this list should be disregarded.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} must implement .ensure_logged_in()"
        )

    def is_logged_in(self) -> bool:
        return not bool(self.missing_authorizers)

    def add_requirements(self, scopes: Iterable[str]):
        log.debug(f"Added required scopes {scopes}")
        scopes = self.normalize_scope_strs_to_globus_scopes(scopes)
        self.required_scopes = self.required_scopes | set(scopes)

    def add_mapped_collection(self, collection_id: t.Union[str, uuid.UUID]):
        """
        Track a Globus Connect Server mapped collection which flows will access, and which
        requires a ``data_access`` consent (for non-HA collections).
        See ``GladierBaseClient.mapped_collections``.

        :raises ValueError: if collection_id is not a UUID
        """
        collection_id = str(uuid.UUID(str(collection_id)))
        if not self.supports_mapped_collections:
            log.warning(
                f"{self.__class__.__name__} does not support requesting data_access "
                f"consent, collection {collection_id} will be ignored."
            )
        if collection_id not in self.mapped_collections:
            self.mapped_collections.append(collection_id)

    def apply_mapped_collections(
        self, scope: t.Union[str, globus_sdk.scopes.Scope]
    ) -> globus_sdk.scopes.Scope:
        """
        Add ``data_access`` dependencies for any mapped collections to a flow scope. Results in:
        ``<flow scope>[*transfer:all[*<collection>/data_access ...]]``. All other scopes are
        returned unchanged.
        """
        if not isinstance(scope, globus_sdk.scopes.Scope):
            scope = globus_sdk.scopes.Scope.parse(scope)
        if not self.mapped_collections or not is_flow_scope(scope):
            return scope
        transfer_scope = globus_sdk.scopes.TransferScopes.all.with_optional(True)
        for collection_id in self.mapped_collections:
            data_access = globus_sdk.scopes.GCSCollectionScopes(
                collection_id
            ).data_access.with_optional(True)
            transfer_scope = transfer_scope.with_dependency(data_access)
        return scope.with_dependency(transfer_scope)

    def add_scope_change(self, scopes: Iterable[str]):
        """
        A scope change happens when the underlying scope gets updated with new dependent scopes,
        and the current token we now have is invalid and can no longer be used. The solution is
        a new login to get a new token.
        """
        log.debug(f"Tracking scope change: {scopes}")
        self.scope_changes = self.scope_changes | set(scopes)

    def clear_scope_changes(self):
        """
        Clear any tracked scopes that required re-authorhization. This is typically called internally
        after successful login and should not be invoked externally.
        """
        self.scope_changes = set()


class CallbackLoginManager(BaseLoginManager):
    """
    The Callback Login Manager allows for finer grained control of auth within Gladier. Logins
    are lazy up until Gladier attempts to make a call to the Compute service, Flows service, or
    tries to run a flow. Scopes for a deployed flow may be modified at any time, requiring
    a re-login with that flow scope.

    :param authorizers: A dict of autorizers by scope. If these satisfy the login requirements
                        then the callback will not be triggered.
    :param callback: A Callable which will be invoked if additional scopes are needed.

    """

    def __init__(
        self,
        authorizers: Mapping[str, Union[AccessTokenAuthorizer, RefreshTokenAuthorizer]],
        callback: Callable = None,
    ):
        super().__init__()
        self.authorizers = authorizers
        self.callback = callback

    def get_authorizers(
        self,
    ) -> Mapping[str, Union[AccessTokenAuthorizer, RefreshTokenAuthorizer]]:
        return self.authorizers

    def login(self, scopes):
        if not self.callback:
            raise AuthException(
                "New login required for scopes and no callback set on "
                f"login manager: {scopes}"
            )
        new_authorizers = self.callback(scopes)
        self.authorizers.update(new_authorizers)
        log.info("New authorizers have been cached for re-use.")


class GlobusAppLoginManager(BaseLoginManager):
    """
    Shared behavior for login managers built on a Globus SDK ``GlobusApp``. Tokens are kept in
    a SQLite Globus Token Storage file alongside the Gladier secrets config.

    The app validates dependent scopes, such as ``data_access`` for mapped collections, against
    the consents in Globus Auth when an authorizer is fetched, and starts a login if any are
    missing. Subclasses define which app to use and how to log in.
    """

    supports_mapped_collections = True

    def __init__(self, storage: GladierSecretsConfig, storage_namespace: str):
        super().__init__()
        self._registered_app_scopes: t.Set[str] = set()
        self.storage = storage
        self.storage_namespace = storage_namespace
        self.token_storage = self.get_token_storage()
        self.globus_app = self.create_globus_app()

    @abc.abstractmethod
    def create_globus_app(self) -> globus_sdk.GlobusApp:
        """Create the Globus App, using ``self.token_storage``"""

    @abc.abstractmethod
    def app_login(self):
        """Run a login with the Globus App for all of its current scope requirements"""

    def get_filepath(self):
        storage_filename = pathlib.Path(self.storage.filename)
        return (
            (storage_filename.parent / storage_filename.stem)
            .with_suffix(".db")
            .absolute()
        )

    def get_token_storage(self) -> globus_sdk.token_storage.TokenStorage:
        """
        Uses Gladier Secrets Config to derive the filenames and sections for the Globus App Token Storage configuraiton.
        """
        filepath = self.get_filepath()
        ts = globus_sdk.token_storage.SQLiteTokenStorage(
            filepath, namespace=self.storage_namespace
        )
        log.info(
            f"Using Globus Token Storage: {filepath}, namespace: {self.storage_namespace}"
        )
        return ts

    def get_token_validation_error_handler(self):
        def token_validation_error_handler(app, error):
            log.warning("Globus App login event!")
            self.app_login()

        return token_validation_error_handler

    def get_authorizers(
        self,
    ) -> Mapping[str, Union[AccessTokenAuthorizer, RefreshTokenAuthorizer]]:
        """
        Get Authorizers for Gladier, using the mechanisms within a Globus App.
        """
        # This is a bit unfortunate. The Globus App doesn't allow us to check what scopes
        # we have saved to disk. We must ask token storage directly for those.
        tokens_by_rs = self.token_storage.get_token_data_by_resource_server()
        # Determine all scopes saved to disk
        scopes = list(
            globus_sdk.scopes.ScopeParser.parse(
                " ".join(t.scope for t in tokens_by_rs.values())
            )
        )
        tokens_by_scope = {}
        for scope in scopes:
            for tdata in tokens_by_rs.values():
                if str(scope) in tdata.scope.split():
                    tokens_by_scope[str(scope)] = tdata

        # The Globus App validates dependent scopes (mapped collection data_access) against the
        # consents when fetching an authorizer, and starts a login if any are missing.
        self._add_app_scope_requirements(
            self.scopes_by_resource_server(
                [s for s in self.required_scopes if is_flow_scope(s)]
            )
        )

        # Use the Globus App to load authorizers for all of the scopes we have. We let the
        # app do this to handle building the authorizer
        auth_by_scope = {
            str(scope): self.globus_app.get_authorizer(tdata.resource_server)
            for scope, tdata in tokens_by_scope.items()
        }
        return auth_by_scope

    def login(self, scopes):
        """
        Integrates the Globus App login flow.
        """
        log.debug(f"Globus App Login with scopes: {scopes}")
        # This is a bit unfortunate. add_scope_requirements() requires passing scopes
        # by resource server, which we don't readily have available. That means we need
        # to figure out which resource servers correspond to which scopes.
        self._add_app_scope_requirements(self.scopes_by_resource_server(scopes))
        self.app_login()

    def _add_app_scope_requirements(self, scopes_by_rs: Mapping[str, List[Any]]):
        """
        Add scopes to the Globus App requirements, with any mapped collection dependencies
        applied. Each scope is only added once, since the app does not de-duplicate its
        requirements.
        """
        new_by_rs = defaultdict(list)
        for resource_server, scopes in scopes_by_rs.items():
            for scope in map(self.apply_mapped_collections, scopes):
                if str(scope) not in self._registered_app_scopes:
                    self._registered_app_scopes.add(str(scope))
                    new_by_rs[resource_server].append(scope)
        if new_by_rs:
            self.globus_app.add_scope_requirements(new_by_rs)

    def logout(self):
        """
        Initiate a Globus App logout. Revokes and clears credentials on this user system.
        """
        # The Globus App doesn't actually check which scopes it has logged in with previously,
        # so anything that's been cached and saved previously is not accounted for when a
        # logout happens. So, to do a proper logout, we need to load the scopes based on
        # what's been saved previously in order to set those on the app for it to properly
        # clear out any scopes it has used previously.
        tokens_by_rs = self.token_storage.get_token_data_by_resource_server()
        self.globus_app.add_scope_requirements(
            {rs: tdata.scope.split() for rs, tdata in tokens_by_rs.items()}
        )
        self.globus_app.logout()

    def get_resource_server(self, scope):
        """
        Get the resource server for a given Globus Scope. Used internally to fetch resource
        servers for Service Clients required by Gladier. Only supports fetching resource servers
        for:
            - Flows Client
            - Auth Client
            - Globus Compute Client
            - Deployed Flows

        raises: ValueError if the resource server for the scope cannot be determined.
        """
        # Scopes may be plain strings or globus_sdk Scope objects
        scope = str(scope)
        services = (globus_sdk.FlowsClient, globus_sdk.AuthClient)
        for service in services:
            if scope in [str(s) for s in service.scopes]:
                return service.resource_server

        if scope == globus_compute_sdk.Client.FUNCX_SCOPE:
            return "funcx_service"

        # For scopes formatted like this: https://auth.globus.org/scopes/eec9b274-0c81/flow_eec9b274_user,
        # parse the URL and derive the resource server and scope name.
        rs, name = urllib.parse.urlparse(scope).path.removeprefix("/scopes/").split("/")
        if name.startswith("flow_"):
            return rs

        raise ValueError(f"Unable to find resource server for {scope}")

    def scopes_by_resource_server(self, scopes: t.List[str]) -> t.Mapping[str, str]:
        """
        Determine the resource servers for each scope given and return a mapping of resource
        servers to scopes. Used by the Globus App.
        returns: A mapping of resource servers to scopes, such that:
        {
            "rs1": ["scope1"],
            "rs2": ["scope2", "scope3"],
        }
        """
        # Organize scopes by resource server.
        by_rs = defaultdict(list)
        for scope in scopes:
            by_rs[self.get_resource_server(scope)] += [scope]
        return by_rs


class ConfidentialClientLoginManager(GlobusAppLoginManager):
    """
    https://globus-sdk-python.readthedocs.io/en/stable/authorization/globus_app/apps.html#globus_sdk.ClientApp

    A login manager for confidential clients, which act as their own identity using a client
    credentials grant. No user interaction is required to log in.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        storage: GladierSecretsConfig,
        app_name: str = "Gladier Client App",
    ):
        self.client_id = client_id
        self.client_secret = client_secret
        self.app_name = app_name
        super().__init__(storage, storage_namespace=f"gladier_client_{client_id}")

    def create_globus_app(self) -> globus_sdk.ClientApp:
        return globus_sdk.ClientApp(
            self.app_name,
            client_id=self.client_id,
            client_secret=self.client_secret,
            config=globus_sdk.GlobusAppConfig(
                token_storage=self.token_storage,
                token_validation_error_handler=self.get_token_validation_error_handler(),
            ),
        )

    def app_login(self):
        log.info("Initiating client credentials grant using client_id and secret")
        # A login would otherwise be skipped if the saved tokens have the right root scopes,
        # such as when only dependent scopes are missing.
        self.globus_app.login(force=True)
        self.storage.write_granted_mapped_collections(self.mapped_collections)

    def logout(self):
        super().logout()
        self.storage.clear_granted_mapped_collections()

    def get_authorizers(
        self,
    ) -> Mapping[str, Union[AccessTokenAuthorizer, RefreshTokenAuthorizer]]:
        tokens_by_rs = self.token_storage.get_token_data_by_resource_server()
        # The Client App builds authorizers from its scope requirements, so it can renew
        # tokens, and saved tokens are loaded before most requirements are known.
        self._add_app_scope_requirements(
            {rs: tdata.scope.split() for rs, tdata in tokens_by_rs.items()}
        )
        # Dependent scopes, such as data_access for mapped collections, are not saved with the
        # tokens, so saved tokens can't show whether they cover every mapped collection. Compare
        # against the collections recorded at the last grant, and only grant again if some
        # are new. Collections which were removed don't need a new grant.
        new_collections = set(self.mapped_collections) - (
            self.storage.read_granted_mapped_collections()
        )
        if tokens_by_rs and new_collections:
            log.info(
                f"New mapped collections {sorted(new_collections)}, new grant needed"
            )
            self._add_app_scope_requirements(
                self.scopes_by_resource_server(
                    [s for s in self.required_scopes if is_flow_scope(s)]
                )
            )
            self.app_login()
        return super().get_authorizers()


class UserAppLoginManager(GlobusAppLoginManager):
    """
    https://globus-sdk-python.readthedocs.io/en/stable/authorization/globus_app/apps.html#globus_sdk.UserApp

    A native Globus SDK implementation of the login manager. Recommended for most users.
    """

    request_refresh_tokens = True

    def __init__(
        self,
        client_id: str,
        app_name: str = "Glaider App",
        globus_auth_parameters: globus_sdk.gare.GlobusAuthorizationParameters = None,
        storage: GladierSecretsConfig = None,
    ):
        self.client_id = client_id
        self.app_name = app_name
        self.globus_auth_parameters = (
            globus_auth_parameters or globus_sdk.gare.GlobusAuthorizationParameters()
        )
        super().__init__(storage, storage_namespace="gladier_storage")

    def create_globus_app(self) -> globus_sdk.UserApp:
        return globus_sdk.UserApp(
            self.app_name,
            client_id=self.client_id,
            config=globus_sdk.GlobusAppConfig(
                request_refresh_tokens=self.request_refresh_tokens,
                token_storage=self.token_storage,
                token_validation_error_handler=self.get_token_validation_error_handler(),
            ),
        )

    def app_login(self):
        self.globus_app.login(auth_params=self.globus_auth_parameters)
