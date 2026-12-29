"""A digest that an earlier embedded engine recorded still belongs to its value."""

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.value_digests import recorded_digests

# Values, each with the digest that the embedded engine of 1.10.0 gave it.
RECORDED = {
    "line breaks and tabs": (
        {"a\tkey": ["one\ntwo\r\n\ttab \x08 \x0c"]},
        "8a69aab3d154dbee171af5854233aeed8b1d7627bc1632f3c3c219d8f4d19620",
    ),
    "backslashes that look like escapes": (
        {"path": "C:\\new\\table\\u{8}\\\\\n"},
        "a52e2ecf66bf9daebbd85ae3c3cf10289994df9777dd93279a6ef7593fd28bbc",
    ),
    "quotes": (
        ['it\'s "both"\n', "it's\n", '"\n'],
        "e78d0a7b93637b5f6d58c421d65fc18b6d6934c2b2ffd79c8897c84facc07f5b",
    ),
    "nothing to escape": (
        ["x", 1, 2.5, True, "é"],
        "74ca6deadec2b7109d3ac39203ab0a15dcb8a4089e9d0f0601f058e1dfcb93da",
    ),
}


@pytest.mark.parametrize("name", RECORDED)
async def test_todays_engine_knows_the_digest_that_the_earlier_one_recorded(name):
    value, recorded = RECORDED[name]
    client = SurrealContentClient(url="memory://")
    try:
        rows = await client.execute_query(
            "RETURN [{digests:" + recorded_digests("$value") + "}];", value=value
        )
    finally:
        await client.close()
    today, earlier = rows[0]["digests"]
    assert earlier == recorded
    assert (today == recorded) == (name == "nothing to escape")
