"""HU-AD-11: una tabla filtrada en CSV, PDF o Excel, con su encabezado."""

import csv
from io import BytesIO, StringIO
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.domain.entities import TablaExportable
from app.domain.ports.exports import TablaExporterPort

_AZUL = "1F3A5F"
_GRIS = "F2F5F9"
# Columnas de Excel: anchas lo justo para el texto, sin pasar de este límite.
_ANCHO_MAXIMO = 50

# Excel interpreta como fórmula lo que empieza así (inyección de CSV).
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _celda(valor: str) -> str:
    return f"'{valor}" if valor.startswith(_FORMULA) else valor


def _encabezado(tabla: TablaExportable) -> list[tuple[str, str]]:
    filtros = tabla.filtros or [("Filtros", "Sin filtros")]
    return [
        ("Generado", tabla.generado),
        ("Generado por", tabla.autor),
        *filtros,
        ("Orden", tabla.orden),
        ("Total de registros", str(len(tabla.filas))),
    ]


class TablaExporter(TablaExporterPort):
    def csv(self, tabla: TablaExportable) -> bytes:
        salida = StringIO()
        escritor = csv.writer(salida, lineterminator="\r\n")
        escritor.writerow([_celda(tabla.titulo)])
        for clave, valor in _encabezado(tabla):
            escritor.writerow([_celda(clave), _celda(valor)])
        escritor.writerow([])
        escritor.writerow(tabla.columnas)
        for fila in tabla.filas:
            escritor.writerow([_celda(valor) for valor in fila])
        # Con BOM, Excel abre los acentos bien.
        return salida.getvalue().encode("utf-8-sig")

    def pdf(self, tabla: TablaExportable) -> bytes:
        buffer = BytesIO()
        documento = SimpleDocTemplate(
            buffer,
            pagesize=landscape(A4),
            leftMargin=10 * mm,
            rightMargin=10 * mm,
            topMargin=10 * mm,
            bottomMargin=12 * mm,
            title=tabla.titulo,
            author=tabla.autor,
            pageCompression=1,
        )
        estilos = getSampleStyleSheet()
        titulo = ParagraphStyle(
            "Titulo", parent=estilos["Title"], fontSize=15, leading=18, alignment=0
        )
        meta = ParagraphStyle(
            "Meta", parent=estilos["Normal"], fontSize=8.5, leading=11, spaceAfter=1
        )
        celda = ParagraphStyle("Celda", parent=estilos["Normal"], fontSize=7, leading=8.5)
        cabecera = ParagraphStyle(
            "Cabecera", parent=celda, fontName="Helvetica-Bold", textColor=colors.white
        )

        visibles = len(tabla.columnas) - tabla.solo_csv
        historia: list = [Paragraph(escape(tabla.titulo), titulo)]
        for clave, valor in _encabezado(tabla):
            historia.append(Paragraph(f"<b>{escape(clave)}:</b> {escape(valor)}", meta))
        historia.append(Spacer(1, 4 * mm))
        if not tabla.filas:
            historia.append(Paragraph("Ningún registro cumple los filtros.", meta))
        else:
            pesos = tabla.anchos[:visibles]
            ancho = documento.width / sum(pesos)
            anchos = [p * ancho for p in pesos]
            # Solo se parte en renglones lo que no cabe: armar párrafos es lo lento.
            caben = [int((a - 6) / (celda.fontSize * 0.55)) for a in anchos]
            datos: list[list] = [
                [Paragraph(escape(c), cabecera) for c in tabla.columnas[:visibles]]
            ]
            datos += [
                [
                    valor if len(valor) <= cabe else Paragraph(escape(valor), celda)
                    for valor, cabe in zip(fila[:visibles], caben, strict=True)
                ]
                for fila in tabla.filas
            ]
            cuadro = Table(datos, colWidths=anchos, repeatRows=1)
            cuadro.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                        ("FONTSIZE", (0, 1), (-1, -1), celda.fontSize),
                        ("LEADING", (0, 1), (-1, -1), celda.leading),
                        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#BBBBBB")),
                        (
                            "ROWBACKGROUNDS",
                            (0, 1),
                            (-1, -1),
                            [colors.white, colors.HexColor("#F2F5F9")],
                        ),
                    ]
                )
            )
            historia.append(cuadro)

        def pie(lienzo, doc) -> None:
            lienzo.saveState()
            lienzo.setFont("Helvetica", 7)
            lienzo.drawRightString(doc.pagesize[0] - doc.rightMargin, 6 * mm, f"Página {doc.page}")
            lienzo.drawString(doc.leftMargin, 6 * mm, f"{tabla.titulo} · {tabla.generado}")
            lienzo.restoreState()

        documento.build(historia, onFirstPage=pie, onLaterPages=pie)
        return buffer.getvalue()

    def xlsx(self, tabla: TablaExportable) -> bytes:
        """Con formato: columnas ajustadas, títulos fijos y filtros de Excel."""
        libro = Workbook()
        hoja = libro.active
        assert hoja is not None
        hoja.title = tabla.titulo[:31]
        total = len(tabla.columnas)
        ultima = get_column_letter(total)

        def texto(fila: int, columna: int, valor: str):
            celda = hoja.cell(row=fila, column=columna)
            celda.value = valor
            # Siempre texto: ni fórmulas ni fechas que Excel reinterprete.
            celda.data_type = "s"
            return celda

        texto(1, 1, tabla.titulo).font = Font(bold=True, size=14, color=_AZUL)
        hoja.merge_cells(f"A1:{ultima}1")
        fila = 2
        for clave, valor in _encabezado(tabla):
            texto(fila, 1, clave).font = Font(bold=True)
            texto(fila, 2, valor).alignment = Alignment(horizontal="left")
            if total > 2:
                hoja.merge_cells(start_row=fila, start_column=2, end_row=fila, end_column=total)
            fila += 1

        titulos = fila + 1
        linea = Side(style="thin", color="BBBBBB")
        borde = Border(left=linea, right=linea, top=linea, bottom=linea)
        for columna, nombre in enumerate(tabla.columnas, start=1):
            celda = texto(titulos, columna, nombre)
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = PatternFill("solid", fgColor=_AZUL)
            celda.alignment = Alignment(vertical="center", wrap_text=True)
            celda.border = borde
        franja = PatternFill("solid", fgColor=_GRIS)
        for numero, valores in enumerate(tabla.filas):
            for columna, valor in enumerate(valores, start=1):
                celda = texto(titulos + 1 + numero, columna, valor)
                celda.alignment = Alignment(vertical="top", wrap_text=True)
                celda.border = borde
                if numero % 2:
                    celda.fill = franja

        for columna, nombre in enumerate(tabla.columnas, start=1):
            largos = [len(nombre)] + [
                max(len(parte) for parte in fila[columna - 1].split("\n")) for fila in tabla.filas
            ]
            if columna == 1:
                # La columna A también lleva las etiquetas del encabezado.
                largos += [len(clave) for clave, _ in _encabezado(tabla)]
            ancho = min(max(largos) + 2, _ANCHO_MAXIMO)
            hoja.column_dimensions[get_column_letter(columna)].width = ancho

        hoja.freeze_panes = f"A{titulos + 1}"
        hoja.auto_filter.ref = f"A{titulos}:{ultima}{titulos + max(len(tabla.filas), 1)}"
        hoja.page_setup.orientation = "landscape"
        hoja.page_setup.fitToWidth = 1
        hoja.page_setup.fitToHeight = 0
        hoja.sheet_properties.pageSetUpPr.fitToPage = True
        hoja.print_title_rows = f"{titulos}:{titulos}"
        libro.properties.title = tabla.titulo
        libro.properties.creator = tabla.autor

        salida = BytesIO()
        libro.save(salida)
        return salida.getvalue()
