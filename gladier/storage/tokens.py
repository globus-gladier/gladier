import os
import stat
import logging
from gladier.storage.serialization import flat_pack, flat_unpack
from gladier.storage.config import GladierConfig

log = logging.getLogger(__name__)


class GladierSecretsConfig(GladierConfig):
    DEFAULT_PERMISSION = stat.S_IRUSR | stat.S_IWUSR

    def __init__(self, *args, tokens_section="tokens", **kwargs):
        self.tokens_section = tokens_section
        super().__init__(*args, **kwargs)

    def save(self):
        super().save()
        os.chmod(self.filename, self.DEFAULT_PERMISSION)

    def load(self):
        super().load()
        if self.tokens_section not in self.sections():
            self[self.tokens_section] = {}
            self.save()

    def write_tokens(self, tokens):
        self.load()
        for name, value in flat_pack(tokens).items():
            self.set(self.tokens_section, name, value)
        log.debug(f"Wrote tokens to {self.filename}")
        self.save()

    def read_tokens(self):
        self.load()
        return flat_unpack(dict(self.items(self.tokens_section)))

    def clear_tokens(self):
        self.load()
        self.remove_section(self.tokens_section)
        self.add_section(self.tokens_section)
        log.debug(f"Tokens cleared from {self.filename}")
        self.save()

    @property
    def collections_section(self):
        return f"{self.tokens_section}_mapped_collections"

    def read_granted_mapped_collections(self) -> set:
        """
        Mapped collections included in the last client credentials grant. Dependent scopes are
        not saved with tokens, so this is the only way to tell whether a new grant is needed.
        """
        self.load()
        value = self.get(self.collections_section, "collections", fallback="")
        return {c for c in value.split(",") if c}

    def write_granted_mapped_collections(self, collections) -> None:
        self.load()
        if not self.has_section(self.collections_section):
            self.add_section(self.collections_section)
        self.set(self.collections_section, "collections", ",".join(sorted(collections)))
        self.save()

    def clear_granted_mapped_collections(self) -> None:
        self.load()
        self.remove_section(self.collections_section)
        self.save()
