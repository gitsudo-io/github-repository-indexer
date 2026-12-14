from indexer.domain.organization import Organization
from indexer.domain.repository import Repository


def test_repository_full_name_comes_from_the_owner_and_the_name() -> None:
    repository = Repository(id=1495490916, owner=Organization(id=5, login="gitsudo-io"), name="x")

    assert repository.full_name == "gitsudo-io/x"


def test_a_renamed_repository_keeps_its_id() -> None:
    owner = Organization(id=5, login="gitsudo-io")
    before = Repository(id=1, owner=owner, name="old")
    after = Repository(id=before.id, owner=owner, name="new")

    assert before.id == after.id
    assert before != after
