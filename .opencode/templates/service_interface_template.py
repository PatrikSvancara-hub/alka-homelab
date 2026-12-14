"""
SERVICE INTERFACE TEMPLATE — Abstract Base Class
=================================================
Pattern: Every service must have an interface (ABC).
- Controller depends only on the interface, never the concrete class
- Enables testing with mocks/fakes without changing controllers
- Mirrors: IClientService.cs

Rule: Interface lives in its own file (or in a separate interfaces/ subpackage).
"""

from abc import ABC, abstractmethod

from .models.request_template import (
    XxxCreateRequest,
    XxxUpdateRequest,
    XxxCollectionFilterRequest,
)
from .models.response_template import XxxResponse, XxxCollectionItemResponse
from .models.shared_model_template import PagedCollectionModel, IdModel


class IXxxService(ABC):
    """
    Contract for XxxService.
    All methods are async — mirrors Task<T> from .NET.
    Return types are always typed models, never primitives for complex results.
    """

    @abstractmethod
    async def get_collection_async(
        self,
        filter: XxxCollectionFilterRequest,
    ) -> PagedCollectionModel[XxxCollectionItemResponse]:
        """Returns paginated collection. Equivalent of GetCollectionAsync."""
        ...

    @abstractmethod
    async def get_async(self, xxx_id: int) -> XxxResponse:
        """Returns single item. Raises NotFoundException if not found."""
        ...

    @abstractmethod
    async def create_async(self, model: XxxCreateRequest) -> IdModel:
        """Creates new record. Returns IdModel with the new ID."""
        ...

    @abstractmethod
    async def update_async(self, xxx_id: int, model: XxxUpdateRequest) -> None:
        """Updates existing record. Raises NotFoundException if not found."""
        ...

    @abstractmethod
    async def delete_async(self, xxx_id: int) -> None:
        """Deletes record. Raises NotFoundException if not found."""
        ...
