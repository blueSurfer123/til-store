/*
 * Cart page (cart.html).
 *
 * Lists the games in the signed-in user's cart, removes them one at a time and
 * checks the whole cart out in one payment, all through the cart API.
 * Prices are rendered as [data-price] AUD amounts, so currency.js shows them in
 * the viewer's chosen currency like everywhere else.
 *
 * Game data is inserted with textContent / DOM nodes only, never innerHTML,
 * because titles are developer input.
 */
(function (window, document) {
    const root = document.getElementById('cart');
    if (!root) return;

    const statusText = document.getElementById('cart-status');
    const message = document.getElementById('cart-message');
    const empty = document.getElementById('cart-empty');
    const content = document.getElementById('cart-content');
    const list = document.getElementById('cart-list');
    const count = document.getElementById('cart-count');
    const total = document.getElementById('cart-total');
    const saleNote = document.getElementById('cart-sale-note');
    const checkout = document.getElementById('cart-checkout');
    const paymentPanel = document.getElementById('cart-payment');
    const cardContainer = document.getElementById('cart-card-element');
    const payNow = document.getElementById('pay-now');
    const payCancel = document.getElementById('pay-cancel');

    let items = [];

    // Stripe is loaded only when a publishable key is configured; without one (or for a
    // free cart) we skip the card form and check out directly.
    const stripeKey = root.dataset.stripeKey;
    const stripe = (stripeKey && window.Stripe) ? window.Stripe(stripeKey) : null;
    let cardElement = null;
    let cardComplete = false;
    let pendingClientSecret = null;
    let pendingIntentId = null;

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function showMessage(parts, kind) {
        message.replaceChildren(...[].concat(parts));
        message.className = 'form-message form-message--' + kind;
        message.hidden = false;
    }

    function gameUrl(gameId) {
        return root.dataset.gameUrlTemplate.replace(/0\/?$/, gameId + '/');
    }

    function itemUrl(itemId) {
        return root.dataset.endpoint + itemId + '/';
    }

    function cover(game) {
        if (game.cover_image) {
            const img = el('img', 'cart-item__cover');
            img.src = game.cover_image;
            img.alt = '';
            img.loading = 'lazy';
            return img;
        }
        const placeholder = el('div', 'cart-item__cover cart-item__cover--empty', game.title.charAt(0).toUpperCase());
        placeholder.setAttribute('aria-hidden', 'true');
        return placeholder;
    }

    // During a store-wide sale the API also sends sale_price (the discounted AUD
    // price). Checkout charges that, so the cart must show and add up the same.
    function unitPrice(game) {
        return game.sale_price != null ? game.sale_price : game.price;
    }

    function priceCell(game) {
        const price = el('span', 'cart-item__price');
        if (game.sale_price == null) {
            price.dataset.price = game.price;
            return price;
        }
        const was = el('s', 'cart-item__was');
        was.dataset.price = game.price;
        const now = el('span', 'cart-item__sale');
        now.dataset.price = game.sale_price;
        price.append(el('span', 'visually-hidden', 'Was '), was, el('span', 'visually-hidden', ', now '), now);
        return price;
    }

    function row(item) {
        const game = item.game;
        const li = el('li', 'cart-item');
        li.appendChild(cover(game));

        const body = el('div', 'cart-item__body');
        const title = el('a', 'cart-item__title', game.title);
        title.href = gameUrl(game.id);
        body.appendChild(title);
        if (game.categories.length) {
            body.appendChild(el('p', 'cart-item__meta', game.categories.map((c) => c.name).join(' · ')));
        }
        li.appendChild(body);

        li.appendChild(priceCell(game));

        const remove = el('button', 'button button--small button--ghost', 'Remove');
        remove.type = 'button';
        remove.setAttribute('aria-label', 'Remove ' + game.title + ' from your cart');
        remove.addEventListener('click', () => removeItem(item, remove));
        li.appendChild(remove);
        return li;
    }

    // The total must equal the sum of the rows and what the server charges, so convert
    // each game to the viewer's currency and round before adding, rather than converting
    // one AUD sum (which can round a cent off on a multi-item cart). The total owns its
    // own text, so it carries no data-price for currency.js to convert.
    function renderTotal() {
        if (!window.TILCurrency) {
            const cents = items.reduce((sum, item) => sum + Math.round(Number(unitPrice(item.game)) * 100), 0);
            total.textContent = 'A$' + (cents / 100).toFixed(2);
            return;
        }
        const sum = items.reduce((acc, item) => acc + window.TILCurrency.convert(unitPrice(item.game)), 0);
        total.textContent = sum === 0 ? 'Free' : window.TILCurrency.formatConverted(sum);
    }

    function render() {
        statusText.hidden = true;
        empty.hidden = items.length > 0;
        content.hidden = items.length === 0;
        checkout.disabled = items.length === 0;
        if (items.length === 0) {
            list.replaceChildren();
            return;
        }

        count.textContent = items.length === 1 ? '1 game' : items.length + ' games';
        total.removeAttribute('data-price');
        saleNote.hidden = !items.some((item) => item.game.sale_price != null);
        list.replaceChildren(...items.map(row));
        renderTotal();
    }

    // The rows carry data-price so currency.js converts them on a currency change; the
    // total is ours, so re-sum it when the currency changes.
    document.addEventListener('til:currencychange', () => {
        if (items.length) renderTotal();
    });

    async function load() {
        const result = await window.TILApi.get(root.dataset.endpoint);
        if (!result.ok) {
            statusText.textContent = 'Could not load your cart. ' + result.error;
            statusText.classList.add('library-status--error');
            return false;
        }
        items = result.data;
        render();
        return true;
    }

    async function removeItem(item, button) {
        button.disabled = true;
        const result = await window.TILApi.del(itemUrl(item.id));
        // 404 means it was already gone (another tab, or checkout), so drop it either way.
        if (!result.ok && result.status !== 404) {
            button.disabled = false;
            showMessage('Could not remove ' + item.game.title + '. ' + result.error, 'error');
            return;
        }
        message.hidden = true;
        items = items.filter((other) => other.id !== item.id);
        render();
    }

    function formatPaid(orders) {
        const currency = orders[0].currency;
        const amount = orders.reduce((sum, order) => sum + Number(order.amount_payable), 0);
        const digits = currency === 'JPY' ? 0 : 2;
        return new Intl.NumberFormat('en-GB', {
            style: 'currency', currency: currency, minimumFractionDigits: digits, maximumFractionDigits: digits,
        }).format(amount);
    }

    // Finish the purchase: fulfil the (already paid, or free/mock) intent server-side.
    async function completeCheckout(intentId) {
        const result = await window.TILApi.post(root.dataset.checkoutEndpoint, { payment_intent_id: intentId });
        if (result.ok) {
            closePayment();
            items = [];
            render();
            const libraryLink = el('a', '', 'Go to My library');
            libraryLink.href = root.dataset.libraryUrl;
            const games = result.data.length === 1 ? '1 game' : result.data.length + ' games';
            showMessage(['Purchase complete: ' + games + ' for ' + formatPaid(result.data) + '. ', libraryLink], 'success');
            return;
        }
        if (result.status === 409) {
            closePayment();
            await load();    // games were removed; show the new cart
        }
        showMessage(result.error, 'error');
    }

    function closePayment() {
        paymentPanel.hidden = true;
        content.hidden = items.length === 0;
        if (cardElement) {
            cardElement.destroy();
            cardElement = null;
        }
        cardContainer.replaceChildren();
        cardComplete = false;
        pendingClientSecret = null;
        pendingIntentId = null;
        payNow.disabled = false;
        payNow.textContent = 'Pay now';
    }

    function openPayment(clientSecret) {
        pendingClientSecret = clientSecret;
        const elements = stripe.elements();
        cardElement = elements.create('card', {
            hidePostalCode: true,
            style: {
                base: {
                    color: '#f8fafc',
                    fontFamily: 'system-ui, sans-serif',
                    fontSize: '16px',
                    '::placeholder': { color: '#94a3b8' },
                },
                invalid: { color: '#fca5a5' },
            },
        });
        payNow.disabled = true;
        cardElement.mount(cardContainer);
        cardElement.on('change', (event) => {
            cardComplete = event.complete;
            payNow.disabled = !cardComplete;
            if (event.error) {
                showMessage(event.error.message, 'error');
            } else {
                message.hidden = true;
            }
        });
        content.hidden = true;
        paymentPanel.hidden = false;
        paymentPanel.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    checkout.addEventListener('click', async () => {
        checkout.disabled = true;
        checkout.textContent = 'Preparing…';
        message.hidden = true;
        const result = await window.TILApi.post(root.dataset.intentEndpoint);
        checkout.textContent = 'Check out';
        checkout.disabled = false;

        if (!result.ok) {
            if (result.status === 409) await load();    // stale games removed
            showMessage(result.error, 'error');
            return;
        }

        // free cart, or mock mode (no stripe key): skip the card screen and fulfil directly,
        // same as buy now, so running locally without keys can still check out
        if (result.data.free || !stripe || !result.data.client_secret
            || result.data.payment_intent_id === 'mock_provider') {
            checkout.disabled = true;
            checkout.textContent = 'Processing…';
            await completeCheckout(result.data.payment_intent_id);
            checkout.disabled = false;
            checkout.textContent = 'Check out';
            return;
        }

        pendingIntentId = result.data.payment_intent_id;
        openPayment(result.data.client_secret);
    });

    payCancel.addEventListener('click', closePayment);

    payNow.addEventListener('click', async () => {
        if (!cardElement || !pendingIntentId) return;
        // capture the ids before the await so a succeeded charge is always fulfilled; Cancel
        // is disabled while paying so it can't clear them and leave the card charged unfulfilled
        const intentId = pendingIntentId;
        const clientSecret = pendingClientSecret;
        payNow.disabled = true;
        payCancel.disabled = true;
        payNow.textContent = 'Paying…';
        message.hidden = true;

        try {
            const confirmation = await stripe.confirmCardPayment(
                clientSecret,
                { payment_method: { card: cardElement } },
            );
            if (confirmation.error) {
                showMessage(confirmation.error.message || 'Payment could not be completed.', 'error');
                return;
            }
            if (
                !confirmation.paymentIntent ||
                // manual capture: the browser only authorises the card, so confirmCardPayment
                // resolves 'requires_capture' - the server captures in completeCheckout. An
                // older auto-capture intent resolves 'succeeded'. Both mean the hold is good.
                !['succeeded', 'requires_capture'].includes(confirmation.paymentIntent.status) ||
                confirmation.paymentIntent.id !== intentId
            ) {
                showMessage('Payment has not completed. Please try again.', 'error');
                return;
            }
            await completeCheckout(confirmation.paymentIntent.id);
        } catch (error) {
            showMessage(
                error instanceof Error ? error.message : 'Payment could not be completed. Please try again.',
                'error',
            );
        } finally {
            payNow.disabled = !cardComplete;
            payCancel.disabled = false;
            payNow.textContent = 'Pay now';
        }
    });

    load();
})(window, document);
