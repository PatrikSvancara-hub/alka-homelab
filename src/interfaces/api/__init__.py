"""Abstract contracts for the HTTP transport layer.

Two interfaces describe the value-object pair every HTTP integration
flows through:

  * :class:`ICoreHttpRequest`  — what to send
  * :class:`ICoreHttpResponse` — what came back

Concrete implementations (frozen dataclasses) live in
:mod:`src.core.layer.api`. The transport
(:class:`src.core.api.http_api_client.HttpApiClient`) consumes
:class:`ICoreHttpRequest` and yields :class:`ICoreHttpResponse` so
test doubles or a future non-httpx backend can drop in without
touching call sites.
"""
