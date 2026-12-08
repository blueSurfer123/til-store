/*
 * "My library" page (library.html).
 *
 * Loads the games the signed-in user owns from the library endpoint and shows
 * each one with a download link. Downloads are ordinary links to the download
 * endpoint: the server checks ownership and the browser saves the file.
 *
 * Game data is inserted with textContent / DOM nodes only, never innerHTML,
 * because titles and descriptions are developer input.
 */
(function () {
    const root = document.getElementById('library');
    if (!root) return;

    const statusText = document.getElementById('library-status');
    const empty = document.getElementById('library-empty');
    const grid = document.getElementById('library-grid');
    const count = document.getElementById('library-count');

    const dateFormat = new Intl.DateTimeFormat('en-AU', { day: 'numeric', month: 'short', year: 'numeric' });

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function cover(game) {
        if (game.cover_image) {
            const img = el('img', 'library-card__cover');
            img.src = game.cover_image;
            img.alt = '';
            img.loading = 'lazy';
            return img;
        }
        const placeholder = el('div', 'library-card__cover library-card__cover--empty', game.title.charAt(0).toUpperCase());
        placeholder.setAttribute('aria-hidden', 'true');
        return placeholder;
    }

    function card(entry) {
        const game = entry.game;
        const item = el('li', 'library-card');
        item.appendChild(cover(game));

        const body = el('div', 'library-card__body');
        body.appendChild(el('h2', 'library-card__title', game.title));
        body.appendChild(el('p', 'library-card__meta', 'by ' + game.developer_name));
        if (game.categories.length) {
            const tags = el('ul', 'library-card__tags');
            tags.setAttribute('aria-label', 'Categories');
            game.categories.forEach((category) => tags.appendChild(el('li', '', category.name)));
            body.appendChild(tags);
        }
        body.appendChild(el('p', 'library-card__meta', 'Added ' + dateFormat.format(new Date(entry.acquired_at))));

        if (entry.download_url) {
            const link = el('a', 'button library-card__download', 'Download');
            link.href = entry.download_url;
            link.setAttribute('download', '');
            link.setAttribute('aria-label', 'Download ' + game.title);
            body.appendChild(link);
        } else {
            body.appendChild(el('p', 'helptext', 'The developer has not uploaded a file yet.'));
        }

        item.appendChild(body);
        return item;
    }

    async function load() {
        const result = await window.TILApi.get(root.dataset.endpoint);
        if (!result.ok) {
            statusText.textContent = 'Could not load your library. ' + result.error;
            statusText.classList.add('library-status--error');
            return;
        }

        statusText.hidden = true;
        if (result.data.length === 0) {
            empty.hidden = false;
            return;
        }
        count.textContent = result.data.length === 1 ? '1 game' : result.data.length + ' games';
        count.hidden = false;
        grid.replaceChildren(...result.data.map(card));
        grid.hidden = false;
    }

    load();
})();
