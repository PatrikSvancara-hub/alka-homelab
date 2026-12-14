from __future__ import annotations

import pytest

from src.interfaces.owu.i_owu_api_key_resolver import IOwuApiKeyResolver
from src.services.owu.fixed_token_resolver import FixedTokenResolver


async def test_get_returns_verbatim_token():
    """The token given at construction is returned unchanged. No
    rotation, no decoration, no cache invalidation — just the bytes."""
    resolver = FixedTokenResolver("sk-deadbeef-1234")
    assert await resolver.get() == "sk-deadbeef-1234"
    assert await resolver.get() == "sk-deadbeef-1234"


def test_resolver_is_iowuapikey_resolver():
    """Production sites typecheck for the interface. Without inheritance,
    the OwuKnowledgeService / OwuRetrievalService constructors would
    accept FixedTokenResolver only by accident."""
    assert isinstance(FixedTokenResolver("sk-x"), IOwuApiKeyResolver)


@pytest.mark.parametrize("bad", ["", "   ", "\t\n"])
def test_empty_or_whitespace_token_rejected(bad: str):
    """A blank token produces a 401 from OWU four call stacks deep.
    Fail at construction so the operator sees the real cause at the
    site that built the resolver."""
    with pytest.raises(ValueError, match="non-empty token"):
        FixedTokenResolver(bad)
