"""Client-side surface for talking to Open WebUI.

Contrast with the sibling :mod:`src.api.controllers` package which describes
what Alka *exposes*; this
package describes what Alka *calls* on the OWU side — endpoint
inventory today, transport conventions tomorrow.

Adding a new OWU endpoint goes here, not in :mod:`src.common.enums`,
because the value is operational ("which OWU URLs do we depend on?"),
not a generic HTTP-protocol enum.
"""

from src.api.owu.endpoint import OwuEndpoint

__all__ = ["OwuEndpoint"]
