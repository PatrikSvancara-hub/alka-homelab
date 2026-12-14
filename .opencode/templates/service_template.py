"""
SERVICE TEMPLATE — Business Logic Layer
========================================
Pattern: All business logic lives here.
- Never accesses DB directly — only via repository or transaction
- Never returns Entity objects — maps them to domain/response models
- May call other services via their interfaces (injected)
- Mirrors: ClientService.cs

Equivalent of:
    internal class ClientService(IClientRepository repository, IMapper mapper, ...) : IClientService
"""

# Application exceptions are mapped to HTTP by the global handler.
from src.exceptions.base import ConflictException, NotFoundException

from .service_interface_template import IXxxService
from .repository_template import IXxxRepository
from .models.request_template import (
    XxxCreateRequest,
    XxxUpdateRequest,
    XxxCollectionFilterRequest,
)
from .models.response_template import XxxResponse, XxxCollectionItemResponse
from .models.shared_model_template import PagedCollectionModel, IdModel
from .entity_template import XxxEntity


class XxxService(IXxxService):
    """
    Concrete implementation of IXxxService.
    Constructor injection mirrors .NET primary constructor DI.
    """

    def __init__(
        self,
        repository: IXxxRepository,
        # Inject other services via their interfaces — never concrete classes
        # other_service: IOtherService,
    ) -> None:
        # Dependencies stored as private attributes
        self._repository = repository
        # self._other_service = other_service

    async def get_collection_async(
        self,
        filter: XxxCollectionFilterRequest,
    ) -> PagedCollectionModel[XxxCollectionItemResponse]:
        # 1. Fetch from repository (returns entities or raw DB results)
        items, total = await self._repository.get_collection_async(filter)

        # 2. Map entities → response models (never expose Entity directly)
        mapped = [self._map_to_collection_item(item) for item in items]

        # 3. Return typed paged model
        return PagedCollectionModel[XxxCollectionItemResponse](
            values=mapped,
            total_items=total,
        )

    async def get_async(self, xxx_id: int) -> XxxResponse:
        # Repository raises NotFoundException if missing — or handle here
        entity = await self._repository.find_async(xxx_id)

        if entity is None:
            # Raise domain exception — middleware maps this to HTTP 404
            raise NotFoundException(f"Xxx with id={xxx_id} not found")

        return self._map_to_response(entity)

    async def create_async(self, model: XxxCreateRequest) -> IdModel:
        # Business rule validation example
        existing = await self._repository.find_by_name_async(model.name)
        if existing is not None:
            raise ConflictException(f"Xxx with name '{model.name}' already exists")

        # Map request model → entity (never persist a raw model)
        entity = XxxEntity(
            name=model.name,
            # ... map other fields
        )

        await self._repository.add_async(entity)
        # After commit, entity.id is populated by the DB
        return IdModel(id=entity.id)

    async def update_async(self, xxx_id: int, model: XxxUpdateRequest) -> None:
        entity = await self._repository.find_async(xxx_id)

        if entity is None:
            raise NotFoundException(f"Xxx with id={xxx_id} not found")

        # Apply changes to the entity — business logic here, not in repository
        entity.name = model.name
        # entity.status = ... (use state machine pattern if needed)

        await self._repository.update_async(entity)

    async def delete_async(self, xxx_id: int) -> None:
        entity = await self._repository.find_async(xxx_id)

        if entity is None:
            raise NotFoundException(f"Xxx with id={xxx_id} not found")

        await self._repository.delete_async(entity)

    # --- Private mapping helpers ---
    # Equivalent of AutoMapper profiles in .NET
    # Keep mappings explicit and visible — no magic attribute mapping

    def _map_to_response(self, entity: XxxEntity) -> XxxResponse:
        return XxxResponse(
            id=entity.id,
            name=entity.name,
            # ... map all response fields
        )

    def _map_to_collection_item(self, entity: XxxEntity) -> XxxCollectionItemResponse:
        return XxxCollectionItemResponse(
            id=entity.id,
            name=entity.name,
            # collection items typically have fewer fields than full response
        )
