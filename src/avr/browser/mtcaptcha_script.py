"""Bind MTCaptcha tokens to the site's existing FormData input, once."""

# Serveur-prive's AJAX handler serializes the existing form. Preserve that
# handler and its CSRF/device/session data; do not manufacture a vote request.
MTCAPTCHA_SCRIPT = r"""(config => {
    if (window !== window.top || location.href !== config.source) return;
    const documentId = crypto.randomUUID();
    let record = null, sequence = 0, api = null, reset = null;
    const invalid = () => ({ambiguous: true});
    const attach = () => {
        const current = window.mtcaptcha;
        if (!current || typeof current.getConfiguration !== 'function'
            || typeof current.resetUI !== 'function') return false;
        if (api === current && current.resetUI === reset) return true;
        record = null;
        const original = current.resetUI;
        const wrapper = function(...args) {
            record = null;
            return original.apply(this, args);
        };
        try {
            if (!Reflect.set(current, 'resetUI', wrapper)
                || current.resetUI !== wrapper) return false;
        } catch { return false; }
        api = current; reset = wrapper;
        return true;
    };
    const read = () => {
        if (location.href !== config.source) return invalid();
        if (!attach()) return null;
        const forms = document.querySelectorAll(config.form);
        if (forms.length !== 1) return invalid();
        const form = forms[0];
        if (form.method.toLowerCase() !== 'post'
            || form.action !== config.submit) return invalid();
        const widgets = form.querySelectorAll('.mtcaptcha');
        const fields = form.querySelectorAll(
            '[name="mtcaptcha-verifiedtoken"]');
        if (!widgets.length || !fields.length) return null;
        if (widgets.length !== 1 || fields.length !== 1
            || !(fields[0] instanceof HTMLInputElement)
            || fields[0].type !== 'hidden' || fields[0].disabled
            || fields[0].form !== form) return invalid();
        let settings;
        try { settings = api.getConfiguration(); } catch { return invalid(); }
        const sitekey = settings?.sitekey;
        const declared = window.mtcaptchaConfig;
        // getConfiguration() includes the vendor's default no-op callback.
        // Check the site's declaration instead: this integration uses the
        // global config and FormData, not an explicitly configured callback.
        if (typeof sitekey !== 'string' || !sitekey.length
            || sitekey.length > 256 || !declared
            || typeof declared !== 'object' || Array.isArray(declared)
            || declared.sitekey !== sitekey || declared['verified-callback']) {
            return invalid();
        }
        const widget = widgets[0], input = fields[0];
        if (record && (record.form !== form || record.widget !== widget
            || record.input !== input || record.sitekey !== sitekey)) {
            record = null;
        }
        // A natural solution must never be overwritten by a pending paid one.
        if ((!record || !record.used) && input.value) return invalid();
        if (!record) record = {id: 'avr-mt-' + (++sequence), form, widget,
            input, sitekey, used: false};
        return {document: documentId, id: record.id, url: location.href,
            kind: 'mtcaptcha', page: false, sitekey, used: record.used,
            user_agent: navigator.userAgent};
    };
    Object.defineProperty(window, config.key, {value: {
        read,
        apply: (document, id, token) => {
            const current = read();
            if (!current || current.ambiguous || current.used
                || document !== documentId || id !== current.id) {
                return 'stale';
            }
            record.used = true;
            record.input.value = token;
            record.input.dispatchEvent(new Event('input', {bubbles: true}));
            record.input.dispatchEvent(new Event('change', {bubbles: true}));
            return 'applied';
        }
    }});
})"""
