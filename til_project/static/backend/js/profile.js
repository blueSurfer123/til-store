/*
 * Settings page (profile.html).
 *
 * Saves display name, profile picture and preferred currency with one
 * PATCH /api/profile/ (multipart, because of the picture), then updates the
 * header (name and currency picker) without a page reload.
 */
(function (window, document) {
    const form = document.getElementById('profile-form');
    if (!form) return;

    const fields = form.elements;
    const message = document.getElementById('profile-message');
    const preview = document.getElementById('profile-preview');
    const previewEmpty = document.getElementById('profile-preview-empty');
    const removeLabel = document.getElementById('remove-image-label');
    const submit = form.querySelector('button[type="submit"]');

    function showMessage(text, kind) {
        message.textContent = text;
        message.className = 'form-message form-message--' + kind;
        message.hidden = false;
    }

    function showPicture(url, initial) {
        preview.hidden = !url;
        if (url) preview.src = url;
        previewEmpty.hidden = Boolean(url);
        previewEmpty.textContent = initial;
        removeLabel.hidden = !url;
    }

    // Local preview as soon as a file is picked; nothing is uploaded until Save.
    fields.profile_image.addEventListener('change', () => {
        const file = fields.profile_image.files[0];
        if (!file) return;
        // A data: URL rather than URL.createObjectURL, because the CSP allows
        // img-src 'self' data: but not blob:.
        const reader = new FileReader();
        reader.addEventListener('load', () => showPicture(reader.result, ''));
        reader.readAsDataURL(file);
        fields.remove_profile_image.checked = false;
    });

    // Keep this form in step with the header picker. Use the user's choice, not the
    // displayed currency: when rates are unavailable prices fall back to AUD, and
    // copying that here would silently save AUD on the next "Save changes".
    const fallbackNote = document.getElementById('currency-fallback-note');
    document.addEventListener('til:currencychange', (event) => {
        fields.preferred_currency.value = event.detail.chosen;
        fallbackNote.hidden = event.detail.currency === event.detail.chosen;
    });

    function updateHeader(profile) {
        const name = document.getElementById('nav-display-name');
        if (name) name.textContent = profile.display_name;
        document.body.dataset.preferredCurrency = profile.preferred_currency;
        if (window.TILCurrency) window.TILCurrency.use(profile.preferred_currency);
    }

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        message.hidden = true;

        const data = new FormData();
        data.append('display_name', fields.display_name.value);
        data.append('preferred_currency', fields.preferred_currency.value);
        if (fields.profile_image.files[0]) {
            data.append('profile_image', fields.profile_image.files[0]);
        } else if (fields.remove_profile_image.checked) {
            data.append('remove_profile_image', 'true');
        }

        submit.disabled = true;
        const result = await window.TILApi.patch(form.dataset.endpoint, data);
        submit.disabled = false;

        if (!result.ok) {
            showMessage(result.error, 'error');
            return;
        }
        const profile = result.data;
        fields.display_name.value = profile.display_name;
        fields.profile_image.value = '';
        fields.remove_profile_image.checked = false;
        showPicture(profile.profile_image, profile.display_name.charAt(0).toUpperCase());
        updateHeader(profile);
        showMessage('Your settings were saved.', 'success');
    });
})(window, document);
