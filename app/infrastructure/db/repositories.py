from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, literal, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.domain.entities import (
    Equipment,
    EquipmentUsageCount,
    Incident,
    IncidentChange,
    IncidentNote,
    Usage,
    User,
    UserSummary,
)
from app.domain.enums import CierreUso, EstadoIncidencia, EstadoUso, Rol, TipoIncidencia
from app.domain.exceptions import ConflictError
from app.domain.ports.repositories import CERRAR_SESIONES
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import (
    Equipo,
    Incidencia,
    IncidenciaCambio,
    IncidenciaNota,
    Uso,
    Usuario,
)


def _user(row: Usuario) -> User:
    return User(
        id=row.id,
        username=row.username,
        password_hash=row.password_hash,
        full_name=row.full_name,
        rol=Rol(row.rol),
        activo=row.activo,
        fcm_token=row.fcm_token,
        created_at=row.created_at,
        correo=row.correo,
        matricula=row.matricula,
        sesion_version=row.sesion_version,
    )


def _equipment(row: Equipo) -> Equipment:
    return Equipment(
        id=row.id,
        codigo=row.codigo,
        nombre=row.nombre,
        descripcion=row.descripcion,
        ubicacion=row.ubicacion,
        qr_token=row.qr_token,
        activo=row.activo,
        created_at=row.created_at,
        laboratorio=row.laboratorio,
    )


def _summary(row: Usuario | None) -> UserSummary | None:
    if row is None:
        return None
    return UserSummary(
        id=row.id, username=row.username, full_name=row.full_name, matricula=row.matricula
    )


# HU-AD-08: la búsqueda de alumnos ignora acentos y mayúsculas. Se quitan antes de
# `lower`, que en algunas configuraciones de la base solo convierte ASCII.
_CON_ACENTO = "ÁÉÍÓÚÜÑáéíóúüñ"
_SIN_ACENTO = "AEIOUUNaeiouun"


def _sin_acentos(valor: Any) -> Any:
    return func.lower(func.translate(valor, _CON_ACENTO, _SIN_ACENTO))


def _asignar_usuario(row: Usuario, values: dict[str, Any]) -> None:
    for key, value in values.items():
        if key == CERRAR_SESIONES:
            if value:
                # HU-GEN-02: los tokens emitidos antes dejan de servir y no se envían más avisos.
                row.sesion_version = Usuario.sesion_version + 1
                row.fcm_token = None
            continue
        setattr(row, key, value)


def _patron(texto: str) -> str:
    """`%` y `_` se buscan tal cual; `\\` es el escape."""
    return "%" + "".join("\\" + c if c in "\\%_" else c for c in texto) + "%"


_USAGE_UNIQUE_INDEXES = (
    "Uso_alumnoId_idempotencyKey_key",
    "Uso_alumnoId_activo_key",
    "Uso_equipoId_activo_key",
)


def _usage(row: Uso) -> Usage:
    return Usage(
        id=row.id,
        alumno_id=row.alumno_id,
        equipo_id=row.equipo_id,
        inicio=row.inicio,
        fin=row.fin,
        estado=EstadoUso(row.estado),
        equipo=_equipment(row.equipo) if row.equipo is not None else None,
        alumno=_summary(row.alumno) if row.alumno is not None else None,
        idempotency_key=row.idempotency_key,
        cierre=CierreUso(row.cierre) if row.cierre else None,
        cerrado_por=_summary(row.cerrado_por),
    )


def _carga_uso() -> tuple[Any, ...]:
    """Todo lo que `_usage` lee: en async no se puede cargar después."""
    return (selectinload(Uso.equipo), selectinload(Uso.alumno), selectinload(Uso.cerrado_por))


async def _cerrar_uso_activo(
    session: AsyncSession, condicion: Any, *, cerrado_por_id: int | None
) -> int | None:
    """HU-AL-04: cierra el uso activo que cumpla la condición, sin confirmar la transacción."""
    result = await session.execute(
        update(Uso)
        .where(condicion, Uso.estado == EstadoUso.ACTIVO)
        .values(
            fin=utcnow(),
            estado=EstadoUso.FINALIZADO,
            cierre=CierreUso.ADMIN.value,
            cerrado_por_id=cerrado_por_id,
        )
        .returning(Uso.id)
    )
    return result.scalar_one_or_none()


async def _usos_por_id(session: AsyncSession, ids: Sequence[int]) -> list[Usage]:
    if not ids:
        return []
    result = await session.execute(
        select(Uso).where(Uso.id.in_(ids)).options(*_carga_uso()).order_by(Uso.id)
    )
    return [_usage(row) for row in result.scalars().all()]


def _incident(row: Incidencia) -> Incident:
    return Incident(
        id=row.id,
        equipo_id=row.equipo_id,
        reportada_por_id=row.reportada_por_id,
        atendida_por_id=row.atendida_por_id,
        titulo=row.titulo,
        descripcion=row.descripcion,
        foto_url=row.foto_url,
        estado=EstadoIncidencia(row.estado),
        solucion=row.solucion,
        creada_en=row.creada_en,
        actualizada_en=row.actualizada_en,
        equipo=_equipment(row.equipo) if row.equipo is not None else None,
        reportada_por=_summary(row.reportada_por),
        atendida_por=_summary(row.atendida_por),
        tipo=TipoIncidencia(row.tipo),
        resuelta_en=getattr(row, "resuelta_en", None),
    )


def _note(row: IncidenciaNota) -> IncidentNote:
    return IncidentNote(
        id=row.id,
        texto=row.texto,
        creada_en=row.creada_en,
        autor=_summary(row.autor) if row.autor is not None else None,
    )


class SqlAlchemyUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_all(self, *, rol: Rol | None, activo: bool | None, q: str | None) -> list[User]:
        stmt = select(Usuario)
        if rol is not None:
            stmt = stmt.where(Usuario.rol == rol)
        if activo is not None:
            stmt = stmt.where(Usuario.activo == activo)
        if q:
            pattern = f"%{q}%"
            stmt = stmt.where(
                or_(
                    Usuario.username.ilike(pattern),
                    Usuario.full_name.ilike(pattern),
                    Usuario.correo.ilike(pattern),
                    Usuario.matricula.ilike(pattern),
                )
            )
        stmt = stmt.order_by(Usuario.id.asc())
        result = await self.session.execute(stmt)
        return [_user(row) for row in result.scalars().all()]

    async def find_by_id(self, user_id: int) -> User | None:
        row = await self.session.get(Usuario, user_id)
        return _user(row) if row else None

    async def find_by_username(self, username: str) -> User | None:
        result = await self.session.execute(select(Usuario).where(Usuario.username == username))
        row = result.scalar_one_or_none()
        return _user(row) if row else None

    async def find_by_login(self, identifier: str) -> User | None:
        result = await self.session.execute(
            select(Usuario).where(
                or_(Usuario.username == identifier, Usuario.matricula == identifier.upper())
            )
        )
        row = result.scalar_one_or_none()
        return _user(row) if row else None

    async def find_by_fcm_token(self, token: str) -> User | None:
        result = await self.session.execute(select(Usuario).where(Usuario.fcm_token == token))
        row = result.scalar_one_or_none()
        return _user(row) if row else None

    async def exists_username(self, username: str, *, exclude_id: int | None = None) -> bool:
        stmt = select(Usuario.id).where(Usuario.username == username)
        if exclude_id is not None:
            stmt = stmt.where(Usuario.id != exclude_id)
        result = await self.session.execute(stmt.limit(1))
        return result.scalar_one_or_none() is not None

    async def exists_correo(self, correo: str, *, exclude_id: int | None = None) -> bool:
        stmt = select(Usuario.id).where(func.lower(Usuario.correo) == correo.lower())
        if exclude_id is not None:
            stmt = stmt.where(Usuario.id != exclude_id)
        result = await self.session.execute(stmt.limit(1))
        return result.scalar_one_or_none() is not None

    async def exists_matricula(self, matricula: str, *, exclude_id: int | None = None) -> bool:
        stmt = select(Usuario.id).where(Usuario.matricula == matricula)
        if exclude_id is not None:
            stmt = stmt.where(Usuario.id != exclude_id)
        result = await self.session.execute(stmt.limit(1))
        return result.scalar_one_or_none() is not None

    async def create(
        self,
        *,
        username: str,
        password_hash: str,
        full_name: str,
        rol: Rol,
        activo: bool,
        correo: str | None = None,
        matricula: str | None = None,
    ) -> User:
        row = Usuario(
            username=username,
            password_hash=password_hash,
            full_name=full_name,
            rol=rol,
            activo=activo,
            correo=correo,
            matricula=matricula,
        )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return _user(row)

    async def update(self, user_id: int, values: dict[str, Any]) -> User:
        row = await self.session.get(Usuario, user_id)
        if row is None:
            raise LookupError(user_id)
        _asignar_usuario(row, values)
        await self.session.commit()
        await self.session.refresh(row)
        return _user(row)

    async def update_cerrando_uso(
        self, user_id: int, values: dict[str, Any], *, autor_id: int | None
    ) -> tuple[User, Usage | None]:
        """HU-AL-04: guarda el cambio y cierra el uso activo del alumno en la misma transacción."""
        row = await self.session.get(Usuario, user_id)
        if row is None:
            raise LookupError(user_id)
        _asignar_usuario(row, values)
        uso_id = await _cerrar_uso_activo(
            self.session, Uso.alumno_id == user_id, cerrado_por_id=autor_id
        )
        await self.session.commit()
        await self.session.refresh(row)
        usos = await _usos_por_id(self.session, [uso_id] if uso_id else [])
        return _user(row), (usos[0] if usos else None)

    async def update_liberando(
        self, user_id: int, values: dict[str, Any], *, autor_id: int, motivo: str
    ) -> tuple[User, list[int]]:
        """HU-AD-03: guarda el cambio y regresa a Pendiente las incidencias en atención del
        técnico, en la misma transacción (nunca queda una sin quien la atienda)."""
        row = await self.session.get(Usuario, user_id)
        if row is None:
            raise LookupError(user_id)
        _asignar_usuario(row, values)
        ahora = utcnow()
        result = await self.session.execute(
            update(Incidencia)
            .where(
                Incidencia.atendida_por_id == user_id,
                Incidencia.estado == EstadoIncidencia.EN_ATENCION,
            )
            .values(estado=EstadoIncidencia.PENDIENTE, atendida_por_id=None, actualizada_en=ahora)
            .returning(Incidencia.id)
        )
        liberadas = sorted(result.scalars().all())
        self.session.add_all(
            IncidenciaCambio(
                incidencia_id=incidencia_id,
                estado_anterior=EstadoIncidencia.EN_ATENCION,
                estado_nuevo=EstadoIncidencia.PENDIENTE,
                usuario_id=autor_id,
                creado_en=ahora,
                motivo=motivo,
            )
            for incidencia_id in liberadas
        )
        await self.session.commit()
        await self.session.refresh(row)
        return _user(row), liberadas

    async def update_fcm_token(self, user_id: int, token: str) -> bool:
        row = await self.session.get(Usuario, user_id)
        if row is None:
            return False
        # El mismo teléfono con otra cuenta: el token deja de ser del usuario anterior.
        await self.session.execute(
            update(Usuario)
            .where(Usuario.fcm_token == token, Usuario.id != user_id)
            .values(fcm_token=None)
        )
        row.fcm_token = token
        await self.session.commit()
        return True

    async def clear_fcm_token(self, user_id: int) -> None:
        await self.session.execute(
            update(Usuario).where(Usuario.id == user_id).values(fcm_token=None)
        )
        await self.session.commit()

    async def cerrar_sesiones(self, user_id: int) -> None:
        """HU-GEN-02: invalida todos los tokens de la cuenta y deja de enviarle avisos."""
        await self.session.execute(
            update(Usuario)
            .where(Usuario.id == user_id)
            .values(sesion_version=Usuario.sesion_version + 1, fcm_token=None)
        )
        await self.session.commit()

    async def clear_fcm_tokens(self, tokens: Sequence[str]) -> None:
        if not tokens:
            return
        await self.session.execute(
            update(Usuario).where(Usuario.fcm_token.in_(list(tokens))).values(fcm_token=None)
        )
        await self.session.commit()


class SqlAlchemyEquipmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_all(
        self,
        *,
        activo: bool | None,
        q: str | None,
        ubicacion: str | None,
        laboratorio: str | None = None,
    ) -> list[Equipment]:
        stmt = select(Equipo)
        if activo is not None:
            stmt = stmt.where(Equipo.activo == activo)
        # HU-AD-05: lo escrito se busca tal cual; `%` y `_` no son comodines.
        if ubicacion:
            stmt = stmt.where(Equipo.ubicacion.ilike(_patron(ubicacion), escape="\\"))
        if laboratorio:
            stmt = stmt.where(Equipo.laboratorio.ilike(_patron(laboratorio), escape="\\"))
        if q:
            pattern = _patron(q)
            stmt = stmt.where(
                or_(
                    Equipo.codigo.ilike(pattern, escape="\\"),
                    Equipo.nombre.ilike(pattern, escape="\\"),
                )
            )
        stmt = stmt.order_by(Equipo.codigo.asc())
        result = await self.session.execute(stmt)
        return [_equipment(row) for row in result.scalars().all()]

    async def find_by_id(self, equipment_id: int) -> Equipment | None:
        row = await self.session.get(Equipo, equipment_id)
        return _equipment(row) if row else None

    async def find_by_code(self, codigo: str) -> Equipment | None:
        result = await self.session.execute(select(Equipo).where(Equipo.codigo == codigo))
        row = result.scalar_one_or_none()
        return _equipment(row) if row else None

    async def find_by_qr_token(self, qr_token: str) -> Equipment | None:
        result = await self.session.execute(select(Equipo).where(Equipo.qr_token == qr_token))
        row = result.scalar_one_or_none()
        return _equipment(row) if row else None

    async def create(
        self,
        *,
        codigo: str,
        nombre: str,
        descripcion: str | None,
        ubicacion: str,
        qr_token: str,
        laboratorio: str | None = None,
    ) -> Equipment:
        row = Equipo(
            codigo=codigo,
            nombre=nombre,
            descripcion=descripcion,
            ubicacion=ubicacion,
            laboratorio=laboratorio,
            qr_token=qr_token,
            activo=True,
        )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return _equipment(row)

    async def update(self, equipment_id: int, values: dict[str, Any]) -> Equipment:
        row = await self.session.get(Equipo, equipment_id)
        if row is None:
            raise LookupError(equipment_id)
        for key, value in values.items():
            setattr(row, key, value)
        await self.session.commit()
        await self.session.refresh(row)
        return _equipment(row)

    async def update_cerrando_uso(
        self, equipment_id: int, values: dict[str, Any], *, autor_id: int | None
    ) -> tuple[Equipment, Usage | None]:
        """HU-AL-04: guarda el cambio y cierra el uso activo del equipo en la misma transacción."""
        row = await self.session.get(Equipo, equipment_id)
        if row is None:
            raise LookupError(equipment_id)
        for key, value in values.items():
            setattr(row, key, value)
        uso_id = await _cerrar_uso_activo(
            self.session, Uso.equipo_id == equipment_id, cerrado_por_id=autor_id
        )
        await self.session.commit()
        await self.session.refresh(row)
        usos = await _usos_por_id(self.session, [uso_id] if uso_id else [])
        return _equipment(row), (usos[0] if usos else None)

    async def update_qr_token(self, equipment_id: int, qr_token: str) -> Equipment:
        return await self.update(equipment_id, {"qr_token": qr_token})


class SqlAlchemyUsageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_active_by_alumno(self, alumno_id: int) -> Usage | None:
        stmt = (
            select(Uso)
            .where(Uso.alumno_id == alumno_id, Uso.estado == EstadoUso.ACTIVO)
            .options(*_carga_uso())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _usage(row) if row else None

    async def find_active_by_equipo(self, equipo_id: int) -> Usage | None:
        stmt = (
            select(Uso)
            .where(Uso.equipo_id == equipo_id, Uso.estado == EstadoUso.ACTIVO)
            .options(*_carga_uso())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _usage(row) if row else None

    async def find_by_id(self, usage_id: int) -> Usage | None:
        stmt = select(Uso).where(Uso.id == usage_id).options(*_carga_uso())
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _usage(row) if row else None

    async def find_by_idempotency_key(self, alumno_id: int, idempotency_key: str) -> Usage | None:
        stmt = (
            select(Uso)
            .where(
                Uso.alumno_id == alumno_id,
                Uso.idempotency_key == idempotency_key,
            )
            .options(*_carga_uso())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _usage(row) if row else None

    async def create(
        self, *, alumno_id: int, equipo_id: int, idempotency_key: str | None = None
    ) -> Usage:
        row = Uso(
            alumno_id=alumno_id,
            equipo_id=equipo_id,
            inicio=utcnow(),
            estado=EstadoUso.ACTIVO,
            idempotency_key=idempotency_key,
        )
        self.session.add(row)
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            if not any(name in str(exc.orig) for name in _USAGE_UNIQUE_INDEXES):
                raise
            raise ConflictError(
                "El equipo ya está en uso o ya tiene un uso activo. "
                "Finalícelo antes de registrar otro."
            ) from exc
        created = await self.find_by_id(row.id)
        assert created is not None
        return created

    async def finalize(
        self, usage_id: int, *, cierre: CierreUso, cerrado_por_id: int | None
    ) -> Usage | None:
        """Solo si sigue activo: entre dos cierres simultáneos gana uno; el otro recibe None."""
        result = await self.session.execute(
            update(Uso)
            .where(Uso.id == usage_id, Uso.estado == EstadoUso.ACTIVO)
            .values(
                fin=utcnow(),
                estado=EstadoUso.FINALIZADO,
                cierre=cierre.value,
                cerrado_por_id=cerrado_por_id,
            )
            .returning(Uso.id)
        )
        cerrado = result.scalar_one_or_none()
        await self.session.commit()
        if cerrado is None:
            return None
        return await self.find_by_id(usage_id)

    async def cerrar_vencidos(
        self,
        limite: timedelta,
        *,
        alumno_id: int | None = None,
        equipo_id: int | None = None,
    ) -> list[Usage]:
        """HU-AL-04: cierra los usos activos que ya duraron `limite`.

        Terminan al cumplirlo, no ahora: la duración no crece por el olvido. Con
        `alumno_id` o `equipo_id` solo revisa los de ese alumno o ese equipo.
        """
        condiciones: list[Any] = [
            Uso.estado == EstadoUso.ACTIVO,
            Uso.inicio <= utcnow() - limite,
        ]
        alcance = [
            *([Uso.alumno_id == alumno_id] if alumno_id is not None else []),
            *([Uso.equipo_id == equipo_id] if equipo_id is not None else []),
        ]
        if alcance:
            condiciones.append(or_(*alcance))
        result = await self.session.execute(
            update(Uso)
            .where(*condiciones)
            .values(
                fin=Uso.inicio + limite,
                estado=EstadoUso.FINALIZADO,
                cierre=CierreUso.AUTOMATICO.value,
                cerrado_por_id=None,
            )
            .returning(Uso.id)
        )
        ids = sorted(result.scalars().all())
        await self.session.commit()
        return await _usos_por_id(self.session, ids)

    async def list_by_alumno(
        self, alumno_id: int, *, limit: int | None = None, antes_de_id: int | None = None
    ) -> list[Usage]:
        # El id desempata inicios iguales: sin él las páginas podrían repetir u omitir usos.
        stmt = (
            select(Uso)
            .where(Uso.alumno_id == alumno_id)
            .options(*_carga_uso())
            .order_by(Uso.inicio.desc(), Uso.id.desc())
        )
        if antes_de_id is not None:
            # El inicio se compara dentro de la base: la API lo redondea a milisegundos.
            limite = select(Uso.inicio, Uso.id).where(Uso.id == antes_de_id).scalar_subquery()
            stmt = stmt.where(tuple_(Uso.inicio, Uso.id) < limite)
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        return [_usage(row) for row in result.scalars().all()]

    async def list_history(
        self,
        *,
        equipo_id: int | None = None,
        alumno_id: int | None = None,
        alumno: str | None = None,
        laboratorio: str | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str = "inicio",
        descendente: bool = True,
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[Usage], int]:
        """HU-AD-08: una página de usos y el total que cumple los filtros.

        `desde` se incluye y `hasta` no; ambos se comparan con el inicio.
        """
        condiciones: list[Any] = []
        if equipo_id is not None:
            condiciones.append(Uso.equipo_id == equipo_id)
        if alumno_id is not None:
            condiciones.append(Uso.alumno_id == alumno_id)
        if laboratorio is not None:
            condiciones.append(Equipo.laboratorio == laboratorio)
        if desde is not None:
            condiciones.append(Uso.inicio >= desde)
        if hasta is not None:
            condiciones.append(Uso.inicio < hasta)
        if alumno is not None:
            patron = _sin_acentos(_patron(alumno))
            condiciones.append(
                or_(
                    *(
                        _sin_acentos(campo).like(patron, escape="\\")
                        for campo in (
                            Usuario.full_name,
                            Usuario.username,
                            func.coalesce(Usuario.matricula, ""),
                        )
                    )
                )
            )

        base = (
            select(Uso)
            .join(Equipo, Equipo.id == Uso.equipo_id)
            .join(Usuario, Usuario.id == Uso.alumno_id)
            .where(*condiciones)
        )
        total = await self.session.scalar(
            select(func.count()).select_from(base.with_only_columns(Uso.id).subquery())
        )

        columna = {
            "inicio": Uso.inicio,
            "fin": Uso.fin,
            "duracion": Uso.fin - Uso.inicio,
            "equipo": Equipo.codigo,
            "laboratorio": Equipo.laboratorio,
            # Sin acentos ni mayúsculas: el orden no depende de la configuración de la base.
            "alumno": _sin_acentos(Usuario.full_name),
        }[orden]
        principal = columna.desc() if descendente else columna.asc()
        # Los usos en curso (sin fin) y los equipos sin laboratorio van al final.
        # El inicio y el id desempatan: sin ellos las páginas repetirían u omitirían usos.
        stmt = (
            base.options(*_carga_uso())
            .order_by(principal.nulls_last(), Uso.inicio.desc(), Uso.id.desc())
            .offset(offset)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        return [_usage(row) for row in result.scalars().all()], total or 0


class SqlAlchemyIncidentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def _load_options():
        return (
            selectinload(Incidencia.equipo),
            selectinload(Incidencia.reportada_por),
            selectinload(Incidencia.atendida_por),
        )

    async def create(
        self,
        *,
        equipo_id: int,
        reportada_por_id: int,
        tipo: TipoIncidencia,
        titulo: str,
        descripcion: str,
        foto_url: str | None,
        idempotency_key: str | None = None,
    ) -> Incident:
        now = utcnow()
        row = Incidencia(
            equipo_id=equipo_id,
            reportada_por_id=reportada_por_id,
            tipo=tipo,
            titulo=titulo,
            descripcion=descripcion,
            foto_url=foto_url,
            estado=EstadoIncidencia.PENDIENTE,
            idempotency_key=idempotency_key,
            creada_en=now,
            actualizada_en=now,
        )
        self.session.add(row)
        self.session.add(
            IncidenciaCambio(
                incidencia=row,
                estado_nuevo=EstadoIncidencia.PENDIENTE,
                usuario_id=reportada_por_id,
                creado_en=now,
            )
        )
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            if "Incidencia_reportadaPorId_idempotencyKey_key" not in str(exc.orig):
                raise
            raise ConflictError("El reporte ya fue registrado") from exc
        created = await self.find_by_id(row.id)
        assert created is not None
        return created

    async def find_by_idempotency_key(
        self, reportada_por_id: int, idempotency_key: str
    ) -> Incident | None:
        stmt = (
            select(Incidencia)
            .where(
                Incidencia.reportada_por_id == reportada_por_id,
                Incidencia.idempotency_key == idempotency_key,
            )
            .options(*self._load_options())
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _incident(row) if row else None

    async def find_by_id(self, incident_id: int) -> Incident | None:
        stmt = select(Incidencia).where(Incidencia.id == incident_id).options(*self._load_options())
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _incident(row) if row else None

    async def list_by_reporter(self, user_id: int) -> list[Incident]:
        stmt = (
            select(Incidencia)
            .where(Incidencia.reportada_por_id == user_id)
            .options(*self._load_options())
            .order_by(Incidencia.creada_en.desc())
        )
        result = await self.session.execute(stmt)
        return [_incident(row) for row in result.scalars().all()]

    async def list_filtered(
        self,
        *,
        estado: EstadoIncidencia | None,
        equipo_id: int | None,
        laboratorio: str | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        tecnico_id: int | None = None,
        abiertas: bool = False,
        por_resolucion: bool = False,
        folio: tuple[int, int | None] | None = None,
        texto: str | None = None,
    ) -> list[Incident]:
        stmt = select(Incidencia).options(*self._load_options())
        resuelta_en = Incidencia.resuelta_en  # type: ignore[attr-defined]
        # HU-ST-07: el historial se consulta por la fecha de resolución.
        fecha = resuelta_en if por_resolucion else Incidencia.creada_en
        if estado is not None:
            stmt = stmt.where(Incidencia.estado == estado)
        if abiertas:
            stmt = stmt.where(Incidencia.estado != EstadoIncidencia.RESUELTA)
        if equipo_id is not None:
            stmt = stmt.where(Incidencia.equipo_id == equipo_id)
        if laboratorio is not None:
            stmt = stmt.where(Incidencia.equipo.has(Equipo.laboratorio == laboratorio))
        if desde is not None:
            stmt = stmt.where(fecha >= desde)
        if hasta is not None:
            stmt = stmt.where(fecha < hasta)
        if tecnico_id is not None:
            stmt = stmt.where(Incidencia.atendida_por_id == tecnico_id)
        if texto is not None:
            # HU-ST-07: por folio o por el código o nombre del equipo.
            patron = "%" + "".join("\\" + c if c in "\\%_" else c for c in texto) + "%"
            coincide = [
                Incidencia.equipo.has(
                    or_(
                        Equipo.codigo.ilike(patron, escape="\\"),
                        Equipo.nombre.ilike(patron, escape="\\"),
                    )
                )
            ]
            if folio is not None:
                numero, anio = folio
                del_folio = Incidencia.id == numero
                if anio is not None:
                    del_folio = del_folio & (func.extract("year", Incidencia.creada_en) == anio)
                coincide.append(del_folio)
            stmt = stmt.where(or_(*coincide))
        if por_resolucion:
            stmt = stmt.order_by(resuelta_en.desc().nulls_last(), Incidencia.id.desc())
            result = await self.session.execute(stmt)
            return [_incident(row) for row in result.scalars().all()]
        resuelta = Incidencia.estado == EstadoIncidencia.RESUELTA
        stmt = stmt.order_by(
            case(
                (Incidencia.estado == EstadoIncidencia.PENDIENTE, 0),
                (resuelta, 2),
                else_=1,
            ),
            # Lo que falta por atender, de lo más antiguo; lo resuelto, de lo más reciente.
            case((resuelta, None), else_=Incidencia.creada_en),
            Incidencia.creada_en.desc(),
            Incidencia.id,
        )
        result = await self.session.execute(stmt)
        return [_incident(row) for row in result.scalars().all()]

    async def list_supervision(
        self,
        *,
        estado: EstadoIncidencia | None = None,
        laboratorio: str | None = None,
        tecnico_id: int | None = None,
        sin_asignar: bool = False,
        horas_atraso: int | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str | None = None,
        descendente: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Incident], int]:
        """HU-AD-09: una página de incidencias para el administrador y el total.

        `desde` se incluye y `hasta` no, sobre la fecha de reporte. Con `horas_atraso`
        quedan solo las abiertas reportadas hace al menos esas horas.
        """
        ahora = utcnow()
        alumno = aliased(Usuario)
        tecnico = aliased(Usuario)
        resuelta = Incidencia.estado == EstadoIncidencia.RESUELTA
        condiciones: list[Any] = []
        if estado is not None:
            condiciones.append(Incidencia.estado == estado)
        if laboratorio is not None:
            condiciones.append(Equipo.laboratorio == laboratorio)
        if tecnico_id is not None:
            condiciones.append(Incidencia.atendida_por_id == tecnico_id)
        if sin_asignar:
            condiciones.append(Incidencia.atendida_por_id.is_(None))
        if horas_atraso is not None:
            condiciones.append(~resuelta)
            condiciones.append(Incidencia.creada_en <= ahora - timedelta(hours=horas_atraso))
        if desde is not None:
            condiciones.append(Incidencia.creada_en >= desde)
        if hasta is not None:
            condiciones.append(Incidencia.creada_en < hasta)

        base = (
            select(Incidencia)
            .join(Equipo, Equipo.id == Incidencia.equipo_id)
            .join(alumno, alumno.id == Incidencia.reportada_por_id)
            .outerjoin(tecnico, tecnico.id == Incidencia.atendida_por_id)
            .where(*condiciones)
        )
        total = await self.session.scalar(
            select(func.count()).select_from(base.with_only_columns(Incidencia.id).subquery())
        )

        prioridad = case(
            (Incidencia.estado == EstadoIncidencia.PENDIENTE, 0), (resuelta, 2), else_=1
        )
        if orden is None:
            # Lo que falta por atender, de lo más antiguo; lo resuelto, de lo más reciente.
            criterios: list[Any] = [
                prioridad,
                case((resuelta, None), else_=Incidencia.creada_en).asc().nulls_last(),
                Incidencia.creada_en.desc(),
                Incidencia.id.desc(),
            ]
        else:
            resuelta_en = Incidencia.resuelta_en  # type: ignore[attr-defined]
            columna = {
                "folio": Incidencia.id,
                "equipo": Equipo.codigo,
                "laboratorio": Equipo.laboratorio,
                "alumno": _sin_acentos(alumno.full_name),
                "tecnico": _sin_acentos(tecnico.full_name),
                "estado": prioridad,
                "reporte": Incidencia.creada_en,
                # Abiertas: desde el reporte hasta ahora; resueltas: lo que tardaron.
                "antiguedad": case(
                    (resuelta, resuelta_en - Incidencia.creada_en),
                    else_=literal(ahora) - Incidencia.creada_en,
                ),
            }[orden]
            principal = columna.desc() if descendente else columna.asc()
            # Sin técnico o sin laboratorio van al final; el id desempata.
            criterios = [principal.nulls_last(), Incidencia.creada_en.desc(), Incidencia.id.desc()]
        stmt = base.options(*self._load_options()).order_by(*criterios).limit(limit).offset(offset)
        result = await self.session.execute(stmt)
        return [_incident(row) for row in result.scalars().all()], total or 0

    async def list_laboratories(self) -> list[str]:
        stmt = (
            select(Equipo.laboratorio)
            .where(Equipo.laboratorio.is_not(None), func.trim(Equipo.laboratorio) != "")
            .distinct()
            .order_by(Equipo.laboratorio)
        )
        result = await self.session.execute(stmt)
        return [laboratorio for laboratorio in result.scalars().all() if laboratorio]

    async def list_history(
        self, *, estado: EstadoIncidencia | None, tecnico_id: int | None
    ) -> list[Incident]:
        stmt = select(Incidencia).options(*self._load_options())
        if estado is not None:
            stmt = stmt.where(Incidencia.estado == estado)
        if tecnico_id is not None:
            stmt = stmt.where(Incidencia.atendida_por_id == tecnico_id)
        stmt = stmt.order_by(Incidencia.actualizada_en.desc())
        result = await self.session.execute(stmt)
        return [_incident(row) for row in result.scalars().all()]

    async def list_changes(self, incident_id: int) -> list[IncidentChange]:
        # El id respeta el orden real: cada cambio espera a que termine el anterior.
        stmt = (
            select(IncidenciaCambio)
            .where(IncidenciaCambio.incidencia_id == incident_id)
            .options(selectinload(IncidenciaCambio.usuario))
            .order_by(IncidenciaCambio.id)
        )
        result = await self.session.execute(stmt)
        return [
            IncidentChange(
                anterior=EstadoIncidencia(row.estado_anterior) if row.estado_anterior else None,
                nuevo=EstadoIncidencia(row.estado_nuevo),
                creado_en=row.creado_en,
                usuario=_summary(row.usuario) if row.usuario is not None else None,
                motivo=row.motivo,
            )
            for row in result.scalars().all()
        ]

    async def list_notes(self, incident_id: int) -> list[IncidentNote]:
        stmt = (
            select(IncidenciaNota)
            .where(IncidenciaNota.incidencia_id == incident_id)
            .options(selectinload(IncidenciaNota.autor))
            .order_by(IncidenciaNota.id)
        )
        result = await self.session.execute(stmt)
        return [_note(row) for row in result.scalars().all()]

    async def find_note_by_key(
        self, incident_id: int, autor_id: int, idempotency_key: str
    ) -> IncidentNote | None:
        stmt = (
            select(IncidenciaNota)
            .where(
                IncidenciaNota.incidencia_id == incident_id,
                IncidenciaNota.autor_id == autor_id,
                IncidenciaNota.idempotency_key == idempotency_key,
            )
            .options(selectinload(IncidenciaNota.autor))
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _note(row) if row else None

    async def add_note(
        self, incident_id: int, *, autor_id: int, texto: str, idempotency_key: str | None
    ) -> IncidentNote:
        row = IncidenciaNota(
            incidencia_id=incident_id,
            autor_id=autor_id,
            texto=texto,
            idempotency_key=idempotency_key,
            creada_en=utcnow(),
        )
        self.session.add(row)
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            if "IncidenciaNota_incidenciaId_autorId_idempotencyKey_key" not in str(exc.orig):
                raise
            raise ConflictError("La nota ya fue registrada") from exc
        result = await self.session.execute(
            select(IncidenciaNota)
            .where(IncidenciaNota.id == row.id)
            .options(selectinload(IncidenciaNota.autor))
        )
        return _note(result.scalar_one())

    async def take(self, incident_id: int, tecnico_id: int) -> bool:
        # También una que quedó en atención sin técnico, para que no se pierda.
        for anterior in (EstadoIncidencia.PENDIENTE, EstadoIncidencia.EN_ATENCION):
            if await self._cambiar(
                incident_id,
                anterior=anterior,
                nuevo=EstadoIncidencia.EN_ATENCION,
                autor_id=tecnico_id,
                solo_sin_tecnico=anterior == EstadoIncidencia.EN_ATENCION,
                atendida_por_id=tecnico_id,
            ):
                return True
        return False

    async def change_state(
        self,
        incident_id: int,
        *,
        anterior: EstadoIncidencia,
        nuevo: EstadoIncidencia,
        autor_id: int,
    ) -> bool:
        # Nunca queda en atención sin responsable.
        valores: dict[str, Any] = {}
        if nuevo == EstadoIncidencia.EN_ATENCION:
            valores["atendida_por_id"] = autor_id
        return await self._cambiar(
            incident_id, anterior=anterior, nuevo=nuevo, autor_id=autor_id, **valores
        )

    async def add_solution(
        self, incident_id: int, solucion: str, *, tecnico_id: int, autor_id: int
    ) -> bool:
        # Solo si sigue asignada a quien la resuelve, en la misma operación.
        return await self._cambiar(
            incident_id,
            anterior=EstadoIncidencia.EN_ATENCION,
            nuevo=EstadoIncidencia.RESUELTA,
            autor_id=autor_id,
            solo_de=tecnico_id,
            solucion=solucion,
        )

    async def _cambiar(
        self,
        incident_id: int,
        *,
        anterior: EstadoIncidencia,
        nuevo: EstadoIncidencia,
        autor_id: int,
        solo_sin_tecnico: bool = False,
        solo_de: int | None = None,
        **valores: Any,
    ) -> bool:
        """Cambia el estado y guarda su historial en la misma transacción.

        Devuelve `False`, sin registrar nada, si otro cambio se adelantó.
        """
        ahora = utcnow()
        condiciones = [Incidencia.id == incident_id, Incidencia.estado == anterior]
        if solo_sin_tecnico:
            condiciones.append(Incidencia.atendida_por_id.is_(None))
        if solo_de is not None:
            condiciones.append(Incidencia.atendida_por_id == solo_de)
        result = await self.session.execute(
            update(Incidencia)
            .where(*condiciones)
            .values(estado=nuevo, actualizada_en=ahora, **valores)
            .returning(Incidencia.id)
        )
        if result.scalar_one_or_none() is None:
            await self.session.rollback()
            return False
        self.session.add(
            IncidenciaCambio(
                incidencia_id=incident_id,
                estado_anterior=anterior,
                estado_nuevo=nuevo,
                usuario_id=autor_id,
                creado_en=ahora,
            )
        )
        await self.session.commit()
        return True


class SqlAlchemyReportRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _count(self, model: type, *conditions: Any) -> int:
        stmt = select(func.count()).select_from(model)
        if conditions:
            stmt = stmt.where(*conditions)
        result = await self.session.execute(stmt)
        return int(result.scalar_one())

    async def get_estadisticas(self) -> dict[str, Any]:
        total_equipos = await self._count(Equipo)
        equipos_activos = await self._count(Equipo, Equipo.activo.is_(True))
        total_usuarios = await self._count(Usuario)
        alumnos = await self._count(Usuario, Usuario.rol == Rol.ALUMNO)
        soportes = await self._count(Usuario, Usuario.rol == Rol.SOPORTE)
        admins = await self._count(Usuario, Usuario.rol == Rol.ADMIN)
        usos_activos = await self._count(Uso, Uso.estado == EstadoUso.ACTIVO)
        usos_finalizados = await self._count(Uso, Uso.estado == EstadoUso.FINALIZADO)
        pendientes = await self._count(Incidencia, Incidencia.estado == EstadoIncidencia.PENDIENTE)
        en_atencion = await self._count(
            Incidencia, Incidencia.estado == EstadoIncidencia.EN_ATENCION
        )
        resueltas = await self._count(Incidencia, Incidencia.estado == EstadoIncidencia.RESUELTA)

        grouped = await self.session.execute(
            select(Uso.equipo_id, func.count().label("total"))
            .group_by(Uso.equipo_id)
            .order_by(func.count().desc())
            .limit(10)
        )
        grouped_rows = grouped.all()
        equipo_ids = [row.equipo_id for row in grouped_rows]
        equipos_map: dict[int, Equipment] = {}
        if equipo_ids:
            result = await self.session.execute(select(Equipo).where(Equipo.id.in_(equipo_ids)))
            equipos_map = {row.id: _equipment(row) for row in result.scalars().all()}
        usos_por_equipo = [
            {
                "equipo": _equipment_dict(equipos_map.get(row.equipo_id)),
                "totalUsos": int(row.total),
            }
            for row in grouped_rows
        ]

        grouped_tecnicos = await self.session.execute(
            select(Incidencia.atendida_por_id, func.count().label("total"))
            .where(Incidencia.atendida_por_id.is_not(None))
            .group_by(Incidencia.atendida_por_id)
        )
        tecnico_rows = grouped_tecnicos.all()
        tecnico_ids = [row.atendida_por_id for row in tecnico_rows if row.atendida_por_id]
        tecnicos_map: dict[int, UserSummary] = {}
        if tecnico_ids:
            tecnicos_result = await self.session.execute(
                select(Usuario).where(Usuario.id.in_(tecnico_ids))
            )
            tecnicos_map = {
                row.id: UserSummary(id=row.id, username=row.username, full_name=row.full_name)
                for row in tecnicos_result.scalars().all()
            }
        incidencias_por_tecnico = [
            {
                "tecnico": (
                    _summary_dict(tecnicos_map.get(row.atendida_por_id))
                    if row.atendida_por_id
                    else None
                ),
                "totalAtendidas": int(row.total),
            }
            for row in tecnico_rows
        ]

        return {
            "equipos": {"total": total_equipos, "activos": equipos_activos},
            "usuarios": {
                "total": total_usuarios,
                "alumnos": alumnos,
                "soportes": soportes,
                "admins": admins,
            },
            "usos": {"activos": usos_activos, "finalizados": usos_finalizados},
            "incidencias": {
                "pendientes": pendientes,
                "enAtencion": en_atencion,
                "resueltas": resueltas,
            },
            "usosPorEquipo": usos_por_equipo,
            "incidenciasPorTecnico": incidencias_por_tecnico,
        }

    async def get_dashboard(
        self, *, desde: datetime | None = None, hasta: datetime | None = None
    ) -> dict[str, Any]:
        """HU-AD-10: agregados del periodo.

        Las incidencias cuentan por fecha de reporte y los usos por inicio; `desde` se
        incluye y `hasta` no. El tiempo de resolución es el de las reportadas en el periodo
        que ya se resolvieron. Los usos en curso cuentan como uso, pero no suman tiempo.
        """

        def periodo(columna: Any) -> list[Any]:
            condiciones = []
            if desde is not None:
                condiciones.append(columna >= desde)
            if hasta is not None:
                condiciones.append(columna < hasta)
            return condiciones

        en_periodo = periodo(Incidencia.creada_en)
        claves = {
            EstadoIncidencia.PENDIENTE: "pendientes",
            EstadoIncidencia.EN_ATENCION: "enAtencion",
            EstadoIncidencia.RESUELTA: "resueltas",
        }

        def vacio() -> dict[str, int]:
            return {"total": 0, **{clave: 0 for clave in claves.values()}}

        laboratorio = func.nullif(func.trim(Equipo.laboratorio), "")
        filas = await self.session.execute(
            select(laboratorio, Incidencia.estado, func.count())
            .join(Equipo, Equipo.id == Incidencia.equipo_id)
            .where(*en_periodo)
            .group_by(laboratorio, Incidencia.estado)
        )
        totales = vacio()
        por_laboratorio: dict[str | None, dict[str, int]] = {}
        for nombre, estado, cantidad in filas.all():
            grupo = por_laboratorio.setdefault(nombre, vacio())
            for destino in (totales, grupo):
                destino[claves[estado]] += int(cantidad)
                destino["total"] += int(cantidad)
        laboratorios = [
            {"laboratorio": nombre, **grupo}
            for nombre, grupo in sorted(
                por_laboratorio.items(),
                # Más incidencias primero; "sin laboratorio" al final de su empate.
                key=lambda par: (-par[1]["total"], par[0] is None, (par[0] or "").casefold()),
            )
        ]

        resuelta_en = Incidencia.resuelta_en  # type: ignore[attr-defined]
        promedio, resueltas = (
            await self.session.execute(
                select(
                    func.avg(func.extract("epoch", resuelta_en - Incidencia.creada_en)),
                    func.count(resuelta_en),
                ).where(Incidencia.estado == EstadoIncidencia.RESUELTA, *en_periodo)
            )
        ).one()

        con_incidencias = func.count(Incidencia.id).label("total")
        top_incidencias = await self.session.execute(
            select(Equipo, con_incidencias)
            .join(Incidencia, Incidencia.equipo_id == Equipo.id)
            .where(*en_periodo)
            .group_by(Equipo.id)
            .order_by(con_incidencias.desc(), Equipo.codigo.asc())
            .limit(5)
        )

        en_usos = periodo(Uso.inicio)
        duracion = func.coalesce(
            func.sum(func.extract("epoch", Uso.fin - Uso.inicio)).filter(Uso.fin.is_not(None)),
            0,
        )
        usos, en_curso, segundos = (
            await self.session.execute(
                select(
                    func.count(Uso.id),
                    func.count(Uso.id).filter(Uso.estado == EstadoUso.ACTIVO),
                    duracion,
                ).where(*en_usos)
            )
        ).one()
        con_usos = func.count(Uso.id).label("total")
        top_usos = await self.session.execute(
            select(Equipo, con_usos, duracion.label("segundos"))
            .join(Uso, Uso.equipo_id == Equipo.id)
            .where(*en_usos)
            .group_by(Equipo.id)
            .order_by(con_usos.desc(), Equipo.codigo.asc())
            .limit(5)
        )

        def equipo(fila: Equipo) -> dict[str, Any]:
            return {
                "id": fila.id,
                "codigo": fila.codigo,
                "nombre": fila.nombre,
                "laboratorio": fila.laboratorio,
                "activo": fila.activo,
            }

        return {
            "incidencias": {
                **totales,
                "porLaboratorio": laboratorios,
                "resolucion": {
                    "promedioSegundos": None if promedio is None else round(float(promedio)),
                    "resueltas": int(resueltas),
                },
                "equiposConMas": [
                    {"equipo": equipo(fila), "total": int(total)}
                    for fila, total in top_incidencias.all()
                ],
            },
            "usos": {
                "total": int(usos),
                "enCurso": int(en_curso),
                "segundos": round(float(segundos)),
                "equiposMasUsados": [
                    {"equipo": equipo(fila), "total": int(total), "segundos": round(float(seg))}
                    for fila, total, seg in top_usos.all()
                ],
            },
        }

    async def get_equipment_usage_counts(self) -> list[EquipmentUsageCount]:
        usos_count = (
            select(func.count(Uso.id))
            .where(Uso.equipo_id == Equipo.id)
            .correlate(Equipo)
            .scalar_subquery()
        )
        inc_count = (
            select(func.count(Incidencia.id))
            .where(Incidencia.equipo_id == Equipo.id)
            .correlate(Equipo)
            .scalar_subquery()
        )
        stmt = select(Equipo, usos_count, inc_count).order_by(Equipo.id.asc())
        result = await self.session.execute(stmt)
        return [
            EquipmentUsageCount(
                equipment=_equipment(row[0]),
                usos=int(row[1]),
                incidencias=int(row[2]),
            )
            for row in result.all()
        ]

    async def list_usages_for_export(self) -> list[Usage]:
        stmt = select(Uso).options(*_carga_uso()).order_by(Uso.inicio.desc())
        result = await self.session.execute(stmt)
        return [_usage(row) for row in result.scalars().all()]

    async def list_incidents_for_export(self) -> list[Incident]:
        stmt = (
            select(Incidencia)
            .options(
                selectinload(Incidencia.equipo),
                selectinload(Incidencia.reportada_por),
                selectinload(Incidencia.atendida_por),
            )
            .order_by(Incidencia.creada_en.desc())
        )
        result = await self.session.execute(stmt)
        return [_incident(row) for row in result.scalars().all()]


def _equipment_dict(equipment: Equipment | None) -> dict[str, Any] | None:
    if equipment is None:
        return None
    return {
        "id": equipment.id,
        "codigo": equipment.codigo,
        "nombre": equipment.nombre,
    }


def _summary_dict(user: UserSummary | None) -> dict[str, Any] | None:
    if user is None:
        return None
    return {"id": user.id, "username": user.username, "fullName": user.full_name}
