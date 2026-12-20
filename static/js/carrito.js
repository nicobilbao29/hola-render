// Carrito en el navegador. El pedido se envía por WhatsApp; el vendedor confirma precio y stock.
(() => {
  const KEY = 'yaproductos-carrito';
  // Pago aprobado: se vacía el carrito.
  if (document.querySelector('[data-cart-clear]')) { try { localStorage.removeItem(KEY); } catch {} }
  const root = document.querySelector('[data-cart]');
  if (!root) return;
  const phone = root.dataset.phone;
  const list = root.querySelector('[data-cart-items]');
  const totalEl = root.querySelector('[data-cart-total]');
  const sendBtn = root.querySelector('[data-cart-send]');
  const empty = root.querySelector('[data-cart-empty]');
  const footer = root.querySelector('[data-cart-footer]');
  const counters = document.querySelectorAll('[data-cart-count]');
  const clp = n => '$' + Number(n).toLocaleString('es-CL');
  // Mismo cálculo que el servidor (pagos.cart_discount); el servidor manda al cobrar.
  const discountMin = Number(root.dataset.discountMin) || 0;
  const discountRate = Number(root.dataset.discountRate) || 0;
  const discountOf = sub => discountMin && sub >= discountMin ? Math.floor(sub * discountRate / 100) : 0;
  const promo = root.querySelector('[data-cart-promo]');
  const discountRow = root.querySelector('[data-cart-discount-row]');
  const shipFee = Number(root.dataset.shipFee) || 0;
  const shipFree = Number(root.dataset.shipFree) || 0;
  const shipOf = amount => shipFree && amount >= shipFree ? 0 : shipFee;
  const shipEl = root.querySelector('[data-cart-shipping]');

  const load = () => { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch { return []; } };
  const save = items => { try { localStorage.setItem(KEY, JSON.stringify(items)); } catch {} render(); };
  let items = load();

  function setQty(id, qty) {
    items = items.map(i => i.id === id ? { ...i, qty: Math.max(1, Math.min(qty, i.stock || 99)) } : i);
    save(items);
  }

  function render() {
    const count = items.reduce((s, i) => s + i.qty, 0);
    const total = items.reduce((s, i) => s + i.qty * i.precio, 0);
    counters.forEach(c => { c.textContent = count; c.hidden = count === 0; });
    empty.hidden = items.length > 0;
    footer.hidden = items.length === 0;
    const discount = discountOf(total);
    const ship = shipEl ? shipOf(total - discount) : 0;
    totalEl.textContent = clp(total - discount + ship);
    if (shipEl) shipEl.textContent = ship ? clp(ship) : 'Gratis';
    if (discountRow) {
      discountRow.hidden = !discount;
      root.querySelector('[data-cart-discount]').textContent = '-' + clp(discount);
    }
    if (promo) {
      promo.textContent = discount ? `¡Tienes ${discountRate}% de descuento por compra directa!` : `Te faltan ${clp(discountMin - total)} para obtener ${discountRate}% de descuento.`;
      promo.classList.toggle('ok', !!discount);
    }
    list.replaceChildren(...items.map(i => {
      const li = document.createElement('li');
      li.className = 'cart-item';
      li.innerHTML = `<img alt="" loading="lazy"><div class="cart-item-info"><a></a><strong></strong>
        <div class="cart-qty"><button type="button" aria-label="Quitar uno">−</button><span></span><button type="button" aria-label="Agregar uno">+</button></div></div>
        <button type="button" class="cart-remove" aria-label="Eliminar">×</button>`;
      const [img, link, price, qty] = [li.querySelector('img'), li.querySelector('a'), li.querySelector('strong'), li.querySelector('.cart-qty span')];
      if (i.foto) img.src = i.foto; else img.remove();
      link.href = i.url; link.textContent = i.nombre;
      price.textContent = clp(i.precio * i.qty);
      qty.textContent = i.qty;
      const [minus, plus] = li.querySelectorAll('.cart-qty button');
      minus.addEventListener('click', () => setQty(i.id, i.qty - 1));
      plus.addEventListener('click', () => setQty(i.id, i.qty + 1));
      plus.disabled = i.stock && i.qty >= i.stock;
      li.querySelector('.cart-remove').addEventListener('click', () => save(items = items.filter(x => x.id !== i.id)));
      return li;
    }));
  }

  const open = () => { root.hidden = false; document.body.classList.add('cart-open'); root.querySelector('.cart-panel').focus(); };
  const close = () => { root.hidden = true; document.body.classList.remove('cart-open'); };
  document.querySelectorAll('[data-cart-open]').forEach(b => b.addEventListener('click', open));
  root.querySelectorAll('[data-cart-close]').forEach(b => b.addEventListener('click', close));
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !root.hidden) close(); });

  document.querySelectorAll('[data-cart-add]').forEach(btn => btn.addEventListener('click', () => {
    const d = btn.dataset, id = Number(d.id), stock = Number(d.stock) || 0;
    const qtyInput = btn.closest('form, div')?.querySelector('[data-cart-qty]');
    const add = Math.max(1, Number(qtyInput?.value) || 1);
    const found = items.find(i => i.id === id);
    if (found) found.qty = Math.min(found.qty + add, stock || 99);
    else items.push({ id, nombre: d.nombre, precio: Number(d.precio), foto: d.foto, url: d.url, code: d.code, stock, qty: Math.min(add, stock || 99) });
    save(items);
    const label = btn.dataset.label ||= btn.textContent;
    btn.textContent = '✓ Agregado';
    setTimeout(() => { btn.textContent = label; }, 1500);
    open();
  }));

  const checkout = root.querySelector('[data-cart-checkout]');
  checkout?.addEventListener('submit', event => {
    if (!items.length) { event.preventDefault(); return; }
    checkout.querySelector('[data-cart-payload]').value = JSON.stringify(items.map(i => ({ id: i.id, qty: i.qty })));
  });

  sendBtn?.addEventListener('click', () => {
    if (!items.length) return;
    const name = root.querySelector('[name=cliente_nombre]').value.trim();
    const comuna = root.querySelector('[name=cliente_comuna]').value.trim();
    const lines = items.map(i => `• ${i.qty} x ${i.nombre} (${i.code}) — ${clp(i.precio * i.qty)}`);
    const total = items.reduce((s, i) => s + i.qty * i.precio, 0);
    let text = `Hola, quiero hacer este pedido:\n\n${lines.join('\n')}\n\nTotal: ${clp(total)} (sin envío)`;
    if (name) text += `\nNombre: ${name}`;
    if (comuna) text += `\nComuna: ${comuna}`;
    window.open(`https://wa.me/${phone}?text=${encodeURIComponent(text)}`, '_blank', 'noopener');
    save(items = []);
    close();
  });

  render();
})();
