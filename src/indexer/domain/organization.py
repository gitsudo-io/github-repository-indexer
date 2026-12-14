"""An organization on GitHub (or a user account that owns repositories)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Organization:
    """The owner of repositories.

    `id` is the permanent numeric ID that GitHub gives to the account. It does not change
    when the account is renamed. `login` is the current name and can change, so use it for
    display and filtering only. A user account that owns a repository is also an
    `Organization` here: the index treats both as an owner.
    """

    id: int
    login: str
