from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    select,
    text,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from app.domain.enums import EstadoIncidencia, EstadoUso, Rol, TipoIncidencia
from app.infrastructure.db.base import Base, utcnow


def _enum_type(enum_cls: type, name: str) -> SAEnum:
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=True,
        create_type=False,
        values_callable=lambda enum: [item.value for item in enum],
    )


class Usuario(Base):
    __tablename__ = "Usuario"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column("passwordHash", Text, nullable=False)
    full_name: Mapped[str] = mapped_column("fullName", Text, nullable=False)
    correo: Mapped[str | None] = mapped_column(Text, unique=True)
    matricula: Mapped[str | None] = mapped_column(Text, unique=True)
    rol: Mapped[Rol] = mapped_column(_enum_type(Rol, "Rol"), nullable=False)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fcm_token: Mapped[str | None] = mapped_column("fcmToken", Text, unique=True)
    # HU-GEN-02: se incrementa al cerrar sesión; los tokens con otra versión dejan de servir.
    sesion_version: Mapped[int] = mapped_column(
        "sesionVersion", Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        "createdAt", DateTime(timezone=False), nullable=False, server_default=func.now()
    )

    usos: Mapped[list[Uso]] = relationship(back_populates="alumno", foreign_keys="Uso.alumno_id")
    incidencias_reportadas: Mapped[list[Incidencia]] = relationship(
        back_populates="reportada_por", foreign_keys="Incidencia.reportada_por_id"
    )
    incidencias_atendidas: Mapped[list[Incidencia]] = relationship(
        back_populates="atendida_por", foreign_keys="Incidencia.atendida_por_id"
    )


class Equipo(Base):
    __tablename__ = "Equipo"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    codigo: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    nombre: Mapped[str] = mapped_column(Text, nullable=False)
    descripcion: Mapped[str | None] = mapped_column(Text)
    ubicacion: Mapped[str] = mapped_column(Text, nullable=False)
    laboratorio: Mapped[str | None] = mapped_column(Text)
    qr_token: Mapped[str] = mapped_column("qrToken", Text, nullable=False, unique=True)
    activo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        "createdAt", DateTime(timezone=False), nullable=False, server_default=func.now()
    )

    usos: Mapped[list[Uso]] = relationship(back_populates="equipo")
    incidencias: Mapped[list[Incidencia]] = relationship(back_populates="equipo")


class Uso(Base):
    __tablename__ = "Uso"
    __table_args__ = (
        Index("Uso_alumnoId_estado_idx", "alumnoId", "estado"),
        Index("Uso_equipoId_idx", "equipoId"),
        Index(
            "Uso_alumnoId_idempotencyKey_key",
            "alumnoId",
            "idempotencyKey",
            unique=True,
            postgresql_where=text('"idempotencyKey" IS NOT NULL'),
        ),
        Index(
            "Uso_alumnoId_activo_key",
            "alumnoId",
            unique=True,
            postgresql_where=text("\"estado\" = 'ACTIVO'"),
        ),
        Index(
            "Uso_equipoId_activo_key",
            "equipoId",
            unique=True,
            postgresql_where=text("\"estado\" = 'ACTIVO'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alumno_id: Mapped[int] = mapped_column(
        "alumnoId",
        ForeignKey("Usuario.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
    )
    equipo_id: Mapped[int] = mapped_column(
        "equipoId",
        ForeignKey("Equipo.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
    )
    inicio: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), nullable=False, server_default=func.now()
    )
    fin: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    estado: Mapped[EstadoUso] = mapped_column(
        _enum_type(EstadoUso, "EstadoUso"), nullable=False, default=EstadoUso.ACTIVO
    )
    idempotency_key: Mapped[str | None] = mapped_column("idempotencyKey", Text)
    # HU-AL-04: ALUMNO, ADMIN o AUTOMATICO; nulo mientras sigue activo.
    cierre: Mapped[str | None] = mapped_column(Text)
    cerrado_por_id: Mapped[int | None] = mapped_column(
        "cerradoPorId", ForeignKey("Usuario.id", ondelete="SET NULL", onupdate="CASCADE")
    )

    alumno: Mapped[Usuario] = relationship(back_populates="usos", foreign_keys=[alumno_id])
    equipo: Mapped[Equipo] = relationship(back_populates="usos", foreign_keys=[equipo_id])
    cerrado_por: Mapped[Usuario | None] = relationship(foreign_keys=[cerrado_por_id])


class Incidencia(Base):
    __tablename__ = "Incidencia"
    __table_args__ = (
        Index("Incidencia_estado_idx", "estado"),
        Index("Incidencia_equipoId_idx", "equipoId"),
        Index(
            "Incidencia_reportadaPorId_idempotencyKey_key",
            "reportadaPorId",
            "idempotencyKey",
            unique=True,
            postgresql_where=text('"idempotencyKey" IS NOT NULL'),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    equipo_id: Mapped[int] = mapped_column(
        "equipoId", ForeignKey("Equipo.id", ondelete="RESTRICT", onupdate="CASCADE"), nullable=False
    )
    reportada_por_id: Mapped[int] = mapped_column(
        "reportadaPorId",
        ForeignKey("Usuario.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
    )
    atendida_por_id: Mapped[int | None] = mapped_column(
        "atendidaPorId",
        ForeignKey("Usuario.id", ondelete="SET NULL", onupdate="CASCADE"),
    )
    tipo: Mapped[TipoIncidencia] = mapped_column(
        _enum_type(TipoIncidencia, "TipoIncidencia"),
        nullable=False,
        default=TipoIncidencia.OTRO,
        server_default=TipoIncidencia.OTRO.value,
    )
    titulo: Mapped[str] = mapped_column(Text, nullable=False)
    descripcion: Mapped[str] = mapped_column(Text, nullable=False)
    foto_url: Mapped[str | None] = mapped_column("fotoUrl", Text)
    estado: Mapped[EstadoIncidencia] = mapped_column(
        _enum_type(EstadoIncidencia, "EstadoIncidencia"),
        nullable=False,
        default=EstadoIncidencia.PENDIENTE,
    )
    solucion: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column("idempotencyKey", Text)
    creada_en: Mapped[datetime] = mapped_column(
        "creadaEn", DateTime(timezone=False), nullable=False, server_default=func.now()
    )
    actualizada_en: Mapped[datetime] = mapped_column(
        "actualizadaEn",
        DateTime(timezone=False),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    equipo: Mapped[Equipo] = relationship(back_populates="incidencias", foreign_keys=[equipo_id])
    reportada_por: Mapped[Usuario] = relationship(
        back_populates="incidencias_reportadas", foreign_keys=[reportada_por_id]
    )
    atendida_por: Mapped[Usuario | None] = relationship(
        back_populates="incidencias_atendidas", foreign_keys=[atendida_por_id]
    )


class IncidenciaCambio(Base):
    __tablename__ = "IncidenciaCambio"
    __table_args__ = (Index("IncidenciaCambio_incidenciaId_idx", "incidenciaId"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incidencia_id: Mapped[int] = mapped_column(
        "incidenciaId",
        ForeignKey("Incidencia.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
    )
    estado_anterior: Mapped[EstadoIncidencia | None] = mapped_column(
        "estadoAnterior", _enum_type(EstadoIncidencia, "EstadoIncidencia")
    )
    estado_nuevo: Mapped[EstadoIncidencia] = mapped_column(
        "estadoNuevo", _enum_type(EstadoIncidencia, "EstadoIncidencia"), nullable=False
    )
    usuario_id: Mapped[int | None] = mapped_column(
        "usuarioId", ForeignKey("Usuario.id", ondelete="SET NULL", onupdate="CASCADE")
    )
    creado_en: Mapped[datetime] = mapped_column(
        "creadoEn", DateTime(timezone=False), nullable=False
    )
    # HU-AD-03: por qué cambió cuando no lo decidió quien la atiende.
    motivo: Mapped[str | None] = mapped_column(Text)

    incidencia: Mapped[Incidencia] = relationship(foreign_keys=[incidencia_id])
    usuario: Mapped[Usuario | None] = relationship(foreign_keys=[usuario_id])


# HU-ST-07: cuándo se resolvió, según el historial (una resuelta ya no cambia).
Incidencia.resuelta_en = column_property(  # type: ignore[attr-defined]
    select(func.max(IncidenciaCambio.creado_en))
    .where(
        IncidenciaCambio.incidencia_id == Incidencia.id,
        IncidenciaCambio.estado_nuevo == EstadoIncidencia.RESUELTA,
    )
    .correlate_except(IncidenciaCambio)
    .scalar_subquery()
)


class IncidenciaNota(Base):
    """HU-ST-06: nota agregada después de resolver; no se edita ni se borra."""

    __tablename__ = "IncidenciaNota"
    __table_args__ = (
        Index("IncidenciaNota_incidenciaId_idx", "incidenciaId"),
        Index(
            "IncidenciaNota_incidenciaId_autorId_idempotencyKey_key",
            "incidenciaId",
            "autorId",
            "idempotencyKey",
            unique=True,
            postgresql_where=text('"idempotencyKey" IS NOT NULL'),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incidencia_id: Mapped[int] = mapped_column(
        "incidenciaId",
        ForeignKey("Incidencia.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
    )
    autor_id: Mapped[int | None] = mapped_column(
        "autorId", ForeignKey("Usuario.id", ondelete="SET NULL", onupdate="CASCADE")
    )
    texto: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column("idempotencyKey", Text)
    creada_en: Mapped[datetime] = mapped_column(
        "creadaEn", DateTime(timezone=False), nullable=False
    )

    autor: Mapped[Usuario | None] = relationship(foreign_keys=[autor_id])
