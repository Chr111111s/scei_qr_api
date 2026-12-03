from datetime import UTC, datetime
from typing import Any, Literal

from app.domain.entities import ReportData
from app.domain.exceptions import BadRequestError
from app.domain.ports.exports import PdfExporterPort, XlsxExporterPort
from app.domain.ports.repositories import ReportRepository


class ReportesService:
    def __init__(
        self,
        reports: ReportRepository,
        xlsx_exporter: XlsxExporterPort,
        pdf_exporter: PdfExporterPort,
    ) -> None:
        self.reports = reports
        self.xlsx_exporter = xlsx_exporter
        self.pdf_exporter = pdf_exporter

    async def get_estadisticas(self) -> dict[str, Any]:
        return await self.reports.get_estadisticas()

    async def get_dashboard(
        self, *, desde: datetime | None = None, hasta: datetime | None = None
    ) -> dict[str, Any]:
        """HU-AD-10: agregados de un periodo; `desde` se incluye y `hasta` no."""
        inicio, fin = _utc(desde), _utc(hasta)
        if inicio is not None and fin is not None and inicio >= fin:
            raise BadRequestError("El rango de fechas no es válido")
        datos = await self.reports.get_dashboard(desde=inicio, hasta=fin)

        def iso(fecha: datetime | None) -> str | None:
            return None if fecha is None else fecha.isoformat(timespec="milliseconds") + "Z"

        return {"desde": iso(inicio), "hasta": iso(fin), **datos}

    async def exportar(self, formato: Literal["xlsx", "pdf"]) -> tuple[bytes, str, str]:
        data = ReportData(
            equipos=await self.reports.get_equipment_usage_counts(),
            usos=await self.reports.list_usages_for_export(),
            incidencias=await self.reports.list_incidents_for_export(),
        )
        fecha = datetime.now(UTC).date().isoformat()
        if formato == "pdf":
            buffer = self.pdf_exporter.build(data)
            return buffer, f"reporte-scei-qr-{fecha}.pdf", "application/pdf"
        buffer = self.xlsx_exporter.build(data)
        return (
            buffer,
            f"reporte-scei-qr-{fecha}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )


def _utc(fecha: datetime | None) -> datetime | None:
    """La base guarda UTC sin zona; una fecha sin zona ya se considera UTC."""
    if fecha is None or fecha.tzinfo is None:
        return fecha
    try:
        return fecha.astimezone(UTC).replace(tzinfo=None)
    except OverflowError as exc:
        raise BadRequestError("El rango de fechas no es válido") from exc
