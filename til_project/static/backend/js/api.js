/*
 * Shared AJAX helper for the whole site.
 *
 * Every dynamic feature (auth forms, cart, search, ...) should call through
 * TILApi instead of using fetch() directly, so CSRF handling, JSON parsing
 * and error shapes stay consistent in one place.
 *
 * Pass a plain object as the body to send JSON, or a FormData to send
 * multipart/form-data (needed for cover_image / game_file uploads).
 *
 * DRF is configured with SessionAuthentication, so unsafe methods (POST,
 * PATCH, DELETE) must send the X-CSRFToken header read from the csrftoken
 * cookie. base.html renders a bare {% csrf_token %} on every page so that
 * cookie exists even on pages with no <form> element.
 */
(function (window) {
    function getCookie(name) {
        const match = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
        return match ? decodeURIComponent(match[1]) : null;
    }

    // "display_name" -> "Display name", so API field keys read like the form labels.
    function fieldLabel(field) {
        const words = field.replace(/_/g, ' ');
        return words.charAt(0).toUpperCase() + words.slice(1);
    }

    // Turns a DRF-style error body into one readable line.
    //   {"detail": "msg"}          -> "msg"
    //   {"field": ["msg", ...]}    -> "Field: msg"
    //   {"non_field_errors": [..]} -> "msg" (no field prefix)
    //   ["msg", ...]               -> "msg"
    function firstError(data) {
        if (!data || typeof data !== 'object') {
            return 'Something went wrong. Please try again.';
        }
        if (typeof data.detail === 'string') {
            return data.detail;
        }
        // serializers.ValidationError("msg") raised in a view arrives as ["msg"].
        if (Array.isArray(data)) {
            return typeof data[0] === 'string' ? data[0] : 'Something went wrong. Please try again.';
        }
        const entry = Object.entries(data)[0];
        if (entry) {
            const [field, messages] = entry;
            const first = Array.isArray(messages) ? messages[0] : messages;
            if (typeof first !== 'string') {
                // Nested serializer errors: don't show "[object Object]".
                return 'Please check the form and try again.';
            }
            return field === 'non_field_errors' ? first : (fieldLabel(field) + ': ' + first);
        }
        return 'Something went wrong. Please try again.';
    }

    const DEFAULT_TIMEOUT_MS = 10000;
    const UPLOAD_TIMEOUT_MS = 120000;

    async function request(url, { method = 'GET', body = null, timeout = null } = {}) {
        // Uploads can be large, so they get a longer default timeout.
        if (timeout === null) {
            timeout = body instanceof FormData ? UPLOAD_TIMEOUT_MS : DEFAULT_TIMEOUT_MS;
        }
        const headers = { Accept: 'application/json' };
        const safeMethod = method === 'GET' || method === 'HEAD' || method === 'OPTIONS';
        if (!safeMethod) {
            const csrftoken = getCookie('csrftoken');
            if (csrftoken) headers['X-CSRFToken'] = csrftoken;
        }

        let payload;
        if (body instanceof FormData) {
            // File uploads: let the browser set the multipart Content-Type
            // itself, since it has to include the boundary string.
            payload = body;
        } else if (body !== null && body !== undefined) {
            headers['Content-Type'] = 'application/json';
            payload = JSON.stringify(body);
        }

        // Abort slow requests so the UI never hangs on a stuck server.
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);

        let response;
        let text;
        try {
            response = await fetch(url, {
                method, headers, body: payload, credentials: 'same-origin', signal: controller.signal,
            });
            text = await response.text();
        } catch (error) {
            const message = error.name === 'AbortError'
                ? 'The server took too long to respond. Please try again.'
                : 'Network error. Check your connection and try again.';
            return { ok: false, status: 0, data: null, error: message };
        } finally {
            clearTimeout(timer);
        }

        let data = null;
        if (text) {
            try { data = JSON.parse(text); } catch (parseError) { /* non-JSON body, leave data null */ }
        }

        if (response.ok) {
            return { ok: true, status: response.status, data, error: null };
        }
        return { ok: false, status: response.status, data, error: firstError(data) };
    }

    window.TILApi = {
        request: request,
        get: (url) => request(url, { method: 'GET' }),
        post: (url, body) => request(url, { method: 'POST', body }),
        patch: (url, body) => request(url, { method: 'PATCH', body }),
        del: (url) => request(url, { method: 'DELETE' }),
    };
})(window);
