/*
 * Displays prices in the viewer's chosen currency.
 *
 * Prices are stored in AUD. Any element rendered as
 *     <span data-price="9.99">A$9.99</span>
 * is rewritten to the selected currency, keeping the AUD price in its tooltip.
 * Pages that build price markup with AJAX need no extra code: a MutationObserver
 * converts new [data-price] elements as they are inserted. TILCurrency.format()
 * is also exposed for scripts that build strings themselves.
 *
 * Rates come from our own /api/currency/rates/ endpoint (which proxies and
 * caches the Frankfurter API), never from the browser directly.
 *
 * Signed-in users: the currency is their account's preferred_currency
 * (data-preferred-currency on <body>), and changing the picker saves it through
 * the profile endpoint, so new orders are priced in that currency too.
 * Signed-out visitors: the choice is only remembered in localStorage.
 */
(function (window, document) {
    const BASE = 'AUD';
    const STORAGE_KEY = 'til.currency';
    const ZERO_DECIMAL = new Set(['JPY']);

    const picker = document.getElementById('currency-picker');
    // Only rendered for signed-in users; its presence means "save to the account".
    const profileEndpoint = picker ? picker.dataset.profileEndpoint : null;
    let rates = null;
    let current = BASE;   // what prices are displayed in (AUD when rates are missing)
    let chosen = BASE;    // what the user picked; this is what gets saved

    function readStored() {
        try { return window.localStorage.getItem(STORAGE_KEY); } catch (error) { return null; }
    }

    function store(code) {
        try { window.localStorage.setItem(STORAGE_KEY, code); } catch (error) { /* private mode */ }
    }

    function formatIn(amount, code) {
        const digits = ZERO_DECIMAL.has(code) ? 0 : 2;
        // en-GB gives every currency an unambiguous prefix: A$, US$, JP¥, CN¥ ...
        return new Intl.NumberFormat('en-GB', {
            style: 'currency', currency: code, minimumFractionDigits: digits, maximumFractionDigits: digits,
        }).format(amount);
    }

    // Formats an AUD amount in the current currency; falls back to AUD until rates load.
    function format(audAmount) {
        const aud = Number(audAmount);
        if (!Number.isFinite(aud)) return '';
        if (current === BASE || !rates || !rates[current]) return formatIn(aud, BASE);
        return formatIn(aud * Number(rates[current]), current);
    }

    // AUD amount converted to the current currency as a Number, rounded to that
    // currency's decimal places the same way each row is shown and the server charges.
    // Summing convert() per item matches the line items and the charge, where converting
    // one AUD sum can round a cent off: round(a+b) != round(a)+round(b).
    function convert(audAmount) {
        const aud = Number(audAmount);
        if (!Number.isFinite(aud)) return 0;
        const rate = (current === BASE || !rates || !rates[current]) ? 1 : Number(rates[current]);
        const factor = ZERO_DECIMAL.has(current) ? 1 : 100;
        return Math.round(aud * rate * factor) / factor;
    }

    // Formats an amount already in the current currency (e.g. a total summed from
    // convert()), without converting it again.
    function formatConverted(amount) {
        const value = Number(amount);
        if (!Number.isFinite(value)) return '';
        return formatIn(value, current);
    }

    function renderElement(element) {
        const aud = element.dataset.price;
        if (Number(aud) === 0) {
            element.textContent = 'Free';
            return;
        }
        element.textContent = format(aud);
        // Orders are priced in the account's preferred currency at checkout, so the
        // tooltip only shows the listed AUD price for reference.
        element.title = current === BASE ? '' : formatIn(Number(aud), BASE) + ' listed price';
    }

    function apply(root) {
        const scope = root || document;
        if (scope.matches && scope.matches('[data-price]')) renderElement(scope);
        scope.querySelectorAll('[data-price]').forEach(renderElement);
    }

    // Fills a price element for a game from the API. During a store-wide sale the API
    // sends sale_price, so show the full price struck through next to the sale price.
    function setPrice(element, game) {
        const onSale = game.sale_price != null && Number(game.price) > 0;
        element.classList.toggle('price--sale', onSale);
        element.title = '';
        if (!onSale) {
            element.replaceChildren();
            element.dataset.price = game.price;
            apply(element);
            return;
        }
        delete element.dataset.price;
        const was = document.createElement('s');
        was.className = 'price__was';
        was.dataset.price = game.price;
        const now = document.createElement('span');
        now.className = 'price__now';
        now.dataset.price = game.sale_price;
        element.replaceChildren(was, now);
        apply(element);
    }

    function setCurrency(code) {
        chosen = code;
        // Without a rate for this currency we can only display AUD, but the user's
        // choice is kept as-is so a missing rate never overwrites their preference.
        current = rates && rates[code] ? code : BASE;
        if (picker) picker.value = current;
        if (!profileEndpoint) store(chosen);
        apply(document);
        document.dispatchEvent(new CustomEvent('til:currencychange', {
            detail: { currency: current, chosen: chosen },
        }));
    }

    async function init() {
        const preferred = profileEndpoint
            ? (document.body.dataset.preferredCurrency || BASE)
            : (readStored() || BASE);
        const endpoint = picker ? picker.dataset.endpoint : null;

        if (endpoint) {
            const result = await window.TILApi.get(endpoint);
            if (result.ok) {
                rates = result.data.rates;
                if (picker) {
                    picker.replaceChildren(...result.data.supported.map((code) => new Option(code, code)));
                    picker.title = 'ECB rates, ' + result.data.date + ' (via Frankfurter)';
                }
            } else if (picker) {
                // Rates unavailable: keep showing AUD and lock the picker.
                picker.disabled = true;
                picker.title = 'Currency conversion is unavailable right now.';
            }
        }
        setCurrency(preferred);

        if (picker) {
            picker.addEventListener('change', () => changeCurrency(picker.value));
        }

        new MutationObserver((mutations) => {
            mutations.forEach((mutation) => {
                mutation.addedNodes.forEach((node) => {
                    if (node.nodeType === Node.ELEMENT_NODE) apply(node);
                });
            });
        }).observe(document.body, { childList: true, subtree: true });
    }

    function showError(text) {
        const box = document.getElementById('site-message');
        if (!box) return;
        box.textContent = text;
        box.className = 'form-message form-message--error';
        box.hidden = false;
    }

    async function changeCurrency(code) {
        const previous = chosen;
        setCurrency(code);
        if (!profileEndpoint) return;

        picker.disabled = true;
        const result = await window.TILApi.patch(profileEndpoint, { preferred_currency: code });
        picker.disabled = false;
        if (result.ok) {
            document.body.dataset.preferredCurrency = result.data.preferred_currency;
        } else {
            setCurrency(previous);
            showError('Could not save your currency. ' + result.error);
        }
    }

    window.TILCurrency = {
        format: format,
        convert: convert,
        formatConverted: formatConverted,
        apply: apply,
        setPrice: setPrice,
        // For pages that already saved preferred_currency themselves (the profile page).
        use: setCurrency,
        get current() { return current; },
        get chosen() { return chosen; },
    };

    init();
})(window, document);
