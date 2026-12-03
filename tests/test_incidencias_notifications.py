from datetime import UTC, datetime

from app.application.services.incidencias_service import IncidenciasService
from app.domain.entities import Equipment, Incident, User
from app.domain.enums import EstadoIncidencia, Rol


def _user(*, id_: int, rol: Rol, token: str | None) -> User:
    return User(
        id=id_,
        username=f"user{id_}",
        password_hash="x",
        full_name=f"User {id_}",
        rol=rol,
        activo=True,
        fcm_token=token,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _incident(
    *,
    id_: int = 1,
    estado: EstadoIncidencia = EstadoIncidencia.PENDIENTE,
    reportada_por_id: int = 1,
    atendida_por_id: int | None = None,
) -> Incident:
    return Incident(
        id=id_,
        equipo_id=10,
        reportada_por_id=reportada_por_id,
        atendida_por_id=atendida_por_id,
        titulo="No enciende",
        descripcion="...",
        foto_url=None,
        estado=estado,
        solucion=None,
        creada_en=datetime(2026, 1, 1, tzinfo=UTC),
        actualizada_en=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _equipment() -> Equipment:
    return Equipment(
        id=10,
        codigo="LAB-PC-001",
        nombre="PC",
        descripcion=None,
        ubicacion="Lab",
        qr_token="qr",
        activo=True,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


class _FakeIncidencias:
    def __init__(self, incident: Incident) -> None:
        self.incident = incident

    async def create(self, **kwargs) -> Incident:
        return self.incident

    async def find_by_id(self, incident_id: int) -> Incident | None:
        return self.incident

    async def take(self, incident_id: int, tecnico_id: int) -> bool:
        return True

    async def change_state(self, incident_id: int, estado: EstadoIncidencia) -> Incident:
        self.incident = _incident(
            id_=incident_id,
            estado=estado,
            reportada_por_id=self.incident.reportada_por_id,
        )
        return self.incident

    async def add_solution(
        self, incident_id: int, solucion: str, tecnico_id: int
    ) -> Incident:
        self.incident = _incident(
            id_=incident_id,
            estado=EstadoIncidencia.RESUELTA,
            reportada_por_id=self.incident.reportada_por_id,
        )
        return self.incident


class _FakeEquipos:
    def __init__(self, equipment: Equipment | None) -> None:
        self.equipment = equipment

    async def find_by_id(self, equipment_id: int) -> Equipment | None:
        return self.equipment


class _FakeUsers:
    def __init__(self, *, support: list[User], reporter: User | None) -> None:
        self.support = support
        self.reporter = reporter
        self.find_all_calls = 0
        self.find_by_id_calls = 0

    async def find_all(
        self, *, rol: Rol | None, activo: bool | None, q: str | None
    ) -> list[User]:
        self.find_all_calls += 1
        return self.support

    async def find_by_id(self, user_id: int) -> User | None:
        self.find_by_id_calls += 1
        return self.reporter


class _FakeNotifier:
    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self.calls: list[tuple[int, str, list[str]]] = []

    async def send_incident_update(
        self, *, incident_id: int, message: str, tokens: list[str]
    ) -> None:
        self.calls.append((incident_id, message, tokens))


async def test_crear_notifica_a_soporte() -> None:
    support = [_user(id_=2, rol=Rol.SOPORTE, token="tok-support")]
    users = _FakeUsers(support=support, reporter=None)
    notifier = _FakeNotifier()
    service = IncidenciasService(
        _FakeIncidencias(_incident()), _FakeEquipos(_equipment()), users, notifier
    )

    await service.crear(
        equipo_id=10,
        titulo="No enciende",
        descripcion="...",
        reportada_por_id=1,
        foto_url=None,
    )

    assert notifier.calls == [(1, "Nueva incidencia: No enciende", ["tok-support"])]


async def test_cambiar_estado_notifica_al_reportante() -> None:
    reporter = _user(id_=1, rol=Rol.ALUMNO, token="tok-reporter")
    users = _FakeUsers(support=[], reporter=reporter)
    notifier = _FakeNotifier()
    service = IncidenciasService(
        _FakeIncidencias(_incident()), _FakeEquipos(_equipment()), users, notifier
    )

    await service.cambiar_estado(1, EstadoIncidencia.EN_ATENCION)

    assert notifier.calls == [
        (1, "Tu incidencia cambió al estado EN_ATENCION.", ["tok-reporter"])
    ]


async def test_notifier_deshabilitado_no_consulta_usuarios() -> None:
    users = _FakeUsers(support=[], reporter=None)
    notifier = _FakeNotifier(enabled=False)
    service = IncidenciasService(
        _FakeIncidencias(_incident()), _FakeEquipos(_equipment()), users, notifier
    )

    await service.crear(
        equipo_id=10,
        titulo="No enciende",
        descripcion="...",
        reportada_por_id=1,
        foto_url=None,
    )
    await service.cambiar_estado(1, EstadoIncidencia.EN_ATENCION)

    assert notifier.calls == []
    assert users.find_all_calls == 0
    assert users.find_by_id_calls == 0
