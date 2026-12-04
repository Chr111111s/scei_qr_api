from datetime import UTC, datetime
from typing import Any, overload

from app.domain.entities import (
    Equipment,
    Incident,
    IncidentChange,
    IncidentNote,
    Usage,
    User,
    UserSummary,
)


def iso_timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def auth_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "fullName": user.full_name,
        "rol": user.rol.value,
    }


def user_public(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "fullName": user.full_name,
        "correo": user.correo,
        "matricula": user.matricula,
        "rol": user.rol.value,
        "activo": user.activo,
        "createdAt": iso_timestamp(user.created_at),
    }


def user_summary(user: UserSummary | None) -> dict[str, Any] | None:
    if user is None:
        return None
    return {"id": user.id, "username": user.username, "fullName": user.full_name}


@overload
def equipment_public(equipment: Equipment) -> dict[str, Any]: ...


@overload
def equipment_public(equipment: None) -> None: ...


def equipment_public(equipment: Equipment | None) -> dict[str, Any] | None:
    # HU-AD-06: el token del QR nunca viaja en JSON. Quien lo conoce puede registrar uso sin
    # estar frente a la computadora; el alumno y soporte lo obtienen solo de la cámara y el QR
    # del administrador lo dibuja el servidor (/equipos/{id}/qr y /equipos/etiquetas).
    if equipment is None:
        return None
    return {
        "id": equipment.id,
        "codigo": equipment.codigo,
        "nombre": equipment.nombre,
        "descripcion": equipment.descripcion,
        "ubicacion": equipment.ubicacion,
        "laboratorio": equipment.laboratorio,
        "activo": equipment.activo,
        "createdAt": iso_timestamp(equipment.created_at),
    }


def usage_public(usage: Usage, *, include_alumno: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": usage.id,
        "alumnoId": usage.alumno_id,
        "equipoId": usage.equipo_id,
        "inicio": iso_timestamp(usage.inicio),
        "fin": iso_timestamp(usage.fin),
        "estado": usage.estado.value,
        "equipo": equipment_public(usage.equipo),
        # HU-AL-04: ALUMNO, ADMIN o AUTOMATICO; nulo mientras sigue activo.
        "cierre": usage.cierre.value if usage.cierre else None,
    }
    if include_alumno:
        payload["cerradoPor"] = user_summary(usage.cerrado_por)
        alumno = user_summary(usage.alumno)
        if alumno is not None and usage.alumno is not None:
            # HU-AD-08: el administrador identifica al alumno por su matrícula.
            alumno["matricula"] = usage.alumno.matricula
        payload["alumno"] = alumno
    return payload


def incident_public(incident: Incident) -> dict[str, Any]:
    return {
        "id": incident.id,
        "equipoId": incident.equipo_id,
        "reportadaPorId": incident.reportada_por_id,
        "atendidaPorId": incident.atendida_por_id,
        "folio": incident.folio,
        "tipo": incident.tipo.value,
        "titulo": incident.titulo,
        "descripcion": incident.descripcion,
        # La ruta del archivo es interna: la foto se pide con sesión.
        "fotoUrl": f"/api/v1/incidencias/{incident.id}/foto" if incident.foto_url else None,
        "estado": incident.estado.value,
        "solucion": incident.solucion,
        "creadaEn": iso_timestamp(incident.creada_en),
        "actualizadaEn": iso_timestamp(incident.actualizada_en),
        "resueltaEn": iso_timestamp(incident.resuelta_en),
        "equipo": equipment_public(incident.equipo),
        "reportadaPor": user_summary(incident.reportada_por),
        "atendidaPor": user_summary(incident.atendida_por),
    }


def note_public(nota: IncidentNote) -> dict[str, Any]:
    return {
        "id": nota.id,
        "texto": nota.texto,
        "fecha": iso_timestamp(nota.creada_en),
        "autor": user_summary(nota.autor),
    }


def incident_detail(
    incident: Incident, cambios: list[IncidentChange], notas: list[IncidentNote]
) -> dict[str, Any]:
    return {
        **incident_public(incident),
        "historial": [
            {
                "estadoAnterior": cambio.anterior.value if cambio.anterior else None,
                "estadoNuevo": cambio.nuevo.value,
                "fecha": iso_timestamp(cambio.creado_en),
                "usuario": user_summary(cambio.usuario),
                "motivo": cambio.motivo,
            }
            for cambio in cambios
        ],
        "notas": [note_public(nota) for nota in notas],
    }
