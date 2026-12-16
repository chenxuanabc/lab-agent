from sqlalchemy.orm import Session, joinedload

from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.schemas.equipment import (
    EquipmentCreateRequest,
    EquipmentResponse,
    EquipmentUpdateRequest,
)


def _to_response(item: Equipment) -> EquipmentResponse:
    return EquipmentResponse(
        id=item.id,
        lab_id=item.lab_id,
        lab_name=item.lab.name if item.lab else None,
        name=item.name,
        description=item.description,
        img=item.img,
        spec=item.spec,
        quantity=item.quantity,
        status=item.status,
    )


def get_equipment_page_list(
    db: Session,
    page: int,
    page_size: int,
    keywords: str | None = None,
    lab_id: int | None = None,
):
    """分页查询实验室设备"""
    query = db.query(Equipment).options(joinedload(Equipment.lab))
    if keywords:
        query = query.filter(Equipment.name.ilike(f"%{keywords}%"))
    if lab_id is not None:
        query = query.filter(Equipment.lab_id == lab_id)
    total = query.count()
    items = (
        query.order_by(Equipment.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PageResponse(list=[_to_response(item) for item in items], total=total)


def create_equipment(db: Session, data: EquipmentCreateRequest) -> EquipmentResponse:
    """新增实验室设备"""
    lab = db.query(Lab).filter(Lab.id == data.lab_id).first()
    if not lab:
        raise BusinessException(message="所属实验室不存在")

    exists = (
        db.query(Equipment)
        .filter(Equipment.lab_id == data.lab_id, Equipment.name == data.name)
        .first()
    )
    if exists:
        raise BusinessException(message="同一个实验室不能存在同名的设备")

    equipment = Equipment(**data.model_dump())
    db.add(equipment)
    db.commit()
    db.refresh(equipment)
    return _to_response(equipment)


def update_equipment(
    db: Session, equipment_id: int, data: EquipmentUpdateRequest
) -> EquipmentResponse:
    """更新实验室设备"""
    equipment = (
        db.query(Equipment)
        .options(joinedload(Equipment.lab))
        .filter(Equipment.id == equipment_id)
        .first()
    )
    if not equipment:
        raise BusinessException(message="实验室设备不存在")

    payload = data.model_dump(exclude_none=True)
    target_lab_id = payload.get("lab_id", equipment.lab_id)
    target_name = payload.get("name", equipment.name)

    if "lab_id" in payload:
        lab = db.query(Lab).filter(Lab.id == payload["lab_id"]).first()
        if not lab:
            raise BusinessException(message="所属实验室不存在")

    exists = (
        db.query(Equipment)
        .filter(
            Equipment.lab_id == target_lab_id,
            Equipment.name == target_name,
            Equipment.id != equipment_id,
        )
        .first()
    )
    if exists:
        raise BusinessException(message="同一个实验室不能存在同名的设备")

    for field, value in payload.items():
        setattr(equipment, field, value)
    db.commit()
    db.refresh(equipment)
    return _to_response(equipment)


def delete_equipment(db: Session, equipment_id: int) -> None:
    """删除实验室设备"""
    equipment = db.query(Equipment).filter(Equipment.id == equipment_id).first()
    if not equipment:
        raise BusinessException(message="实验室设备不存在")
    db.delete(equipment)
    db.commit()
