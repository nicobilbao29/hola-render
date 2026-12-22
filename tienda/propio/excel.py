"""Exporta tablas a Excel (una hoja por tabla)."""
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

FORMATO_PESOS = '"$"#,##0'
ENCABEZADO = PatternFill("solid", fgColor="1E293B")
PROHIBIDOS = '\\/?*[]:'


def _valor(v):
    return float(v) if isinstance(v, Decimal) else v


def _nombre_hoja(titulo):
    return "".join("-" if c in PROHIBIDOS else c for c in titulo)[:31]


def guardar(ruta, hojas):
    """hojas: [(titulo, [(clave, encabezado)], filas, claves_en_pesos)]"""
    wb = Workbook()
    wb.remove(wb.active)
    for titulo, columnas, filas, pesos in hojas:
        ws = wb.create_sheet(_nombre_hoja(titulo))
        ws.append([enc for _, enc in columnas])
        for f in filas:
            ws.append([_valor(f.get(k)) for k, _ in columnas])
        for i, (clave, enc) in enumerate(columnas, start=1):
            letra = get_column_letter(i)
            celda = ws[f"{letra}1"]
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = ENCABEZADO
            celda.alignment = Alignment(horizontal="center")
            largo = max([len(str(enc))] + [len(str(f.get(clave) or "")) for f in filas])
            ws.column_dimensions[letra].width = min(max(largo + 4, 10), 45)
            if clave in pesos:
                for fila in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                    fila[0].number_format = FORMATO_PESOS
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    wb.save(ruta)
