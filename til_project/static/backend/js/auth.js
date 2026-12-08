/*
 * Wires the register / login / logout UI to the API endpoints via TILApi
 * (see api.js). Forms submit with fetch instead of a full page POST, so a
 * validation error shows inline without a reload; only a real success
 * navigates away.
 *
 * Each form still has method="post" and a normal action, so if this script
 * fails to load the browser falls back to the Django views (and passwords
 * never end up in the URL). Endpoints come from data-* attributes rendered
 * with {% url %}, so there are no hardcoded paths here.
 */
(function () {
    function showMessage(el, text, kind) {
        if (!el) return;
        el.textContent = text;
        el.hidden = false;
        el.className = 'form-message form-message--' + kind;
    }

    function hideMessage(el) {
        if (el) el.hidden = true;
    }

    function setBusy(form, busy, busyLabel) {
        const button = form.querySelector('button[type="submit"]');
        if (!button) return;
        button.disabled = busy;
        if (!button.dataset.originalText) button.dataset.originalText = button.textContent;
        button.textContent = busy ? busyLabel : button.dataset.originalText;
    }

    // Only follow same-site relative paths from ?next=, to avoid an open
    // redirect. "//evil.com" and "/\evil.com" are treated as external by
    // browsers, so both are rejected.
    function safeNext() {
        const next = new URLSearchParams(window.location.search).get('next');
        if (next && next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/\\')) {
            return next;
        }
        return '/';
    }

    const registerForm = document.getElementById('register-form');
    if (registerForm) {
        registerForm.addEventListener('submit', async function (event) {
            // Native validation (required, type="email", maxlength) has
            // already passed by the time submit fires.
            event.preventDefault();
            const message = document.getElementById('form-message');
            const password = registerForm.password1.value;

            if (password !== registerForm.password2.value) {
                showMessage(message, 'Passwords do not match.', 'error');
                registerForm.password2.focus();
                return;
            }

            hideMessage(message);
            setBusy(registerForm, true, 'Creating account…');
            const result = await TILApi.post(registerForm.dataset.endpoint, {
                username: registerForm.username.value.trim(),
                email: registerForm.email.value.trim(),
                display_name: registerForm.display_name.value.trim(),
                role: registerForm.role.value,
                password: password,
            });

            if (result.ok) {
                // Keep the button disabled while the browser navigates away,
                // so a second click can't send a duplicate request.
                showMessage(message, 'Account created. Check your email for the verification code.', 'success');
                window.location.href = '/login/verify/';
            } else {
                setBusy(registerForm, false);
                showMessage(message, result.error, 'error');
            }
        });
    }

    const loginForm = document.getElementById('login-form');
    if (loginForm) {
        loginForm.addEventListener('submit', async function (event) {
            event.preventDefault();
            const message = document.getElementById('form-message');

            hideMessage(message);
            setBusy(loginForm, true, 'Signing in…');
            const result = await TILApi.post(loginForm.dataset.endpoint, {
                username: loginForm.username.value.trim(),
                password: loginForm.password.value,
                next: safeNext(),
            });

            if (result.ok) {
                window.location.href = result.data && result.data.mfa_required
                    ? '/login/verify/'
                    : safeNext();
            } else {
                setBusy(loginForm, false);
                showMessage(message, result.error, 'error');
            }
        });
    }

    const verifyLoginForm = document.getElementById('verify-login-form');
    if (verifyLoginForm) {
        verifyLoginForm.addEventListener('submit', async function (event) {
            event.preventDefault();
            const message = document.getElementById('form-message');

            hideMessage(message);
            setBusy(verifyLoginForm, true, 'Verifying…');
            const result = await TILApi.post(verifyLoginForm.dataset.endpoint, {
                challenge_id: verifyLoginForm.dataset.challengeId,
                code: verifyLoginForm.code.value.trim(),
            });

            if (result.ok) {
                window.location.href = result.data.redirect_to || '/';
            } else {
                setBusy(verifyLoginForm, false);
                showMessage(message, result.error, 'error');
            }
        });
    }

    const passwordResetForm = document.getElementById('password-reset-form');
    if (passwordResetForm) {
        passwordResetForm.addEventListener('submit', async function (event) {
            event.preventDefault();
            const message = document.getElementById('form-message');

            hideMessage(message);
            setBusy(passwordResetForm, true, 'Sending…');
            const result = await TILApi.post(passwordResetForm.dataset.endpoint, {
                email: passwordResetForm.email.value.trim(),
            });

            if (result.ok) {
                window.location.href = passwordResetForm.dataset.successUrl;
            } else {
                setBusy(passwordResetForm, false);
                showMessage(message, result.error, 'error');
            }
        });
    }

    const logoutForm = document.getElementById('logout-form');
    if (logoutForm) {
        logoutForm.addEventListener('submit', async function (event) {
            event.preventDefault();
            const button = logoutForm.querySelector('button[type="submit"]');
            const message = document.getElementById('site-message');
            button.disabled = true;

            const result = await TILApi.post(logoutForm.dataset.endpoint);
            if (result.ok) {
                window.location.href = '/';
                return;
            }

            // A failed logout can mean the session had already expired, in
            // which case the user is effectively signed out. Ask the server
            // instead of guessing from the error text.
            const me = await TILApi.get(logoutForm.dataset.meEndpoint);
            if (me.status === 403 || me.status === 401) {
                window.location.href = '/';
                return;
            }

            button.disabled = false;
            showMessage(message, 'Could not sign out: ' + result.error, 'error');
        });
    }
})();
