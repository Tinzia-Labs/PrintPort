"""Custom/extra fields for spoolman entities."""

import json
import logging

from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from services.printport_inventory.core.database import filament as db_filament
from services.printport_inventory.core.database import setting as db_setting
from services.printport_inventory.core.database import spool as db_spool
from services.printport_inventory.core.database import vendor as db_vendor
from services.printport_inventory.core.exceptions import ItemNotFoundError
from services.printport_inventory.core.extra_field_registry import (
    EntityType,
    ExtraField,
    ExtraFieldParameters,
    ExtraFieldType,
    add_or_update_extra_field,
    extra_field_cache,
    get_extra_fields,
    registry_lock,
    validate_extra_field,
    validate_extra_field_dict,
    validate_extra_field_value,
)
from services.printport_inventory.core.settings import parse_setting

logger = logging.getLogger(__name__)

__all__ = [
    "EntityType",
    "ExtraField",
    "ExtraFieldParameters",
    "ExtraFieldType",
    "add_or_update_extra_field",
    "delete_extra_field",
    "extra_field_cache",
    "get_extra_fields",
    "populate_with_defaults",
    "validate_extra_field",
    "validate_extra_field_dict",
    "validate_extra_field_value",
]


async def delete_extra_field(db: AsyncSession, entity_type: EntityType, key: str) -> None:
    """Delete an extra field for a specific entity type.

    The stored values are cleared first and the definition removed last: if a cleanup fails, the field still
    exists and deleting it again finishes the job (never a missing definition with values left behind)."""
    async with registry_lock():
        extra_field_cache.pop(entity_type, None)
        await _delete(db, entity_type, key)


async def _delete(db: AsyncSession, entity_type: EntityType, key: str) -> None:
    extra_fields = await get_extra_fields(db, entity_type)

    # Check if the field exists
    if not any(field.key == key for field in extra_fields):
        raise ItemNotFoundError(f"Extra field with key {key} does not exist.")

    extra_fields = [field for field in extra_fields if field.key != key]

    if entity_type == EntityType.vendor:
        await db_vendor.clear_extra_field(db, key)
    elif entity_type == EntityType.filament:
        await db_filament.clear_extra_field(db, key)
    elif entity_type == EntityType.spool:
        await db_spool.clear_extra_field(db, key)
    else:
        raise ValueError(f"Unknown entity type {entity_type.name}.")

    setting_def = parse_setting(f"extra_fields_{entity_type.name}")
    await db_setting.update(db=db, definition=setting_def, value=json.dumps(jsonable_encoder(extra_fields)))
    extra_field_cache[entity_type] = extra_fields

    logger.info("Deleted extra field %r for entity type %r.", key, entity_type.name)


async def populate_with_defaults(db: AsyncSession, entity_type: EntityType, existing: dict[str, str]) -> None:
    """Populate the given list of extra fields with defaults."""
    extra_fields = await get_extra_fields(db, entity_type)
    for extra_field in extra_fields:
        if extra_field.default_value is None:
            continue
        if extra_field.key in existing:
            continue
        existing[extra_field.key] = extra_field.default_value
