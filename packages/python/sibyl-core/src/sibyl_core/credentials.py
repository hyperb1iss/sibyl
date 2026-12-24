"""Reading a credential that another service issued.

One that came out of a file, a Kubernetes Secret or a clipboard often ends in
a newline. HTTP libraries refuse such a header with an error that quotes its
value, so the newline both breaks the call and writes the credential into the
log.

The JWT secret, the password pepper and the database passwords are not issued
credentials. They have to match what they already signed, hashed or were set
to, newline included, so nothing here is for them.
"""

import os
from typing import Annotated

from pydantic import BeforeValidator, SecretStr, StringConstraints


def _stripped(value: object) -> object:
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    return raw.strip() if isinstance(raw, str) else value


IssuedCredential = Annotated[SecretStr, BeforeValidator(_stripped)]
PastedCredential = Annotated[str, StringConstraints(strip_whitespace=True)]


def env_credential(*names: str) -> str:
    """The first of these environment variables that is not blank, or ``""``."""
    return next((value for name in names if (value := os.environ.get(name, "").strip())), "")
