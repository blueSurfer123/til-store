// Notification bell (base.html). Opens a WebSocket to ws/notifications/
// (backend/consumers.py), shows what the server sends, and sends back
// "mark_read" / "mark_all_read". Reconnects on its own if the connection drops.
// Messages are inserted with textContent only, since they contain game titles
// and admins' reasons.
(function () {
    const root = document.getElementById('notifications');
    if (!root || !('WebSocket' in window)) return;

    const button = document.getElementById('notif-button');
    const label = document.getElementById('notif-label');
    const count = document.getElementById('notif-count');
    const panel = document.getElementById('notif-panel');
    const status = document.getElementById('notif-status');
    const list = document.getElementById('notif-list');
    const markAll = document.getElementById('notif-mark-all');
    const toasts = document.getElementById('notif-toasts');

    let socket = null;
    let retryDelay = 1000;
    let notifications = [];

    // --- Showing things ------------------------------------------------------

    function setUnread(unread) {
        count.hidden = unread === 0;
        count.textContent = unread > 99 ? '99+' : String(unread);
        label.textContent = unread ? 'Notifications, ' + unread + ' unread' : 'Notifications';
        markAll.disabled = unread === 0 || !isOpen();
    }

    function timeAgo(iso) {
        const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
        if (seconds < 60) return 'Just now';
        const minutes = Math.round(seconds / 60);
        if (minutes < 60) return minutes + ' min ago';
        const hours = Math.round(minutes / 60);
        if (hours < 24) return hours + (hours === 1 ? ' hour ago' : ' hours ago');
        return new Date(iso).toLocaleDateString();
    }

    function itemFor(notification) {
        const li = document.createElement('li');
        const entry = document.createElement('button');
        entry.type = 'button';
        entry.className = 'notif__item' + (notification.is_read ? '' : ' notif__item--unread');

        const message = document.createElement('span');
        message.className = 'notif__message';
        message.textContent = notification.message;
        const time = document.createElement('span');
        time.className = 'notif__time';
        time.textContent = timeAgo(notification.created_at);

        entry.append(message, time);
        entry.addEventListener('click', () => openNotification(notification));
        li.appendChild(entry);
        return li;
    }

    function renderList() {
        list.replaceChildren(...notifications.map(itemFor));
        if (notifications.length === 0) {
            status.textContent = 'No notifications yet.';
            status.hidden = false;
        } else if (isOpen()) {
            status.hidden = true;
        }
    }

    function showToast(notification) {
        const toast = document.createElement('div');
        toast.className = 'notif__toast';
        toast.tabIndex = 0;
        toast.textContent = notification.message;
        toast.addEventListener('click', () => {
            toast.remove();
            openNotification(notification);
        });
        toasts.appendChild(toast);
        setTimeout(() => toast.remove(), 7000);
    }

    // --- Talking to the server -----------------------------------------------

    function isOpen() {
        return socket !== null && socket.readyState === WebSocket.OPEN;
    }

    function send(message) {
        if (!isOpen()) return false;
        socket.send(JSON.stringify(message));
        return true;
    }

    function openNotification(notification) {
        if (!notification.is_read && send({ type: 'mark_read', id: notification.id })) {
            notification.is_read = true;
            renderList();
        }
        if (notification.link) window.location.href = notification.link;
    }

    function handle(data) {
        if (data.type === 'snapshot') {
            notifications = data.notifications;
            status.hidden = true;
            renderList();
            setUnread(data.unread);
        } else if (data.type === 'notification') {
            notifications = [data.notification].concat(notifications).slice(0, 20);
            renderList();
            setUnread(data.unread);
            showToast(data.notification);
        } else if (data.type === 'unread') {
            setUnread(data.unread);
        } else if (data.type === 'sale') {
            // A store-wide sale started or ended; pages showing prices refresh them.
            document.dispatchEvent(new CustomEvent('til:sale', { detail: data.sale }));
        }
    }

    function connect() {
        const scheme = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
        socket = new WebSocket(scheme + window.location.host + root.dataset.socketPath);

        socket.addEventListener('open', () => {
            retryDelay = 1000;
        });
        socket.addEventListener('message', (event) => {
            try {
                handle(JSON.parse(event.data));
            } catch (error) {
                // Ignore anything that isn't the JSON we expect.
            }
        });
        socket.addEventListener('close', () => {
            markAll.disabled = true;
            status.textContent = 'Live updates paused. Reconnecting…';
            status.hidden = false;
            // Wait a little longer after each failed attempt, up to 30 seconds.
            setTimeout(connect, retryDelay);
            retryDelay = Math.min(retryDelay * 2, 30000);
        });
    }

    // --- The dropdown --------------------------------------------------------

    function setPanel(open) {
        panel.hidden = !open;
        button.setAttribute('aria-expanded', String(open));
    }

    button.addEventListener('click', () => setPanel(panel.hidden));

    markAll.addEventListener('click', () => {
        if (!send({ type: 'mark_all_read' })) return;
        notifications.forEach((notification) => { notification.is_read = true; });
        renderList();
        setUnread(0);
    });

    document.addEventListener('click', (event) => {
        if (!panel.hidden && !root.contains(event.target)) setPanel(false);
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && !panel.hidden) {
            setPanel(false);
            button.focus();
        }
    });

    connect();
})();
