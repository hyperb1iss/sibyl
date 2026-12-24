"""Many cases of one rule in the one world of a test.

Setting up the real stores takes seconds on a server. Most cases need only a row
of their own in them, and get one by its title.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from functools import wraps
from itertools import chain, product
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

type Case = dict[str, Any]
type Test = Callable[..., Awaitable[None]]


def every(**values: Any) -> list[Case]:
    """Each combination of these values."""
    return [dict(zip(values, row, strict=True)) for row in product(*values.values())]


def each_case(*groups: list[Case]) -> Callable[[Test], Test]:
    """Run a test once for each case, all in one world, where `world.title` is new each time.

    A case that fails is reported with its values, and the ones after it still run.
    """
    cases = list(chain(*groups))

    def of(test: Test) -> Test:
        signature = inspect.signature(test)
        fixtures = [
            parameter for name, parameter in signature.parameters.items() if name not in cases[0]
        ]

        @wraps(test)
        async def in_one_world(
            world: SimpleNamespace, subtests: pytest.Subtests, **fixtures: Any
        ) -> None:
            for case in cases:
                world.title = f"Quasarwombat {uuid4().hex}"
                named = {name: getattr(value, "__name__", value) for name, value in case.items()}
                with subtests.test(**named):
                    await test(world=world, **fixtures, **case)

        wanted = inspect.Parameter("subtests", inspect.Parameter.KEYWORD_ONLY)
        in_one_world.__signature__ = signature.replace(parameters=[*fixtures, wanted])  # type: ignore[attr-defined]
        return in_one_world

    return of
