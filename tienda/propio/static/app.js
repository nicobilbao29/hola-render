const BASE = document.body.dataset.base || '';  // prefijo dentro del panel de la tienda
// ---------- utilidades ----------
const numero = t => parseFloat(String(t ?? "").replace(/[$.\s]/g, "").replace(",", ".")) || 0;
const pesos = v => (v < 0 ? "-" : "") + "$" + Math.round(Math.abs(v)).toLocaleString("es-CL");
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
const api = url => fetch(url).then(r => r.ok ? r.json() : null);

// Filas de tabla clickeables (editar)
document.addEventListener("click", e => {
  const fila = e.target.closest("tr[data-href]");
  if (fila) location.href = fila.dataset.href;
});

// ---------- buscador de producto: pistola (código + Enter) o nombre ----------
function selectorProducto(caja, alElegir) {
  const campo = caja.querySelector("input[type=search]"), lista = caja.querySelector("datalist");
  const oculto = caja.querySelector("input[type=hidden]"), info = caja.querySelector(".info");
  let opciones = {}, elegido = "";

  const texto = p => `${p.nombre} | Talla ${p.talla || "-"} | Stock: ${p.stock} | ${p.bodega || "-"} / ${p.ubicacion || "-"}`;

  function elegir(p, avisar = true) {
    oculto.value = p.id;
    campo.value = elegido = p.codigo;
    info.textContent = texto(p);
    info.className = "info ok";
    if (avisar && alElegir) alElegir(p);
  }

  function mostrar(filas) {
    opciones = Object.fromEntries(filas.map(p => [p.codigo, p]));
    lista.innerHTML = filas.map(p =>
      `<option value="${p.codigo}">${p.nombre} · Talla ${p.talla || "-"} · Stock ${p.stock}</option>`).join("");
  }

  async function buscarEnter() {
    const t = campo.value.trim();
    if (!t) return;
    const p = opciones[t] || await api(`${BASE}/api/productos/codigo/${encodeURIComponent(t)}`);
    if (p) return elegir(p);
    const filas = await api(`${BASE}/api/productos/?q=${encodeURIComponent(t)}`) || [];
    if (filas.length === 1) return elegir(filas[0]);
    oculto.value = "";
    info.textContent = filas.length ? "Varias coincidencias: elige de la lista" : "No encontrado";
    info.className = "info " + (filas.length ? "" : "error");
    mostrar(filas);
  }

  campo.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); buscarEnter(); } });
  campo.addEventListener("input", debounce(async () => {
    const t = campo.value.trim();
    if (oculto.value && t === elegido) return;      // ya elegido (pistola: Enter antes que esto)
    if (opciones[t]) return elegir(opciones[t]);  // eligió una opción de la lista
    oculto.value = "";
    if (t.length >= 2) mostrar(await api(`${BASE}/api/productos/?q=${encodeURIComponent(t)}`) || []);
  }, 250));

  if (oculto.value) api(`${BASE}/api/productos/${oculto.value}`).then(p => p && elegir(p));  // al editar
}

// ---------- productos: pistola en "Código" y fotos (archivo o cámara) ----------
function fotosProducto() {
  const form = document.getElementById("form-producto");
  const input = document.getElementById("input-fotos"), pendientes = document.getElementById("pendientes");
  const dialogo = document.getElementById("camara"), video = dialogo.querySelector("video");
  const lista = document.getElementById("lista-camaras"), estado = document.getElementById("estado-camara");
  let archivos = [], stream = null;

  // Código pistoleado: si ya existe abre ese producto; si no, sigue con el nombre
  form.codigo.addEventListener("keydown", async e => {
    if (e.key !== "Enter" || form.elements.id.value) return;
    e.preventDefault();
    const p = await api(`${BASE}/api/productos/codigo/${encodeURIComponent(form.codigo.value.trim())}`);
    if (p) location.href = `?id=${p.id}`; else form.nombre.focus();
  });

  function sincronizar() {  // archivos elegidos + capturas -> input del formulario
    const dt = new DataTransfer();
    archivos.forEach(a => dt.items.add(a));
    input.files = dt.files;
    pendientes.innerHTML = "";
    archivos.forEach((a, i) => {
      const fig = document.createElement("figure");
      fig.innerHTML = `<img src="${URL.createObjectURL(a)}"><figcaption><button type="button" class="peligro mini">✕</button></figcaption>`;
      fig.querySelector("button").onclick = () => { archivos.splice(i, 1); sincronizar(); };
      pendientes.append(fig);
    });
  }

  input.addEventListener("change", () => { archivos.push(...input.files); input.removeAttribute("capture"); sincronizar(); });

  async function encender(deviceId) {
    stream?.getTracks().forEach(t => t.stop());
    stream = await navigator.mediaDevices.getUserMedia(
      { video: deviceId ? { deviceId: { exact: deviceId } } : { facingMode: "environment" } });
    video.srcObject = stream;
  }

  document.getElementById("abrir-camara").onclick = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {  // celular por http: usa la cámara del sistema
      input.setAttribute("capture", "environment");
      return input.click();
    }
    try {
      await encender();
      const camaras = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === "videoinput");
      lista.innerHTML = camaras.map((c, i) => `<option value="${c.deviceId}">${c.label || "Cámara " + i}</option>`).join("");
      lista.hidden = camaras.length < 2;
      dialogo.showModal();
    } catch (ex) {
      alert("No pude abrir la cámara: " + ex.message +
            "\nRevisa que otro programa no la esté usando y que el navegador tenga permiso.");
    }
  };
  lista.onchange = () => encender(lista.value);

  function capturar() {
    const c = document.createElement("canvas");
    [c.width, c.height] = [video.videoWidth, video.videoHeight];
    c.getContext("2d").drawImage(video, 0, 0);
    c.toBlob(b => {
      archivos.push(new File([b], `camara-${Date.now()}.jpg`, { type: "image/jpeg" }));
      sincronizar();
      estado.textContent = `✔ ${archivos.length} foto(s) lista(s). Recuerda apretar Guardar`;
    }, "image/jpeg", 0.9);
  }
  document.getElementById("capturar").onclick = capturar;
  dialogo.addEventListener("keydown", e => { if (e.code === "Space") { e.preventDefault(); capturar(); } });
  const cerrar = () => { stream?.getTracks().forEach(t => t.stop()); dialogo.close(); };
  document.getElementById("cerrar-camara").onclick = cerrar;
  dialogo.addEventListener("cancel", cerrar);
}
