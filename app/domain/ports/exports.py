from typing import Protocol

from app.domain.entities import Equipment, ReportData, TablaExportable


class XlsxExporterPort(Protocol):
    def build(self, data: ReportData) -> bytes: ...


class PdfExporterPort(Protocol):
    def build(self, data: ReportData) -> bytes: ...


class TablaExporterPort(Protocol):
    """HU-AD-11: la misma tabla en CSV, PDF o Excel."""

    def csv(self, tabla: TablaExportable) -> bytes: ...

    def pdf(self, tabla: TablaExportable) -> bytes: ...

    def xlsx(self, tabla: TablaExportable) -> bytes: ...


class QrLabelExporterPort(Protocol):
    def single_label(self, equipment: Equipment) -> bytes: ...

    def labels_sheet(self, equipos: list[Equipment]) -> bytes: ...
