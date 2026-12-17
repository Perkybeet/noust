# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Under pydantic 1 a class check against a model costs memory in every model there is (item 207).

Every pydantic 1 model is an ``ABCMeta`` class, and ``issubclass(x, Model)`` asks the model's
subclasses too, and theirs, remembering the answer for ``x`` in each one's cache. pydantic and
FastAPI ask it of every field they build, so the API's three thousand models each kept a reference
to every class a field had ever been asked about: 1.3 million weak references after the routes
were built and again after the schema, 450 MB on Ubuntu 24.04. The models never register a virtual
subclass, so the ordinary check says the same and keeps nothing.

Run it under pydantic 1 (the CI job "Panel on pydantic 1" does); under pydantic 2, which does not
fill the caches this way, the bridge leaves the metaclass alone.
"""

from __future__ import annotations

import abc

import pytest
from pydantic import BaseModel

import noust.web  # noqa: F401  (applies the bridge, as every way into the console does)
from noust.web.pydantic_compat import PYDANTIC_V2, plain_subclass_checks

v1_only = pytest.mark.skipif(PYDANTIC_V2, reason="the caches that fill are pydantic 1's")


def _cached_entries(model: type[BaseModel]) -> int:
    registry, cache, negative, _ = abc._get_dump(model)  # type: ignore[attr-defined]
    return len(registry) + len(cache) + len(negative)


@v1_only
class TestClassChecksKeepNothing:
    def test_asking_about_many_classes_leaves_the_caches_of_the_models_empty(self) -> None:
        class Base(BaseModel):
            name: str = ""

        children = [type(f"Child{i}", (Base,), {"__annotations__": {}}) for i in range(40)]
        strangers = [type(f"Stranger{i}", (str,), {}) for i in range(60)]

        for stranger in strangers:
            assert not issubclass(stranger, Base)

        assert _cached_entries(Base) == 0
        assert sum(_cached_entries(child) for child in children) == 0

    def test_the_answers_are_the_same_as_before(self) -> None:
        class Base(BaseModel):
            pass

        class Child(Base):
            pass

        class Grandchild(Child):
            pass

        class Other(BaseModel):
            pass

        assert issubclass(Child, Base) and issubclass(Grandchild, Base)
        assert issubclass(Grandchild, Child) and issubclass(Base, Base)
        assert not issubclass(Base, Child) and not issubclass(Other, Base)
        assert not issubclass(int, Base)
        assert isinstance(Grandchild(), Base) and isinstance(Grandchild(), Child)
        assert not isinstance(Child(), Grandchild) and not isinstance(Other(), Base)
        assert not isinstance(3, Base)

    def test_a_subclass_made_after_the_check_is_still_a_subclass(self) -> None:
        class Base(BaseModel):
            pass

        assert not issubclass(str, Base)

        class Later(Base):
            pass

        assert issubclass(Later, Base)

    def test_applying_it_again_changes_nothing(self) -> None:
        assert plain_subclass_checks() is False


@pytest.mark.skipif(not PYDANTIC_V2, reason="pydantic 1 is the one that is changed")
def test_pydantic_2_is_left_alone() -> None:
    metaclass = type(BaseModel)
    before = dict(vars(metaclass))

    assert plain_subclass_checks() is False
    assert dict(vars(metaclass)) == before
