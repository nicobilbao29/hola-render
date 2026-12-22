"""Configuración del inventario propio. Las rutas las fija install() con el DATA_DIR de la app."""
from pathlib import Path

IVA = 19                                  # %
CARPETA_FOTOS = "fotos"                   # así se guarda en la base: "fotos/abc.jpg"
RUTA_DB = Path("inventario.db")           # install(): DATA_DIR/inventario.db
RUTA_FOTOS = Path(CARPETA_FOTOS)          # install(): DATA_DIR/inventario_fotos
