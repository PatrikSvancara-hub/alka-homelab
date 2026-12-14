"""
Shared deny lists for credential / secret-looking paths used by the
CLI agent's tool-use surface.

Both ``file_read`` (CA1) and ``file_write`` (CA2) in
``src.services.agent_tools`` reject any path that matches one of
the three categories below. Centralising them here as ``StrEnum`` members
gives a single source of truth, IDE autocomplete, and lets future tools
(file_move, file_delete, …) reuse the exact same registry without
duplicating literals.

Three categories, three enums:

- :class:`DeniedSecretSuffix` — file extensions (``Path.suffix``,
  including the leading ``.``). Lowercased match.
- :class:`DeniedSecretName` — exact filename match (``Path.name``).
  Lowercased match.
- :class:`DeniedSecretSubstring` — substring match against the lowercased
  filename. Used for ``credentials.json`` / ``api-secret.yaml`` /
  ``private_key.pem`` style names that the literal sets do not catch.

``StrEnum`` keeps the value side identical to the literal string so the
sets used by the runtime checks
(``frozenset(e.value for e in DeniedSecretSuffix)``) are exactly the
same strings a code reviewer sees in this file. New entries land here
and propagate to both tools automatically through
``src.services.agent_tools._is_denied_secret_path``.
"""

from __future__ import annotations

from enum import StrEnum


class DeniedSecretSuffix(StrEnum):
    """File extensions (with leading ``.``) that look like a credential.

    Matched against ``Path.suffix.lower()``. Includes both the literal
    cert/key formats (PEM/PFX/P12) and the keystore family, plus the
    catch-all ``.credentials`` / ``.secret`` suffixes some tools emit.
    """

    PEM = ".pem"
    KEY = ".key"
    P12 = ".p12"
    PFX = ".pfx"
    CREDENTIALS = ".credentials"
    SECRET = ".secret"
    KEYSTORE = ".keystore"


class DeniedSecretName(StrEnum):
    """Exact filenames that hold credentials.

    Matched against ``Path.name.lower()``. Grouped in source order by
    family (dotenv → ssh → cloud → ecosystem) so a new tool that wants
    to extend one slice can do so without scanning the whole list.
    """

    ENV = ".env"
    ENV_LOCAL = ".env.local"
    ENV_PRODUCTION = ".env.production"
    ENV_DEVELOPMENT = ".env.development"
    ENV_STAGING = ".env.staging"
    ENV_PROD = ".env.prod"
    ENV_DEV = ".env.dev"
    ENVRC = ".envrc"

    ID_RSA = "id_rsa"
    ID_ED25519 = "id_ed25519"
    ID_ECDSA = "id_ecdsa"
    ID_DSA = "id_dsa"
    KNOWN_HOSTS = "known_hosts"

    CREDENTIALS = "credentials"
    CREDENTIALS_JSON = "credentials.json"
    CREDENTIALS_YAML = "credentials.yaml"
    CREDENTIALS_YML = "credentials.yml"
    CONFIG_JSON = "config.json"

    NPMRC = ".npmrc"
    PYPIRC = ".pypirc"
    NETRC = ".netrc"
    DOCKERCONFIGJSON = ".dockerconfigjson"


class DeniedSecretSubstring(StrEnum):
    """Substrings that, when found inside a lowercased filename, mark it
    as secret-looking.

    Catches ``prod-credentials.yaml.bak``, ``service-account-secret``,
    ``api_private_key.pem``, etc. Substring matching is deliberately
    permissive — a developer who legitimately needs to read a file
    whose name *contains* ``credentials`` can rename it.
    """

    CREDENTIALS = "credentials"
    SECRET = "secret"
    PRIVATE_KEY = "private_key"
    PRIVATEKEY = "privatekey"
    ID_RSA = "id_rsa"
    ID_ED25519 = "id_ed25519"
