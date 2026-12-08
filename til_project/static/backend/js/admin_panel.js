// Admin panel page (admin_panel.html). Lists and actions go through the
// /api/admin-panel/ endpoints via TILApi. API data is only ever inserted with
// textContent, since names, titles and reasons are user input.
(function () {
    const root = document.getElementById('admin-panel');
    if (!root) return;

    const endpoints = {
        summary: root.dataset.summaryEndpoint,
        refunds: root.dataset.refundsEndpoint,
        games: root.dataset.gamesEndpoint,
        users: root.dataset.usersEndpoint,
        activity: root.dataset.activityEndpoint,
    };
    const siteMessage = document.getElementById('site-message');
    const refundFilter = document.getElementById('refund-status-filter');
    const gameSearch = document.getElementById('game-search');
    const userSearch = document.getElementById('user-search');

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = text;
        return node;
    }

    function cell(...children) {
        const td = document.createElement('td');
        td.append(...children);
        return td;
    }

    function badge(text, kind) {
        return el('span', 'badge badge--' + kind, text);
    }

    function actionButton(label, action, id, extraClass) {
        const button = el('button', 'button button--small' + (extraClass ? ' ' + extraClass : ''), label);
        button.type = 'button';
        button.dataset.action = action;
        button.dataset.id = id;
        return button;
    }

    function twoLines(main, secondary) {
        const wrapper = el('div');
        wrapper.append(el('strong', null, main), el('span', 'admin-secondary', secondary));
        return wrapper;
    }

    function formatDate(iso) {
        return iso ? new Date(iso).toLocaleString() : '';
    }

    function showMessage(target, text, kind) {
        target.textContent = text;
        target.className = 'form-message form-message--' + kind;
        target.hidden = false;
    }

    function hideMessage(target) {
        target.hidden = true;
    }

    // data-price lets currency.js convert it, same as on the developer page.
    function priceElement(price) {
        const span = el('span', null, Number(price) === 0 ? 'Free' : 'A$' + Number(price).toFixed(2));
        span.dataset.price = price;
        return span;
    }

    // Orders keep the currency they were paid in, so this isn't converted.
    function refundAmount(refund) {
        const decimals = refund.currency === 'JPY' ? 0 : 2;
        return refund.currency + ' ' + Number(refund.amount).toFixed(decimals);
    }

    const REFUND_BADGES = {
        requested: ['Waiting for review', 'pending'],
        approved: ['Approved', 'live'],
        completed: ['Refunded', 'live'],
        rejected: ['Rejected', 'danger'],
    };

    function refundRow(refund) {
        const [label, kind] = REFUND_BADGES[refund.status] || [refund.status_display, 'draft'];
        const when = refund.resolved_at
            ? 'Resolved ' + formatDate(refund.resolved_at)
            : 'Requested ' + formatDate(refund.requested_at);

        const actions = el('div', 'row-actions');
        if (refund.status === 'requested') {
            actions.append(
                actionButton('Approve', 'approve', refund.id),
                actionButton('Reject', 'reject', refund.id, 'button--danger'),
            );
        }

        const row = el('tr');
        row.dataset.id = refund.id;
        row.append(
            cell(twoLines('Refund #' + refund.id, when)),
            cell('@' + refund.gamer),
            cell(twoLines(refund.game_title, refund.gamer_reason ? '“' + refund.gamer_reason + '”' : 'No reason given')),
            cell(refundAmount(refund)),
            cell(badge(label, kind)),
            cell(actions),
        );
        return row;
    }

    function gameStatus(game) {
        if (game.taken_down) return badge('Taken down', 'danger');
        return game.is_published ? badge('Published', 'live') : badge('Draft', 'draft');
    }

    function gameRow(game) {
        const actions = el('div', 'row-actions');
        actions.append(game.taken_down
            ? actionButton('Restore', 'restore', game.id)
            : actionButton('Take down', 'takedown', game.id, 'button--danger'));

        const statusCell = cell(gameStatus(game));
        if (game.takedown_reason) statusCell.append(el('span', 'admin-secondary', game.takedown_reason));

        const row = el('tr');
        row.dataset.id = game.id;
        row.append(
            cell(twoLines(game.title, 'Added ' + new Date(game.created_at).toLocaleDateString())),
            cell(twoLines(game.developer, '@' + game.developer_username)),
            cell(priceElement(game.price)),
            statusCell,
            cell(actions),
        );
        return row;
    }

    function userRow(user) {
        const role = el('span', null, user.role.charAt(0).toUpperCase() + user.role.slice(1));
        const roleCell = cell(role);
        if (user.is_admin) roleCell.append(badge('Admin', 'role'));

        let actions;
        if (user.protected_reason) {
            actions = el('p', 'admin-locked', user.protected_reason);
        } else {
            actions = el('div', 'row-actions');
            actions.append(user.is_active
                ? actionButton('Deactivate', 'deactivate', user.id, 'button--danger')
                : actionButton('Reactivate', 'reactivate', user.id));
        }

        const row = el('tr');
        row.dataset.id = user.id;
        row.append(
            cell(twoLines(user.display_name || user.username, '@' + user.username)),
            cell(user.email),
            roleCell,
            cell(user.is_active ? badge('Active', 'live') : badge('Deactivated', 'danger')),
            cell(actions),
        );
        return row;
    }

    function activityRow(entry) {
        const row = el('tr');
        row.append(
            cell(formatDate(entry.created_at)),
            cell('@' + entry.admin),
            cell(entry.action_display),
            cell(entry.target_label),
            cell(el('span', 'admin-log-reason', entry.reason || '—')),
        );
        return row;
    }

    function withSearch(url, term) {
        term = term.trim();
        return term ? url + '?search=' + encodeURIComponent(term) : url;
    }

    const sections = {
        refunds: {
            url: () => endpoints.refunds + '?status=' + encodeURIComponent(refundFilter.value),
            empty: () => refundFilter.value === 'requested'
                ? 'No refund requests are waiting for review.'
                : 'No refund requests match this filter.',
            render: refundRow,
        },
        games: {
            url: () => withSearch(endpoints.games, gameSearch.value),
            empty: () => gameSearch.value.trim() ? 'No games match your search.' : 'No games have been listed yet.',
            render: gameRow,
        },
        users: {
            url: () => withSearch(endpoints.users, userSearch.value),
            empty: () => 'No accounts match your search.',
            render: userRow,
        },
        activity: {
            url: () => endpoints.activity,
            empty: () => 'No admin actions yet. Approvals, rejections and suspensions will appear here.',
            render: activityRow,
        },
    };
    Object.values(sections).forEach((section) => {
        section.items = new Map();
        section.requestId = 0;
    });

    function panelFor(name) {
        return document.getElementById('panel-' + name);
    }

    async function loadSection(name) {
        const section = sections[name];
        const panel = panelFor(name);
        const status = panel.querySelector('[data-status]');
        const table = panel.querySelector('table');
        const tbody = table.querySelector('tbody');

        const requestId = ++section.requestId;
        status.hidden = false;
        status.textContent = 'Loading…';

        const result = await TILApi.get(section.url());
        // Drop responses from an older search that finished after a newer one.
        if (requestId !== section.requestId) return;

        if (!result.ok) {
            table.hidden = true;
            status.textContent = 'Could not load this list: ' + result.error + ' ';
            const retry = el('button', 'link-button', 'Try again');
            retry.type = 'button';
            retry.addEventListener('click', () => loadSection(name));
            status.append(retry);
            return;
        }

        section.items = new Map(result.data.map((item) => [String(item.id), item]));
        if (result.data.length === 0) {
            table.hidden = true;
            status.textContent = section.empty();
            return;
        }
        status.hidden = true;
        table.hidden = false;
        tbody.replaceChildren(...result.data.map(section.render));
    }

    async function loadSummary() {
        const result = await TILApi.get(endpoints.summary);
        if (!result.ok) return;
        root.querySelectorAll('[data-count]').forEach((counter) => {
            const value = result.data[counter.dataset.count];
            counter.textContent = value;
            counter.classList.toggle('admin-count--alert', counter.dataset.count === 'pending_refunds' && value > 0);
        });
    }

    const tabs = Array.from(root.querySelectorAll('[role="tab"]'));

    function selectTab(tab, moveFocus) {
        tabs.forEach((other) => {
            const selected = other === tab;
            other.setAttribute('aria-selected', String(selected));
            other.tabIndex = selected ? 0 : -1;
            panelFor(other.dataset.tab).hidden = !selected;
        });
        if (moveFocus) tab.focus();
        hideMessage(siteMessage);
        loadSection(tab.dataset.tab);
    }

    tabs.forEach((tab, index) => {
        tab.addEventListener('click', () => selectTab(tab, false));
        tab.addEventListener('keydown', (event) => {
            const keys = {
                ArrowRight: (index + 1) % tabs.length,
                ArrowLeft: (index - 1 + tabs.length) % tabs.length,
                Home: 0,
                End: tabs.length - 1,
            };
            if (event.key in keys) {
                event.preventDefault();
                selectTab(tabs[keys[event.key]], true);
            }
        });
    });

    refundFilter.addEventListener('change', () => loadSection('refunds'));

    function debounce(fn, delay) {
        let timer;
        return () => {
            clearTimeout(timer);
            timer = setTimeout(fn, delay);
        };
    }
    gameSearch.addEventListener('input', debounce(() => loadSection('games'), 300));
    userSearch.addEventListener('input', debounce(() => loadSection('users'), 300));

    const ACTIONS = {
        approve: {
            section: 'refunds',
            path: 'approve',
            title: (r) => 'Approve refund #' + r.id + '?',
            body: (r) => refundAmount(r) + ' goes back to @' + r.gamer
                + ' through Stripe, and ' + r.game_title + ' is removed from their library.',
            confirm: 'Approve refund',
            done: 'Refund approved and paid back.',
            hint: '(optional, shown to the gamer and saved in the activity log)',
        },
        reject: {
            section: 'refunds',
            path: 'reject',
            title: (r) => 'Reject refund #' + r.id + '?',
            body: (r) => '@' + r.gamer + ' keeps ' + r.game_title + ' and the request will be closed.',
            confirm: 'Reject refund',
            done: 'Refund rejected.',
            danger: true,
            hint: '(optional, shown to the gamer and saved in the activity log)',
        },
        takedown: {
            section: 'games',
            path: 'take-down',
            title: (g) => 'Take down "' + g.title + '"?',
            body: (g) => 'It leaves the store straight away and @' + g.developer_username
                + ' can\'t publish it again until an admin restores it. Players who already bought it keep it.',
            confirm: 'Take down game',
            done: 'Game taken down.',
            danger: true,
            hint: '(optional, shown to the developer and saved in the activity log)',
        },
        restore: {
            section: 'games',
            path: 'restore',
            title: (g) => 'Restore "' + g.title + '"?',
            body: (g) => '@' + g.developer_username + ' will be able to publish it again. It stays unpublished until they do.',
            confirm: 'Restore game',
            done: 'Game restored. The developer can publish it again.',
            hint: '(optional, shown to the developer and saved in the activity log)',
        },
        deactivate: {
            section: 'users',
            path: 'deactivate',
            title: (u) => 'Deactivate @' + u.username + '?',
            body: () => 'They are signed out on their next page load and cannot sign in until the account is reactivated.',
            confirm: 'Deactivate account',
            done: 'Account deactivated.',
            danger: true,
        },
        reactivate: {
            section: 'users',
            path: 'reactivate',
            title: (u) => 'Reactivate @' + u.username + '?',
            body: () => 'They will be able to sign in again.',
            confirm: 'Reactivate account',
            done: 'Account reactivated.',
        },
    };

    const dialog = document.getElementById('admin-dialog');
    const dialogForm = document.getElementById('admin-dialog-form');
    const dialogTitle = document.getElementById('admin-dialog-title');
    const dialogBody = document.getElementById('admin-dialog-body');
    const dialogMessage = document.getElementById('admin-dialog-message');
    const reasonField = document.getElementById('admin-reason');
    const reasonHint = document.getElementById('admin-reason-hint');
    const confirmButton = document.getElementById('admin-dialog-confirm');
    const cancelButton = document.getElementById('admin-dialog-cancel');

    let pending = null;

    function openDialog(definition, item, trigger) {
        pending = { definition, item, trigger };
        dialogTitle.textContent = definition.title(item);
        dialogBody.textContent = definition.body(item);
        confirmButton.textContent = definition.confirm;
        confirmButton.className = 'button' + (definition.danger ? ' button--confirm-danger' : '');
        confirmButton.disabled = false;
        reasonField.value = '';
        // Refund and game reasons reach the gamer or developer as a notification.
        reasonHint.textContent = definition.hint || '(optional, saved in the activity log)';
        hideMessage(dialogMessage);
        dialog.showModal();
        reasonField.focus();
    }

    function replaceRow(sectionName, item) {
        const section = sections[sectionName];
        section.items.set(String(item.id), item);
        const oldRow = panelFor(sectionName).querySelector('tbody tr[data-id="' + item.id + '"]');
        if (!oldRow) return;
        const newRow = section.render(item);
        newRow.classList.add('admin-row--updated');
        oldRow.replaceWith(newRow);
    }

    root.addEventListener('click', (event) => {
        const trigger = event.target.closest('button[data-action]');
        if (!trigger) return;
        const definition = ACTIONS[trigger.dataset.action];
        if (!definition) return;
        const item = sections[definition.section].items.get(trigger.dataset.id);
        if (item) openDialog(definition, item, trigger);
    });

    cancelButton.addEventListener('click', () => dialog.close());

    dialog.addEventListener('close', () => {
        if (pending && pending.trigger.isConnected) pending.trigger.focus();
        pending = null;
    });

    dialogForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (!pending) return;
        const { definition, item } = pending;
        const url = endpoints[definition.section] + item.id + '/' + definition.path + '/';

        confirmButton.disabled = true;
        hideMessage(dialogMessage);
        const result = await TILApi.post(url, { reason: reasonField.value.trim() });
        confirmButton.disabled = false;

        if (!result.ok) {
            showMessage(dialogMessage, result.error, 'error');
            // 404/409: someone else changed it first, so reload the list.
            if (result.status === 404 || result.status === 409) {
                loadSection(definition.section);
                loadSummary();
            }
            return;
        }

        dialog.close();
        replaceRow(definition.section, result.data);
        showMessage(siteMessage, definition.done, 'success');
        loadSummary();
    });

    // Store-wide flash sale: one sale runs at a time (starting one ends the last).
    const saleBox = document.getElementById('admin-sale');
    const saleState = document.getElementById('admin-sale-state');
    const saleForm = document.getElementById('admin-sale-form');
    const saleName = document.getElementById('sale-name');
    const salePercent = document.getElementById('sale-percent');
    const saleStart = document.getElementById('sale-start');
    const saleEnd = document.getElementById('sale-end');

    function showSale(sale) {
        saleBox.classList.toggle('admin-sale--live', Boolean(sale));
        saleEnd.hidden = !sale;
        saleStart.textContent = sale ? 'Replace sale' : 'Start sale';
        saleState.textContent = sale
            ? 'Live now: ' + sale.name + ', ' + sale.percent_off + '% off every game.'
            : 'No sale is running. Prices are at full price.';
    }

    async function loadSale() {
        const result = await TILApi.get(saleBox.dataset.currentEndpoint);
        if (result.ok) showSale(result.data.sale);
        else saleState.textContent = 'Could not check the current sale: ' + result.error;
    }

    saleForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        saleStart.disabled = true;
        hideMessage(siteMessage);
        const result = await TILApi.post(saleBox.dataset.startEndpoint, {
            name: saleName.value.trim(),
            percent_off: Number(salePercent.value),
        });
        saleStart.disabled = false;
        if (!result.ok) {
            showMessage(siteMessage, result.error, 'error');
            return;
        }
        showSale(result.data);
        showMessage(siteMessage, 'Flash sale started: ' + result.data.percent_off + '% off.', 'success');
    });

    saleEnd.addEventListener('click', async () => {
        saleEnd.disabled = true;
        hideMessage(siteMessage);
        const result = await TILApi.post(saleBox.dataset.endEndpoint, {});
        saleEnd.disabled = false;
        if (!result.ok) {
            showMessage(siteMessage, result.error, 'error');
            loadSale();
            return;
        }
        showSale(null);
        showMessage(siteMessage, 'Flash sale ended. Prices are back to normal.', 'success');
    });

    selectTab(tabs[0], false);
    loadSummary();
    loadSale();
})();
