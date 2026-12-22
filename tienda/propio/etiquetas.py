from io import BytesIO

from barcode import Code128
from PIL import Image, ImageDraw, ImageFont

from tienda.propio.repo import ajustes


def formato(a=None):
    """Marca, teléfono y tamaño en puntos según lo guardado en Configuración."""
    a = a or ajustes.obtener()
    dpi = int(a["dpi"])
    a["ancho_px"] = round(float(a["etiqueta_ancho_mm"]) / 25.4 * dpi)  # 60 mm a 203 dpi = 480 px
    a["alto_px"] = round(float(a["etiqueta_alto_mm"]) / 25.4 * dpi)
    a["dpi"] = dpi
    return a


def _fuente(tam):
    for nombre in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(nombre, tam)
        except OSError:
            pass
    return ImageFont.load_default(tam)


def _texto_ajustado(d, texto, ancho_max, tam):
    """Achica la letra hasta que el texto quepa en el ancho."""
    while tam > 10:
        f = _fuente(tam)
        if d.textlength(texto, font=f) <= ancho_max:
            return f
        tam -= 1
    return _fuente(tam)


def imagen(p, fmt=None):
    """Etiqueta: marca y teléfono, nombre, talla/color, código de barra y bodega/ubicación."""
    fmt = fmt or formato()
    ANCHO, ALTO = fmt["ancho_px"], fmt["alto_px"]
    MARGEN = round(ALTO * 0.04)
    img = Image.new("RGB", (ANCHO, ALTO), "white")
    d = ImageDraw.Draw(img)
    util = ANCHO - 2 * MARGEN
    centro = ANCHO / 2
    h = lambda f: round(ALTO * f)  # medidas proporcionales al alto

    # cabecera: marca + teléfono y una línea
    cabecera = "  ·  ".join(t for t in (fmt["marca"], fmt["telefono"]) if t)
    d.text((centro, MARGEN), cabecera, fill="black", font=_texto_ajustado(d, cabecera, util, h(0.06)), anchor="mt")
    y = MARGEN + h(0.08)
    d.line((MARGEN, y, ANCHO - MARGEN, y), fill="black", width=2)

    nombre = p["nombre"][:40]
    y += h(0.025)
    d.text((centro, y), nombre, fill="black", font=_texto_ajustado(d, nombre, util, h(0.075)), anchor="mt")
    y += h(0.09)
    detalle = "  ·  ".join(t for t in (p["talla"] and f"Talla {p['talla']}", p["color"]) if t)  # vacío si no hay
    d.text((centro, y), detalle, fill="black", font=_fuente(h(0.058)), anchor="mt")

    pie = " / ".join(t for t in (p["bodega"], p["ubicacion"]) if t)
    d.text((centro, ALTO - MARGEN), pie, fill="black", font=_fuente(h(0.05)), anchor="mb")

    # código de barra con el número debajo
    arriba = y + h(0.085)
    abajo = ALTO - MARGEN - h(0.19)
    barra = _barras(p["codigo"], util, abajo - arriba)
    img.paste(barra, ((ANCHO - barra.width) // 2, arriba))
    d.text((centro, arriba + barra.height + 4), p["codigo"], fill="black", font=_fuente(h(0.065)), anchor="mt")
    return img


def _barras(codigo, ancho_max, alto):
    """Barras nítidas: cada módulo mide un número entero de puntos (lo que mejor lee la pistola)."""
    modulos = Code128(codigo).build()[0]  # '1101001...' 1 = barra negra
    k = max(1, ancho_max // (len(modulos) + 20))  # deja zona blanca de 10 módulos a cada lado
    img = Image.new("RGB", (len(modulos) * k, alto), "white")
    d = ImageDraw.Draw(img)
    for i, m in enumerate(modulos):
        if m == "1":
            d.rectangle((i * k, 0, (i + 1) * k - 1, alto), fill="black")
    return img


def pdf(items):
    """items: [(producto, copias)] -> PDF en memoria, una etiqueta por página del tamaño exacto."""
    fmt = formato()
    paginas = [imagen(p, fmt) for p, copias in items for _ in range(copias)]
    if not paginas:
        raise ValueError("No hay etiquetas para imprimir")
    buf = BytesIO()
    paginas[0].save(buf, "PDF", save_all=True, append_images=paginas[1:], resolution=fmt["dpi"])
    buf.seek(0)
    return buf


def png(img):
    buf = BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def impresoras():
    """Impresoras instaladas en Windows."""
    import win32print
    return [p[2] for p in win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]


def _dc_con_papel(nombre, ancho_mm, alto_mm):
    """Abre la impresora forzando el papel al tamaño de la etiqueta (60x40 mm),
    sin depender de lo que tenga configurado Windows. Así avanza solo una etiqueta por página."""
    import win32con
    import win32gui
    import win32print
    import win32ui

    h = win32print.OpenPrinter(nombre)
    try:
        dm = win32print.GetPrinter(h, 2)["pDevMode"]
    finally:
        win32print.ClosePrinter(h)
    dm.PaperSize = win32con.DMPAPER_USER       # tamaño personalizado
    dm.PaperWidth = int(ancho_mm * 10)         # en décimas de mm
    dm.PaperLength = int(alto_mm * 10)
    dm.Orientation = win32con.DMORIENT_PORTRAIT
    dm.Fields |= (win32con.DM_PAPERSIZE | win32con.DM_PAPERWIDTH |
                  win32con.DM_PAPERLENGTH | win32con.DM_ORIENTATION)
    return win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", nombre, dm))


def imprimir(items):
    """Manda las etiquetas directo a la impresora, a tamaño real (sin pasar por el PDF)."""
    import win32print
    from PIL import ImageWin

    fmt = formato()
    nombre = fmt.get("impresora") or win32print.GetDefaultPrinter()
    dc = _dc_con_papel(nombre, float(fmt["etiqueta_ancho_mm"]), float(fmt["etiqueta_alto_mm"]))
    ancho, alto = dc.GetDeviceCaps(8), dc.GetDeviceCaps(10)   # área imprimible en puntos
    dpi_x, dpi_y = dc.GetDeviceCaps(88), dc.GetDeviceCaps(90)  # puntos por pulgada de la impresora
    try:
        dc.StartDoc("Etiquetas")
        for p, copias in items:
            img = imagen(p, fmt)
            # tamaño real en la impresora (60x40 mm siguen siendo 60x40 mm)
            w, h = img.width * dpi_x / fmt["dpi"], img.height * dpi_y / fmt["dpi"]
            if (w > ancho or h > alto) and h <= ancho and w <= alto:  # cabe solo girada
                img = img.rotate(90, expand=True)
                w, h = h, w
            escala = min(1, ancho / w, alto / h)  # si no cabe, se achica (nunca se agranda)
            w, h = int(w * escala), int(h * escala)
            x = (ancho - w) // 2
            dib = ImageWin.Dib(img)
            for _ in range(copias):
                dc.StartPage()
                dib.draw(dc.GetHandleOutput(), (x, 0, x + w, h))
                dc.EndPage()
        dc.EndDoc()
    finally:
        dc.DeleteDC()
    return nombre