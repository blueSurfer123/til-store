/*
 * "My orders" page (orders.html): purchase history and refund requests.
 *
 * Loads every order from the orders API (following pagination) and shows what
 * was charged, the order's status and any refund request. A completed order
 * without a refund request gets a "Request refund" button that opens a small
 * form; the request is sent to /api/orders/<id>/refund/ and the row updates in
 * place.
 *
 * Amounts are shown in the order's own currency, as charged, so they do not use
 * data-price (which converts AUD list prices to the picker's currency).
 * Game data is inserted with textContent / DOM nodes only, never innerHTML.
 */
(function (window, document) {
    const root = document.getElementById('orders');
    if (!root) return;

    const statusText = document.getElementById('orders-status');
    const empty = document.getElementById('orders-empty');
    const list = document.getElementById('orders-list');

    const dateFormat = new Intl.DateTimeFormat('en-AU', { day: 'numeric', month: 'short', year: 'numeric' });

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function money(amount, currency) {
        const digits = currency === 'JPY' ? 0 : 2;
        return new Intl.NumberFormat('en-GB', {
            style: 'currency', currency: currency, minimumFractionDigits: digits, maximumFractionDigits: digits,
        }).format(Number(amount));
    }

    function urlFor(template, id) {
        return template.replace(/0\/(refund\/)?$/, id + '/$1');
    }

    // What the order's badge says, and its colour, from the order and refund status.
    function describe(order) {
        const refund = order.refund;
        if (order.status === 'refunded' || (refund && refund.status === 'completed')) {
            return { label: 'Refunded', kind: 'refunded' };
        }
        if (refund && refund.status === 'requested') return { label: 'Refund requested', kind: 'pending' };
        if (refund && refund.status === 'rejected') return { label: 'Refund rejected', kind: 'failed' };
        if (order.status === 'completed') return { label: 'Completed', kind: 'done' };
        if (order.status === 'failed') return { label: 'Payment failed', kind: 'failed' };
        return { label: 'Payment not completed', kind: 'pending' };
    }

    function cover(order) {
        if (order.game_cover) {
            const img = el('img', 'cart-item__cover');
            img.src = order.game_cover;
            img.alt = '';
            img.loading = 'lazy';
            return img;
        }
        const placeholder = el('div', 'cart-item__cover cart-item__cover--empty', order.game_title.charAt(0).toUpperCase());
        placeholder.setAttribute('aria-hidden', 'true');
        return placeholder;
    }

    function refundForm(order, row) {
        const form = el('form', 'order-refund');
        const label = el('label', '', 'Reason (optional)');
        const reason = el('textarea');
        reason.id = 'refund-reason-' + order.id;
        reason.rows = 2;
        reason.maxLength = 500;
        label.htmlFor = reason.id;
        const error = el('p', 'order-refund__error');
        error.setAttribute('role', 'alert');
        error.hidden = true;
        const submit = el('button', 'button button--small', 'Send request');
        submit.type = 'submit';
        const cancel = el('button', 'button button--small button--ghost', 'Cancel');
        cancel.type = 'button';
        const actions = el('div', 'order-refund__actions');
        actions.append(submit, cancel);
        form.append(label, reason, error, actions);

        cancel.addEventListener('click', () => row.replaceWith(renderOrder(order)));
        form.addEventListener('submit', async (event) => {
            event.preventDefault();
            submit.disabled = true;
            cancel.disabled = true;
            const result = await window.TILApi.post(
                urlFor(root.dataset.refundUrlTemplate, order.id), { reason: reason.value.trim() },
            );
            if (!result.ok) {
                submit.disabled = false;
                cancel.disabled = false;
                error.textContent = result.error;
                error.hidden = false;
                return;
            }
            const updated = Object.assign({}, order, { refund: result.data });
            const newRow = renderOrder(updated);
            row.replaceWith(newRow);
            newRow.querySelector('.order-row__note').textContent =
                'Refund requested. An admin will review it, and you will get a notification.';
        });
        return form;
    }

    function renderOrder(order) {
        const row = el('li', 'order-row');
        row.appendChild(cover(order));

        const body = el('div', 'order-row__body');
        const title = el('a', 'cart-item__title', order.game_title);
        title.href = urlFor(root.dataset.gameUrlTemplate, order.game);
        body.appendChild(title);
        body.appendChild(el('p', 'cart-item__meta',
            'Order #' + order.id + ' · ' + dateFormat.format(new Date(order.created_at))));
        if (order.refund && order.refund.reason) {
            body.appendChild(el('p', 'cart-item__meta', 'Your reason: “' + order.refund.reason + '”'));
        }
        const note = el('p', 'order-row__note');
        body.appendChild(note);
        row.appendChild(body);

        const side = el('div', 'order-row__side');
        side.appendChild(el('span', 'cart-item__price', money(order.amount_payable, order.currency)));
        const state = describe(order);
        side.appendChild(el('span', 'order-badge order-badge--' + state.kind, state.label));
        if (order.status === 'completed' && !order.refund) {
            const request = el('button', 'button button--small button--ghost', 'Request refund');
            request.type = 'button';
            request.setAttribute('aria-label', 'Request a refund for ' + order.game_title);
            request.addEventListener('click', () => {
                request.hidden = true;
                body.appendChild(refundForm(order, row));
                body.querySelector('textarea').focus();
            });
            side.appendChild(request);
        }
        row.appendChild(side);
        return row;
    }

    async function loadAll() {
        const orders = [];
        let next = root.dataset.endpoint;
        while (next) {
            const result = await window.TILApi.get(next);
            if (!result.ok) throw new Error(result.error);
            const page = result.data;
            orders.push(...(Array.isArray(page) ? page : page.results));
            next = Array.isArray(page) ? null : page.next;
        }
        return orders;
    }

    loadAll().then((orders) => {
        statusText.hidden = true;
        if (orders.length === 0) {
            empty.hidden = false;
            return;
        }
        list.replaceChildren(...orders.map(renderOrder));
        list.hidden = false;
    }).catch((error) => {
        statusText.textContent = 'Could not load your orders. ' + error.message;
        statusText.classList.add('library-status--error');
    });
})(window, document);
