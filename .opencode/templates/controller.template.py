"""
CONTROLLER TEMPLATE — FastAPI Router
=====================================
Pattern: Thin layer only. No business logic here.
- Receives HTTP request
- Delegates entirely to service
- Returns typed response model

Equivalent of: ClientController.cs
"""

from typing import Annotated

from fastapi import APIRouter, Depends, status

# --- Import typed models (never return raw dicts) ---
from .models.request_template import (
    XxxCollectionFilterRequest,
    XxxCreateRequest,
    XxxUpdateRequest,
)
from .models.response_template import XxxCollectionItemResponse, XxxResponse
from .models.shared_model_template import IdModel, PagedCollectionModel

# --- Import service interface (never the concrete implementation) ---
from .service_interface_template import IXxxService


# --- DI placeholder; define the real factory in src/services/api/dependencies.py ---
def get_xxx_service() -> IXxxService:
    raise NotImplementedError("Replace this placeholder with the project's service factory")


router = APIRouter(
    # Set the mount prefix in src/core/api/routers.py.
    tags=["Xxx"],
    # Apply the auth dependencies required by the route's contract.
    # dependencies=[Depends(require_authenticated_user)],
)


@router.get(
    "",
    response_model=PagedCollectionModel[XxxCollectionItemResponse],
    # Explicit status codes — mirrors [Ok], [NotFound] attributes from .NET
    status_code=status.HTTP_200_OK,
    summary="Get paginated collection of Xxx",
)
async def get_collection(
    # Query params auto-bound from Pydantic model using Depends()
    filter: Annotated[XxxCollectionFilterRequest, Depends()],
    service: Annotated[IXxxService, Depends(get_xxx_service)],
) -> PagedCollectionModel[XxxCollectionItemResponse]:
    # Controller body: one line — delegate to service
    return await service.get_collection_async(filter)


@router.get(
    "/{xxx_id}",
    response_model=XxxResponse,
    status_code=status.HTTP_200_OK,
    summary="Get single Xxx by ID",
    responses={404: {"description": "Not found"}},
)
async def get_by_id(
    xxx_id: int,
    service: Annotated[IXxxService, Depends(get_xxx_service)],
) -> XxxResponse:
    # Service raises NotFoundException — caught by global exception handler
    return await service.get_async(xxx_id)


@router.post(
    "",
    response_model=IdModel,
    status_code=status.HTTP_201_CREATED,
    summary="Create new Xxx",
    responses={409: {"description": "Conflict — already exists"}},
)
async def create(
    model: XxxCreateRequest,
    service: Annotated[IXxxService, Depends(get_xxx_service)],
) -> IdModel:
    return await service.create_async(model)


@router.put(
    "/{xxx_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Update existing Xxx",
    responses={404: {"description": "Not found"}, 409: {"description": "Conflict"}},
)
async def update(
    xxx_id: int,
    model: XxxUpdateRequest,
    service: Annotated[IXxxService, Depends(get_xxx_service)],
) -> None:
    await service.update_async(xxx_id, model)


@router.delete(
    "/{xxx_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Xxx",
    responses={404: {"description": "Not found"}},
)
async def delete(
    xxx_id: int,
    service: Annotated[IXxxService, Depends(get_xxx_service)],
) -> None:
    await service.delete_async(xxx_id)
