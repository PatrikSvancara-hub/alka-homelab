"""HTTP layer — outbound transport + inbound routing.

Groups every module that decides how the app talks HTTP, in either
direction:

  * :mod:`src.core.api.api_routing`     — URL prefix + scheme builder
                                           (``/api/v1/...``, scheme switch).
  * :mod:`src.core.api.routers`         — FastAPI router-registration table
                                           (``get_router_configurations``).
  * :mod:`src.core.api.http_api_client` — outbound httpx wrapper
                                           (:class:`HttpApiClient`) +
                                           module-level helpers.
"""
