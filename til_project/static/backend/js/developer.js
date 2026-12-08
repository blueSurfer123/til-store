/*
 * Developer game management page (developer_games.html).
 *
 * Lists the signed-in developer's games (drafts included) and lets them add,
 * edit, publish/unpublish and delete games without a page reload. All calls
 * go through TILApi (api.js); endpoints come from data-* attributes on
 * #developer-games.
 *
 * Game data is inserted with textContent / DOM nodes only, never innerHTML,
 * because titles and descriptions are user input.
 */
(function () {
    const root = document.getElementById('developer-games');
    if (!root) return;

    const endpoints = {
        list: root.dataset.listEndpoint,
        games: root.dataset.gamesEndpoint,
        categories: root.dataset.categoriesEndpoint,
    };
    const gameUrl = (id) => endpoints.games + id + '/';

    const statusText = document.getElementById('games-status');
    const table = document.getElementById('games-table');
    const tbody = document.getElementById('games-body');
    const siteMessage = document.getElementById('site-message');

    const panel = document.getElementById('game-form-panel');
    const form = document.getElementById('game-form');
    // form.elements rather than form.title etc., which would collide with built-in form properties.
    const fields = form.elements;
    const formTitle = document.getElementById('game-form-title');
    const formMessage = document.getElementById('game-form-message');
    const categoryBox = document.getElementById('category-options');
    const coverHelp = document.getElementById('cover-help');
    const fileHelp = document.getElementById('file-help');

    let games = [];
    let editingId = null; // null while adding a new game

    function showMessage(el, text, kind) {
        el.textContent = text;
        el.className = 'form-message form-message--' + kind;
        el.hidden = false;
    }

    function hideMessage(el) {
        el.hidden = true;
    }

    // Same fallback text currency.js expects; it converts [data-price] itself when loaded.
    function priceElement(price) {
        const span = document.createElement('span');
        span.dataset.price = price;
        span.textContent = Number(price) === 0 ? 'Free' : 'A$' + Number(price).toFixed(2);
        return span;
    }

    function button(label, action, id, extraClass) {
        const el = document.createElement('button');
        el.type = 'button';
        el.className = 'button button--small' + (extraClass ? ' ' + extraClass : '');
        el.textContent = label;
        el.dataset.action = action;
        el.dataset.id = id;
        return el;
    }

    function cell(...children) {
        const td = document.createElement('td');
        td.append(...children);
        return td;
    }

    function renderRow(game) {
        const tr = document.createElement('tr');
        tr.dataset.id = game.id;

        const info = document.createElement('div');
        info.className = 'game-cell';
        if (game.cover_image) {
            const img = document.createElement('img');
            img.src = game.cover_image;
            img.alt = '';
            img.className = 'game-cell__cover';
            info.append(img);
        }
        const text = document.createElement('div');
        const title = document.createElement('strong');
        title.textContent = game.title;
        const added = document.createElement('span');
        added.className = 'helptext';
        added.textContent = 'Added ' + new Date(game.created_at).toLocaleDateString();
        text.append(title, document.createElement('br'), added);
        info.append(text);

        const badge = document.createElement('span');
        badge.className = 'badge ' + (game.is_published ? 'badge--live' : 'badge--draft');
        badge.textContent = game.is_published ? 'Published' : 'Draft';

        const actions = document.createElement('div');
        actions.className = 'row-actions';
        actions.append(
            button('Edit', 'edit', game.id),
            button(game.is_published ? 'Unpublish' : 'Publish', 'toggle', game.id),
            button('Delete', 'delete', game.id, 'button--danger'),
        );

        tr.append(
            cell(info),
            cell(priceElement(game.price)),
            cell(game.categories.map((c) => c.name).join(', ') || '—'),
            cell(badge),
            cell(actions),
        );
        return tr;
    }

    function renderGames() {
        if (games.length === 0) {
            table.hidden = true;
            statusText.hidden = false;
            statusText.textContent = 'You have not added any games yet. Use "Add game" to create your first listing.';
            return;
        }
        statusText.hidden = true;
        table.hidden = false;
        tbody.replaceChildren(...games.map(renderRow));
    }

    async function loadGames() {
        statusText.hidden = false;
        statusText.textContent = 'Loading your games…';
        const result = await TILApi.get(endpoints.list);
        if (!result.ok) {
            statusText.textContent = 'Could not load your games: ' + result.error + ' ';
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'link-button';
            retry.textContent = 'Try again';
            retry.addEventListener('click', loadGames);
            statusText.append(retry);
            return;
        }
        games = result.data;
        renderGames();
    }

    async function loadCategories() {
        const result = await TILApi.get(endpoints.categories);
        if (!result.ok) {
            categoryBox.textContent = 'Could not load categories: ' + result.error;
            return;
        }
        categoryBox.replaceChildren(...result.data.map((category) => {
            const label = document.createElement('label');
            label.className = 'checkbox';
            const input = document.createElement('input');
            input.type = 'checkbox';
            input.name = 'category_ids';
            input.value = category.id;
            label.append(input, ' ' + category.name);
            return label;
        }));
    }

    function openForm(game) {
        editingId = game ? game.id : null;
        form.reset();
        hideMessage(formMessage);
        formTitle.textContent = game ? 'Edit "' + game.title + '"' : 'Add game';

        if (game) {
            fields.title.value = game.title;
            fields.description.value = game.description;
            fields.price.value = game.price;
            fields.is_published.checked = game.is_published;
            const selected = new Set(game.categories.map((c) => String(c.id)));
            form.querySelectorAll('input[name="category_ids"]').forEach((box) => {
                box.checked = selected.has(box.value);
            });
        }
        coverHelp.textContent = game ? 'Leave empty to keep the current cover.' : 'Required. PNG, JPG or GIF.';
        fileHelp.textContent = game ? 'Leave empty to keep the current file.' : 'Required. A .zip of the game build.';

        panel.hidden = false;
        panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
        fields.title.focus({ preventScroll: true });
    }

    function closeForm() {
        panel.hidden = true;
        editingId = null;
    }

    // Returns [message, field] for the first problem, or null if the form is ok.
    // The API validates too; this just saves a round trip for obvious mistakes.
    function validate() {
        const price = fields.price.value.trim();
        if (!fields.title.value.trim()) return ['Title is required.', fields.title];
        if (!fields.description.value.trim()) return ['Description is required.', fields.description];
        if (price === '' || !(Number(price) >= 0)) return ['Price must be 0 or more.', fields.price];
        if (!form.querySelector('input[name="category_ids"]:checked')) {
            return ['Choose at least one category.', categoryBox.querySelector('input')];
        }
        if (editingId === null && !fields.cover_image.files.length) return ['Choose a cover image.', fields.cover_image];
        if (editingId === null && !fields.game_file.files.length) return ['Choose the game file.', fields.game_file];
        return null;
    }

    function buildFormData() {
        const data = new FormData();
        data.append('title', fields.title.value.trim());
        data.append('description', fields.description.value.trim());
        data.append('price', fields.price.value.trim());
        data.append('is_published', fields.is_published.checked ? 'true' : 'false');
        form.querySelectorAll('input[name="category_ids"]:checked').forEach((box) => {
            data.append('category_ids', box.value);
        });
        // On edit, an empty file input means "keep the current file".
        if (fields.cover_image.files.length) data.append('cover_image', fields.cover_image.files[0]);
        if (fields.game_file.files.length) data.append('game_file', fields.game_file.files[0]);
        return data;
    }

    form.addEventListener('submit', async function (event) {
        event.preventDefault();
        const problem = validate();
        if (problem) {
            showMessage(formMessage, problem[0], 'error');
            if (problem[1]) problem[1].focus();
            return;
        }

        hideMessage(formMessage);
        const submit = form.querySelector('button[type="submit"]');
        submit.disabled = true;
        submit.textContent = editingId === null ? 'Uploading…' : 'Saving…';

        const creating = editingId === null;
        const result = creating
            ? await TILApi.post(endpoints.games, buildFormData())
            : await TILApi.patch(gameUrl(editingId), buildFormData());

        submit.disabled = false;
        submit.textContent = 'Save game';
        if (!result.ok) {
            showMessage(formMessage, result.error, 'error');
            return;
        }

        if (creating) {
            games.unshift(result.data);
        } else {
            games = games.map((game) => (game.id === result.data.id ? result.data : game));
        }
        closeForm();
        renderGames();
        showMessage(siteMessage, '"' + result.data.title + '" was ' + (creating ? 'added.' : 'saved.'), 'success');
    });

    async function togglePublished(game, control) {
        control.disabled = true;
        const result = await TILApi.patch(gameUrl(game.id), { is_published: !game.is_published });
        if (!result.ok) {
            control.disabled = false;
            showMessage(siteMessage, 'Could not update "' + game.title + '": ' + result.error, 'error');
            return;
        }
        games = games.map((g) => (g.id === result.data.id ? result.data : g));
        renderGames();
        showMessage(siteMessage, '"' + game.title + '" is now ' + (result.data.is_published ? 'published.' : 'a draft.'), 'success');
    }

    async function deleteGame(game, control) {
        if (!window.confirm('Delete "' + game.title + '"? This cannot be undone.')) return;
        control.disabled = true;
        const result = await TILApi.del(gameUrl(game.id));
        if (!result.ok) {
            control.disabled = false;
            showMessage(siteMessage, 'Could not delete "' + game.title + '": ' + result.error, 'error');
            return;
        }
        games = games.filter((g) => g.id !== game.id);
        if (editingId === game.id) closeForm();
        renderGames();
        showMessage(siteMessage, '"' + game.title + '" was deleted.', 'success');
    }

    tbody.addEventListener('click', function (event) {
        const control = event.target.closest('button[data-action]');
        if (!control) return;
        const game = games.find((g) => String(g.id) === control.dataset.id);
        if (!game) return;
        hideMessage(siteMessage);

        if (control.dataset.action === 'edit') openForm(game);
        else if (control.dataset.action === 'toggle') togglePublished(game, control);
        else if (control.dataset.action === 'delete') deleteGame(game, control);
    });

    document.getElementById('add-game-button').addEventListener('click', () => {
        hideMessage(siteMessage);
        openForm(null);
    });
    document.getElementById('cancel-game-form').addEventListener('click', closeForm);

    loadCategories();
    loadGames();
})();
